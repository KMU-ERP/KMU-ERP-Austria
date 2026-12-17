# ruff: noqa: RUF001
# En dashes are intentional in the German tax template names.

"""Native country templates and optional item rate exceptions for Austria.

Document templates contain the ordinary rates. An item needs one shared,
category-free Item Tax Template only when its rates differ from those defaults.
The caller must disable automatic insertion of accounts from item templates:
the document template determines the accounts participating in a transaction.
"""

import hashlib
import json
import re
from decimal import Decimal, InvalidOperation

import click
import frappe
from frappe.model.naming import append_number_if_name_exists
from frappe.model.rename_doc import rename_doc

AT_RATES = (20, 10, 13, 4.9)
DE_RATES = (19, 7)
AT_TAX_ACCOUNT_NUMBERS = ("2500", "3500", "2501", "3501", "2508", "3508", "2502", "3502")
DE_TAX_ACCOUNT_NUMBERS = ("2511", "3511")
EU_SALES_ACCOUNT_NUMBERS = ("3512", "3513")
IMPORT_VAT_ACCOUNT = "2510"
EXPORT_GOODS_TAX_ACCOUNT = "3522"
EXPORT_SERVICES_TAX_ACCOUNT = "3523"
# These ledgers are optional. A matching number alone must never re-purpose a customer's account.
THIRD_COUNTRY_ACCOUNT_NAMES = {
	IMPORT_VAT_ACCOUNT: "Einfuhrumsatzsteuer",
	EXPORT_GOODS_TAX_ACCOUNT: "Steuerfreie Ausfuhrlieferungen",
	EXPORT_SERVICES_TAX_ACCOUNT: "Nicht steuerbare Drittland-Dienstleistungen",
}
THIRD_COUNTRY_ZERO_ACCOUNT_NUMBERS = tuple(THIRD_COUNTRY_ACCOUNT_NAMES)
EXPORT_GOODS = "Drittland – Steuerfreie Ausfuhrlieferung"
EXPORT_SERVICES = "Drittland – Nicht steuerbare Dienstleistungen"
IMPORT_GOODS = "Drittland – Wareneinfuhr (Lieferantenrechnung)"
IMPORT_SERVICES = "Drittland – Dienstleistungen Reverse Charge"
THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS = {
	EXPORT_GOODS: "shipping_country",
	EXPORT_SERVICES: "billing_country",
	IMPORT_GOODS: "shipping_country",
	IMPORT_SERVICES: "billing_country",
}
REVERSE_CHARGE_RATES = (
	{
		"account_number": "2502",
		"description": "Vorsteuer Reverse Charge",
		"rate": 20,
		"add_deduct_tax": "Add",
	},
	{
		"account_number": "3502",
		"description": "Umsatzsteuer Reverse Charge",
		"rate": 20,
		"add_deduct_tax": "Deduct",
	},
)
TAX_ACCOUNT_DEFAULT_RATES = {
	**dict.fromkeys(AT_TAX_ACCOUNT_NUMBERS, 20),
	**dict.fromkeys(DE_TAX_ACCOUNT_NUMBERS, 19),
	**dict.fromkeys(EU_SALES_ACCOUNT_NUMBERS, 0),
	**dict.fromkeys(THIRD_COUNTRY_ZERO_ACCOUNT_NUMBERS, 0),
}

# Titles describe the tax treatment; Sales/Purchase are already separate native
# DocTypes. Keep the previous titles as aliases for migrations and old callers.
DOCUMENT_TEMPLATE_TITLE_ALIASES = {
	"Sales": {
		"Österreich": "Österreich – Umsatzsteuer",
		"Deutschland": "Deutschland – OSS",
		"EU – Waren": "EU – Steuerfreie Warenlieferung",
		"EU – Dienstleistungen": "EU – Dienstleistungen Reverse Charge",
	},
	"Purchase": {
		"Österreich": "Österreich – Vorsteuer",
		"EU – Waren": "EU – Innergemeinschaftlicher Erwerb",
		"EU – Dienstleistungen": "EU – Dienstleistungen Reverse Charge",
		"Reverse Charge": "Reverse Charge – Steuerschuldübernahme",
		"Deutschland": "Deutschland – Ausländische Umsatzsteuer",
	},
}


def document_template_title(tax_type, title):
	"""Resolve a previous app title without changing user-defined template titles."""
	return DOCUMENT_TEMPLATE_TITLE_ALIASES.get(tax_type, {}).get(title, title)


AT_SALES_TEMPLATES = (
	{
		"title": document_template_title("Sales", "Österreich"),
		"rates": ({"account_number": "3500", "description": "Umsatzsteuer Österreich", "rate": 20},),
	},
	{
		"title": document_template_title("Sales", "Deutschland"),
		"rates": ({"account_number": "3511", "description": "Umsatzsteuer Deutschland – OSS", "rate": 19},),
	},
	{
		"title": document_template_title("Sales", "EU – Waren"),
		"rates": (
			{
				"account_number": "3512",
				"description": "Steuerfreie innergemeinschaftliche Lieferung",
				"rate": 0,
			},
		),
	},
	{
		"title": document_template_title("Sales", "EU – Dienstleistungen"),
		"rates": (
			{"account_number": "3513", "description": "Sonstige Leistungen EU – Reverse Charge", "rate": 0},
		),
	},
	{
		"title": EXPORT_GOODS,
		"rates": (
			{
				"account_number": EXPORT_GOODS_TAX_ACCOUNT,
				"description": "Steuerfreie Ausfuhrlieferung",
				"rate": 0,
			},
		),
	},
	{
		"title": EXPORT_SERVICES,
		"rates": (
			{
				"account_number": EXPORT_SERVICES_TAX_ACCOUNT,
				"description": "Im Inland nicht steuerbare Dienstleistung",
				"rate": 0,
			},
		),
	},
)

AT_PURCHASE_TEMPLATES = (
	{
		"title": document_template_title("Purchase", "Österreich"),
		"rates": (
			{
				"account_number": "2500",
				"description": "Vorsteuer Österreich",
				"rate": 20,
				"add_deduct_tax": "Add",
			},
		),
	},
	{
		"title": document_template_title("Purchase", "EU – Waren"),
		"rates": (
			{
				"account_number": "2501",
				"description": "Vorsteuer innergemeinschaftlicher Erwerb",
				"rate": 20,
				"add_deduct_tax": "Add",
			},
			{
				"account_number": "3501",
				"description": "Erwerbsteuer innergemeinschaftlicher Erwerb",
				"rate": 20,
				"add_deduct_tax": "Deduct",
			},
		),
	},
	{
		"title": document_template_title("Purchase", "EU – Dienstleistungen"),
		"rates": (
			{
				"account_number": "2508",
				"description": "Vorsteuer sonstige Leistungen EU",
				"rate": 20,
				"add_deduct_tax": "Add",
			},
			{
				"account_number": "3508",
				"description": "Umsatzsteuer sonstige Leistungen EU",
				"rate": 20,
				"add_deduct_tax": "Deduct",
			},
		),
	},
	{
		"title": document_template_title("Purchase", "Reverse Charge"),
		"rates": REVERSE_CHARGE_RATES,
	},
	{
		"title": document_template_title("Purchase", "Deutschland"),
		"rates": (
			{
				"account_number": "2511",
				"description": "Deutsche Vorsteuer",
				"rate": 19,
				"add_deduct_tax": "Add",
			},
		),
	},
	{
		"title": IMPORT_GOODS,
		"rates": (
			{
				"account_number": IMPORT_VAT_ACCOUNT,
				"description": "Einfuhrumsatzsteuer separat laut Abgabenbeleg",
				"rate": 0,
				"add_deduct_tax": "Add",
			},
		),
	},
	{
		"title": IMPORT_SERVICES,
		"rates": REVERSE_CHARGE_RATES,
	},
)

TAX_CATEGORIES = ()


def _rate_label(rate):
	return format(Decimal(str(rate)).normalize(), "f").replace(".", ",")


def build_item_tax_profile(at_rate=20, de_rate=19):
	"""Build symmetric rate exceptions; do not infer these from a party's country."""
	account_rates = {
		**dict.fromkeys(AT_TAX_ACCOUNT_NUMBERS, at_rate),
		**dict.fromkeys(DE_TAX_ACCOUNT_NUMBERS, de_rate),
	}
	labels = [
		f"{country} {_rate_label(rate)}%"
		for country, rate, default in (("Österreich", at_rate, 20), ("Deutschland", de_rate, 19))
		if Decimal(str(rate)) != Decimal(str(default))
	]
	return {
		"title": " / ".join(labels) or "Standardsteuersätze",
		"account_rates": {
			number: rate
			for number, rate in account_rates.items()
			if Decimal(str(rate)) != Decimal(str(TAX_ACCOUNT_DEFAULT_RATES[number]))
		},
	}


ITEM_TAX_TEMPLATES = tuple(
	build_item_tax_profile(at_rate, de_rate)
	for at_rate, de_rate in ((4.9, 7), (10, 7), (10, 19), (13, 7), (13, 19), (20, 7), (0, 0))
)
AT_ITEM_TAX_TEMPLATES = ITEM_TAX_TEMPLATES
DE_ITEM_TAX_TEMPLATES = ()

# These native filters distinguish a specific Tax Rule from an unrestricted
# company/category rule. Existing dated rules are preserved too.
TAX_RULE_FILTER_FIELDS = (
	"customer",
	"customer_group",
	"supplier",
	"supplier_group",
	"item",
	"item_group",
	"billing_city",
	"billing_county",
	"billing_state",
	"billing_zipcode",
	"billing_country",
	"shipping_city",
	"shipping_county",
	"shipping_state",
	"shipping_zipcode",
	"shipping_country",
)


def import_tax_templates(company=None):
	"""Create the complete setup during installation, without committing."""
	companies = [company] if company else frappe.get_all("Company", pluck="name")
	if not companies:
		click.echo(click.style("  NOTE: No company found – tax setup skipped.", fg="yellow"))
		return
	for company_name in companies:
		if not is_austrian_company(company_name):
			continue
		click.echo(f"  Creating Austrian tax defaults for '{company_name}' ...")
		ensure_tax_setup(company_name)


def is_austrian_company(company):
	return frappe.db.get_value("Company", company, "country") in ("Austria", "Österreich")


def ensure_tax_setup(company):
	"""Add category-free native templates and domestic country rules.

	Foreign treatment needs an explicit business classification; a country alone
	does not establish OSS, an intra-community supply or reverse charge.
	"""
	changed = {
		key: []
		for key in ("categories", "sales_templates", "purchase_templates", "item_templates", "tax_rules")
	}
	if not is_austrian_company(company):
		return changed
	for tax_type, templates, result_key in (
		("Sales", AT_SALES_TEMPLATES, "sales_templates"),
		("Purchase", AT_PURCHASE_TEMPLATES, "purchase_templates"),
	):
		for tpl in templates:
			name, created = _ensure_document_template(company, tax_type, tpl)
			if not name:
				continue
			if created:
				changed[result_key].append(name)
			if tpl["title"] == document_template_title(tax_type, "Österreich"):
				rule = _ensure_country_tax_rule(company, tax_type, "Austria", name)
				if rule:
					changed["tax_rules"].append(rule)
	changed["item_templates"] = ensure_item_tax_templates(company)
	return changed


def ensure_tax_categories():
	"""Compatibility entry point: the simplified setup does not create categories."""
	return []


def ensure_item_tax_templates(company):
	"""Add common shared rate exceptions; ordinary 20%/19% needs no item profile."""
	if not is_austrian_company(company):
		return []
	changed = []
	for tpl in ITEM_TAX_TEMPLATES:
		name = _create_item_tax_template(company, tpl)
		if name:
			changed.append(name)
	return changed


def _get_account(company, account_number):
	return frappe.db.get_value(
		"Account",
		{
			"company": company,
			"account_number": account_number,
			**(
				{"account_name": THIRD_COUNTRY_ACCOUNT_NAMES[account_number]}
				if account_number in THIRD_COUNTRY_ACCOUNT_NAMES
				else {}
			),
			"is_group": 0,
			"disabled": 0,
			"account_type": "Tax",
			"tax_rate": 0,
			"root_type": "Asset" if account_number.startswith("25") else "Liability",
		},
		"name",
	)


def _ensure_document_template(company, tax_type, tpl):
	doctype = f"{tax_type} Taxes and Charges Template"
	existing = frappe.db.get_value(
		doctype,
		{"company": company, "title": tpl["title"], "tax_category": ["is", "not set"], "disabled": 0},
		"name",
	)
	if existing:
		if _document_template_matches(frappe.get_doc(doctype, existing), company, tax_type, tpl):
			return existing, False
		click.echo(
			click.style(
				f"  NOTE: '{tpl['title']}' for '{company}' preserved: its configured tax rows differ from the country defaults.",
				fg="yellow",
			)
		)
		return None, False
	if frappe.db.exists(doctype, {"title": tpl["title"], "company": company}):
		return None, False
	if renamed := _rename_previous_document_template(company, tax_type, tpl):
		return renamed, False

	tax_rows = []
	for entry in tpl["rates"]:
		account = _get_account(company, entry["account_number"])
		if not account:
			_warn_missing_account(company, tpl["title"], entry["account_number"])
			return None, False
		row = {
			"doctype": f"{tax_type} Taxes and Charges",
			"charge_type": "On Net Total",
			"account_head": account,
			"rate": entry["rate"],
			"description": entry["description"],
			"included_in_print_rate": 0,
		}
		if tax_type == "Purchase":
			row.update(category="Total", add_deduct_tax=entry["add_deduct_tax"])
		tax_rows.append(row)
	doc = frappe.get_doc(
		{
			"doctype": doctype,
			"title": tpl["title"],
			"company": company,
			"tax_category": "",
			"is_default": 0,
			"disabled": 0,
			"taxes": tax_rows,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name, True


def _rename_previous_document_template(company, tax_type, spec):
	"""Rename an unchanged app seed through Frappe, retaining all native links.

	Only master identity/title change. No transaction is saved or recalculated;
	JSON export snapshots are not Link fields and remain untouched by renaming.
	Never merge into an existing name or rename an individually edited template.
	"""
	old_title = next(
		(
			old
			for old, new in DOCUMENT_TEMPLATE_TITLE_ALIASES.get(tax_type, {}).items()
			if new == spec["title"]
		),
		None,
	)
	if not old_title:
		return None
	doctype = f"{tax_type} Taxes and Charges Template"
	old_name = frappe.db.get_value(doctype, {"company": company, "title": old_title}, "name")
	if not old_name:
		return None
	abbr = frappe.get_cached_value("Company", company, "abbr") or company
	new_name = f"{spec['title']} - {abbr}"
	if old_name != f"{old_title} - {abbr}" or frappe.db.exists(doctype, new_name):
		return None
	doc = frappe.get_doc(doctype, old_name)
	if not _is_unchanged_previous_document_template(doc, company, tax_type, old_title, spec):
		return None
	renamed = rename_doc(
		doctype,
		old_name,
		new_name,
		ignore_permissions=True,
		show_alert=False,
		rebuild_search=False,
	)
	frappe.db.set_value(doctype, renamed, "title", spec["title"], update_modified=False)
	return renamed


def _is_unchanged_previous_document_template(doc, company, tax_type, old_title, spec):
	from kmu_erp_austria.setup import legacy_tax_cleanup as cleanup

	if (
		doc.get("company") != company
		or doc.get("title") != old_title
		or doc.get("tax_category")
		or doc.get("is_default")
		or doc.get("disabled")
		or cleanup._has_custom_values(doc)
		or not _document_template_matches(doc, company, tax_type, spec)
	):
		return False
	default_cost_center = frappe.get_cached_value("Company", company, "cost_center")
	default_currency = frappe.get_cached_value("Company", company, "default_currency")
	for row, entry in zip(doc.taxes, spec["rates"], strict=True):
		if (
			row.get("description") != entry["description"]
			or cleanup._has_custom_values(row)
			or any(row.get(field) for field in cleanup.CUSTOM_TAX_ROW_FIELDS)
			or any(
				Decimal(str(row.get(field) or 0))
				for field in (*cleanup.TAX_AMOUNT_FIELDS, "net_amount", "base_net_amount")
			)
			or row.get("cost_center") not in (None, "", default_cost_center)
			or row.get("account_currency") not in (None, "", default_currency)
			or row.get("item_wise_tax_detail") not in (None, "", "{}")
		):
			return False
	return True


def _document_template_matches(doc, company, tax_type, spec):
	if len(doc.taxes) != len(spec["rates"]):
		return False
	expected = {}
	for entry in spec["rates"]:
		account = _get_account(company, entry["account_number"])
		if not account:
			return False
		expected[account] = entry
	seen = set()
	for row in doc.taxes:
		entry = expected.get(row.account_head)
		if not entry or row.account_head in seen:
			return False
		seen.add(row.account_head)
		if (
			row.charge_type != "On Net Total"
			or Decimal(str(row.rate or 0)) != Decimal(str(entry["rate"]))
			or row.get("included_in_print_rate")
			or (
				spec["title"] in THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS
				and row.get("description") != entry["description"]
			)
		):
			return False
		if tax_type == "Purchase" and (
			row.category != "Total" or row.add_deduct_tax != entry["add_deduct_tax"]
		):
			return False
	return True


def _create_item_tax_template(company, tpl):
	if frappe.db.exists("Item Tax Template", {"title": tpl["title"], "company": company}):
		return None
	tax_rows = []
	account_rates = tpl.get("account_rates")
	if account_rates is None:
		# Older setup callers can still supply a uniform rate, without seeding
		# or assigning those old category-specific templates automatically.
		account_rates = dict.fromkeys(tpl["account_numbers"], tpl["rate"])
	if not account_rates:
		return None
	for number, rate in sorted(account_rates.items()):
		account = _get_account(company, number)
		if not account:
			_warn_missing_account(company, tpl["title"], number)
			return None
		tax_rows.append({"doctype": "Item Tax Template Detail", "tax_type": account, "tax_rate": rate})
	doc = frappe.get_doc(
		{
			"doctype": "Item Tax Template",
			"title": tpl["title"],
			"company": company,
			"disabled": 0,
			"taxes": tax_rows,
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def ensure_item_tax_profile(company, account_rates, *, title=None):
	"""Return one native item profile for exact account-number/rate exceptions.

	A default-only mapping returns None. Missing ledgers or an unusable existing
	profile raise ValueError so a migration cannot mistake failure for no tax.
	Existing customized templates are never overwritten or re-enabled.
	"""
	rates = _normalise_account_rates(account_rates)
	if not rates:
		return None
	if not is_austrian_company(company):
		raise ValueError("Shared Austrian item tax profiles require an Austrian company")
	accounts = {}
	for number in rates:
		account = _get_account(company, number)
		if not account:
			raise ValueError(f"Cannot create item tax profile for {company}: tax account {number} is missing")
		accounts[account] = rates[number]

	base_title = title or _profile_title(rates)
	signature = hashlib.sha256(json.dumps(rates, sort_keys=True).encode()).hexdigest()[:10]
	# The readable name can already belong to a user-defined or partial matrix.
	# Keep it and use a deterministic alternate name for these exact exceptions.
	for candidate in (base_title[:100], f"{base_title[:88]} ({signature})"):
		name = frappe.db.get_value("Item Tax Template", {"company": company, "title": candidate}, "name")
		if name:
			doc = frappe.get_doc("Item Tax Template", name)
			if doc.disabled:
				raise ValueError(f"Existing item tax profile {candidate} for {company} is disabled")
			existing = {
				row.tax_type: float(row.tax_rate) for row in doc.taxes if not row.get("not_applicable")
			}
			if len(doc.taxes) == len(existing) and existing == accounts:
				return name
			continue
		name = _create_item_tax_template(company, {"title": candidate, "account_rates": rates})
		if name:
			return name
		raise ValueError(f"Cannot create item tax profile {candidate} for {company}")
	raise ValueError(f"Existing item tax profile {base_title} for {company} has different or disabled rates")


def _normalise_account_rates(account_rates):
	rates = {}
	for number, value in account_rates.items():
		if number not in TAX_ACCOUNT_DEFAULT_RATES:
			raise ValueError(f"Unsupported tax account number {number}")
		try:
			rate = Decimal(str(value))
		except InvalidOperation as exc:
			raise ValueError(f"Invalid tax rate for account {number}") from exc
		if not rate.is_finite() or rate < 0:
			raise ValueError(f"Invalid tax rate for account {number}")
		if number in EU_SALES_ACCOUNT_NUMBERS and rate != 0:
			raise ValueError(f"Tax-free EU account {number} cannot receive a positive item rate")
		if number in THIRD_COUNTRY_ZERO_ACCOUNT_NUMBERS and rate != 0:
			raise ValueError(f"Drittland account {number} cannot receive a positive item rate")
		if rate != Decimal(str(TAX_ACCOUNT_DEFAULT_RATES[number])):
			rates[number] = float(rate)
	return dict(sorted(rates.items()))


def _profile_title(rates):
	parts = []
	for label, numbers in (("Österreich", AT_TAX_ACCOUNT_NUMBERS), ("Deutschland", DE_TAX_ACCOUNT_NUMBERS)):
		country_rates = sorted({rates[number] for number in numbers if number in rates})
		if country_rates:
			parts.append(f"{label} {' / '.join(_rate_label(rate) + '%' for rate in country_rates)}")
	return " / ".join(parts) or "Abweichende Steuersätze"


def _ensure_country_tax_rule(company, tax_type, country, template):
	"""Create a native billing-country rule without a category or party mutation."""
	fieldname = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
	existing = frappe.get_all(
		"Tax Rule",
		filters={"tax_type": tax_type, "tax_category": ["is", "not set"], "billing_country": country},
		fields=["name", "company", *TAX_RULE_FILTER_FIELDS],
	)
	other_filters = tuple(field for field in TAX_RULE_FILTER_FIELDS if field != "billing_country")
	if any(
		rule.get("company") in (None, "", company) and not any(rule.get(field) for field in other_filters)
		for rule in existing
	):
		return None
	doc = frappe.get_doc(
		{
			**dict.fromkeys(TAX_RULE_FILTER_FIELDS, ""),
			"doctype": "Tax Rule",
			"company": company,
			"tax_type": tax_type,
			"tax_category": "",
			"billing_country": country,
			fieldname: template,
			"priority": 1,
			"use_for_shopping_cart": 0,
		}
	)
	label = "Verkauf" if tax_type == "Sales" else "Einkauf"
	title = "Österreich" if country == "Austria" else country
	doc.insert(ignore_permissions=True, set_name=_tax_rule_name(company, f"{title} – {label}"))
	return doc.name


def _create_tax_rule(company, tax_type, tax_category, template):
	fieldname = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
	existing = frappe.get_all(
		"Tax Rule",
		filters={"company": company, "tax_type": tax_type, "tax_category": tax_category},
		fields=[
			"name",
			*TAX_RULE_FILTER_FIELDS,
			"from_date",
			"to_date",
			"priority",
			"use_for_shopping_cart",
			"sales_tax_template",
			"purchase_tax_template",
		],
	)
	unrestricted = [rule for rule in existing if not any(rule.get(field) for field in TAX_RULE_FILTER_FIELDS)]
	if unrestricted:
		# Native matching only considers filters provided by the caller. A rule
		# for an item or address can tie with this default if that filter is not
		# supplied; renaming can then change the database's tie order.
		if len(existing) != 1 or not _is_generated_default_tax_rule(unrestricted[0], fieldname, template):
			return None
		shared_rules = frappe.get_all(
			"Tax Rule",
			filters={"tax_type": tax_type, "tax_category": tax_category},
			fields=["name", "company"],
		)
		if any(
			rule["name"] != unrestricted[0]["name"] and rule.get("company") in (None, "", company)
			for rule in shared_rules
		):
			return None
		if frappe.db.get_value(f"{tax_type} Taxes and Charges Template", template, "title") != tax_category:
			return None
		doc = frappe.get_doc("Tax Rule", unrestricted[0]["name"])
		if any(doc.get(field.fieldname) for field in doc.meta.get_custom_fields()):
			return None
		return rename_doc(
			"Tax Rule",
			doc.name,
			_tax_rule_name(company, tax_category),
			ignore_permissions=True,
			show_alert=False,
		)
	doc = frappe.get_doc(
		{
			"doctype": "Tax Rule",
			"company": company,
			"tax_type": tax_type,
			"tax_category": tax_category,
			fieldname: template,
			"priority": 1,
			"use_for_shopping_cart": 0,
		}
	)
	# Native set_name retains Tax Rule validation without changing its DocType
	# naming series globally. Names stay distinct for each company.
	doc.insert(ignore_permissions=True, set_name=_tax_rule_name(company, tax_category))
	return doc.name


def _tax_rule_name(company, tax_category):
	abbr = frappe.get_cached_value("Company", company, "abbr") or company
	return append_number_if_name_exists("Tax Rule", f"{tax_category} - {abbr}")


def _is_generated_default_tax_rule(rule, fieldname, template):
	other_template = "purchase_tax_template" if fieldname == "sales_tax_template" else "sales_tax_template"
	return (
		bool(re.fullmatch(r"ACC-TAX-RULE-\d{4}-\d{5,}", rule["name"]))
		and not any(rule.get(field) for field in TAX_RULE_FILTER_FIELDS)
		and not rule.get("from_date")
		and not rule.get("to_date")
		and rule.get("priority") == 1
		and not rule.get("use_for_shopping_cart")
		and rule.get(fieldname) == template
		and not rule.get(other_template)
	)


def _warn_missing_account(company, title, number):
	click.echo(
		click.style(
			f"  NOTE: '{title}' for '{company}' skipped: active zero-rate Tax leaf {number} under its expected root is missing.",
			fg="yellow",
		)
	)
