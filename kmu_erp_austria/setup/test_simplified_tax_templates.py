# ruff: noqa: RUF001
# En dashes are intentional in the German tax template names.

"""Shared native item profiles preserve exact rate exceptions and ordinary defaults."""

import unittest
from unittest.mock import patch

import frappe

from kmu_erp_austria.bmd_export.tests import test_item_tax_templates as native_calculation
from kmu_erp_austria.setup import tax_templates


class ProfileDocument(frappe._dict):
	def __init__(self, values, records):
		super().__init__(values)
		self.taxes = [frappe._dict(row) for row in self.get("taxes", [])]
		self.name = f"{self.title} - AT"
		self._records = records

	def insert(self, *, ignore_permissions):
		return self._records.setdefault(self.name, self)


class TestExactItemRateProfiles(unittest.TestCase):
	def setUp(self):
		self.records = {}
		self.framework = self.enterContext(patch.object(tax_templates, "frappe"))
		self.framework.db.get_value.side_effect = self.get_value
		self.framework.db.exists.side_effect = lambda doctype, filters: self.get_value(
			doctype, filters, "name"
		)
		self.framework.get_doc.side_effect = self.get_doc
		self.company = "Austrian Company"

	def get_value(self, doctype, filters, field):
		if doctype == "Company":
			return "Austria" if filters == self.company else "Germany"
		if doctype == "Account":
			return f"{filters['account_number']} - AT"
		return next(
			(
				doc.get(field)
				for doc in self.records.values()
				if doc.doctype == doctype and all(doc.get(key) == value for key, value in filters.items())
			),
			None,
		)

	def get_doc(self, values, name=None):
		return self.records[name] if name else ProfileDocument(values, self.records)

	def test_normal_articles_need_no_profile_or_database_calls(self):
		self.assertIsNone(tax_templates.ensure_item_tax_profile(self.company, {"3500": 20, "2511": 19}))
		self.assertIsNone(tax_templates.ensure_item_tax_profile(self.company, {}))
		self.framework.db.get_value.assert_not_called()
		self.framework.get_doc.assert_not_called()

	def test_exact_sales_exemption_keeps_zero_and_does_not_infer_purchase_exemption(self):
		name = tax_templates.ensure_item_tax_profile(self.company, {"3500": 0, "3511": 19})
		doc = self.records[name]
		self.assertEqual([(row.tax_type, row.tax_rate) for row in doc.taxes], [("3500 - AT", 0)])
		self.assertFalse(doc.get("tax_category"))
		self.assertEqual(doc.title, "Österreich 0%")
		self.framework.db.commit.assert_not_called()

	def test_rate_order_and_numeric_representation_do_not_duplicate_a_profile(self):
		first = tax_templates.ensure_item_tax_profile(self.company, {"3500": "10.0", "3511": 7})
		second = tax_templates.ensure_item_tax_profile(self.company, {"3511": "7.00", "3500": 10})
		self.assertEqual(first, second)
		self.assertEqual(len(self.records), 1)
		self.assertEqual(self.records[first].title, "Österreich 10% / Deutschland 7%")

	def test_partial_and_symmetric_matrices_with_same_rates_stay_distinct(self):
		full = tax_templates.build_item_tax_profile(10, 19)
		full_name = tax_templates.ensure_item_tax_profile(self.company, full["account_rates"])
		partial_name = tax_templates.ensure_item_tax_profile(self.company, {"3500": 10})
		self.assertNotEqual(full_name, partial_name)
		self.assertEqual(len(self.records[partial_name].taxes), 1)
		self.assertEqual(len(self.records[full_name].taxes), len(tax_templates.AT_TAX_ACCOUNT_NUMBERS))
		self.assertEqual(tax_templates.ensure_item_tax_profile(self.company, {"3500": 10}), partial_name)

	def test_disabled_profile_is_preserved_and_not_reactivated_under_another_name(self):
		name = tax_templates.ensure_item_tax_profile(self.company, {"3500": 10})
		self.records[name].disabled = 1
		with self.assertRaisesRegex(ValueError, "disabled"):
			tax_templates.ensure_item_tax_profile(self.company, {"3500": 10})
		self.assertEqual(len(self.records), 1)
		self.assertEqual(self.records[name].disabled, 1)

	def test_missing_account_is_a_failure_instead_of_default_only_result(self):
		with patch.object(tax_templates, "_get_account", return_value=None):
			with self.assertRaisesRegex(ValueError, "3500 is missing"):
				tax_templates.ensure_item_tax_profile(self.company, {"3500": 10})
		self.assertEqual(self.records, {})

	def test_invalid_rates_and_unknown_accounts_never_create_a_partial_profile(self):
		for rates in ({"3500": -1}, {"3500": "NaN"}, {"3500": "Infinity"}, {"3500": "bad"}, {"9999": 10}):
			with self.subTest(rates=rates), self.assertRaises(ValueError):
				tax_templates.ensure_item_tax_profile(self.company, rates)
		self.assertEqual(self.records, {})

	def test_eu_sales_zero_accounts_cannot_be_overridden_by_item_rates(self):
		for number in tax_templates.EU_SALES_ACCOUNT_NUMBERS:
			with self.subTest(number=number), self.assertRaisesRegex(ValueError, "Tax-free EU"):
				tax_templates.ensure_item_tax_profile(self.company, {number: 10})
		self.assertIsNone(tax_templates.ensure_item_tax_profile(self.company, {"3512": 0, "3513": 0}))
		self.assertEqual(self.records, {})


class TestOneProfileAcrossNativeDocuments(unittest.TestCase):
	def test_shared_profile_changes_only_accounts_selected_by_each_document_template(self):
		calculator = native_calculation.TestNativeMixedTaxCalculation()
		profile = "Österreich 10% / Deutschland 7%"
		for tax_type, title, total, accounts, rate in (
			("Sales", "Österreich", 110, ("3500",), 10),
			("Sales", "Deutschland", 107, ("3511",), 7),
			("Purchase", "Österreich", 110, ("2500",), 10),
			("Purchase", "Deutschland", 107, ("2511",), 7),
			("Purchase", "EU – Waren", 100, ("2501", "3501"), 10),
			("Purchase", "EU – Dienstleistungen", 100, ("2508", "3508"), 10),
			("Purchase", "Reverse Charge", 100, ("2502", "3502"), 10),
			("Sales", "EU – Waren", 100, ("3512",), 0),
			("Sales", "EU – Dienstleistungen", 100, ("3513",), 0),
			("Sales", tax_templates.EXPORT_GOODS, 100, ("3522",), 0),
			("Sales", tax_templates.EXPORT_SERVICES, 100, ("3523",), 0),
			("Purchase", tax_templates.IMPORT_GOODS, 100, ("2510",), 0),
			("Purchase", tax_templates.IMPORT_SERVICES, 100, ("2502", "3502"), 10),
		):
			with self.subTest(tax_type=tax_type, title=title):
				doc = calculator.calculate(tax_type, title, [profile])
				self.assertEqual(doc.grand_total, total)
				self.assertEqual(
					[row.account_head for row in doc.taxes], [f"{number} - TEST" for number in accounts]
				)
				self.assertEqual([row.rate for row in doc._item_wise_tax_details], [rate] * len(accounts))

	def test_de_reduced_only_profile_keeps_austrian_default_twenty_percent(self):
		calculator = native_calculation.TestNativeMixedTaxCalculation()
		self.assertEqual(calculator.calculate("Sales", "Österreich", ["Deutschland 7%"]).grand_total, 120)
		self.assertEqual(calculator.calculate("Sales", "Deutschland", ["Deutschland 7%"]).grand_total, 107)
