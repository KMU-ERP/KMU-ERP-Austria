"""Explicit eligibility and posting checks for the four standard third-country templates."""

import json
from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from kmu_erp_austria.setup.tax_templates import (
	AT_PURCHASE_TEMPLATES,
	AT_SALES_TEMPLATES,
	EXPORT_GOODS,
	EXPORT_SERVICES,
	IMPORT_GOODS,
	IMPORT_SERVICES,
	_document_template_matches,
)
from kmu_erp_austria.setup.vat_territory import vat_territory

EXPORT_CONFIRMED = "Export from Austria with proof checked or pending"
B2B_CONFIRMED = "B2B service with place of supply in a third country"
SPECIAL_CONFIRMED = "Special rule with place of supply in a third country"
IMPORT_CONFIRMED = "Import into Austria with separate import VAT"
RC_CONFIRMED = "Austrian reverse charge with full input VAT deduction"
BASES = {
	EXPORT_GOODS: (EXPORT_CONFIRMED,),
	EXPORT_SERVICES: (B2B_CONFIRMED, SPECIAL_CONFIRMED),
	IMPORT_GOODS: (IMPORT_CONFIRMED,),
	IMPORT_SERVICES: (RC_CONFIRMED,),
}


def confirmation_fields(is_sales):
	options = (
		(EXPORT_CONFIRMED, B2B_CONFIRMED, SPECIAL_CONFIRMED) if is_sales else (IMPORT_CONFIRMED, RC_CONFIRMED)
	)
	fields = [
		{
			"fieldname": "kmu_third_country_basis",
			"fieldtype": "Select",
			"label": "Confirmed third-country treatment",
			"options": "\n" + "\n".join(options),
			"insert_after": "taxes_and_charges",
			"depends_on": "eval:doc.taxes_and_charges && doc.taxes_and_charges.indexOf('Drittland') === 0 && !doc.return_against",
			"no_copy": 1,
			"print_hide": 1,
			"description": (
				"Verify the movement of goods and keep the export evidence, or check the service, recipient status and place of supply. Track outstanding export evidence separately."
				if is_sales
				else "Verify dispatch, customs procedure and importer, or check the Austrian place of supply, supplier establishment, reverse charge and full deductibility. Use separate postings for restricted deduction."
			),
		}
	]
	if is_sales:
		fields.append(
			{
				"fieldname": "kmu_third_country_reason",
				"fieldtype": "Data",
				"label": "Legal basis and place of supply",
				"insert_after": "kmu_third_country_basis",
				"depends_on": f"eval:doc.taxes_and_charges && doc.taxes_and_charges.indexOf('Drittland') === 0 && doc.kmu_third_country_basis === '{SPECIAL_CONFIRMED}' && !doc.return_against",
				"no_copy": 1,
				"print_hide": 1,
			}
		)
	return fields


def transaction_address(doc, title):
	if title == EXPORT_GOODS:
		return doc.get("shipping_address_name")
	if title == EXPORT_SERVICES:
		return doc.get("customer_address")
	if title == IMPORT_GOODS and doc.get("dispatch_address"):
		return doc.get("dispatch_address")
	return doc.get("supplier_address")


def validate_third_country(doc, party, title, tax_type):
	definitions = AT_SALES_TEMPLATES if tax_type == "Sales" else AT_PURCHASE_TEMPLATES
	spec = next((entry for entry in definitions if entry["title"] == title), None)
	if not party or not spec:
		frappe.throw(_("Select the correct third-country template and a customer or supplier."))
	address = transaction_address(doc, title)
	country = frappe.db.get_value("Address", address, "country") if address else None
	postcode = (
		frappe.db.get_value("Address", address, "pincode")
		if address and country in ("United Kingdom", "Spain")
		else None
	)
	if vat_territory(country, postcode, goods=title in (EXPORT_GOODS, IMPORT_GOODS)) != "Third Country":
		frappe.throw(
			_(
				"Check the third-country address. Use the actual destination for exports, dispatch for imports and billing address for services. Include a UK postcode for goods."
			)
		)
	# The sales and purchase DocTypes use different Address link fields.
	if title == EXPORT_GOODS and doc.get("dispatch_address_name"):
		if frappe.db.get_value("Address", doc.get("dispatch_address_name"), "country") not in (
			"Austria",
			"Österreich",
		):
			frappe.throw(_("This export template requires dispatch from Austria."))
	if title == IMPORT_GOODS and doc.get("shipping_address"):
		if frappe.db.get_value("Address", doc.get("shipping_address"), "country") not in (
			"Austria",
			"Österreich",
		):
			frappe.throw(_("This import template requires delivery to Austria."))
	basis = doc.get("kmu_third_country_basis")
	if basis not in BASES[title]:
		frappe.throw(
			_("Confirm the applicable third-country treatment for the selected template before submitting.")
		)
	if basis == B2B_CONFIRMED:
		group = doc.get("customer_group") or frappe.get_cached_value("Customer", party, "customer_group")
		group_type = (group or "").partition(" ")[0]
		if group_type == "Privatkunden" or (
			frappe.get_cached_value("Customer", party, "customer_type") == "Individual"
			and group_type != "Geschäftskunden"
		):
			frappe.throw(
				_(
					"For private customers check the place of supply. Use Austrian VAT or document an applicable special rule."
				)
			)
	if basis == SPECIAL_CONFIRMED and not (doc.get("kmu_third_country_reason") or "").strip():
		frappe.throw(_("Enter the legal basis and place of supply for the special rule."))
	_validate_posting(doc, spec, tax_type)
	return country


def _validate_posting(doc, spec, tax_type):
	"""Use ERPNext's effective item rates and amounts without recalculating taxes."""
	rc = spec["title"] == IMPORT_SERVICES
	if not doc.get("taxes") or not _document_template_matches(doc, doc.company, tax_type, spec):
		frappe.throw(
			_(
				"The accounts, rates, signs or tax notices differ from the standard third-country template. Reload it and check the item taxes."
			)
		)
	rows = doc.get("taxes")
	for field in (
		"tax_amount",
		"base_tax_amount",
		"tax_amount_after_discount_amount",
		"base_tax_amount_after_discount_amount",
	):
		if flt(rows[0].get(field)) != (flt(rows[1].get(field)) if rc else 0):
			frappe.throw(
				_("Third-country tax amounts must not change the amount payable. Check the tax rows.")
			)
	if (
		flt(doc.get("total_taxes_and_charges"))
		or flt(doc.get("base_total_taxes_and_charges"))
		or (
			not doc.get("is_cash_or_non_trade_discount")
			and flt(doc.get("grand_total")) != flt(doc.get("net_total"))
		)
	):
		frappe.throw(_("The third-country template must leave the net amount payable unchanged."))

	rates_by_item = {}
	for item in doc.get("items") or []:
		try:
			rates = json.loads(item.get("item_tax_rate") or "{}")
		except (ValueError, TypeError, RecursionError):
			rates = None
		if not isinstance(rates, dict):
			frappe.throw(_("Check the effective third-country tax rate on item {0}.").format(item.get("idx")))
		effective = [flt(rates.get(row.account_head, row.rate)) for row in rows]
		rates_by_item[item.get("idx")] = effective[0]
		if (rc and (effective[0] != effective[1] or effective[0] not in (10, 13, 20))) or (
			not rc and effective[0]
		):
			frappe.throw(_("Check the effective third-country tax rate on item {0}.").format(item.get("idx")))

	# v16 creates these signed base amounts before submission and persists
	# them afterwards. Opposing differences across items must not cancel out.
	by_item = defaultdict(list)
	for detail in doc.get("_item_wise_tax_details") or []:
		by_item[detail.item.idx].append(detail)
	for idx, details in by_item.items():
		if (
			len(details) != len(rows)
			or any(flt(detail.rate) != rates_by_item.get(idx) for detail in details)
			or sum(flt(detail.amount) for detail in details)
		):
			frappe.throw(_("Check the third-country tax amounts on item {0}.").format(idx))
