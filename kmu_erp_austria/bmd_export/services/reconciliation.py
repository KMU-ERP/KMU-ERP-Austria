from __future__ import annotations

from decimal import Decimal

import frappe
from frappe import _

from kmu_erp_austria.bmd_export.services.models import BookingLine, NormalizedInvoice, ZERO
from kmu_erp_austria.bmd_export.services.transform import CENT, TransformError, money


def reconcile_invoice(invoice: NormalizedInvoice, lines: list[BookingLine]) -> None:
	if not lines:
		raise TransformError("EMPTY_INVOICE", _("Invoice produced no Satzart 0 rows."))
	expected_gross = money(abs(invoice.base_grand_total) * invoice.amount_sign)
	actual_gross = sum((line.gross_amount for line in lines), ZERO)
	if money(actual_gross) != expected_gross:
		raise TransformError(
			"INVOICE_RECONCILIATION_FAILED",
			_("BMD gross {0} does not match invoice gross {1}.").format(
				actual_gross, expected_gross
			),
		)
	for line in lines:
		kore_total = sum(
			(Decimal(str(row.get("kobetrag") or 0)) for row in line.kore_rows), ZERO
		)
		if line.kore_rows and money(kore_total) != money(line.net_amount):
			raise TransformError(
				"KORE_RECONCILIATION_FAILED",
				_("Satzart 1 amounts do not equal the preceding booking line net amount."),
			)


def reconcile_gl(invoice: NormalizedInvoice) -> None:
	rows = frappe.get_all(
		"GL Entry",
		filters={
			"voucher_type": invoice.doctype,
			"voucher_no": invoice.name,
			"account": invoice.control_account,
			"is_cancelled": 0,
		},
		fields=[
			"debit",
			"credit",
			"against",
			"party_type",
			"party",
			"against_voucher",
			"against_voucher_type",
		],
		limit_page_length=0,
	)
	if not rows:
		raise TransformError(
			"GL_RECONCILIATION_FAILED",
			_("No control-account GL Entry exists for {0} {1}.").format(
				_(invoice.doctype), invoice.name
			),
		)
	if invoice.doctype == "Purchase Invoice":
		source = frappe.get_doc(invoice.doctype, invoice.name)
		if source.is_paid and source.cash_bank_account and source.paid_amount:
			# ERPNext appends the invoice's own payment after merging the invoice
			# entries, and persists it separately (merge_entries=False). Match its
			# actual metadata and amount before excluding it from invoice gross.
			against_voucher = (
				invoice.return_against
				if invoice.is_return and invoice.return_against and not source.update_outstanding_for_self
				else invoice.name
			)
			payment_rows = [
				row
				for row in rows
				if row.against == source.cash_bank_account
				and row.party_type == "Supplier"
				and row.party == invoice.party
				and row.against_voucher_type == invoice.doctype
				and row.against_voucher == against_voucher
			]
			actual_payment = _gl_amount(payment_rows)
			expected_payment = money(Decimal(str(source.base_paid_amount or 0)))
			if not payment_rows or actual_payment != expected_payment:
				raise TransformError(
					"GL_RECONCILIATION_FAILED",
					_("Integrated payment GL amount {0} does not match invoice payment amount {1}.").format(
						actual_payment, expected_payment
					),
				)
			rows = [row for row in rows if row not in payment_rows]
	actual = _gl_amount(rows)
	expected = money(abs(invoice.base_grand_total) * invoice.amount_sign)
	if actual != expected:
		raise TransformError(
			"GL_RECONCILIATION_FAILED",
			_("Control-account GL amount {0} does not match invoice amount {1}.").format(
				actual, expected
			),
		)


def _gl_amount(rows) -> Decimal:
	return money(
		sum((Decimal(str(row.debit or 0)) - Decimal(str(row.credit or 0)) for row in rows), ZERO)
	)
