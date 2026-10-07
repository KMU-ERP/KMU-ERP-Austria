from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from kmu_erp_austria.bmd_export.services.models import NormalizedTax
from kmu_erp_austria.bmd_export.services.normalization import (
	_applicable_item_taxes,
	_bmd_stock_account,
	load_invoice,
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


class TestStockItemBMDAccount(unittest.TestCase):
	def setUp(self):
		self.row = frappe._dict(item_code="Ring clamps", expense_account="3310 - C", is_fixed_asset=0)
		self.item = frappe._dict(
			name="Ring clamps", is_stock_item=1, is_fixed_asset=0,
			item_defaults=[frappe._dict(company="Company", expense_account="5000 - C")],
			has_permission=lambda permission: True,
		)
		self.expense = frappe._dict(
			name="5000 - C", company="Company", is_group=0, disabled=0,
			root_type="Expense", report_type="Profit and Loss", account_type="Cost of Goods Sold",
			has_permission=lambda permission: True,
		)
		self.source_type = self.enterContext(patch(
			"kmu_erp_austria.bmd_export.services.normalization.frappe.get_cached_value",
			return_value="Stock Received But Not Billed",
		))
		self.documents = self.enterContext(patch(
			"kmu_erp_austria.bmd_export.services.normalization.frappe.get_cached_doc",
			side_effect=lambda doctype, name: self.item if doctype == "Item" else self.expense,
		))
		self.enterContext(patch(
			"kmu_erp_austria.bmd_export.services.normalization._", side_effect=lambda text: text,
		))

	def resolve(self, **kwargs):
		return _bmd_stock_account(self.row, "Company", self.row.expense_account, **kwargs)

	def test_saved_item_expense_overrides_only_bmd_source(self):
		for source_type in ("Stock", "Stock Received But Not Billed"):
			with self.subTest(source_type=source_type):
				self.source_type.return_value = source_type
				self.assertEqual(self.resolve(), {
					"bmd_source_account": "5000 - C", "bmd_source_account_origin": "Item Default",
				})
		self.assertEqual(self.row.expense_account, "3310 - C")
		self.assertEqual(self.item.item_defaults[0].expense_account, "5000 - C")

	def test_posted_expense_account_is_never_replaced(self):
		for account_type in ("", "Expense Account", "Cost of Goods Sold"):
			with self.subTest(account_type=account_type):
				self.source_type.return_value = account_type
				self.assertEqual(self.resolve(), {})
		self.documents.assert_not_called()

	def test_company_clearing_account_with_unset_account_type_is_supported(self):
		self.source_type.side_effect = lambda doctype, name, fieldname: "3310 - C" if doctype == "Company" else ""
		self.assertEqual(self.resolve()["bmd_source_account"], "5000 - C")

	def test_nonstock_and_fixed_asset_master_are_unaffected(self):
		for stock, fixed in ((0, 0), (1, 1)):
			with self.subTest(stock=stock, fixed=fixed):
				self.item.is_stock_item, self.item.is_fixed_asset = stock, fixed
				self.assertEqual(self.resolve(), {})

	def test_fixed_asset_invoice_snapshot_is_unaffected(self):
		self.row.is_fixed_asset = 1
		self.assertEqual(self.resolve(), {})
		self.documents.assert_not_called()

	def test_rows_without_an_item_are_unaffected(self):
		self.row.item_code = None
		self.assertEqual(self.resolve(), {})
		self.documents.assert_not_called()

	def test_missing_or_blank_company_item_default_is_actionable(self):
		for defaults in (
			[],
			[frappe._dict(company="Company", expense_account=None)],
			[frappe._dict(company="Other Company", expense_account="5000 - Other")],
		):
			with self.subTest(defaults=defaults):
				self.item.item_defaults = defaults
				result = self.resolve()
				self.assertEqual(result["bmd_source_account_error_code"], "STOCK_ITEM_ACCOUNT_REQUIRED")
				self.assertIn("Set and save", result["bmd_source_account_error"])
				self.assertNotIn("bmd_source_account", result)

	def test_other_company_defaults_are_ignored(self):
		self.item.item_defaults.insert(0, frappe._dict(company="Other Company", expense_account="6000 - Other"))
		self.assertEqual(self.resolve()["bmd_source_account"], "5000 - C")

	def test_duplicate_company_defaults_require_resolution(self):
		self.item.item_defaults.append(frappe._dict(company="Company", expense_account="5300 - C"))
		self.assertEqual(self.resolve()["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT")

	def test_invalid_saved_accounts_are_rejected(self):
		for fieldname, value in (
			("company", "Other Company"), ("is_group", 1), ("disabled", 1),
			("root_type", "Asset"), ("report_type", "Balance Sheet"),
			*( ("account_type", account_type) for account_type in (
				"Tax", "Stock", "Stock Adjustment", "Stock Received But Not Billed",
				"Expenses Included In Valuation", "Expenses Included In Asset Valuation",
			)),
		):
			with self.subTest(fieldname=fieldname, value=value):
				original = self.expense[fieldname]
				self.expense[fieldname] = value
				result = self.resolve()
				self.assertEqual(result["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT")
				self.assertEqual(result["bmd_source_account"], "5000 - C")
				self.expense[fieldname] = original

	def test_deleted_saved_account_is_actionable(self):
		def documents(doctype, name):
			if doctype == "Item":
				return self.item
			raise frappe.DoesNotExistError
		self.documents.side_effect = documents
		self.assertEqual(self.resolve()["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT")

	def test_unreadable_item_or_saved_account_is_rejected(self):
		for document in (self.item, self.expense):
			with self.subTest(document=document.name):
				document.has_permission = lambda permission: False
				self.assertEqual(self.resolve()["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT")
				document.has_permission = lambda permission: True

	def test_internal_loading_skips_permissions_but_not_account_validation(self):
		self.item.has_permission = self.expense.has_permission = lambda permission: False
		self.assertEqual(self.resolve(check_permissions=False)["bmd_source_account"], "5000 - C")
		self.expense.company = "Other Company"
		self.assertEqual(self.resolve(check_permissions=False)["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT")

	def test_load_purchase_preserves_posted_account_and_resolves_export_account(self):
		self.row.update(
			name="ROW-1", idx=1, net_amount=59.8, base_net_amount=59.8,
			cost_center=None, project=None, description="Ring clamps", item_group="Materials",
		)
		doc = frappe._dict(
			name="PI-1", docstatus=1, company="Company", supplier="Supplier", supplier_name="Supplier",
			items=[self.row], conversion_rate=1, taxes=[], item_wise_tax_details=[],
			posting_date="2026-10-07", bill_date="2026-10-07", credit_to="3300 - C",
			currency="EUR", base_net_total=59.8, base_grand_total=59.8, grand_total=59.8,
			is_return=0, return_against=None, modified="2026-10-07", remarks="Invoice",
			has_permission=lambda permission: True,
		)
		doc = SimpleNamespace(**doc)
		doc.get = lambda fieldname: getattr(doc, fieldname, None)
		with patch("kmu_erp_austria.bmd_export.services.normalization.frappe.get_doc", return_value=doc), patch(
			"kmu_erp_austria.bmd_export.services.normalization.frappe.get_all", return_value=[],
		):
			result = load_invoice("Purchase Invoice", "PI-1")
		self.assertEqual(result.items[0].account, "3310 - C")
		self.assertEqual(result.items[0].mapping_account, "5000 - C")
		self.assertEqual(result.items[0].base_net_amount, Decimal("59.8"))
