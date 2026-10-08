"""Provision native VAT setup without replacing company books or user master data."""

import frappe

from kmu_erp_austria.setup.item_group_defaults import ensure_item_groups, import_item_group_defaults
from kmu_erp_austria.setup.legacy_tax_cleanup import retire_legacy_tax_setup
from kmu_erp_austria.setup.tax_accounts import ensure_tax_accounts
from kmu_erp_austria.setup.tax_templates import import_tax_templates


def ensure_tax_configuration(company: str | None = None) -> None:
	ensure_item_groups()
	companies = [company] if company else frappe.get_all("Company", pluck="name")
	for name in companies:
		if frappe.get_cached_value("Company", name, "country") not in ("Austria", "Österreich"):
			continue
		if not ensure_tax_accounts(name):
			continue
		import_tax_templates(company=name)
		import_item_group_defaults(company=name)
		retire_legacy_tax_setup(name)


def on_company_update(doc, method=None) -> None:
	# The native Company controller creates its chart before on_update app hooks run.
	ensure_tax_configuration(company=doc.name)
