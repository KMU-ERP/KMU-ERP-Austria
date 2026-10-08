"""Regression coverage for the adopted Austrian Excel chart and native import."""

import json
import unittest
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from erpnext.accounts.doctype.account.chart_of_accounts import chart_of_accounts

CHART_PATH = Path(__file__).resolve().parents[1] / "data" / "at_standard_kontenplan.json"


def account_rows(tree, parent=None):
	for name, node in tree.items():
		if isinstance(node, dict):
			yield name, node, parent
			yield from account_rows(node, name)


class TestExcelAccountPlan(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.chart = json.loads(CHART_PATH.read_bytes())
		cls.rows = list(account_rows(cls.chart["tree"]))
		cls.numbered = {
			node["account_number"]: (name, node, parent)
			for name, node, parent in cls.rows
			if node.get("account_number")
		}

	def test_account_numbers_are_unique_and_excel_exceptions_are_preserved(self):
		numbers = [node["account_number"] for _, node, _ in self.rows if node.get("account_number")]
		self.assertEqual(len(numbers), 1119)
		self.assertEqual(len(numbers), len(set(numbers)))
		self.assertNotIn("3087", self.numbered)
		name, account, parent = self.numbered["3310"]
		self.assertEqual(name, "Verbindlichkeiten, nicht fakturierte Leistungen")
		self.assertEqual(account["account_type"], "Stock Received But Not Billed")
		self.assertEqual(account["root_type"], "Liability")
		self.assertTrue(parent.startswith("3 - "))
		self.assertEqual(self.numbered["0100"][1]["account_number"], "0100")

	def test_only_root_groups_are_unnumbered_and_all_text_is_trimmed(self):
		self.assertEqual(self.chart["country_code"], "at")
		unnumbered = [
			(name, node, parent) for name, node, parent in self.rows if not node.get("account_number")
		]
		self.assertEqual(len(unnumbered), 12)
		for name, node, parent in unnumbered:
			self.assertIsNone(parent, name)
			self.assertEqual(node["is_group"], 1, name)
		self.assertNotIn("VAT", {name for name, _, _ in self.rows})

		def check_strings(value):
			if isinstance(value, dict):
				for key, child in value.items():
					self.assertEqual(key, key.strip())
					check_strings(child)
			elif isinstance(value, str):
				self.assertEqual(value, value.strip())

		check_strings(self.chart)

	def test_class_eight_has_separate_income_expense_and_equity_roots(self):
		class_eight = [
			(name, node, parent)
			for name, node, parent in self.rows
			if str(node.get("account_number", "")).startswith("8")
		]
		self.assertEqual(
			Counter(node["root_type"] for _, node, _ in class_eight),
			{"Income": 52, "Expense": 39, "Equity": 9},
		)
		for name, node, parent in class_eight:
			root = self.chart["tree"][parent]
			self.assertEqual(root["root_type"], node["root_type"], name)
			self.assertTrue(parent.startswith("8 - "))

	def test_tax_accounts_have_no_fixed_rate_and_corrected_types_are_retained(self):
		tax_accounts = [node for _, node, _ in self.rows if node.get("account_type") == "Tax"]
		self.assertEqual(len(tax_accounts), 48)
		for node in tax_accounts:
			self.assertEqual(node["tax_rate"], 0)
		self.assertEqual(self.numbered["2500"][1]["root_type"], "Asset")
		self.assertEqual(self.numbered["3500"][1]["root_type"], "Liability")
		self.assertEqual(self.numbered["2850"][1]["account_type"], "Bank")
		for number in ("2080", "2090", "2140", "2190", "2240", "2280", "2490", "2612", "2690"):
			self.assertEqual(self.numbered[number][1]["account_type"], "Current Asset")

	def test_native_create_charts_inherits_root_and_report_types_for_every_account(self):
		inserted = {}

		class NativeAccount:
			def __init__(self, values):
				self.values = values
				self.flags = SimpleNamespace()
				self.name = " - ".join(
					part for part in (values["account_number"], values["account_name"], "TEST") if part
				)

			def insert(self):
				inserted[self.name] = self.values

		with (
			patch.object(chart_of_accounts, "frappe") as frappe_mock,
			patch.object(chart_of_accounts, "rebuild_tree") as rebuild,
		):
			frappe_mock.local.flags = SimpleNamespace(allow_unverified_charts=False)
			frappe_mock.get_doc.side_effect = NativeAccount
			chart_of_accounts.create_charts("Excel Chart Test", custom_chart=self.chart["tree"])
			rebuild.assert_called_once_with("Account")
			self.assertFalse(frappe_mock.local.flags.ignore_update_nsm)
		self.assertEqual(len(inserted), 1131)
		by_number = {row["account_number"]: row for row in inserted.values() if row["account_number"]}
		self.assertEqual(set(by_number), set(self.numbered))
		for row in inserted.values():
			self.assertEqual(row["company"], "Excel Chart Test")
			self.assertEqual(row["account_currency"], "EUR")
			self.assertEqual(
				row["report_type"],
				"Profit and Loss" if row["root_type"] in ("Income", "Expense") else "Balance Sheet",
			)
			if row["parent_account"]:
				parent = inserted[row["parent_account"]]
				self.assertEqual(parent["is_group"], 1)
				self.assertEqual(row["root_type"], parent["root_type"])
				self.assertEqual(row["is_group"], 0)
			else:
				self.assertEqual(row["is_group"], 1)
		for number, (_, source, _) in self.numbered.items():
			self.assertEqual(by_number[number]["account_type"], source.get("account_type"))
			self.assertEqual(by_number[number]["root_type"], source["root_type"])
			self.assertEqual(by_number[number]["tax_rate"], source.get("tax_rate"))


if __name__ == "__main__":
	unittest.main()
