from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, getdate, nowdate

from kmu_erp_austria.bmd_export.services.account_suggestions import (
	CATEGORIES,
	INELIGIBLE_ACCOUNT_TYPES,
	USAGES,
	money_value,
	suggest_accounts,
)


def _json_object(value, label: str) -> dict:
	try:
		parsed = frappe.parse_json(value) if isinstance(value, str) else value
	except (ValueError, TypeError):
		frappe.throw(_("{0} must be a JSON object.").format(label))
	if parsed is None:
		return {}
	if not isinstance(parsed, dict):
		frappe.throw(_("{0} must be a JSON object.").format(label))
	return dict(parsed)


def _company(name: str):
	if not name:
		frappe.throw(_("Choose a company before requesting account suggestions."))
	doc = frappe.get_doc("Company", name)
	doc.check_permission("read")
	return doc


def _expense_account(company: str, account_name: str):
	account = frappe.get_doc("Account", account_name)
	account.check_permission("read")
	if account.company != company:
		frappe.throw(_("Expense Account belongs to another company."))
	if account.disabled or account.is_group:
		frappe.throw(_("Expense Account must be an active individual account."))
	if (
		account.root_type != "Expense"
		or account.report_type != "Profit and Loss"
		or account.account_type in INELIGIBLE_ACCOUNT_TYPES
	):
		frappe.throw(_("Choose an expense account rather than a tax or inventory account."))
	return account


def _company_default(rows, company: str) -> str | None:
	return next((row.get("expense_account") for row in rows or [] if row.get("company") == company), None)


def _read_defaults(item, company_doc, context: dict | None = None) -> dict:
	context = context or {}
	stock = bool(context.get("is_stock_item"))
	defaults = {
		"company": company_doc.get("stock_adjustment_account" if stock else "default_expense_account")
	}
	if item:
		defaults["item"] = _company_default(item.get("item_defaults"), company_doc.name)
	group_name = (
		context.get("item_group") if "item_group" in context else (item.get("item_group") if item else None)
	)
	if group_name:
		group = frappe.get_doc("Item Group", group_name)
		group.check_permission("read")
		defaults["item_group"] = _company_default(group.get("item_group_defaults"), company_doc.name)
	brand_name = context.get("brand") if "brand" in context else (item.get("brand") if item else None)
	# ERPNext Material Issue takes Item/Item Group expense defaults, then the
	# company's stock adjustment account. Brand expense defaults are not used.
	if brand_name and not stock:
		brand = frappe.get_doc("Brand", brand_name)
		brand.check_permission("read")
		defaults["brand"] = _company_default(brand.get("brand_defaults"), company_doc.name)
	return defaults


def _prepare_context(context: dict) -> dict:
	context = dict(context)
	doctype = context.get("doctype")
	if doctype not in {"Item", "Purchase Invoice"}:
		frappe.throw(_("Account suggestions support Items and draft Purchase Invoices."))
	company = _company(context.get("company"))
	invoice = None
	if doctype == "Purchase Invoice":
		if context.get("docname"):
			invoice = frappe.get_doc("Purchase Invoice", context["docname"])
			invoice.check_permission("read")
			invoice.check_permission("write")
			if invoice.docstatus != 0:
				frappe.throw(_("Account suggestions are available only for draft Purchase Invoices."))
			if invoice.company != company.name:
				frappe.throw(_("The invoice belongs to another company."))
			context.setdefault("posting_date", invoice.posting_date)
			context["tax_category"] = invoice.get("tax_category")
			if invoice.get("supplier_address"):
				address = frappe.get_doc("Address", invoice.supplier_address)
				if address.has_permission("read"):
					context["country"] = address.country
		else:
			frappe.has_permission("Purchase Invoice", ptype="create", throw=True)
	item_name = (
		context.get("docname") if doctype == "Item" and context.get("docname") else context.get("item_code")
	)
	item = None
	if item_name and frappe.db.exists("Item", item_name):
		item = frappe.get_doc("Item", item_name)
		item.check_permission("read")
		if item.get("disabled"):
			frappe.throw(_("Disabled items cannot be used for account suggestions."))
		context["item_code"] = item.name
		context.setdefault("item_name", item.item_name)
		context.setdefault("description", item.description)
		if doctype != "Item" or "item_group" not in context:
			context["item_group"] = item.item_group
		if doctype != "Item" or "brand" not in context:
			context["brand"] = item.get("brand")
		# A persisted stock/asset flag cannot be bypassed by client input.
		context["is_stock_item"] = bool(item.is_stock_item or cint(context.get("is_stock_item")))
		context["is_fixed_asset"] = bool(item.is_fixed_asset or cint(context.get("is_fixed_asset")))
	elif doctype == "Item":
		if context.get("docname"):
			frappe.throw(_("The item does not exist."))
		frappe.has_permission("Item", ptype="create", throw=True)
	elif item_name:
		frappe.throw(_("The item does not exist."))
	if invoice and context.get("row_name"):
		row = next((row for row in invoice.items if row.name == context["row_name"]), None)
		if row:
			context["is_fixed_asset"] = bool(context.get("is_fixed_asset") or row.is_fixed_asset)
	context["is_stock_item"] = bool(cint(context.get("is_stock_item")))
	context["is_fixed_asset"] = bool(cint(context.get("is_fixed_asset")))
	context["company"] = company.name
	context["company_currency"] = company.default_currency
	context["company_country"] = company.get("country")
	context["posting_date"] = str(getdate(context.get("posting_date") or nowdate()))
	context["_defaults"] = _read_defaults(item, company, context)
	context["_can_remember"] = bool(item and item.has_permission("write"))
	for fieldname in ("unit_net_amount", "unit_gross_amount"):
		money_value(context.get(fieldname))
	return context


def _validate_answers(answers: dict) -> dict:
	choices = {
		"usage": set(USAGES),
		"category": set(CATEGORIES),
		"long_term": {"yes", "no", "unknown"},
		"vat_deductible": {"yes", "no", "unknown"},
	}
	for field, values in choices.items():
		value = answers.get(field)
		if value is not None and value != "" and (not isinstance(value, str) or value not in values):
			frappe.throw(_("Unsupported answer for {0}.").format(field))
	if "purchase_cost" in answers:
		money_value(answers["purchase_cost"])
	answers["review"] = bool(cint(answers.get("review")))
	return answers


@frappe.whitelist(methods=["POST"])
def get_account_suggestion(context_json: str | dict, answers_json: str | dict | None = None) -> dict:
	context = _prepare_context(_json_object(context_json, _("Context")))
	answers = _validate_answers(_json_object(answers_json, _("Answers")))
	return suggest_accounts(context, answers)


@frappe.whitelist(methods=["POST"])
def remember_account_suggestion(
	company: str, item_code: str, account: str, invoice_name: str, invoice_row: str
) -> dict:
	"""Remember only an account already saved on the selected draft invoice row."""
	_company(company)
	invoice = frappe.get_doc("Purchase Invoice", invoice_name)
	invoice.check_permission("read")
	invoice.check_permission("write")
	item = frappe.get_doc("Item", item_code)
	item.check_permission("write")
	_expense_account(company, account)
	# Re-read both documents after taking locks; another client may have changed
	# a draft row or the item's stock/asset status since the dialog was opened.
	frappe.db.get_value("Purchase Invoice", invoice_name, "name", for_update=True)
	frappe.db.get_value("Item", item_code, "name", for_update=True)
	invoice.reload()
	item.reload()
	if invoice.docstatus != 0:
		frappe.throw(_("An account can be remembered only from a draft Purchase Invoice."))
	if invoice.company != company:
		frappe.throw(_("The invoice belongs to another company."))
	row = next((row for row in invoice.items if row.name == invoice_row), None)
	if not row or row.item_code != item.name or row.expense_account != account:
		frappe.throw(_("Save the selected account on this invoice item before remembering it."))
	if item.disabled or item.is_stock_item or item.is_fixed_asset or row.is_fixed_asset:
		frappe.throw(_("Accounts can be remembered only for active non-stock, non-asset items."))
	default = next((row for row in item.item_defaults if row.company == company), None)
	if default:
		default.expense_account = account
	else:
		item.append("item_defaults", {"company": company, "expense_account": account})
	item.save()
	return {"remembered": True, "company": company, "item_code": item.name, "account": account}


@frappe.whitelist(methods=["POST"])
def remember_stock_consumption_account(company: str, item_code: str, account: str) -> dict:
	"""Save a stock Item consumption default without changing any invoice."""
	_company(company)
	item = frappe.get_doc("Item", item_code)
	item.check_permission("read")
	item.check_permission("write")
	frappe.db.get_value("Item", item_code, "name", for_update=True)
	item.reload()
	if item.disabled or not item.is_stock_item or item.is_fixed_asset:
		frappe.throw(
			_(
				"Consumption expense defaults can be saved only for active stock items without fixed-asset accounting."
			)
		)
	_expense_account(company, account)
	default = next((row for row in item.item_defaults if row.company == company), None)
	if default:
		default.expense_account = account
	else:
		item.append("item_defaults", {"company": company, "expense_account": account})
	item.save()
	return {
		"remembered": True,
		"applied": False,
		"company": company,
		"item_code": item.name,
		"account": account,
	}
