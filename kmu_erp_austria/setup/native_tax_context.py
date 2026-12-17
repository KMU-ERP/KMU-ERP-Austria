# ruff: noqa: RUF001
"""Complete native tax-rule context without replacing ERPNext's rule engine.

ERPNext filters only keys supplied to ``get_tax_template``. Missing groups or
addresses must therefore be explicit empty values, rather than absent filters.
These API adapters leave calculation, template loading and document mapping to
ERPNext and do not modify parties, transactions or tax rules.
"""

from datetime import date

import frappe
from erpnext import require_party_permission, require_permission
from erpnext.accounts import party as native_party
from erpnext.accounts.doctype.tax_rule.tax_rule import (
	get_party_address_names,
	get_tax_rule_party_details,
	get_tax_template,
)
from frappe.utils import cint

from kmu_erp_austria.setup.country_tax_rules import setup_enabled
from kmu_erp_austria.setup.vat_territory import EU_COUNTRIES, vat_territory

ADDRESS_FIELDS = tuple(
	f"{prefix}_{field}"
	for prefix in ("billing", "shipping")
	for field in ("city", "county", "state", "zipcode", "country")
)
SALES_PARTIES = ("Customer", "Lead", "Prospect", "CRM Deal")


@frappe.whitelist()
def set_taxes(
	party: str | None,
	party_type: str,
	posting_date: str | date | None,
	company: str | None,
	customer_group: str | None = None,
	supplier_group: str | None = None,
	tax_category: str | None = None,
	billing_address: str | None = None,
	shipping_address: str | None = None,
	use_for_shopping_cart: bool | int | str | None = None,
) -> str | None:
	"""Pass complete party/address criteria to the native rule selector."""
	if not setup_enabled(company):
		return native_party.set_taxes(
			party,
			party_type,
			posting_date,
			company,
			customer_group,
			supplier_group,
			tax_category,
			billing_address,
			shipping_address,
			use_for_shopping_cart,
		)

	require_party_permission(party_type, party)
	is_sales = party_type in SALES_PARTIES
	args = {
		**dict.fromkeys(ADDRESS_FIELDS, ""),
		"company": company,
		"tax_type": "Sales" if is_sales else "Purchase",
		"tax_category": tax_category or "",
		"customer": (party or "") if party_type == "Customer" else "",
		"supplier": (party or "") if party_type == "Supplier" else "",
		"customer_group": "",
		"supplier_group": "",
		"item": "",
		"item_group": "",
	}
	if party and party_type in ("Customer", "Supplier"):
		group_field = "customer_group" if is_sales else "supplier_group"
		group = customer_group if is_sales else supplier_group
		args[group_field] = group or frappe.get_cached_value(party_type, party, group_field) or ""

	provided = (
		{"billing_address": billing_address, "shipping_address": shipping_address}
		if billing_address or shipping_address
		else None
	)
	billing, shipping = get_party_address_names(party, party_type, provided)
	for address in {billing, shipping} - {None, ""}:
		require_permission("Address", address, "read")
	details = get_tax_rule_party_details(
		party, party_type, {"billing_address": billing, "shipping_address": shipping}
	)
	args.update({field: details.get(field) or "" for field in ADDRESS_FIELDS})
	# The confirmed business-goods profile permits a billing destination when
	# no delivery address is maintained. OSS always requires actual delivery.
	if (
		is_sales
		and args["customer_group"] == "Geschäftskunden – Waren"
		and not args["shipping_country"]
		and args["billing_country"] in EU_COUNTRIES
	):
		for field in ("city", "county", "state", "zipcode", "country"):
			args[f"shipping_{field}"] = args[f"billing_{field}"]
	# Native country filters cannot express exceptional VAT territories. Do
	# not suggest UK exports to Belfast or EU treatment for the Canary Islands.
	goods = (
		args["customer_group"] == "Geschäftskunden – Waren" or args["supplier_group"] == "Lieferanten – Waren"
	)
	for prefix in ("billing", "shipping"):
		country = args[f"{prefix}_country"]
		if country not in ("Spain", "United Kingdom"):
			continue
		territory = vat_territory(country, args[f"{prefix}_zipcode"], goods=goods)
		if (country == "Spain" and territory != "EU") or (
			country == "United Kingdom" and territory != "Third Country"
		):
			args[f"{prefix}_country"] = ""
	if use_for_shopping_cart:
		args["use_for_shopping_cart"] = cint(use_for_shopping_cart)
	return get_tax_template(posting_date, args)


@frappe.whitelist()
def get_party_details(
	party: str | None = None,
	account: str | None = None,
	party_type: str = "Customer",
	company: str | None = None,
	posting_date: str | date | None = None,
	bill_date: str | date | None = None,
	price_list: str | None = None,
	currency: str | None = None,
	doctype: str | None = None,
	ignore_permissions: bool | int | str | None = False,
	fetch_payment_terms_template: bool | int | str | None = True,
	party_address: str | None = None,
	company_address: str | None = None,
	shipping_address: str | None = None,
	dispatch_address: str | None = None,
	pos_profile: str | None = None,
) -> dict:
	"""Keep native party details, correcting only its tax-template default."""
	details = native_party.get_party_details(
		party,
		account,
		party_type,
		company,
		posting_date,
		bill_date,
		price_list,
		currency,
		doctype,
		ignore_permissions,
		fetch_payment_terms_template,
		party_address,
		company_address,
		shipping_address,
		dispatch_address,
		pos_profile,
	)
	if not party or not setup_enabled(company):
		return details
	billing_field = (
		"customer_address" if party_type in ("Lead", "Prospect") else f"{party_type.lower()}_address"
	)
	native_default = details.get("taxes_and_charges")
	details["taxes_and_charges"] = set_taxes(
		party=party,
		party_type=party_type,
		posting_date=posting_date,
		company=company,
		customer_group=details.get("customer_group"),
		supplier_group=details.get("supplier_group"),
		tax_category=details.get("tax_category"),
		billing_address=details.get(billing_field),
		shipping_address=details.get(
			"shipping_address_name" if party_type in SALES_PARTIES else "dispatch_address"
		),
	)
	if native_default and not details["taxes_and_charges"]:
		# Reselecting the party refreshes its defaults. Native selection with
		# omitted criteria may have returned an inapplicable automatic default;
		# clearing the selector alone does not clear tax rows in the native UI.
		details["taxes"] = []
	return details
