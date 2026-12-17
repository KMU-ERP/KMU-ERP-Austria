# ruff: noqa: RUF001
# En dashes are intentional in the German tax template names.

from __future__ import annotations

import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export.services.models import NormalizedTax
from kmu_erp_austria.bmd_export.services.normalization import (
	_applicable_item_taxes,
	_bmd_stock_account,
	_unmatched_item_tax_accounts,
	load_invoice,
)


def tax(row, rate=0, amount=0):
	return NormalizedTax(row, f"VAT-{row}", Decimal(str(rate)), Decimal(str(amount)), Decimal("100"))


class TestApplicableItemTaxes(unittest.TestCase):
	def setUp(self):
		self.rows = {str(rate): SimpleNamespace(rate=rate) for rate in (0, 10, 13, 20)}

	def test_mixed_rate_invoice_keeps_only_each_items_actual_tax(self):
		for rate, amount in ((20, 80), (10, 76)):
			with self.subTest(rate=rate):
				taxes = [
					tax(str(r), rate if r == rate else 0, amount if r == rate else 0) for r in (20, 13, 10, 0)
				]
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
		self.assertEqual(
			_applicable_item_taxes([tax("0", amount=5), tax("13")], self.rows), (tax("0", amount=5),)
		)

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
		row = frappe._dict(
			base_net_amount=100,
			item_tax_template="AT USt 20%",
			item_tax_rate='{"Output VAT": 20, "Input VAT": 0}',
		)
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

	def test_shared_item_matrix_keeps_intentional_native_eu_zero_tax(self):
		for account in ("EU Goods Zero", "EU Services Zero"):
			with self.subTest(account=account):
				row = frappe._dict(
					base_net_amount=100,
					item_tax_template="Austria 10% / Germany 7%",
					item_tax_rate=json.dumps({"Output VAT": 10, "Input VAT": 10, "OSS VAT": 7, account: 0}),
				)
				rows = {"0": SimpleNamespace(account_head=account, rate=0)}
				self.assertEqual(_unmatched_item_tax_accounts(row, [tax("0")], rows, {account}), ())

	def test_zero_account_requires_its_saved_zero_rate(self):
		for rate in (None, "", "invalid"):
			with self.subTest(rate=rate):
				row = frappe._dict(
					base_net_amount=100,
					item_tax_template="Shared template",
					item_tax_rate=json.dumps({"Output VAT": 10, "EU Zero": rate}),
				)
				rows = {"0": SimpleNamespace(account_head="EU Zero", rate=0)}
				self.assertEqual(
					_unmatched_item_tax_accounts(row, [tax("0")], rows, {"EU Zero"}),
					("Output VAT",),
				)

	def test_zero_account_from_another_invoice_cannot_hide_wrong_direction(self):
		row = frappe._dict(
			base_net_amount=100,
			item_tax_template="Sales only",
			item_tax_rate='{"Output VAT": 20, "Input VAT": 0, "EU Zero": 0}',
		)
		rows = {"0": SimpleNamespace(account_head="Input VAT", rate=0)}
		self.assertEqual(
			_unmatched_item_tax_accounts(row, [tax("0")], rows, {"EU Zero"}),
			("Output VAT",),
		)

	def test_only_native_not_applicable_marker_bypasses_mismatch(self):
		for invalid_rate in ("not applicable", "invalid", "n/a", ""):
			with self.subTest(invalid_rate=invalid_rate):
				row = frappe._dict(
					base_net_amount=100,
					item_tax_template="Sales only",
					item_tax_rate=json.dumps({"Output VAT": 20, "Input VAT": invalid_rate}),
				)
				rows = {"0": SimpleNamespace(account_head="Input VAT", rate=0)}
				self.assertEqual(_unmatched_item_tax_accounts(row, [tax("0")], rows), ("Output VAT",))

	def test_saved_zero_override_on_nonzero_header_keeps_other_country_rates(self):
		row = frappe._dict(
			base_net_amount=100,
			item_tax_template="AT zero / DE reduced",
			item_tax_rate='{"Output VAT": 0, "OSS VAT": 7}',
		)
		rows = {"0": SimpleNamespace(account_head="Output VAT", rate=20)}
		self.assertEqual(_unmatched_item_tax_accounts(row, [tax("0")], rows), ())


class TestNativeTaxSnapshotsForBMD(unittest.TestCase):
	def invoice_document(self, tax_type, header, item_templates):
		from kmu_erp_austria.bmd_export.tests.test_item_tax_templates import TestNativeMixedTaxCalculation

		doc = TestNativeMixedTaxCalculation().calculate(tax_type, header, item_templates)
		for index, row in enumerate(doc.items, start=1):
			row.update(
				name=f"ROW-{index}",
				base_net_amount=row.net_amount,
				income_account="Sales - TEST",
				expense_account="Expense - TEST",
				item_group="Group",
				description=f"Item {index}",
				item_tax_template=f"{item_templates[index - 1]} - TEST"
				if item_templates[index - 1]
				else None,
			)
		for index, row in enumerate(doc.taxes, start=1):
			row.name = f"TAX-{index}"
		doc.item_wise_tax_details = [
			frappe._dict(
				item_row=detail.item.name,
				tax_row=detail.tax.name,
				rate=detail.rate,
				amount=detail.amount,
				taxable_amount=detail.taxable_amount,
			)
			for detail in doc._item_wise_tax_details
		]
		for fieldname, value in dict(
			name="INV-TEST",
			docstatus=1,
			company="Test Company",
			currency="EUR",
			customer="Customer",
			customer_name="Customer",
			supplier="Supplier",
			supplier_name="Supplier",
			posting_date="2026-10-07",
			bill_date="2026-10-07",
			bill_no="Bill-1",
			debit_to="Receivable - TEST",
			credit_to="Payable - TEST",
			tax_category="",
			taxes_and_charges=f"{header} - TEST",
			is_return=0,
			return_against=None,
			modified="2026-10-07",
			remarks="Test Invoice",
			has_permission=lambda *args: True,
		).items():
			setattr(doc, fieldname, value)
		return doc

	def load(self, doc, account_rates=None, template_title=None):
		def cached_value(doctype, name, field):
			if doctype == "Company":
				return "EUR"
			if field == "tax_rate":
				return (account_rates or {}).get(name, 0)
			if doctype == "Account" and field == "account_number":
				return name.split(" - ")[0]
			if doctype == "Sales Taxes and Charges Template":
				return template_title
			return "Expense Account" if field == "account_type" else None

		with (
			patch("kmu_erp_austria.bmd_export.services.normalization.frappe.get_doc", return_value=doc),
			patch("kmu_erp_austria.bmd_export.services.normalization.frappe.get_all", return_value=[]),
			patch(
				"kmu_erp_austria.bmd_export.services.normalization.frappe.get_cached_value",
				side_effect=cached_value,
			),
		):
			return load_invoice(doc.doctype, doc.name)

	def booking_lines(self, normalized, *, reverse_charge=False, zero=False):
		from kmu_erp_austria.bmd_export.services.transform import build_booking_lines
		from kmu_erp_austria.bmd_export.tests.test_transform import settings

		def mapping(**criteria):
			output_component = (criteria["erp_tax_account"] or "").startswith("35")
			return SimpleNamespace(
				amount_source="Zero" if zero else "ERP Item Tax Detail",
				sign_rule="Zero"
				if zero
				else "Output-side Tax"
				if reverse_charge
				else (
					"Standard Output Tax" if normalized.transaction_type == "Sales" else "Standard Input Tax"
				),
				export_tax=output_component if reverse_charge else 1,
				tax_included_in_gross=not (reverse_charge or zero),
				bmd_tax_code="99",
				default_branch="",
				oss_target_country="",
				oss_schema="",
				oss_uid="",
			)

		resolver = SimpleNamespace(
			party=Mock(return_value="200000"),
			account=Mock(return_value="4000"),
			dimensions=Mock(return_value={}),
			tax=Mock(side_effect=mapping),
		)
		return build_booking_lines(normalized, settings(), resolver), resolver.tax.call_args_list

	def test_shared_account_mixed_rates_load_and_export_actual_item_details(self):
		for direction, account, gross_sign, tax_sign in (
			("Sales", "3500 - TEST", 1, -1),
			("Purchase", "2500 - TEST", -1, 1),
		):
			with self.subTest(direction=direction):
				doc = self.invoice_document(direction, "Österreich", [None, "Österreich 10%"])
				self.assertEqual(doc.taxes[0].rate, 20)
				normalized = self.load(doc)
				self.assertEqual(
					[item.taxes[0].rate for item in normalized.items], [Decimal(20), Decimal(10)]
				)
				self.assertEqual([item.taxes[0].account for item in normalized.items], [account, account])
				lines, lookups = self.booking_lines(normalized)
				self.assertEqual({line.values["prozent"] for line in lines}, {Decimal(20), Decimal(10)})
				self.assertEqual(sum(line.values["betrag"] for line in lines), Decimal(230 * gross_sign))
				self.assertEqual(sum(line.values["steuer"] for line in lines), Decimal(30 * tax_sign))
				self.assertEqual({call.kwargs["erp_tax_account"] for call in lookups}, {account})

	def test_reverse_charge_loads_both_components_and_exports_only_output_tax(self):
		for header, accounts in (
			("EU – Waren", ("2501 - TEST", "3501 - TEST")),
			("EU – Dienstleistungen", ("2508 - TEST", "3508 - TEST")),
		):
			with self.subTest(header=header):
				normalized = self.load(self.invoice_document("Purchase", header, [None]))
				self.assertEqual([tax.account for tax in normalized.items[0].taxes], list(accounts))
				self.assertEqual([tax.rate for tax in normalized.items[0].taxes], [Decimal(20), Decimal(20)])
				self.assertEqual(
					[tax.amount for tax in normalized.items[0].taxes], [Decimal(20), Decimal(-20)]
				)
				lines, lookups = self.booking_lines(normalized, reverse_charge=True)
				self.assertEqual(len(lines), 1)
				self.assertEqual(lines[0].values["betrag"], Decimal("-100.00"))
				self.assertEqual(lines[0].values["steuer"], Decimal("-20.00"))
				self.assertEqual({call.kwargs["erp_tax_account"] for call in lookups}, set(accounts))

	def test_native_eu_sales_keep_zero_account_with_or_without_shared_item_matrix(self):
		for header, account in (("EU – Waren", "3512 - TEST"), ("EU – Dienstleistungen", "3513 - TEST")):
			for profile in (None, "Österreich 10% / Deutschland 7%"):
				with self.subTest(header=header, profile=profile):
					normalized = self.load(self.invoice_document("Sales", header, [profile]))
					self.assertEqual([tax.account for tax in normalized.items[0].taxes], [account])
					self.assertEqual(normalized.items[0].unmatched_tax_accounts, ())
					lines, lookups = self.booking_lines(normalized, zero=True)
					self.assertEqual(lines[0].values["betrag"], Decimal("100.00"))
					self.assertEqual(lines[0].values["steuer"], Decimal("0.00"))
					self.assertEqual(lookups[0].kwargs["tax_category"], "")
					self.assertEqual(lookups[0].kwargs["erp_tax_account"], account)

	def test_historic_empty_eu_sales_snapshot_keeps_category_specific_fallback(self):
		for category in ("EU Waren Verkauf", "EU Dienstleistung Verkauf"):
			with self.subTest(category=category):
				doc = self.invoice_document("Sales", "EU – Waren", [None])
				doc.taxes = []
				doc.item_wise_tax_details = []
				doc.tax_category = category
				normalized = self.load(doc)
				self.assertEqual(normalized.items[0].taxes, ())
				lines, lookups = self.booking_lines(normalized, zero=True)
				self.assertEqual(lines[0].values["betrag"], Decimal("100.00"))
				self.assertEqual(lines[0].values["steuer"], Decimal("0.00"))
				self.assertEqual(lookups[0].kwargs["tax_category"], category)
				self.assertIsNone(lookups[0].kwargs["erp_tax_account"])

	def test_preserved_rates_on_disabled_legacy_accounts_keep_historic_zero_selection(self):
		doc = self.invoice_document(
			"Sales",
			"Österreich",
			[None],
		)
		doc.taxes = [
			frappe._dict(name=f"TAX-{rate}", account_head=f"350{rate:02d} - TEST", rate=0, disabled=1)
			for rate in (20, 10, 0)
		]
		doc.item_wise_tax_details = [
			frappe._dict(
				item_row="ROW-1",
				tax_row=row.name,
				rate=0,
				amount=0,
				taxable_amount=100,
			)
			for row in doc.taxes
		]
		doc.items[0].item_tax_rate = '{"35000 - TEST": 0}'
		normalized = self.load(doc, {"35020 - TEST": 20, "35010 - TEST": 10, "35000 - TEST": 0})
		self.assertEqual([tax.account for tax in normalized.items[0].taxes], ["35000 - TEST"])

	def test_shared_zero_profile_keeps_explicit_exemption_in_sales_and_purchase(self):
		for direction in ("Sales", "Purchase"):
			with self.subTest(direction=direction):
				doc = self.invoice_document(direction, "Österreich", ["Österreich 0% / Deutschland 0%"])
				normalized = self.load(doc)
				self.assertEqual(normalized.items[0].unmatched_tax_accounts, ())
				self.assertEqual([tax.rate for tax in normalized.items[0].taxes], [Decimal(0)])
				lines, _ = self.booking_lines(normalized, zero=True)
				self.assertEqual(lines[0].values["steuer"], Decimal("0.00"))

	def test_wrong_direction_template_keeps_native_nonzero_purchase_header_tax(self):
		from erpnext.stock.get_item_details import get_item_tax_map

		from kmu_erp_austria.bmd_export.tests.test_item_tax_templates import CalculationRow

		doc = self.invoice_document("Purchase", "Österreich", [None])
		with (
			patch.object(frappe, "in_test", True),
			patch.object(
				frappe,
				"get_cached_doc",
				return_value=frappe._dict(
					taxes=[CalculationRow(tax_type="3500 - TEST", tax_rate=20)],
				),
			),
			patch.object(frappe, "get_cached_value", return_value=doc.company),
		):
			doc.items[0].item_tax_rate = get_item_tax_map(
				doc={"company": doc.company, "taxes": doc.taxes}, tax_template="Sales only"
			)
		self.assertEqual(json.loads(doc.items[0].item_tax_rate), {"2500 - TEST": 20, "3500 - TEST": 20})
		doc.items[0].item_tax_template = "Sales only"
		normalized = self.load(doc)
		self.assertEqual(normalized.items[0].unmatched_tax_accounts, ())
		self.assertEqual([tax.rate for tax in normalized.items[0].taxes], [Decimal(20)])

	def test_confirmed_third_country_and_zero_components_survive_address_changes(self):
		from kmu_erp_austria.setup.tax_templates import EXPORT_GOODS, EXPORT_SERVICES, IMPORT_GOODS

		for direction, title, number in (
			("Sales", EXPORT_GOODS, "3522"),
			("Sales", EXPORT_SERVICES, "3523"),
			("Purchase", IMPORT_GOODS, "2510"),
		):
			with self.subTest(template=title):
				doc = self.invoice_document(direction, title, ["Österreich 10%"])
				doc.customer_address = doc.supplier_address = doc.shipping_address_name = "Now in EU"
				doc.kmu_third_country_vat_country = "Switzerland"
				with patch.object(frappe, "db", Mock()) as db:
					db.get_value.return_value = "Germany"
					normalized = self.load(doc)
				self.assertEqual(normalized.country, "Switzerland")
				self.assertTrue(normalized.third_country)
				self.assertEqual(normalized.items[0].unmatched_tax_accounts, ())
				self.assertEqual(
					[(t.account, t.rate, t.amount) for t in normalized.items[0].taxes],
					[(f"{number} - TEST", 0, 0)],
				)

	def test_unconfirmed_custom_zero_account_cannot_silence_a_mismatched_item_template(self):
		from kmu_erp_austria.setup.tax_templates import EXPORT_GOODS

		doc = self.invoice_document("Sales", EXPORT_GOODS, ["Österreich 10%"])
		doc.taxes_and_charges = "Custom template"
		normalized = self.load(doc)
		self.assertFalse(normalized.third_country)
		self.assertTrue(normalized.items[0].unmatched_tax_accounts)

	def test_third_country_credit_uses_original_tax_jurisdiction(self):
		doc = self.invoice_document("Sales", "Österreich", [None])
		doc.is_return, doc.return_against = 1, "ORIGINAL"
		with patch.object(frappe, "db", Mock()) as db:
			db.get_value.side_effect = lambda dt, name, field: {
				"kmu_third_country_vat_country": "Canada",
				"posting_date": "2026-10-01",
			}.get(field)
			normalized = self.load(doc)
		self.assertTrue(normalized.third_country)
		self.assertEqual(normalized.country, "Canada")

	def test_oss_country_uses_delivery_address_and_other_sales_keep_billing_address(self):
		for header, title, expected_country in (
			("Deutschland", None, "Germany"),
			("Österreich", "Deutschland", "Germany"),
			("Österreich", "OSS Deutschland", "Germany"),
			("Österreich", "DE OSS Verkauf", "Germany"),
			("Österreich", None, "Austria"),
		):
			with self.subTest(header=header, title=title):
				doc = self.invoice_document("Sales", header, [None])
				doc.customer_address, doc.shipping_address_name = "Billing", "Delivery"
				with patch.object(frappe, "db", Mock()) as db:
					db.get_value.side_effect = lambda doctype, name, field: {
						"Billing": "Austria",
						"Delivery": "Germany",
					}.get(name)
					normalized = self.load(doc, template_title=title)
				self.assertEqual(normalized.country, expected_country)

	def test_oss_without_usable_delivery_country_falls_back_to_billing(self):
		for address in (None, "Delivery without country"):
			with self.subTest(address=address):
				doc = self.invoice_document("Sales", "Deutschland", [None])
				doc.customer_address, doc.shipping_address_name = "Billing", address
				with patch.object(frappe, "db", Mock()) as db:
					db.get_value.side_effect = lambda doctype, name, field: (
						"Austria" if name == "Billing" else None
					)
					self.assertEqual(self.load(doc).country, "Austria")

	def test_readable_oss_template_title_uses_delivery_country_without_numbered_oss_account(self):
		# Exercise the title fallback independently of account 3511, as needed
		# for an existing template using a differently numbered company ledger.
		for delivery_country, expected in (("Germany", "Germany"), (None, "Austria")):
			with self.subTest(delivery_country=delivery_country):
				doc = self.invoice_document("Sales", "Österreich", [None])
				doc.taxes_and_charges = "Deutschland – OSS - TEST"
				doc.customer_address, doc.shipping_address_name = "Billing", "Delivery"
				self.assertFalse(any(row.account_head.startswith("3511 - ") for row in doc.taxes))
				with patch.object(frappe, "db", Mock()) as db:
					db.get_value.side_effect = lambda doctype, name, field: {
						"Billing": "Austria",
						"Delivery": delivery_country,
					}.get(name)
					normalized = self.load(doc, template_title="Deutschland – OSS")
				self.assertEqual(normalized.country, expected)
				self.assertEqual(normalized.items[0].taxes[0].amount, Decimal(20))

	def test_german_purchase_keeps_supplier_country(self):
		doc = self.invoice_document("Purchase", "Deutschland", [None])
		doc.supplier_address, doc.shipping_address_name = "Supplier", "Delivery"
		with patch.object(frappe, "db", Mock()) as db:
			db.get_value.side_effect = lambda doctype, name, field: {
				"Supplier": "Germany",
				"Delivery": "Austria",
			}.get(name)
			self.assertEqual(self.load(doc).country, "Germany")


class TestStockItemBMDAccount(unittest.TestCase):
	def setUp(self):
		self.row = frappe._dict(item_code="Ring clamps", expense_account="3310 - C", is_fixed_asset=0)
		self.item = frappe._dict(
			name="Ring clamps",
			is_stock_item=1,
			is_fixed_asset=0,
			item_defaults=[frappe._dict(company="Company", expense_account="5000 - C")],
			has_permission=lambda permission: True,
		)
		self.expense = frappe._dict(
			name="5000 - C",
			company="Company",
			is_group=0,
			disabled=0,
			root_type="Expense",
			report_type="Profit and Loss",
			account_type="Cost of Goods Sold",
			has_permission=lambda permission: True,
		)
		self.source_type = self.enterContext(
			patch(
				"kmu_erp_austria.bmd_export.services.normalization.frappe.get_cached_value",
				return_value="Stock Received But Not Billed",
			)
		)
		self.documents = self.enterContext(
			patch(
				"kmu_erp_austria.bmd_export.services.normalization.frappe.get_cached_doc",
				side_effect=lambda doctype, name: self.item if doctype == "Item" else self.expense,
			)
		)
		self.enterContext(
			patch(
				"kmu_erp_austria.bmd_export.services.normalization._",
				side_effect=lambda text: text,
			)
		)

	def resolve(self, **kwargs):
		return _bmd_stock_account(self.row, "Company", self.row.expense_account, **kwargs)

	def test_saved_item_expense_overrides_only_bmd_source(self):
		for source_type in ("Stock", "Stock Received But Not Billed"):
			with self.subTest(source_type=source_type):
				self.source_type.return_value = source_type
				self.assertEqual(
					self.resolve(),
					{
						"bmd_source_account": "5000 - C",
						"bmd_source_account_origin": "Item Default",
					},
				)
		self.assertEqual(self.row.expense_account, "3310 - C")
		self.assertEqual(self.item.item_defaults[0].expense_account, "5000 - C")

	def test_posted_expense_account_is_never_replaced(self):
		for account_type in ("", "Expense Account", "Cost of Goods Sold"):
			with self.subTest(account_type=account_type):
				self.source_type.return_value = account_type
				self.assertEqual(self.resolve(), {})
		self.documents.assert_not_called()

	def test_company_clearing_account_with_unset_account_type_is_supported(self):
		self.source_type.side_effect = lambda doctype, name, fieldname: (
			"3310 - C" if doctype == "Company" else ""
		)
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
		self.item.item_defaults.insert(
			0, frappe._dict(company="Other Company", expense_account="6000 - Other")
		)
		self.assertEqual(self.resolve()["bmd_source_account"], "5000 - C")

	def test_duplicate_company_defaults_require_resolution(self):
		self.item.item_defaults.append(frappe._dict(company="Company", expense_account="5300 - C"))
		self.assertEqual(self.resolve()["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT")

	def test_invalid_saved_accounts_are_rejected(self):
		for fieldname, value in (
			("company", "Other Company"),
			("is_group", 1),
			("disabled", 1),
			("root_type", "Asset"),
			("report_type", "Balance Sheet"),
			*(
				("account_type", account_type)
				for account_type in (
					"Tax",
					"Stock",
					"Stock Adjustment",
					"Stock Received But Not Billed",
					"Expenses Included In Valuation",
					"Expenses Included In Asset Valuation",
				)
			),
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
				self.assertEqual(
					self.resolve()["bmd_source_account_error_code"], "INVALID_STOCK_ITEM_ACCOUNT"
				)
				document.has_permission = lambda permission: True

	def test_internal_loading_skips_permissions_but_not_account_validation(self):
		self.item.has_permission = self.expense.has_permission = lambda permission: False
		self.assertEqual(self.resolve(check_permissions=False)["bmd_source_account"], "5000 - C")
		self.expense.company = "Other Company"
		self.assertEqual(
			self.resolve(check_permissions=False)["bmd_source_account_error_code"],
			"INVALID_STOCK_ITEM_ACCOUNT",
		)

	def test_load_purchase_preserves_posted_account_and_resolves_export_account(self):
		self.row.update(
			name="ROW-1",
			idx=1,
			net_amount=59.8,
			base_net_amount=59.8,
			cost_center=None,
			project=None,
			description="Ring clamps",
			item_group="Materials",
		)
		doc = frappe._dict(
			name="PI-1",
			custom_kmu_voucher="/private/files/supplier-voucher.pdf",
			docstatus=1,
			company="Company",
			supplier="Supplier",
			supplier_name="Supplier",
			items=[self.row],
			conversion_rate=1,
			taxes=[],
			item_wise_tax_details=[],
			posting_date="2026-10-07",
			bill_date="2026-10-07",
			credit_to="3300 - C",
			currency="EUR",
			base_net_total=59.8,
			base_grand_total=59.8,
			grand_total=59.8,
			is_return=0,
			return_against=None,
			modified="2026-10-07",
			remarks="Invoice",
			has_permission=lambda permission: True,
		)
		doc = SimpleNamespace(**doc)
		doc.get = lambda fieldname: getattr(doc, fieldname, None)
		with (
			patch("kmu_erp_austria.bmd_export.services.normalization.frappe.get_doc", return_value=doc),
			patch(
				"kmu_erp_austria.bmd_export.services.normalization.frappe.get_all",
				return_value=[],
			),
		):
			result = load_invoice("Purchase Invoice", "PI-1")
		self.assertEqual(result.custom_kmu_voucher, "/private/files/supplier-voucher.pdf")
		self.assertEqual(result.items[0].account, "3310 - C")
		self.assertEqual(result.items[0].mapping_account, "5000 - C")
		self.assertEqual(result.items[0].base_net_amount, Decimal("59.8"))
