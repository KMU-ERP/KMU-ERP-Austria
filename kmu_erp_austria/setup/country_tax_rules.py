# ruff: noqa: RUF001
# En dashes are intentional in the German tax template names.

"""Maintain shared tax settings and validate native ERPNext template selections.

Customer and supplier tax treatment use ERPNext's own tax templates and rules.
Retired party selectors are removed without changing existing rules or vouchers.
"""

import frappe
from frappe import _
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields
from frappe.utils import cint

from kmu_erp_austria.setup.tax_templates import (
	DOCUMENT_TEMPLATE_TITLE_ALIASES,
	THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS,
)
from kmu_erp_austria.setup.third_country import confirmation_fields, validate_third_country
from kmu_erp_austria.setup.vat_territory import EU_COUNTRIES, vat_territory

RETIRED_PARTY_TAX_FIELD = "kmu_eu_tax_treatment"
RULE_MARKER = "kmu_country_tax_rule"
THIRD_COUNTRY_SIGNATURE = "kmu_third_country_rule_signature"
SETUP_KEY = "kmu_erp_austria_simplified_tax_setup"
SALES_DOCTYPES = ("Quotation", "Sales Order", "Delivery Note", "Sales Invoice")
PURCHASE_DOCTYPES = ("Supplier Quotation", "Purchase Order", "Purchase Receipt", "Purchase Invoice")


def ensure_tax_selection_fields():
	definitions = {
		"Company": [
			{
				"fieldname": "kmu_oss_enabled",
				"fieldtype": "Check",
				"label": "Use OSS for Germany",
				"insert_after": "tax_id",
				"default": "0",
				"description": "Enable only after the company's OSS treatment has been confirmed. This allows the Germany sales template to be selected on applicable transactions.",
			},
			{
				"fieldname": "kmu_third_country_rules",
				"fieldtype": "Table",
				"label": "Third-country tax rules",
				"options": "KMU Third Country Rule",
				"insert_after": "kmu_oss_enabled",
				"depends_on": "eval:doc.country === 'Austria' || doc.country === 'Österreich'",
				"no_copy": 1,
				"description": "Select only confirmed recurring cases. Rules use the standard business customer and supplier groups. Each document still requires confirmation.",
			},
		],
		"Tax Rule": [
			{
				"fieldname": RULE_MARKER,
				"fieldtype": "Check",
				"label": "Managed Country Tax Rule",
				"hidden": 1,
				"read_only": 1,
				"default": "0",
			},
			{
				"fieldname": THIRD_COUNTRY_SIGNATURE,
				"fieldtype": "Data",
				"label": "Managed third-country rule signature",
				"hidden": 1,
				"read_only": 1,
				"no_copy": 1,
				"print_hide": 1,
			},
		],
	}
	for doctype in SALES_DOCTYPES + PURCHASE_DOCTYPES:
		definitions[doctype] = confirmation_fields(doctype in SALES_DOCTYPES)
	for doctype in ("Sales Invoice", "Purchase Invoice"):
		definitions[doctype].append(
			{
				"fieldname": "kmu_third_country_vat_country",
				"fieldtype": "Link",
				"options": "Country",
				"label": "Third country at submission",
				"hidden": 1,
				"read_only": 1,
				"no_copy": 1,
				"print_hide": 1,
			}
		)
	missing = {
		doctype: [
			field
			for field in fields
			if not frappe.db.exists("Custom Field", f"{doctype}-{field['fieldname']}")
		]
		for doctype, fields in definitions.items()
	}
	missing = {doctype: fields for doctype, fields in missing.items() if fields}
	if missing:
		create_custom_fields(missing, update=False)


def retire_legacy_party_tax_fields():
	"""Remove the two retired selectors through Frappe's native metadata API.

	Keep existing native Tax Rules, party data and historical invoices intact.
	Frappe retains physical columns; no destructive table trimming is performed.
	"""
	removed = []
	for doctype in ("Customer", "Supplier"):
		name = f"{doctype}-{RETIRED_PARTY_TAX_FIELD}"
		if frappe.db.exists("Custom Field", name):
			frappe.delete_doc("Custom Field", name, ignore_permissions=True)
			removed.append(name)
	return removed


def setup_enabled(company):
	return bool(company and cint(frappe.db.get_global(f"{SETUP_KEY}:{company}")))


def configure_item_tax_settings():
	"""One-time prerequisite for shared account-rate matrices, not a settings reset."""
	if not frappe.db.get_global(SETUP_KEY):
		frappe.db.set_single_value("Accounts Settings", "add_taxes_from_item_tax_template", 0)
		frappe.db.set_global(SETUP_KEY, "1")


def validate_item_tax_settings(doc, method=None):
	if cint(doc.get("add_taxes_from_item_tax_template")) and frappe.db.get_global(SETUP_KEY):
		frappe.throw(
			_(
				"Shared country item tax templates require Automatically add Taxes and Charges from Item Tax Template to be disabled. The transaction tax template supplies the applicable accounts."
			)
		)


def _other_eu_address(address, country):
	if country not in EU_COUNTRIES - {"Austria"}:
		return False
	postcode = frappe.db.get_value("Address", address, "pincode") if country == "Spain" else None
	return vat_territory(country, postcode, goods=True) == "EU"


def validate_country_tax_selection(doc, method=None):
	"""Reject stale domestic/OSS defaults; preserve manual and mapped native taxes."""
	previous = doc.get_doc_before_save() if hasattr(doc, "get_doc_before_save") else None
	if previous and previous.docstatus == 1:
		return
	# Derive this snapshot on the server. A later address edit must not change
	# the tax jurisdiction of a submitted invoice or its linked credit note.
	invoice = doc.doctype in ("Sales Invoice", "Purchase Invoice")
	if invoice and doc.get("kmu_third_country_vat_country"):
		doc.set("kmu_third_country_vat_country", None)
	if doc.get("is_return") and doc.get("return_against"):
		return
	if not setup_enabled(doc.get("company")):
		return
	if doc.doctype not in SALES_DOCTYPES + PURCHASE_DOCTYPES:
		return
	is_sales = doc.doctype in SALES_DOCTYPES
	party_type = "Customer" if is_sales else "Supplier"
	party = doc.get("customer") if is_sales else doc.get("supplier")
	if doc.doctype == "Quotation":
		party = doc.get("party_name") if doc.get("quotation_to") == "Customer" else None
	address = doc.get("customer_address") if is_sales else doc.get("supplier_address")
	country = frappe.db.get_value("Address", address, "country") if address else None
	template_type = "Sales Taxes and Charges Template" if is_sales else "Purchase Taxes and Charges Template"
	template = (
		frappe.db.get_value(
			template_type,
			doc.get("taxes_and_charges"),
			["title", "tax_category", "disabled", "company"],
			as_dict=True,
		)
		if doc.get("taxes_and_charges")
		else None
	)
	third_country = template and template.title in THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS
	if template and template.tax_category and not third_country:
		return  # Historical open documents retain their original category-specific setup.
	if template and template.disabled:
		frappe.throw(_("The selected tax template is disabled. Select an active tax template."))
	tax_type = "Sales" if is_sales else "Purchase"
	aliases = DOCUMENT_TEMPLATE_TITLE_ALIASES[tax_type]
	title = next((old for old, new in aliases.items() if template and template.title == new), None)
	if template and title is None and template.title in aliases:
		title = template.title  # Retained, customized or historically linked old templates.
	if template and title is None and not third_country:
		return  # User-authored native templates keep their own business rules.
	if not party and not third_country:
		if title and title != "Österreich":
			frappe.throw(
				_(
					"Select a customer or supplier with a confirmed tax treatment before using an EU or OSS tax template."
				)
			)
		return  # Domestic and custom lead/prospect quotations keep their native flow.
	if doc.get("tax_category") or (third_country and template.tax_category):
		frappe.throw(_("Clear the old Tax Category before using a category-free country tax template."))
	if not template and doc.get("taxes") and not doc.get("taxes_and_charges"):
		return  # Explicit native tax rows remain available without a reusable template.
	if not template:
		frappe.throw(
			_("Select a tax template or configure an appropriate native Tax Rule for this transaction.")
		)
	if third_country:
		if template.company != doc.company:
			frappe.throw(_("Select a third-country template for the document company."))
		vat_country = validate_third_country(doc, party, template.title, tax_type)
		if invoice:
			doc.set("kmu_third_country_vat_country", vat_country)
	if title == "Deutschland" or (title and title.startswith("EU –")):
		group_field = "customer_group" if is_sales else "supplier_group"
		meta = getattr(doc, "meta", None)
		group = (
			doc.get(group_field)
			if meta and meta.has_field(group_field)
			else frappe.get_cached_value(party_type, party, group_field)
		)
		if not group:
			frappe.throw(
				_(
					"Assign a customer or supplier group before using a foreign tax template. Then reselect the party to refresh the native tax selection."
				)
			)
	if title and title.startswith("EU –"):
		if not _other_eu_address(address, country):
			frappe.throw(
				_("The selected EU tax template requires a party billing address in another EU member state.")
			)
		if not frappe.get_cached_value(party_type, party, "tax_id"):
			frappe.throw(
				_("Enter and verify the customer or supplier VAT ID before using the EU tax template.")
			)
		if not is_sales and title == "EU – Waren" and (dispatch := doc.get("dispatch_address")):
			origin = frappe.db.get_value("Address", dispatch, "country")
			if not _other_eu_address(dispatch, origin):
				frappe.throw(
					_(
						"The EU acquisition template requires dispatch from another EU member state. Check the dispatch address and customs procedure."
					)
				)
		if is_sales and title == "EU – Waren":
			shipping = doc.get("shipping_address_name") or address
			destination = frappe.db.get_value("Address", shipping, "country") if shipping else None
			if not _other_eu_address(shipping, destination):
				frappe.throw(
					_(
						"The EU goods template requires delivery to another EU member state. Check the delivery address and tax treatment."
					)
				)
	if title == "Deutschland":
		if is_sales:
			shipping = doc.get("shipping_address_name")
			destination = frappe.db.get_value("Address", shipping, "country") if shipping else None
			if destination != "Germany" or not frappe.get_cached_value(
				"Company", doc.company, "kmu_oss_enabled"
			):
				frappe.throw(
					_(
						"The Germany sales template requires a German delivery address and confirmed OSS treatment in the company settings."
					)
				)
		elif country != "Germany":
			frappe.throw(_("The Germany purchase template requires a German supplier address."))
	# Austrian VAT can also apply to a foreign customer, for example under
	# the general B2C services rule. The address alone must not forbid it.
	if cint(frappe.db.get_single_value("Accounts Settings", "add_taxes_from_item_tax_template")):
		frappe.throw(
			_(
				"Disable Automatically add Taxes and Charges from Item Tax Template before using shared country item tax templates."
			)
		)
