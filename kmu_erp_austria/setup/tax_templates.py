"""Create native ERPNext tax defaults for Austrian companies.

Document templates identify the transaction and contain each tax account once,
with a zero placeholder rate. Item Tax Templates supply the actual positive
rates. Existing configuration and historic documents are preserved; recognizable
default tax rules receive readable names through Frappe's native rename API.
"""

import re

import click
import frappe
from frappe.model.naming import append_number_if_name_exists
from frappe.model.rename_doc import rename_doc


AT_RATES = (20, 10, 13, 4.9)
DE_RATES = (19, 7)

AT_SALES_TEMPLATES = (
	{
		"title": "AT Verkauf",
		"tax_category": "AT Verkauf",
		"rates": ({"account_number": "3500", "description": "Umsatzsteuer Österreich"},),
	},
	{
		"title": "DE OSS Verkauf",
		"tax_category": "DE OSS Verkauf",
		"rates": ({"account_number": "3511", "description": "Umsatzsteuer Deutschland – OSS"},),
	},
	{"title": "EU Waren Verkauf", "tax_category": "EU Waren Verkauf", "rates": ()},
	{"title": "EU Dienstleistung Verkauf", "tax_category": "EU Dienstleistung Verkauf", "rates": ()},
)

AT_PURCHASE_TEMPLATES = (
	{
		"title": "AT Einkauf",
		"tax_category": "AT Einkauf",
		"rates": ({"account_number": "2500", "description": "Vorsteuer Österreich", "add_deduct_tax": "Add"},),
	},
	{
		"title": "EU Waren Einkauf",
		"tax_category": "EU Waren Einkauf",
		"rates": (
			{"account_number": "2501", "description": "Vorsteuer innergemeinschaftlicher Erwerb", "add_deduct_tax": "Add"},
			{"account_number": "3501", "description": "Erwerbsteuer innergemeinschaftlicher Erwerb", "add_deduct_tax": "Deduct"},
		),
	},
	{
		"title": "EU Dienstleistung Einkauf",
		"tax_category": "EU Dienstleistung Einkauf",
		"rates": (
			{"account_number": "2508", "description": "Vorsteuer sonstige Leistungen EU", "add_deduct_tax": "Add"},
			{"account_number": "3508", "description": "Umsatzsteuer sonstige Leistungen EU", "add_deduct_tax": "Deduct"},
		),
	},
	{
		"title": "RC Einkauf",
		"tax_category": "RC Einkauf",
		"rates": (
			{"account_number": "2502", "description": "Vorsteuer Reverse Charge", "add_deduct_tax": "Add"},
			{"account_number": "3502", "description": "Umsatzsteuer Reverse Charge", "add_deduct_tax": "Deduct"},
		),
	},
	{
		"title": "DE Einkauf",
		"tax_category": "DE Einkauf",
		"rates": ({"account_number": "2511", "description": "Deutsche Vorsteuer", "add_deduct_tax": "Add"},),
	},
)

TAX_CATEGORIES = tuple(tpl["tax_category"] for tpl in (*AT_SALES_TEMPLATES, *AT_PURCHASE_TEMPLATES))


def _item_templates(prefix, rates, account_numbers):
	return tuple(
		{
			"title": f"{prefix} {str(rate).replace('.', ',')}%",
			"rate": rate,
			"account_numbers": account_numbers,
		}
		for rate in rates
	)


AT_ITEM_TAX_TEMPLATES = (
	*_item_templates("AT Verkauf", AT_RATES, ("3500",)),
	{"title": "AT Verkauf befreit", "rate": 0, "account_numbers": ("3500",)},
	*_item_templates("AT Einkauf", AT_RATES, ("2500",)),
	*_item_templates("EU Erwerb", AT_RATES, ("2501", "3501")),
	*_item_templates("EU Dienstleistung Einkauf", (20, 10, 13), ("2508", "3508")),
	*_item_templates("RC Einkauf", (20,), ("2502", "3502")),
)
DE_ITEM_TAX_TEMPLATES = (
	*_item_templates("DE OSS", DE_RATES, ("3511",)),
	*_item_templates("DE Einkauf", DE_RATES, ("2511",)),
)
ITEM_TAX_TEMPLATES = (*AT_ITEM_TAX_TEMPLATES, *DE_ITEM_TAX_TEMPLATES)

# These native filters distinguish a specific Tax Rule from an unrestricted
# company/category rule. Existing dated rules are preserved too.
TAX_RULE_FILTER_FIELDS = (
	"customer", "customer_group", "supplier", "supplier_group", "item", "item_group",
	"billing_city", "billing_county", "billing_state", "billing_zipcode", "billing_country",
	"shipping_city", "shipping_county", "shipping_state", "shipping_zipcode", "shipping_country",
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
	"""Add missing native categories, document/item templates and tax rules.

	Existing rates, assignments, validity and enabled state are preserved.
	Unchanged generated tax rules receive readable names. No B2B/OSS routing is inferred:
	the transaction's Tax Category must be selected explicitly.
	"""
	changed = {key: [] for key in ("categories", "sales_templates", "purchase_templates", "item_templates", "tax_rules")}
	if not is_austrian_company(company):
		return changed
	changed["categories"] = ensure_tax_categories()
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
			rule = _create_tax_rule(company, tax_type, tpl["tax_category"], name)
			if rule:
				changed["tax_rules"].append(rule)
	changed["item_templates"] = ensure_item_tax_templates(company)
	return changed


def ensure_tax_categories():
	changed = []
	for title in TAX_CATEGORIES:
		if frappe.db.exists("Tax Category", title):
			continue
		doc = frappe.get_doc({"doctype": "Tax Category", "title": title, "disabled": 0})
		doc.insert(ignore_permissions=True)
		changed.append(doc.name)
	return changed


def ensure_item_tax_templates(company):
	"""Add missing category-specific item templates; preserve existing records."""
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
		{"company": company, "account_number": account_number, "is_group": 0, "disabled": 0,
			"account_type": "Tax", "tax_rate": 0,
			"root_type": "Asset" if account_number.startswith("25") else "Liability"},
		"name",
	)


def _ensure_document_template(company, tax_type, tpl):
	doctype = f"{tax_type} Taxes and Charges Template"
	category = tpl["tax_category"]
	if frappe.db.get_value("Tax Category", category, "disabled"):
		return None, False
	# ERPNext allows only one enabled document template per company/category.
	# Reuse a user template serving that category instead of competing with it.
	existing = frappe.db.get_value(doctype, {"company": company, "tax_category": category, "disabled": 0}, "name")
	if existing:
		return existing, False
	if frappe.db.exists(doctype, {"title": tpl["title"], "company": company}):
		return None, False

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
			"rate": 0,
			"description": entry["description"],
			"included_in_print_rate": 0,
		}
		if tax_type == "Purchase":
			row.update(category="Total", add_deduct_tax=entry["add_deduct_tax"])
		tax_rows.append(row)
	doc = frappe.get_doc({
		"doctype": doctype,
		"title": tpl["title"],
		"company": company,
		"tax_category": category,
		"is_default": 0,
		"disabled": 0,
		"taxes": tax_rows,
	})
	doc.insert(ignore_permissions=True)
	return doc.name, True


def _create_item_tax_template(company, tpl):
	if frappe.db.exists("Item Tax Template", {"title": tpl["title"], "company": company}):
		return None
	tax_rows = []
	for number in tpl["account_numbers"]:
		account = _get_account(company, number)
		if not account:
			_warn_missing_account(company, tpl["title"], number)
			return None
		tax_rows.append({"doctype": "Item Tax Template Detail", "tax_type": account, "tax_rate": tpl["rate"]})
	doc = frappe.get_doc({
		"doctype": "Item Tax Template",
		"title": tpl["title"],
		"company": company,
		"disabled": 0,
		"taxes": tax_rows,
	})
	doc.insert(ignore_permissions=True)
	return doc.name


def _create_tax_rule(company, tax_type, tax_category, template):
	fieldname = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
	existing = frappe.get_all(
		"Tax Rule",
		filters={"company": company, "tax_type": tax_type, "tax_category": tax_category},
		fields=["name", *TAX_RULE_FILTER_FIELDS, "from_date", "to_date", "priority",
			"use_for_shopping_cart", "sales_tax_template", "purchase_tax_template"],
	)
	unrestricted = [rule for rule in existing if not any(rule.get(field) for field in TAX_RULE_FILTER_FIELDS)]
	if unrestricted:
		# Native matching only considers filters provided by the caller. A rule
		# for an item or address can tie with this default if that filter is not
		# supplied; renaming can then change the database's tie order.
		if len(existing) != 1 or not _is_generated_default_tax_rule(unrestricted[0], fieldname, template):
			return None
		shared_rules = frappe.get_all(
			"Tax Rule", filters={"tax_type": tax_type, "tax_category": tax_category},
			fields=["name", "company"],
		)
		if any(rule["name"] != unrestricted[0]["name"] and rule.get("company") in (None, "", company)
			for rule in shared_rules):
			return None
		if frappe.db.get_value(f"{tax_type} Taxes and Charges Template", template, "title") != tax_category:
			return None
		doc = frappe.get_doc("Tax Rule", unrestricted[0]["name"])
		if any(doc.get(field.fieldname) for field in doc.meta.get_custom_fields()):
			return None
		return rename_doc(
			"Tax Rule", doc.name, _tax_rule_name(company, tax_category),
			ignore_permissions=True, show_alert=False,
		)
	doc = frappe.get_doc({
		"doctype": "Tax Rule",
		"company": company,
		"tax_type": tax_type,
		"tax_category": tax_category,
		fieldname: template,
		"priority": 1,
		"use_for_shopping_cart": 0,
	})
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
		and not rule.get("from_date") and not rule.get("to_date")
		and rule.get("priority") == 1 and not rule.get("use_for_shopping_cart")
		and rule.get(fieldname) == template and not rule.get(other_template)
	)


def _warn_missing_account(company, title, number):
	click.echo(click.style(
		f"  NOTE: '{title}' for '{company}' skipped: active zero-rate Tax leaf {number} under its expected root is missing.",
		fg="yellow",
	))
