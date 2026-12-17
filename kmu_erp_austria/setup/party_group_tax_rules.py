# ruff: noqa: RUF001
"""Opt-in native group defaults for confirmed recurring Austrian tax cases.

Groups describe the party's usual transactions, not proof of tax eligibility.
No party is regrouped and no custom tax selector or calculation is introduced.
"""

from __future__ import annotations

import hashlib
import json

import frappe
from frappe.utils import cint

from kmu_erp_austria.setup.country_tax_rules import RULE_MARKER, THIRD_COUNTRY_SIGNATURE
from kmu_erp_austria.setup.tax_templates import (
	EXPORT_GOODS,
	EXPORT_SERVICES,
	IMPORT_GOODS,
	IMPORT_SERVICES,
	TAX_RULE_FILTER_FIELDS,
	THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS,
	_document_template_matches,
	_tax_rule_name,
	document_template_title,
	is_austrian_company,
)
from kmu_erp_austria.setup.vat_territory import EU_COUNTRIES, EU_VAT_COUNTRIES

GROUPS_KEY = "kmu_native_tax_groups_v1"
RULES_KEY = "kmu_native_group_tax_rules_v1"
CUSTOMER_GROUPS = (
	"Privatkunden",
	"Privatkunden – Warenversand",
	"Geschäftskunden",
	"Geschäftskunden – Waren",
	"Geschäftskunden – Dienstleistungen",
)
SUPPLIER_GROUPS = (
	"Lieferanten – Waren",
	"Lieferanten – Dienstleistungen",
	"Lieferanten – Sonderfälle",
)
THIRD_COUNTRY_CASES = (
	("export_goods", "Sales", "Geschäftskunden – Waren", EXPORT_GOODS),
	("export_services", "Sales", "Geschäftskunden – Dienstleistungen", EXPORT_SERVICES),
	("import_goods", "Purchase", "Lieferanten – Waren", IMPORT_GOODS),
	("import_services", "Purchase", "Lieferanten – Dienstleistungen", IMPORT_SERVICES),
)
SNAPSHOT_FIELDS = (
	"company",
	"tax_type",
	"tax_category",
	*TAX_RULE_FILTER_FIELDS,
	"sales_tax_template",
	"purchase_tax_template",
	"from_date",
	"to_date",
	"priority",
	"use_for_shopping_cart",
	RULE_MARKER,
)


def ensure_party_group_tax_rules(company):
	"""Provision native defaults idempotently; preserve custom and dated rules.

	The registry records only documents actually created here. Removing the OSS
	company flag retires only an unchanged OSS rule created by this function.
	"""
	report = {key: [] for key in ("groups", "rules", "removed", "preserved")}
	if not is_austrian_company(company):
		return report
	groups = _ensure_groups(report)
	expected = list(_expected_rules(company, groups))
	registry_key = f"{RULES_KEY}:{company}"
	registry = _read_registry(registry_key)
	original = dict(registry)
	existing = frappe.get_all("Tax Rule", fields=["name", *SNAPSHOT_FIELDS, THIRD_COUNTRY_SIGNATURE])
	# Store the original fingerprint on each optional rule. Adding many countries
	# must not overflow the 64 KiB DefaultValue registry used by existing rules.
	expected_signatures = {
		v[THIRD_COUNTRY_SIGNATURE] for v, _label in expected if THIRD_COUNTRY_SIGNATURE in v
	}
	for row in list(existing):
		signature = row.get(THIRD_COUNTRY_SIGNATURE)
		if row.company != company or not signature or signature in expected_signatures:
			continue
		if not row.get(RULE_MARKER) or _signature(row) != signature or _has_extra_custom_values(row.name):
			report["preserved"].append(row.name)
			continue
		frappe.delete_doc("Tax Rule", row.name, ignore_permissions=True)
		existing.remove(row)
		report["removed"].append(row.name)
	for name, entry in list(registry.items()):
		is_retired_oss = entry.get("oss") and not cint(
			frappe.get_cached_value("Company", company, "kmu_oss_enabled")
		)
		if not is_retired_oss:
			continue
		current = next((row for row in existing if row.name == name), None)
		if current and _signature(current) == entry["signature"] and not _has_extra_custom_values(name):
			frappe.delete_doc("Tax Rule", name, ignore_permissions=True)
			existing.remove(current)
			report["removed"].append(name)
		elif current:
			report["preserved"].append(name)
			continue
		del registry[name]
	for values, label in expected:
		# Unrestricted-company rules also apply here. Never hide an existing
		# deliberate rule behind a new generated rule for the same context.
		if any(_same_context(row, values) for row in existing):
			continue
		doc = frappe.get_doc({"doctype": "Tax Rule", **values})
		doc.insert(ignore_permissions=True, set_name=_tax_rule_name(company, label))
		snapshot = _snapshot(doc)
		if THIRD_COUNTRY_SIGNATURE not in values:
			registry[doc.name] = {
				"signature": _signature(doc),
				"oss": doc.tax_type == "Sales"
				and doc.customer_group == "Privatkunden – Warenversand"
				and doc.shipping_country == "Germany",
			}
		existing.append(frappe._dict(name=doc.name, **snapshot))
		report["rules"].append(doc.name)
	if registry != original:
		frappe.db.set_global(registry_key, json.dumps(registry, sort_keys=True))
	return report


def _ensure_groups(report):
	registry = _read_registry(GROUPS_KEY)
	original = {key: list(value) for key, value in registry.items()}
	available = {}
	for doctype, names, field, parent in (
		("Customer Group", CUSTOMER_GROUPS, "customer_group_name", "parent_customer_group"),
		("Supplier Group", SUPPLIER_GROUPS, "supplier_group_name", "parent_supplier_group"),
	):
		root = frappe.db.get_value(doctype, {parent: ["is", "not set"], "is_group": 1}, "name")
		if not root:
			root_name = "All Customer Groups" if doctype == "Customer Group" else "All Supplier Groups"
			root = (
				frappe.get_doc({"doctype": doctype, field: root_name, "is_group": 1})
				.insert(ignore_permissions=True)
				.name
			)
		owned = registry.setdefault(doctype, [])
		available[doctype] = set()
		for name in names:
			if frappe.db.exists(doctype, name):
				if name not in owned or cint(frappe.db.get_value(doctype, name, "is_group")):
					report["preserved"].append(f"{doctype}: {name}")
					continue
			else:
				frappe.get_doc({"doctype": doctype, field: name, parent: root, "is_group": 0}).insert(
					ignore_permissions=True
				)
				if name not in owned:
					owned.append(name)
				report["groups"].append(name)
			available[doctype].add(name)
	if registry != original:
		frappe.db.set_global(GROUPS_KEY, json.dumps(registry, sort_keys=True))
	return available


def validate_third_country_rules(doc, method=None):
	seen = set()
	for row in doc.get("kmu_third_country_rules") or []:
		if doc.country not in ("Austria", "Österreich") or not row.country or row.country in EU_VAT_COUNTRIES:
			frappe.throw(
				frappe._(
					"Third-country rules require an Austrian company and a country outside the EU VAT area."
				)
			)
		if row.country in seen:
			frappe.throw(frappe._("Select each third country only once."))
		if row.country == "Northern Ireland" and (row.export_goods or row.import_goods):
			frappe.throw(frappe._("Northern Ireland follows EU VAT rules for goods."))
		seen.add(row.country)


def _third_country_rules(company, groups):
	rows = frappe.get_all(
		"KMU Third Country Rule",
		filters={"parenttype": "Company", "parentfield": "kmu_third_country_rules", "parent": company},
		fields=["country", *(case[0] for case in THIRD_COUNTRY_CASES)],
	)
	for flag, tax_type, group, title in THIRD_COUNTRY_CASES:
		doctype = "Customer Group" if tax_type == "Sales" else "Supplier Group"
		countries = {row.country for row in rows if row.country and cint(row.get(flag))} - EU_VAT_COUNTRIES
		if title in (EXPORT_GOODS, IMPORT_GOODS):
			countries.discard("Northern Ireland")
		if not countries or group not in groups[doctype]:
			continue
		template = safe_group_template(company, tax_type, title)
		if not template:
			continue
		for country in sorted(countries):
			values = _rule_values(company, tax_type, group, template)
			values[THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS[title]] = country
			if title == IMPORT_GOODS:
				# An EU billing address and a third-country dispatch can both
				# match group defaults. Prefer dispatch, below explicit rules.
				values["priority"] = -9
			values[THIRD_COUNTRY_SIGNATURE] = _signature(values)
			yield values, f"{title} – {frappe._(country, lang='de')}"


def _expected_rules(company, groups):
	yield from _third_country_rules(company, groups)
	for tax_type, group, title, label in (
		("Sales", "Geschäftskunden – Waren", "EU – Waren", "EU – Warenlieferung"),
		("Sales", "Geschäftskunden – Dienstleistungen", "EU – Dienstleistungen", "EU – Dienstleistung"),
		("Purchase", "Lieferanten – Waren", "EU – Waren", "EU – Warenerwerb"),
		("Purchase", "Lieferanten – Dienstleistungen", "EU – Dienstleistungen", "EU – Dienstleistung"),
	):
		doctype = "Customer Group" if tax_type == "Sales" else "Supplier Group"
		if group not in groups[doctype]:
			continue
		template = safe_group_template(company, tax_type, title)
		if not template:
			continue
		for country in sorted(EU_COUNTRIES - {"Austria"}):
			values = _rule_values(company, tax_type, group, template)
			country_field = (
				"shipping_country" if tax_type == "Sales" and title == "EU – Waren" else "billing_country"
			)
			values[country_field] = country
			kind = "Verkauf" if tax_type == "Sales" else "Einkauf"
			yield values, f"{label} – {frappe._(country, lang='de')} – {kind}"
	if template := safe_group_template(company, "Sales", "Österreich"):
		for group in ("Geschäftskunden – Waren", "Privatkunden – Warenversand"):
			if group in groups["Customer Group"]:
				values = _rule_values(company, "Sales", group, template)
				values["shipping_country"] = "Austria"
				yield values, f"Österreich – Warenlieferung – {group}"
	if (
		"Privatkunden – Warenversand" in groups["Customer Group"]
		and cint(frappe.get_cached_value("Company", company, "kmu_oss_enabled"))
		and (template := safe_group_template(company, "Sales", "Deutschland"))
	):
		values = _rule_values(company, "Sales", "Privatkunden – Warenversand", template)
		values["shipping_country"] = "Germany"
		# Group + destination matches more conditions than the domestic billing
		# rule. Keep low priority so equally specific explicit party rules win.
		yield values, "Deutschland – OSS für Warenversand"


def safe_group_template(company, tax_type, title):
	"""Return only an active, unchanged bundled template for a default rule."""
	from kmu_erp_austria.setup.tax_templates import AT_PURCHASE_TEMPLATES, AT_SALES_TEMPLATES

	title = document_template_title(tax_type, title)
	definitions = AT_SALES_TEMPLATES if tax_type == "Sales" else AT_PURCHASE_TEMPLATES
	spec = next(row for row in definitions if row["title"] == title)
	doctype = f"{tax_type} Taxes and Charges Template"
	name = frappe.db.get_value(
		doctype,
		{"company": company, "title": title, "disabled": 0, "tax_category": ["is", "not set"]},
		"name",
	)
	if name and _document_template_matches(frappe.get_doc(doctype, name), company, tax_type, spec):
		return name
	return None


def _rule_values(company, tax_type, group, template):
	return {
		**dict.fromkeys(TAX_RULE_FILTER_FIELDS, ""),
		"company": company,
		"tax_type": tax_type,
		"tax_category": "",
		"customer_group" if tax_type == "Sales" else "supplier_group": group,
		"sales_tax_template" if tax_type == "Sales" else "purchase_tax_template": template,
		"priority": -10,
		"use_for_shopping_cart": 0,
		RULE_MARKER: 1,
	}


def _snapshot(values):
	return {
		field: cint(values.get(field))
		if field in ("priority", "use_for_shopping_cart", RULE_MARKER)
		else str(values.get(field) or "")
		for field in SNAPSHOT_FIELDS
	}


def _signature(values):
	return hashlib.sha256(json.dumps(_snapshot(values), sort_keys=True).encode()).hexdigest()


def _context(values):
	return tuple(
		str(values.get(field) or "") for field in ("tax_type", "tax_category", *TAX_RULE_FILTER_FIELDS)
	)


def _same_context(existing, expected):
	return existing.get("company") in (None, "", expected["company"]) and _context(existing) == _context(
		expected
	)


def _has_extra_custom_values(name):
	doc = frappe.get_doc("Tax Rule", name)
	return any(
		doc.get(field.fieldname)
		for field in doc.meta.get_custom_fields()
		if field.fieldname not in (RULE_MARKER, THIRD_COUNTRY_SIGNATURE)
	)


def _read_registry(key):
	return json.loads(frappe.db.get_global(key) or "{}")
