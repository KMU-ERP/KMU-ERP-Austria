from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from kmu_erp_austria.bmd_export.services.models import NormalizedInvoice
from kmu_erp_austria.bmd_export.services.reconciliation import reconcile_gl
from kmu_erp_austria.bmd_export.services.transform import TransformError


def invoice(doctype="Purchase Invoice", *, is_return=False):
	return NormalizedInvoice(
		doctype=doctype,
		name="INV-1",
		company="Test Company",
		posting_date=date(2026, 9, 1),
		belegdatum=date(2026, 9, 1),
		party_type="Supplier" if doctype == "Purchase Invoice" else "Customer",
		party="PARTY-1",
		party_name="Test Party",
		control_account="Control - TC",
		country="Austria",
		tax_category=None,
		currency="EUR",
		company_currency="EUR",
		conversion_rate=Decimal("1"),
		base_net_total=Decimal("100"),
		base_grand_total=Decimal("120"),
		grand_total=Decimal("120"),
		is_return=is_return,
		return_against=None,
		return_against_posting_date=None,
		bill_no="SUP-1",
		modified="2026-09-01 00:00:00",
		remarks="Test Invoice",
		items=(),
	)


def gl_row(*, debit=0, credit=0, against="Expense - TC", against_voucher="INV-1", **values):
	return frappe._dict(
		debit=debit,
		credit=credit,
		against=against,
		party_type="Supplier",
		party="PARTY-1",
		against_voucher=against_voucher,
		against_voucher_type="Purchase Invoice",
		**values,
	)


class TestBMDGLReconciliation(unittest.TestCase):
	def setUp(self):
		self.source = SimpleNamespace(
			is_paid=0,
			cash_bank_account="Bank - TC",
			paid_amount=0,
			base_paid_amount=0,
			update_outstanding_for_self=0,
		)
		self.get_doc = self.enterContext(patch.object(frappe, "get_doc", return_value=self.source))
		self.get_all = self.enterContext(patch.object(frappe, "get_all"))
		self.enterContext(
			patch("kmu_erp_austria.bmd_export.services.reconciliation._", side_effect=lambda text: text)
		)

	def set_integrated_payment(self, amount=120):
		self.source.is_paid = 1
		self.source.paid_amount = amount
		self.source.base_paid_amount = amount

	def assert_invalid(self, normalized=None):
		with self.assertRaises(TransformError) as raised:
			reconcile_gl(normalized or invoice())
		self.assertEqual(raised.exception.code, "GL_RECONCILIATION_FAILED")

	def test_unpaid_purchase_invoice_matches_gross(self):
		self.get_all.return_value = [gl_row(credit=120)]
		reconcile_gl(invoice())
		self.assertEqual(self.get_all.call_args.kwargs["filters"]["is_cancelled"], 0)

	def test_paid_purchase_excludes_only_matching_integrated_payment(self):
		self.set_integrated_payment()
		self.get_all.return_value = [
			gl_row(credit=120),
			gl_row(debit=120, against="Bank - TC"),
		]
		reconcile_gl(invoice())

	def test_partial_payment_uses_base_currency_amount(self):
		self.set_integrated_payment(amount=50)
		self.source.base_paid_amount = 60
		self.get_all.return_value = [
			gl_row(credit=120),
			gl_row(debit=60, against="Bank - TC"),
		]
		reconcile_gl(invoice())

	def test_true_invoice_difference_remains_invalid_with_payment(self):
		self.set_integrated_payment()
		self.get_all.return_value = [
			gl_row(credit=119),
			gl_row(debit=120, against="Bank - TC"),
		]
		self.assert_invalid()

	def test_missing_control_account_rows_remain_invalid(self):
		self.get_all.return_value = []
		self.assert_invalid()

	def test_missing_invoice_row_remains_invalid_with_payment(self):
		self.set_integrated_payment()
		self.get_all.return_value = [gl_row(debit=120, against="Bank - TC")]
		self.assert_invalid()

	def test_missing_or_incorrect_payment_row_remains_invalid(self):
		self.set_integrated_payment()
		for rows in (
			[gl_row(credit=120)],
			[gl_row(credit=120), gl_row(debit=119, against="Bank - TC")],
			[gl_row(credit=120), gl_row(debit=120, against="Other Bank - TC")],
			[gl_row(credit=120), gl_row(debit=120, against="Bank - TC", against_voucher="OTHER-INV")],
		):
			with self.subTest(rows=rows):
				self.get_all.return_value = rows
				self.assert_invalid()

	def test_payment_is_not_excluded_without_invoice_payment_flag(self):
		self.get_all.return_value = [
			gl_row(credit=120),
			gl_row(debit=120, against="Bank - TC"),
		]
		self.assert_invalid()

	def test_paid_purchase_return_uses_signed_refund_and_original_voucher(self):
		self.set_integrated_payment(amount=-120)
		self.get_all.return_value = [
			gl_row(debit=120, against_voucher="INV-ORIGINAL"),
			gl_row(credit=120, against="Bank - TC", against_voucher="INV-ORIGINAL"),
		]
		reconcile_gl(replace(invoice(is_return=True), return_against="INV-ORIGINAL"))

	def test_purchase_return_posting_to_itself_uses_current_voucher(self):
		self.set_integrated_payment(amount=-120)
		self.source.update_outstanding_for_self = 1
		self.get_all.return_value = [
			gl_row(debit=120),
			gl_row(credit=120, against="Bank - TC"),
		]
		reconcile_gl(replace(invoice(is_return=True), return_against="INV-ORIGINAL"))

	def test_unpaid_purchase_return_and_sales_baselines(self):
		for doctype, is_return, debit, credit in (
			("Purchase Invoice", True, 120, 0),
			("Sales Invoice", False, 120, 0),
			("Sales Invoice", True, 0, 120),
		):
			with self.subTest(doctype=doctype, is_return=is_return):
				self.get_all.return_value = [gl_row(debit=debit, credit=credit)]
				reconcile_gl(invoice(doctype, is_return=is_return))

	def test_unpaid_invoice_difference_remains_invalid(self):
		self.get_all.return_value = [gl_row(credit=119)]
		self.assert_invalid()


if __name__ == "__main__":
	unittest.main()
