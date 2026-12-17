"""Provision native VAT setup without replacing company books or user master data."""

import frappe

from kmu_erp_austria.setup.country_tax_rules import (
	SETUP_KEY,
	configure_item_tax_settings,
	ensure_tax_selection_fields,
	retire_legacy_party_tax_fields,
	setup_enabled,
)
from kmu_erp_austria.setup.legacy_tax_cleanup import retire_legacy_tax_setup
from kmu_erp_austria.setup.party_group_tax_rules import ensure_party_group_tax_rules
from kmu_erp_austria.setup.simplified_tax_migration import (
	ensure_neutral_item_group,
	migrate_simplified_tax_setup,
)
from kmu_erp_austria.setup.tax_accounts import ensure_tax_accounts
from kmu_erp_austria.setup.tax_templates import import_tax_templates


def ensure_tax_configuration(company: str | None = None) -> None:
	retire_legacy_party_tax_fields()
	ensure_tax_selection_fields()
	ensure_neutral_item_group()
	if company and frappe.get_cached_value("Company", company, "country") not in ("Austria", "Österreich"):
		return
	# Items, item groups and parties are shared between companies. Even a
	# single Company update must prepare all Austrian companies before those
	# masters can lose their old category-based assignments.
	companies = frappe.get_all("Company", pluck="name")
	prepared = []
	blocked = []
	for name in companies:
		if frappe.get_cached_value("Company", name, "country") not in ("Austria", "Österreich"):
			continue
		if not ensure_tax_accounts(name):
			blocked.append(name)
			continue
		import_tax_templates(company=name)
		if not _templates_ready(name):
			frappe.logger("kmu_tax_setup").warning(
				"Tax migration for %s skipped: a required country template is missing or customized.", name
			)
			blocked.append(name)
			continue
		prepared.append(name)
	if blocked:
		frappe.logger("kmu_tax_setup").warning(
			"Global tax master migration skipped: Austrian companies are not ready: %s", ", ".join(blocked)
		)
		return
	if not prepared:
		return
	configure_item_tax_settings()
	# Provision every company's accounts before the initial shared master
	# migration. Later updates maintain templates and rules without revisiting
	# Item Tax rows retained for historical/open documents during that migration.
	for name in prepared:
		if not setup_enabled(name):
			report = migrate_simplified_tax_setup(name)
			for row in report["preserved"]:
				frappe.logger("kmu_tax_setup").info("Preserved tax configuration: %s", row)
			retire_legacy_tax_setup(name)
			frappe.db.set_global(f"{SETUP_KEY}:{name}", "1")
		ensure_party_group_tax_rules(name)


def _templates_ready(company):
	from kmu_erp_austria.setup.tax_templates import (
		AT_PURCHASE_TEMPLATES,
		AT_SALES_TEMPLATES,
		THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS,
		_document_template_matches,
	)

	for tax_type, definitions in (("Sales", AT_SALES_TEMPLATES), ("Purchase", AT_PURCHASE_TEMPLATES)):
		for spec in definitions:
			if spec["title"] in THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS:
				continue  # Optional third-country templates do not gate the shared migration.
			doctype = f"{tax_type} Taxes and Charges Template"
			name = frappe.db.get_value(
				doctype, {"company": company, "title": spec["title"], "disabled": 0}, "name"
			)
			if not name or not _document_template_matches(
				frappe.get_doc(doctype, name), company, tax_type, spec
			):
				return False
	return True


def on_company_update(doc, method=None) -> None:
	# The native Company controller creates its chart before on_update app hooks run.
	ensure_tax_configuration(company=doc.name)
