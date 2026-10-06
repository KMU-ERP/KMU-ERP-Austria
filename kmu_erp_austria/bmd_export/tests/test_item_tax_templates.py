from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.setup import tax_templates


class TemplateDocument:
	def __init__(self, data):
		self.name = f"{data['title']} - TEST"
		self.disabled = data.get("disabled", 0)
		self.taxes = [frappe._dict(row) for row in data.get("taxes", [])]
		self.flags = SimpleNamespace()
		self.insert = Mock()
		self.save = Mock()

	def get(self, fieldname):
		return getattr(self, fieldname, None)

	def append(self, fieldname, row):
		getattr(self, fieldname).append(frappe._dict(row))


class TestSharedItemTaxTemplates(unittest.TestCase):
	def setUp(self):
		self.company = "Test Company"
		self.frappe = self.enterContext(patch.object(tax_templates, "frappe"))
		self.account = self.enterContext(patch.object(tax_templates, "_get_account"))
		self.account.side_effect = lambda company, number: f"{number} - TEST"
		self.frappe.db.exists.return_value = None
		self.frappe.get_doc.side_effect = TemplateDocument
		self.tpl = tax_templates.AT_ITEM_TAX_TEMPLATES[0]

	def existing(self, rows, *, disabled=0):
		doc = TemplateDocument({"title": self.tpl["title"], "taxes": rows, "disabled": disabled})
		self.frappe.db.exists.return_value = doc.name
		self.frappe.get_doc.side_effect = None
		self.frappe.get_doc.return_value = doc
		return doc

	def test_all_known_templates_create_matching_sales_and_purchase_rates(self):
		for tpl in (*tax_templates.AT_ITEM_TAX_TEMPLATES, *tax_templates.DE_ITEM_TAX_TEMPLATES):
			with self.subTest(title=tpl["title"]):
				name = tax_templates._create_item_tax_template(self.company, tpl)
				payload = self.frappe.get_doc.call_args.args[0]
				self.assertEqual(name, f"{tpl['title']} - TEST")
				self.assertEqual(payload["company"], self.company)
				self.assertEqual(
					{row["tax_type"]: row["tax_rate"] for row in payload["taxes"]},
					{f"{tpl['account_number']} - TEST": tpl["rate"], f"{tpl['input_account_number']} - TEST": tpl["rate"]},
				)

	def test_existing_output_template_is_extended_once_preserving_disabled_rates(self):
		doc = self.existing([
			{"tax_type": "35020 - TEST", "tax_rate": 20},
			{"tax_type": "35013 - TEST", "tax_rate": 0},
			{"tax_type": "35010 - TEST", "tax_rate": 0},
		])
		original_rows = [dict(row) for row in doc.taxes]

		self.assertEqual(tax_templates._create_item_tax_template(self.company, self.tpl), doc.name)
		self.assertIsNone(tax_templates._create_item_tax_template(self.company, self.tpl))

		self.assertEqual([dict(row) for row in doc.taxes[:3]], original_rows)
		self.assertEqual(doc.taxes[-1].tax_type, "25020 - TEST")
		self.assertEqual(doc.taxes[-1].tax_rate, 20)
		doc.save.assert_called_once_with()
		doc.insert.assert_not_called()

	def test_erpnext_uses_twenty_percent_for_purchase_with_shared_template(self):
		from erpnext.controllers.taxes_and_totals import calculate_taxes_and_totals

		doc = self.existing([
			{"tax_type": "35020 - TEST", "tax_rate": 20},
			{"tax_type": "35013 - TEST", "tax_rate": 0},
		])
		tax_templates._create_item_tax_template(self.company, self.tpl)
		item_tax_map = {row.tax_type: row.tax_rate for row in doc.taxes}
		calculator = object.__new__(calculate_taxes_and_totals)
		calculator.doc = SimpleNamespace(precision=lambda *args: 6)

		self.assertEqual(calculator._get_tax_rate(
			frappe._dict(account_head="25020 - TEST", rate=0), item_tax_map,
		), 20)
		self.assertEqual(calculator._get_tax_rate(
			frappe._dict(account_head="35020 - TEST", rate=0), item_tax_map,
		), 20)
		self.assertEqual(calculator._get_tax_rate(
			frappe._dict(account_head="25013 - TEST", rate=0), item_tax_map,
		), 0)

	def test_explicit_purchase_rate_is_preserved_including_zero(self):
		for rate in (0, 10, 20):
			with self.subTest(rate=rate):
				doc = self.existing([
					{"tax_type": "35020 - TEST", "tax_rate": 20},
					{"tax_type": "25020 - TEST", "tax_rate": rate},
				])
				self.assertIsNone(tax_templates._create_item_tax_template(self.company, self.tpl))
				self.assertEqual(doc.taxes[-1].tax_rate, rate)
				doc.save.assert_not_called()

	def test_custom_output_rate_is_preserved(self):
		doc = self.existing([{"tax_type": "35020 - TEST", "tax_rate": 0}])

		self.assertIsNone(tax_templates._create_item_tax_template(self.company, self.tpl))

		self.assertEqual(len(doc.taxes), 1)
		doc.save.assert_not_called()

	def test_other_active_custom_tax_prevents_augmentation(self):
		doc = self.existing([
			{"tax_type": "35020 - TEST", "tax_rate": 20},
			{"tax_type": "Custom VAT - TEST", "tax_rate": -20},
		])

		self.assertIsNone(tax_templates._create_item_tax_template(self.company, self.tpl))

		self.assertEqual(len(doc.taxes), 2)
		doc.save.assert_not_called()

	def test_disabled_or_not_applicable_template_is_preserved(self):
		for disabled, not_applicable in ((1, 0), (0, 1)):
			with self.subTest(disabled=disabled, not_applicable=not_applicable):
				doc = self.existing([
					{"tax_type": "35020 - TEST", "tax_rate": 20, "not_applicable": not_applicable},
				], disabled=disabled)
				self.assertIsNone(tax_templates._create_item_tax_template(self.company, self.tpl))
				doc.save.assert_not_called()

	def test_missing_company_tax_account_does_not_create_incomplete_template(self):
		for missing_number in ("35020", "25020"):
			with self.subTest(missing_number=missing_number):
				self.account.side_effect = lambda company, number: None if number == missing_number else f"{number} - TEST"
				self.frappe.get_doc.reset_mock()
				self.assertIsNone(tax_templates._create_item_tax_template(self.company, self.tpl))
				self.frappe.get_doc.assert_not_called()

	def test_public_ensure_limits_changes_to_known_item_templates(self):
		with patch.object(tax_templates, "_create_item_tax_template", side_effect=["AT USt 20% - TEST", None, None, None, None, None, None]) as create:
			self.assertEqual(tax_templates.ensure_item_tax_templates(self.company), ["AT USt 20% - TEST"])

		self.assertEqual([call.args for call in create.call_args_list], [
			(self.company, tpl) for tpl in (*tax_templates.AT_ITEM_TAX_TEMPLATES, *tax_templates.DE_ITEM_TAX_TEMPLATES)
		])
