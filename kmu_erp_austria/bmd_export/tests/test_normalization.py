from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace

import frappe

from kmu_erp_austria.bmd_export.services.models import NormalizedTax
from kmu_erp_austria.bmd_export.services.normalization import (
	_applicable_item_taxes,
	_unmatched_item_tax_accounts,
)


def tax(row, rate=0, amount=0):
	return NormalizedTax(row, f"VAT-{row}", Decimal(str(rate)), Decimal(str(amount)), Decimal("100"))


class TestApplicableItemTaxes(unittest.TestCase):
	def setUp(self):
		self.rows = {str(rate): SimpleNamespace(rate=rate) for rate in (0, 10, 13, 20)}

	def test_mixed_rate_invoice_keeps_only_each_items_actual_tax(self):
		for rate, amount in ((20, 80), (10, 76)):
			with self.subTest(rate=rate):
				taxes = [tax(str(r), rate if r == rate else 0, amount if r == rate else 0) for r in (20, 13, 10, 0)]
				self.assertEqual(_applicable_item_taxes(taxes, self.rows), (tax(str(rate), rate, amount),))

	def test_genuine_zero_rate_item_keeps_zero_rate_mapping(self):
		taxes = [tax(str(r)) for r in (20, 13, 10, 0)]
		self.assertEqual(_applicable_item_taxes(taxes, self.rows), (tax("0"),))

	def test_rounded_zero_amount_with_nonzero_rate_is_not_dropped(self):
		self.assertEqual(_applicable_item_taxes([tax("20", 20), tax("0")], self.rows), (tax("20", 20),))

	def test_reverse_charge_keeps_both_nonzero_components(self):
		taxes = [tax("20", 20, 20), tax("10", 20, -20), tax("0")]
		self.assertEqual(_applicable_item_taxes(taxes, self.rows), tuple(taxes[:2]))

	def test_zero_rate_with_actual_amount_is_not_dropped(self):
		self.assertEqual(_applicable_item_taxes([tax("0", amount=5), tax("13")], self.rows), (tax("0", amount=5),))

	def test_without_zero_rate_row_explicit_zero_override_is_preserved(self):
		self.assertEqual(_applicable_item_taxes([tax("20")], self.rows), (tax("20"),))

	def test_multiple_zero_rate_components_remain_for_ambiguity_validation(self):
		rows = {"a": SimpleNamespace(rate=0), "b": SimpleNamespace(rate=0)}
		taxes = [tax("a"), tax("b")]
		self.assertEqual(_applicable_item_taxes(taxes, rows), tuple(taxes))

	def test_empty_details_stay_empty_for_existing_tax_free_fallback(self):
		self.assertEqual(_applicable_item_taxes([], self.rows), ())

	def test_zero_rate_purchase_template_uses_configured_account_rates(self):
		rows = {str(rate): SimpleNamespace(rate=0) for rate in (20, 13, 10, 0)}
		taxes = [tax(str(rate)) for rate in (20, 13, 10, 0)]
		account_rates = {f"VAT-{rate}": rate for rate in (20, 13, 10, 0)}
		self.assertEqual(_applicable_item_taxes(taxes, rows, account_rates), (tax("0"),))

	def test_configured_nonzero_account_still_preserves_single_explicit_zero_override(self):
		self.assertEqual(_applicable_item_taxes([tax("20")], self.rows, {"VAT-20": 20}), (tax("20"),))

	def test_sales_only_template_on_zero_tax_purchase_is_reported(self):
		row = frappe._dict(base_net_amount=100, item_tax_template="AT USt 20%", item_tax_rate='{"Output VAT": 20, "Input VAT": 0}')
		rows = {"20": SimpleNamespace(account_head="Input VAT")}
		self.assertEqual(_unmatched_item_tax_accounts(row, [tax("20")], rows), ("Output VAT",))

	def test_actual_tax_and_explicit_zero_template_are_not_reported_as_wrong_template(self):
		rows = {"20": SimpleNamespace(account_head="Input VAT")}
		for rates, taxes in (
			('{"Output VAT": 20, "Input VAT": 20}', [tax("20", 20, 20)]),
			('{"Input VAT": 0}', [tax("20")]),
			('{"Input VAT": 20}', [tax("20")]),
			('{"Input VAT": "N/A", "Output VAT": 20}', [tax("20")]),
			('{"Input VAT": 0, "Output VAT": "N/A"}', [tax("20")]),
		):
			with self.subTest(rates=rates):
				row = frappe._dict(base_net_amount=100, item_tax_template="Tax Template", item_tax_rate=rates)
				self.assertEqual(_unmatched_item_tax_accounts(row, taxes, rows), ())
