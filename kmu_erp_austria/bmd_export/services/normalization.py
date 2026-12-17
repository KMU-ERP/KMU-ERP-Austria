from __future__ import annotations

import json
from collections import defaultdict
from datetime import date
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import getdate

from kmu_erp_austria.bmd_export.services.models import (
	NormalizedInvoice,
	NormalizedItem,
	NormalizedTax,
)
from kmu_erp_austria.setup.tax_templates import (
	EU_SALES_ACCOUNT_NUMBERS,
	THIRD_COUNTRY_ZERO_ACCOUNT_NUMBERS,
)

STOCK_CLEARING_ACCOUNT_TYPES = {"Stock", "Stock Received But Not Billed"}
INELIGIBLE_STOCK_EXPENSE_ACCOUNT_TYPES = {
	"Tax",
	"Stock",
	"Stock Adjustment",
	"Stock Received But Not Billed",
	"Expenses Included In Valuation",
	"Expenses Included In Asset Valuation",
}
OSS_TAX_ACCOUNT_NUMBERS = {"3511"}
OSS_TEMPLATE_TITLES = {"Deutschland", "Deutschland – OSS", "OSS Deutschland", "DE OSS Verkauf"}  # noqa: RUF001


def _bmd_stock_account(row, company: str, account: str, *, check_permissions: bool = True) -> dict:
	"""Resolve only an explicit Item Default for technical purchase stock rows.

	Item Group/Company defaults and numeric account guesses are deliberately not
	used. Validation errors remain on the normalized item so preview can report
	other independent setup problems in the same invoice.
	"""
	if row.get("is_fixed_asset") or not row.get("item_code"):
		return {}
	if frappe.get_cached_value("Account", account, "account_type") not in STOCK_CLEARING_ACCOUNT_TYPES:
		# ERPNext also selects the Company's clearing account by name when its
		# Account Type is blank. Respect that configured role without guessing.
		if account != frappe.get_cached_value("Company", company, "stock_received_but_not_billed"):
			return {}
	item = frappe.get_cached_doc("Item", row.item_code)
	if not item.is_stock_item or item.is_fixed_asset:
		return {}
	result = {"bmd_source_account_origin": "Item Default"}

	def invalid(message: str, code: str = "INVALID_STOCK_ITEM_ACCOUNT") -> dict:
		return {**result, "bmd_source_account_error": message, "bmd_source_account_error_code": code}

	if check_permissions and not item.has_permission("read"):
		return invalid(
			_("Item {0} cannot be read. Ask for access before selecting its BMD expense account.").format(
				row.item_code
			)
		)
	defaults = [default for default in item.get("item_defaults") or [] if default.company == company]
	if len(defaults) > 1:
		return invalid(
			_(
				"Item {0} has multiple company defaults for {1}. Keep exactly one confirmed expense account for the BMD export."
			).format(row.item_code, company)
		)
	selected_account = defaults[0].expense_account if defaults else None
	if not selected_account:
		return invalid(
			_(
				"Stock item {0} uses a stock clearing account in the invoice. Set and save its expense account under Item Defaults for company {1}, then create the BMD account mapping for that account."
			).format(row.item_code, company),
			"STOCK_ITEM_ACCOUNT_REQUIRED",
		)
	result["bmd_source_account"] = selected_account
	try:
		expense = frappe.get_cached_doc("Account", selected_account)
	except frappe.DoesNotExistError:
		return invalid(
			_(
				"Expense account {0} saved for stock item {1} no longer exists. Select and save a valid expense account in the Item Defaults for {2}."
			).format(selected_account, row.item_code, company)
		)
	if check_permissions and not expense.has_permission("read"):
		return invalid(
			_(
				"Expense account {0} saved for stock item {1} cannot be read. Ask for access or select an accessible expense account in the Item Defaults for {2}."
			).format(selected_account, row.item_code, company)
		)
	if (
		expense.company != company
		or expense.disabled
		or expense.is_group
		or expense.root_type != "Expense"
		or expense.report_type != "Profit and Loss"
		or expense.account_type in INELIGIBLE_STOCK_EXPENSE_ACCOUNT_TYPES
	):
		return invalid(
			_(
				"Expense account {0} saved for stock item {1} is not an active expense account for {2}. Select a company expense account, not a tax, stock or clearing account, in the Item Defaults."
			).format(selected_account, row.item_code, company)
		)
	return result


def decimal_value(value) -> Decimal:
	return Decimal(str(value or 0))


def _address_country(address_name: str | None) -> str | None:
	if not address_name:
		return None
	return frappe.db.get_value("Address", address_name, "country")


def _applicable_item_taxes(
	taxes: list[NormalizedTax], tax_rows: dict, account_rates: dict | None = None
) -> tuple[NormalizedTax, ...]:
	# ERPNext's multi-rate templates disable unused accounts with a zero rate.
	# Keep nonzero rates even when rounding produces a zero amount, and keep
	# both sides of reverse charge even when their amounts cancel out.
	active = tuple(tax for tax in taxes if tax.rate != 0 or tax.amount != 0)
	if active:
		return active
	# A genuinely tax-free item still needs its zero-rate mapping. Prefer
	# actual zero-rate rows over disabled 10/13/20% rows in the same template.
	# Multi-rate invoice templates can set every row's nominal rate to zero;
	# the Account's configured rate still distinguishes the real zero-rate account.
	zero_rate_rows = tuple(
		tax
		for tax in taxes
		if decimal_value(tax_rows[tax.tax_row].rate) == 0
		and decimal_value((account_rates or {}).get(tax.account)) == 0
	)
	return zero_rate_rows or tuple(taxes)


def _unmatched_item_tax_accounts(
	row,
	taxes: list[NormalizedTax],
	tax_rows: dict,
	intentional_zero_accounts: set[str] | None = None,
) -> tuple[str, ...]:
	# Use the invoice's saved rate snapshot, not today's mutable Item Tax Template.
	# A sales-only template on a purchase can otherwise look like a tax-free item.
	if not row.get("item_tax_template") or not row.base_net_amount:
		return ()
	if any(tax.rate != 0 or tax.amount != 0 for tax in taxes):
		return ()
	try:
		rates = json.loads(row.get("item_tax_rate") or "{}")
	except ValueError, TypeError:
		return ()
	if not isinstance(rates, dict):
		return ()
	invoice_accounts = {tax.account_head for tax in tax_rows.values()}
	explicit_zero_accounts = set(intentional_zero_accounts or ())
	# A saved zero that differs from the invoice's nominal nonzero rate can
	# only come from an item override, rather than its inherited header rate.
	explicit_zero_accounts.update(
		tax.account_head for tax in tax_rows.values() if decimal_value(getattr(tax, "rate", 0)) != 0
	)
	declared_accounts = set()
	for account, rate in rates.items():
		# ERPNext writes N/A only for an explicit not-applicable override. In
		# contrast, it copies ordinary zero rates from the invoice's tax rows,
		# even when the selected item template belongs to the wrong direction.
		if rate == "N/A" and account in invoice_accounts:
			return ()
		try:
			value = decimal_value(rate)
			if value != 0:
				declared_accounts.add(account)
			elif (
				account in invoice_accounts
				and account in explicit_zero_accounts
				and rate is not None
				and rate != ""
			):
				# Dedicated native zero accounts or a proven explicit override
				# can coexist with other AT/DE rates in a shared item matrix.
				return ()
		except InvalidOperation:
			continue
	if declared_accounts and not declared_accounts.intersection(invoice_accounts):
		return tuple(sorted(declared_accounts))
	return ()


def load_invoice(doctype: str, name: str, *, check_permissions: bool = True) -> NormalizedInvoice:
	if doctype not in {"Sales Invoice", "Purchase Invoice"}:
		raise ValueError(_("Unsupported voucher type {0}.").format(repr(doctype)))
	doc = frappe.get_doc(doctype, name)
	if check_permissions and not doc.has_permission("read"):
		raise frappe.PermissionError
	if doc.docstatus != 1:
		raise ValueError(_("{0} {1} is not submitted.").format(_(doctype), name))

	is_sales = doctype == "Sales Invoice"
	party_type = "Customer" if is_sales else "Supplier"
	party = doc.customer if is_sales else doc.supplier
	party_name = doc.customer_name if is_sales else doc.supplier_name
	address = doc.get("customer_address") if is_sales else doc.get("supplier_address")
	company_currency = frappe.get_cached_value("Company", doc.company, "default_currency")
	conversion_rate = decimal_value(doc.conversion_rate or 1)
	if conversion_rate <= 0:
		raise ValueError(_("{0} {1} has an invalid conversion rate.").format(_(doctype), name))

	tax_rows = {row.name: row for row in doc.get("taxes") or []}
	tax_accounts = {row.account_head for row in tax_rows.values() if row.account_head}
	account_rates = {
		account: frappe.get_cached_value("Account", account, "tax_rate") for account in tax_accounts
	}
	account_numbers = {
		account: frappe.get_cached_value("Account", account, "account_number") for account in tax_accounts
	}
	vat_country = doc.get("kmu_third_country_vat_country")
	if doc.get("is_return") and doc.get("return_against"):
		vat_country = frappe.db.get_value(doctype, doc.return_against, "kmu_third_country_vat_country")
	intentional_zero_accounts = {
		account
		for account, number in account_numbers.items()
		if number in EU_SALES_ACCOUNT_NUMBERS
		or (vat_country and number in THIRD_COUNTRY_ZERO_ACCOUNT_NUMBERS)
	}
	country = vat_country or _address_country(address)
	if is_sales and not vat_country:
		is_oss = any(number in OSS_TAX_ACCOUNT_NUMBERS for number in account_numbers.values())
		if not is_oss and doc.get("taxes_and_charges"):
			is_oss = (
				frappe.get_cached_value("Sales Taxes and Charges Template", doc.taxes_and_charges, "title")
				in OSS_TEMPLATE_TITLES
			)
		if is_oss:
			country = _address_country(doc.get("shipping_address_name")) or country
	item_rows = {row.name for row in doc.items}
	accounting_dimension_fields = frappe.get_all(
		"Accounting Dimension", filters={"disabled": 0}, pluck="fieldname"
	)
	taxes_by_item: dict[str, list[NormalizedTax]] = defaultdict(list)
	for detail in doc.get("item_wise_tax_details") or []:
		tax_row = tax_rows.get(detail.tax_row)
		if detail.item_row not in item_rows or not tax_row:
			raise ValueError(
				_("{0} {1} contains an invalid item-wise tax reference ({2}, {3}).").format(
					_(doctype), name, repr(detail.item_row), repr(detail.tax_row)
				)
			)
		taxes_by_item[detail.item_row].append(
			NormalizedTax(
				tax_row=detail.tax_row,
				account=tax_row.account_head,
				rate=decimal_value(detail.rate),
				amount=decimal_value(detail.amount),
				taxable_amount=decimal_value(detail.taxable_amount),
				add_deduct_tax=tax_row.get("add_deduct_tax"),
			)
		)

	items = []
	for row in doc.items:
		item_taxes = taxes_by_item.get(row.name, [])
		account = row.income_account if is_sales else row.expense_account
		if not account:
			raise ValueError(
				_("Invoice item {0} has no {1} account.").format(
					row.idx, _("income") if is_sales else _("expense")
				)
			)
		items.append(
			NormalizedItem(
				row_name=row.name,
				item_code=row.item_code,
				item_group=row.get("item_group")
				or (frappe.get_cached_value("Item", row.item_code, "item_group") if row.item_code else None),
				account=account,
				net_amount=decimal_value(row.net_amount),
				base_net_amount=decimal_value(row.base_net_amount),
				cost_center=row.cost_center,
				project=row.project,
				description=(row.description or row.item_name or row.item_code or doc.name).strip(),
				taxes=_applicable_item_taxes(item_taxes, tax_rows, account_rates),
				accounting_dimensions=tuple(
					(fieldname, row.get(fieldname))
					for fieldname in accounting_dimension_fields
					if row.get(fieldname)
				),
				item_tax_template=row.get("item_tax_template"),
				unmatched_tax_accounts=_unmatched_item_tax_accounts(
					row,
					item_taxes,
					tax_rows,
					intentional_zero_accounts,
				),
				**(
					_bmd_stock_account(row, doc.company, account, check_permissions=check_permissions)
					if not is_sales
					else {}
				),
			)
		)

	belegdatum: date = getdate(doc.posting_date)
	if not is_sales and doc.get("bill_date"):
		belegdatum = getdate(doc.bill_date)
	return NormalizedInvoice(
		doctype=doctype,
		name=doc.name,
		company=doc.company,
		posting_date=getdate(doc.posting_date),
		belegdatum=belegdatum,
		party_type=party_type,
		party=party,
		party_name=party_name or party,
		control_account=doc.debit_to if is_sales else doc.credit_to,
		country=country,
		third_country=bool(vat_country),
		tax_category=doc.get("tax_category"),
		currency=doc.currency,
		company_currency=company_currency,
		conversion_rate=conversion_rate,
		base_net_total=decimal_value(doc.base_net_total),
		base_grand_total=decimal_value(doc.base_grand_total),
		grand_total=decimal_value(doc.grand_total),
		is_return=bool(doc.is_return),
		return_against=doc.return_against,
		return_against_posting_date=(
			getdate(frappe.db.get_value(doctype, doc.return_against, "posting_date"))
			if doc.return_against
			else None
		),
		bill_no=doc.get("bill_no"),
		modified=str(doc.modified),
		remarks=(doc.remarks or doc.name).strip(),
		items=tuple(items),
		custom_kmu_voucher=doc.get("custom_kmu_voucher") if not is_sales else None,
	)
