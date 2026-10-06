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
		tax for tax in taxes
		if decimal_value(tax_rows[tax.tax_row].rate) == 0
		and decimal_value((account_rates or {}).get(tax.account)) == 0
	)
	return zero_rate_rows or tuple(taxes)


def _unmatched_item_tax_accounts(row, taxes: list[NormalizedTax], tax_rows: dict) -> tuple[str, ...]:
	# Use the invoice's saved rate snapshot, not today's mutable Item Tax Template.
	# A sales-only template on a purchase can otherwise look like a tax-free item.
	if not row.get("item_tax_template") or not row.base_net_amount:
		return ()
	if any(tax.rate != 0 or tax.amount != 0 for tax in taxes):
		return ()
	try:
		rates = json.loads(row.get("item_tax_rate") or "{}")
	except (ValueError, TypeError):
		return ()
	if not isinstance(rates, dict):
		return ()
	invoice_accounts = {tax.account_head for tax in tax_rows.values()}
	declared_accounts = set()
	for account, rate in rates.items():
		try:
			if decimal_value(rate) != 0:
				declared_accounts.add(account)
		except InvalidOperation:
			# ERPNext uses "N/A" for explicitly not applicable taxes. Respect
			# that choice for invoice accounts rather than infer a template error.
			if account in invoice_accounts:
				return ()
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
	account_rates = {
		row.account_head: frappe.get_cached_value("Account", row.account_head, "tax_rate")
		for row in tax_rows.values()
		if row.account_head
	}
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
				unmatched_tax_accounts=_unmatched_item_tax_accounts(row, item_taxes, tax_rows),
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
		country=_address_country(address),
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
	)
