"""Scope and native validation coverage for the legacy 3310 default patch."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.patches.v0_1 import set_stock_received_but_not_billed_account as clearing_patch


class TestStockReceivedDefaultPatch(unittest.TestCase):
	def setUp(self):
		self.api = self.enterContext(patch.object(clearing_patch, "frappe"))
		self.enterContext(patch.object(clearing_patch.click, "echo"))
		self.company = SimpleNamespace(
			name="Example AT",
			country="Austria",
			chart_of_accounts=clearing_patch.KMU_CHART_OF_ACCOUNTS,
			create_chart_of_accounts_based_on="Standard Template",
			existing_company=None,
			default_currency="USD",
			stock_received_but_not_billed=None,
			save=Mock(),
		)
		self.account = frappe._dict(
			name="3310 - Individuelle Bezeichnung - EA",
			company=self.company.name,
			account_type="Stock Received But Not Billed",
			root_type="Liability",
			report_type="Balance Sheet",
			is_group=0,
			disabled=0,
			account_currency="USD",
		)
		self.api.get_all.return_value = [self.company.name]
		self.api.get_doc.side_effect = self.get_doc
		self.api.db.get_value.side_effect = self.get_value
		self.inherited_chart = clearing_patch.KMU_CHART_OF_ACCOUNTS
		self.parent = "Individually numbered parent - EA"
		self.created = []
		self.parent_queries = []
		self.chart_path = (
			Path(self.enterContext(tempfile.TemporaryDirectory(prefix="kmu-3310-patch-"))) / "chart.json"
		)
		self.write_chart(
			{
				"Liabilities from spreadsheet": {
					"is_group": 1,
					"root_type": "Liability",
					"account_currency": "EUR",
					"Clearing label from spreadsheet": {
						"account_number": "3310",
						"account_type": "Stock Received But Not Billed",
						"is_group": 0,
					},
				},
			}
		)
		self.api.get_app_path.return_value = str(self.chart_path)

	def tearDown(self):
		self.api.db.commit.assert_not_called()
		self.api.db.set_value.assert_not_called()

	def write_chart(self, tree):
		self.chart_path.write_text(json.dumps({"tree": tree}), encoding="utf-8")

	def get_value(self, doctype, filters, field="name", **kwargs):
		if doctype == "Company":
			self.assertEqual(filters, self.company.existing_company)
			self.assertEqual(field, "chart_of_accounts")
			return self.inherited_chart
		self.assertEqual(doctype, "Account")
		self.assertEqual(filters["company"], self.company.name)
		if filters.get("account_number") == "3310":
			return self.account
		self.parent_queries.append(dict(filters))
		return self.parent

	def get_doc(self, doctype_or_values, name=None):
		if isinstance(doctype_or_values, str):
			self.assertEqual((doctype_or_values, name), ("Company", self.company.name))
			return self.company
		values = dict(doctype_or_values)
		self.created.append(values)
		doc = SimpleNamespace(
			**values,
			name="3310 - Native new account - EA",
			disabled=0,
			root_type="Liability",
			report_type="Balance Sheet",
		)
		doc.insert = Mock(return_value=doc)
		self.insert = doc.insert
		return doc

	def test_existing_numbered_account_with_custom_label_is_assigned_by_native_company_save(self):
		clearing_patch.execute()
		self.assertEqual(self.company.stock_received_but_not_billed, self.account.name)
		self.company.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(
			self.api.db.get_value.call_args.args[1], {"account_number": "3310", "company": self.company.name}
		)
		self.assertFalse(self.created)

	def test_rerun_preserves_existing_default_without_saving_again(self):
		clearing_patch.execute()
		clearing_patch.execute()
		self.company.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(self.api.db.get_value.call_count, 1)

	def test_custom_existing_default_is_preserved_without_adding_an_unused_3310(self):
		self.company.stock_received_but_not_billed = "Custom clearing account"
		self.account = None
		clearing_patch.execute()
		self.company.save.assert_not_called()
		self.api.db.get_value.assert_not_called()
		self.assertFalse(self.created)

	def test_foreign_countries_and_other_charts_are_untouched(self):
		for country, chart in (
			("Germany", clearing_patch.KMU_CHART_OF_ACCOUNTS),
			("Austria", "Standard"),
			("Austria", "Other Austrian Chart"),
			("Switzerland", "Standard"),
		):
			with self.subTest(country=country, chart=chart):
				self.company.country, self.company.chart_of_accounts = country, chart
				clearing_patch.execute()
		self.api.db.get_value.assert_not_called()
		self.company.save.assert_not_called()
		self.assertFalse(self.created)

	def test_austrian_alias_and_inherited_app_chart_use_numbered_account(self):
		self.company.country = "Österreich"
		self.company.chart_of_accounts = None
		self.company.create_chart_of_accounts_based_on = "Existing Company"
		self.company.existing_company = "Parent AT"
		clearing_patch.execute()
		self.assertEqual(self.company.stock_received_but_not_billed, self.account.name)
		self.company.save.assert_called_once_with(ignore_permissions=True)

	def test_inherited_foreign_chart_and_missing_source_company_are_untouched(self):
		self.company.create_chart_of_accounts_based_on = "Existing Company"
		self.company.existing_company = "Parent AT"
		self.inherited_chart = "Other chart"
		clearing_patch.execute()
		self.company.existing_company = None
		clearing_patch.execute()
		self.company.save.assert_not_called()
		self.assertFalse(self.created)
		self.assertEqual(self.api.db.get_value.call_count, 1)

	def test_unsuitable_existing_account_is_preserved_and_not_assigned(self):
		original = self.account.copy()
		for changes in (
			{"company": "Other company"},
			{"is_group": 1},
			{"disabled": 1},
			{"account_type": "Payable"},
			{"root_type": "Asset"},
			{"report_type": "Profit and Loss"},
			{"account_currency": "EUR"},
		):
			with self.subTest(changes=changes):
				self.account = frappe._dict({**original, **changes})
				clearing_patch.execute()
		self.company.save.assert_not_called()
		self.assertIsNone(self.company.stock_received_but_not_billed)
		self.assertFalse(self.created)

	def test_missing_account_uses_chart_label_resolved_parent_and_company_currency(self):
		self.account = None
		clearing_patch.execute()
		self.assertEqual(
			self.created,
			[
				{
					"doctype": "Account",
					"account_name": "Clearing label from spreadsheet",
					"account_number": "3310",
					"company": self.company.name,
					"account_currency": "USD",
					"parent_account": self.parent,
					"account_type": "Stock Received But Not Billed",
					"is_group": 0,
				}
			],
		)
		self.assertEqual(
			self.parent_queries,
			[
				{
					"company": self.company.name,
					"is_group": 1,
					"disabled": 0,
					"root_type": "Liability",
					"account_name": "Liabilities from spreadsheet",
				}
			],
		)
		self.insert.assert_called_once_with(ignore_permissions=True)
		self.company.save.assert_called_once_with(ignore_permissions=True)

	def test_numbered_nested_chart_parent_is_resolved_by_number(self):
		self.account = None
		self.write_chart(
			{
				"Liabilities": {
					"is_group": 1,
					"root_type": "Liability",
					"Subgroup": {
						"is_group": 1,
						"account_number": "330",
						"Clearing": {
							"account_number": "3310",
							"account_type": "Stock Received But Not Billed",
							"is_group": 0,
						},
					},
				}
			}
		)
		clearing_patch.execute()
		self.assertEqual(self.parent_queries[0]["account_number"], "330")
		self.assertNotIn("account_name", self.parent_queries[0])
		self.assertEqual(self.created[0]["parent_account"], self.parent)

	def test_missing_or_malformed_chart_definition_and_unresolved_parent_do_not_create_account(self):
		self.account = None
		for tree in (
			{},
			{
				"Invalid root clearing": {
					"account_number": "3310",
					"account_type": "Stock Received But Not Billed",
				}
			},
			{
				"Liabilities": {
					"is_group": 1,
					"Clearing": {"account_number": "3310", "account_type": "Payable"},
				}
			},
		):
			with self.subTest(tree=tree):
				self.write_chart(tree)
				clearing_patch.execute()
		self.assertFalse(self.created)
		self.company.save.assert_not_called()
		self.parent = None
		self.write_chart(
			{
				"Liabilities": {
					"is_group": 1,
					"Clearing": {
						"account_number": "3310",
						"account_type": "Stock Received But Not Billed",
						"is_group": 0,
					},
				}
			}
		)
		clearing_patch.execute()
		self.assertFalse(self.created)
		self.company.save.assert_not_called()

	def test_native_company_validation_failure_propagates_without_direct_database_update(self):
		self.company.save.side_effect = frappe.ValidationError("Company validation failed")
		with self.assertRaises(frappe.ValidationError):
			clearing_patch.execute()

	def test_native_account_validation_failure_propagates_before_company_default_is_set(self):
		self.account = None
		original_get_doc = self.api.get_doc.side_effect

		def rejecting_account(doctype_or_values, name=None):
			doc = original_get_doc(doctype_or_values, name)
			if isinstance(doctype_or_values, dict):
				doc.insert.side_effect = frappe.ValidationError("Account validation failed")
			return doc

		self.api.get_doc.side_effect = rejecting_account
		with self.assertRaises(frappe.ValidationError):
			clearing_patch.execute()
		self.assertIsNone(self.company.stock_received_but_not_billed)
		self.company.save.assert_not_called()

	def test_real_app_chart_defines_3310_under_a_liability_parent(self):
		path = Path(__file__).resolve().parents[1] / "data" / "at_standard_kontenplan.json"
		definition = clearing_patch._find_account(json.loads(path.read_text(encoding="utf-8"))["tree"])
		self.assertIsNotNone(definition)
		self.assertEqual(definition[1]["root_type"], "Liability")
		self.assertEqual(definition[3]["account_type"], "Stock Received But Not Billed")
