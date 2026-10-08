from __future__ import annotations

import json
import logging
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.setup import tax_templates


class TemplateDocument:
	def __init__(self, data):
		self.data = data
		self.name = f"{data.get('title', data['doctype'])} - TEST"
		self.insert = Mock(side_effect=self._insert)

	def _insert(self, *, set_name=None, **kwargs):
		if set_name:
			self.name = set_name
		return self


class TestCategorySpecificTaxSetup(unittest.TestCase):
	def setUp(self):
		self.company = "Test Austrian Company"
		self.frappe = self.enterContext(patch.object(tax_templates, "frappe"))
		self.account = self.enterContext(patch.object(tax_templates, "_get_account"))
		self.account.side_effect = lambda company, number: f"{number} - TEST"
		self.frappe.db.exists.return_value = None
		self.frappe.db.get_value.return_value = None
		self.frappe.get_all.return_value = []
		self.documents = []
		def make_doc(data):
			doc = TemplateDocument(data)
			self.documents.append(doc)
			return doc
		self.frappe.get_doc.side_effect = make_doc
		self.frappe.get_cached_value.return_value = "TEST"
		self.naming = self.enterContext(patch.object(tax_templates, "append_number_if_name_exists", side_effect=lambda doctype, name: name))

	def test_every_item_template_has_only_its_business_case_accounts(self):
		for tpl in tax_templates.ITEM_TAX_TEMPLATES:
			with self.subTest(title=tpl["title"]):
				name = tax_templates._create_item_tax_template(self.company, tpl)
				payload = self.frappe.get_doc.call_args.args[0]
				self.assertEqual(name, f"{tpl['title']} - TEST")
				self.assertEqual(payload["company"], self.company)
				self.assertEqual(
					{row["tax_type"]: row["tax_rate"] for row in payload["taxes"]},
					{f"{number} - TEST": tpl["rate"] for number in tpl["account_numbers"]},
				)
				self.assertEqual(len(payload["taxes"]), len(tpl["account_numbers"]))
				self.assertGreaterEqual(tpl["rate"], 0)

	def test_readable_titles_include_comma_and_percent(self):
		titles = {tpl["title"] for tpl in tax_templates.ITEM_TAX_TEMPLATES}
		for prefix in ("AT Verkauf", "AT Einkauf", "EU Erwerb"):
			self.assertIn(f"{prefix} 4,9%", titles)
		self.assertIn("AT Verkauf befreit", titles)
		self.assertIn("DE OSS 19%", titles)
		self.assertIn("DE OSS 7%", titles)
		self.assertFalse(any("_" in title for title in titles))
		self.assertNotIn("EU Dienstleistung Einkauf 4,9%", titles)

	def test_existing_custom_or_disabled_item_templates_are_preserved(self):
		self.frappe.db.exists.return_value = "Existing customized template"
		for tpl in tax_templates.ITEM_TAX_TEMPLATES:
			self.assertIsNone(tax_templates._create_item_tax_template(self.company, tpl))
		self.frappe.get_doc.assert_not_called()
		self.account.assert_not_called()

	def test_missing_reverse_charge_account_does_not_create_partial_item_template(self):
		tpl = next(tpl for tpl in tax_templates.ITEM_TAX_TEMPLATES if tpl["title"] == "EU Erwerb 20%")
		for missing in tpl["account_numbers"]:
			with self.subTest(missing=missing):
				self.account.side_effect = lambda company, number: None if number == missing else f"{number} - TEST"
				self.assertIsNone(tax_templates._create_item_tax_template(self.company, tpl))
		self.frappe.get_doc.assert_not_called()

	def test_sales_templates_use_one_zero_row_per_shared_account(self):
		for tpl in tax_templates.AT_SALES_TEMPLATES:
			with self.subTest(title=tpl["title"]):
				name, created = tax_templates._ensure_document_template(self.company, "Sales", tpl)
				payload = self.frappe.get_doc.call_args.args[0]
				self.assertTrue(created)
				self.assertEqual(name, f"{tpl['title']} - TEST")
				self.assertEqual(payload["tax_category"], tpl["tax_category"])
				self.assertEqual(payload["is_default"], 0)
				self.assertEqual(len(payload["taxes"]), len(tpl["rates"]))
				self.assertEqual(len({row["account_head"] for row in payload["taxes"]}), len(payload["taxes"]))
				for row in payload["taxes"]:
					self.assertEqual(row["rate"], 0)
					self.assertEqual(row["charge_type"], "On Net Total")
					self.assertEqual(row["included_in_print_rate"], 0)
				if tpl["title"].startswith("EU "):
					self.assertEqual(payload["taxes"], [])

	def test_purchase_templates_use_total_and_explicit_add_deduct(self):
		for tpl in tax_templates.AT_PURCHASE_TEMPLATES:
			with self.subTest(title=tpl["title"]):
				tax_templates._ensure_document_template(self.company, "Purchase", tpl)
				payload = self.frappe.get_doc.call_args.args[0]
				self.assertEqual(payload["tax_category"], tpl["tax_category"])
				for expected, row in zip(tpl["rates"], payload["taxes"], strict=True):
					self.assertEqual(row["account_head"], f"{expected['account_number']} - TEST")
					self.assertEqual(row["add_deduct_tax"], expected["add_deduct_tax"])
					self.assertEqual(row["category"], "Total")
					self.assertEqual(row["rate"], 0)
					self.assertEqual(row["charge_type"], "On Net Total")
					self.assertEqual(row["included_in_print_rate"], 0)

	def test_missing_purchase_account_prevents_partial_document_template(self):
		tpl = tax_templates.AT_PURCHASE_TEMPLATES[1]
		self.account.side_effect = lambda company, number: None if number == "3501" else f"{number} - TEST"
		self.assertEqual(tax_templates._ensure_document_template(self.company, "Purchase", tpl), (None, False))
		self.frappe.get_doc.assert_not_called()

	def test_existing_active_category_template_is_reused(self):
		self.frappe.db.get_value.side_effect = lambda doctype, filters, field: "Custom AT sales" if doctype == "Sales Taxes and Charges Template" else None
		self.assertEqual(tax_templates._ensure_document_template(self.company, "Sales", tax_templates.AT_SALES_TEMPLATES[0]), ("Custom AT sales", False))
		self.frappe.get_doc.assert_not_called()

	def test_disabled_category_or_existing_title_are_preserved(self):
		self.frappe.db.get_value.return_value = 1
		self.assertEqual(tax_templates._ensure_document_template(self.company, "Sales", tax_templates.AT_SALES_TEMPLATES[0]), (None, False))
		self.frappe.db.get_value.return_value = None
		self.frappe.db.exists.return_value = "Existing disabled/custom template"
		self.assertEqual(tax_templates._ensure_document_template(self.company, "Sales", tax_templates.AT_SALES_TEMPLATES[0]), (None, False))
		self.frappe.get_doc.assert_not_called()

	def test_tax_rules_use_native_company_category_filters_and_naming(self):
		for tax_type, templates in (("Sales", tax_templates.AT_SALES_TEMPLATES), ("Purchase", tax_templates.AT_PURCHASE_TEMPLATES)):
			for tpl in templates:
				with self.subTest(title=tpl["title"]):
					name = tax_templates._create_tax_rule(self.company, tax_type, tpl["tax_category"], "Document Template")
					payload = self.frappe.get_doc.call_args.args[0]
					self.assertTrue(name)
					self.assertEqual(payload["tax_type"], tax_type)
					self.assertEqual(payload["company"], self.company)
					self.assertEqual(payload["tax_category"], tpl["tax_category"])
					field = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
					self.assertEqual(payload[field], "Document Template")
					self.assertNotIn("name", payload)
					self.documents[-1].insert.assert_called_once_with(
						ignore_permissions=True, set_name=f"{tpl['tax_category']} - TEST",
					)
					self.assertEqual(name, f"{tpl['tax_category']} - TEST")
					self.assertEqual(self.naming.call_args.args, ("Tax Rule", f"{tpl['tax_category']} - TEST"))
					self.assertEqual(payload["use_for_shopping_cart"], 0)
					self.assertFalse(any(payload.get(field) for field in tax_templates.TAX_RULE_FILTER_FIELDS))
					self.assertFalse(payload.get("from_date"))
					self.assertFalse(payload.get("to_date"))

	def test_existing_unrestricted_rule_is_preserved_even_if_dated_or_custom(self):
		self.frappe.get_all.return_value = [{"name": "Existing dated rule", "from_date": "2026-07-01", "sales_tax_template": "Custom template"}]
		self.assertIsNone(tax_templates._create_tax_rule(self.company, "Sales", "AT Verkauf", "AT sales"))
		self.frappe.get_doc.assert_not_called()

	def test_specific_rule_allows_a_generic_category_rule(self):
		self.frappe.get_all.return_value = [{"name": "Existing customer rule", "customer": "Specific Customer"}]
		self.assertTrue(tax_templates._create_tax_rule(self.company, "Sales", "AT Verkauf", "AT sales"))

	def test_existing_categories_are_not_reenabled_or_renamed(self):
		self.frappe.db.exists.return_value = "Existing category"
		self.assertEqual(tax_templates.ensure_tax_categories(), [])
		self.frappe.get_doc.assert_not_called()

	def test_non_austrian_company_receives_no_tax_defaults(self):
		self.frappe.db.get_value.return_value = "Germany"
		self.assertFalse(any(tax_templates.ensure_tax_setup(self.company).values()))
		self.frappe.get_doc.assert_not_called()

	def test_full_setup_creates_nine_rules_and_twenty_one_item_templates(self):
		with patch.object(tax_templates, "is_austrian_company", return_value=True):
			changed = tax_templates.ensure_tax_setup(self.company)
		self.assertEqual(len(changed["categories"]), 9)
		self.assertEqual(len(changed["sales_templates"]), 4)
		self.assertEqual(len(changed["purchase_templates"]), 5)
		self.assertEqual(len(changed["tax_rules"]), 9)
		self.assertEqual(len(changed["item_templates"]), 21)
		self.frappe.db.commit.assert_not_called()

	def test_repeated_setup_does_not_duplicate_or_rewrite_records(self):
		records = []

		def matches(record, doctype, filters):
			if record["doctype"] != doctype:
				return False
			if isinstance(filters, str):
				return record["name"] == filters
			return all(record.get(field) == value for field, value in filters.items())

		def get_value(doctype, filters, field):
			if doctype == "Company":
				return "Austria"
			record = next((record for record in records if matches(record, doctype, filters)), None)
			return record.get(field) if record else None

		def make_doc(data):
			doc = TemplateDocument(data)
			doc.name = data["title"] if data["doctype"] == "Tax Category" else f"{doc.name} {len(records)}"
			def insert(**kwargs):
				if kwargs.get("set_name"):
					doc.name = kwargs["set_name"]
				records.append({**data, "name": doc.name})
				return doc
			doc.insert.side_effect = insert
			return doc

		self.frappe.db.get_value.side_effect = get_value
		self.frappe.db.exists.side_effect = lambda doctype, filters: get_value(doctype, filters, "name")
		self.frappe.get_doc.side_effect = make_doc
		self.frappe.get_all.side_effect = lambda doctype, filters, fields: [
			record for record in records if matches(record, doctype, filters)
		]

		first = tax_templates.ensure_tax_setup(self.company)
		original_records = json.loads(json.dumps(records))
		second = tax_templates.ensure_tax_setup(self.company)

		self.assertEqual(sum(len(names) for names in first.values()), 48)
		self.assertFalse(any(second.values()))
		self.assertEqual(records, original_records)

	def test_category_manifest_matches_runtime_and_is_not_a_fixture(self):
		app_path = Path(tax_templates.__file__).resolve().parents[1]
		manifest = json.loads((app_path / "data" / "tax_categories.json").read_text())
		self.assertEqual(tuple(row["title"] for row in manifest), tax_templates.TAX_CATEGORIES)
		self.assertFalse((app_path / "fixtures" / "tax_category.json").exists())


class TestSafeSharedTaxAccountLookup(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(tax_templates, "frappe"))
		self.enterContext(patch.object(tax_templates.click, "echo"))
		self.company = "Austrian Company"
		self.account = {
			"name": "3500 - AT", "company": self.company, "account_number": "3500",
			"root_type": "Liability", "account_type": "Tax", "tax_rate": 0, "is_group": 0, "disabled": 0,
		}
		self.framework.db.exists.return_value = False
		self.framework.db.get_value.side_effect = self.value
		self.documents = []
		def document(payload):
			doc = TemplateDocument(payload)
			self.documents.append(doc)
			return doc
		self.framework.get_doc.side_effect = document

	def value(self, doctype, filters, field):
		if doctype == "Company":
			return "Austria" if filters == self.company else "Germany"
		if doctype != "Account":
			return None
		return self.account[field] if all(self.account.get(key) == value for key, value in filters.items()) else None

	def test_active_zero_rate_tax_leaf_is_used_with_native_validation(self):
		self.assertEqual(tax_templates._get_account(self.company, "3500"), self.account["name"])
		_, created = tax_templates._ensure_document_template(self.company, "Sales", tax_templates.AT_SALES_TEMPLATES[0])
		self.assertTrue(created)
		payload = self.framework.get_doc.call_args.args[0]
		self.assertEqual(payload["taxes"][0]["rate"], 0)
		self.assertEqual(payload["taxes"][0]["account_head"], self.account["name"])
		self.assertFalse(payload.get("ignore_mandatory"))
		self.assertFalse(payload.get("ignore_links"))
		self.documents[0].insert.assert_called_once_with(ignore_permissions=True)

	def test_fixed_rate_wrong_type_root_company_or_disabled_leaf_never_creates_defaults(self):
		original = dict(self.account)
		item_template = next(tpl for tpl in tax_templates.ITEM_TAX_TEMPLATES if tpl["title"] == "AT Verkauf 20%")
		for field, value in (("tax_rate", 20), ("tax_rate", 10), ("account_type", "Income Account"),
			("root_type", "Asset"), ("company", "Other Company"), ("is_group", 1), ("disabled", 1)):
			with self.subTest(field=field, value=value):
				self.account = {**original, field: value}
				before = dict(self.account)
				self.assertEqual(tax_templates._ensure_document_template(self.company, "Sales", tax_templates.AT_SALES_TEMPLATES[0]), (None, False))
				self.assertIsNone(tax_templates._create_item_tax_template(self.company, item_template))
				self.assertEqual(self.account, before)
		self.framework.get_doc.assert_not_called()
		self.framework.db.set_value.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_direct_public_item_template_setup_is_scoped_to_austrian_companies(self):
		self.assertEqual(tax_templates.ensure_item_tax_templates("German Company"), [])
		self.framework.get_doc.assert_not_called()
		self.framework.db.exists.assert_not_called()


class CalculationRow(frappe._dict):
	def precision(self, fieldname, *_):
		return 6 if fieldname == "rate" else 2

	def set(self, fieldname, value):
		self[fieldname] = value


class CalculationDocument(SimpleNamespace):
	def get(self, fieldname, default=None):
		return getattr(self, fieldname, default)

	def precision(self, fieldname, *_):
		return 6 if fieldname == "rate" else 2

	def set(self, fieldname, value):
		setattr(self, fieldname, value)

	def round_floats_in(self, doc, fieldnames=None):
		from frappe.utils import flt

		for field in fieldnames or ():
			doc.set(field, flt(doc.get(field), doc.precision(field)))


class TestNativeMixedTaxCalculation(unittest.TestCase):
	def calculate(self, tax_type, header_title, item_titles):
		# Importing ERPNext's calculator loads the PDF logger. Keep these pure
		# arithmetic tests independent of a site's log directory and database.
		with patch.object(frappe, "logger", return_value=logging.getLogger(__name__)):
			from erpnext.controllers import taxes_and_totals

		templates = tax_templates.AT_SALES_TEMPLATES if tax_type == "Sales" else tax_templates.AT_PURCHASE_TEMPLATES
		header = next(tpl for tpl in templates if tpl["title"] == header_title)
		rows = [CalculationRow(
			idx=idx, doctype=f"{tax_type} Taxes and Charges", charge_type="On Net Total",
			account_head=f"{entry['account_number']} - TEST", rate=0,
			included_in_print_rate=0, category="Total" if tax_type == "Purchase" else None,
			add_deduct_tax=entry.get("add_deduct_tax"),
		) for idx, entry in enumerate(header["rates"], start=1)]
		items = []
		for idx, title in enumerate(item_titles, start=1):
			tpl = next(tpl for tpl in tax_templates.ITEM_TAX_TEMPLATES if tpl["title"] == title) if title else None
			item_map = {f"{number} - TEST": tpl["rate"] for number in tpl["account_numbers"]} if tpl else {}
			items.append(CalculationRow(idx=idx, item_code=f"ITEM-{idx}", net_amount=100, item_tax_rate=json.dumps(item_map)))
		doc = CalculationDocument(
			doctype=f"{tax_type} Invoice", taxes=rows, items=items, net_total=100 * len(items),
			base_net_total=100 * len(items), conversion_rate=1, apply_discount_on="",
			meta=SimpleNamespace(get_field=lambda field: None), flags=SimpleNamespace(ignore_validate=False),
		)
		calculator = object.__new__(taxes_and_totals.calculate_taxes_and_totals)
		calculator.doc = doc
		calculator._items = items
		calculator.discount_amount_applied = False
		with (
			patch.object(taxes_and_totals.frappe, "flags", frappe._dict(round_off_applicable_accounts=[], round_row_wise_tax=0)),
			patch.object(frappe, "get_system_settings", return_value="Commercial Rounding"),
		):
			calculator.initialize_taxes()
			calculator.calculate_taxes()
			calculator.calculate_totals()
		return doc

	def test_mixed_austrian_sales_share_one_account_and_total_230(self):
		doc = self.calculate("Sales", "AT Verkauf", ["AT Verkauf 20%", "AT Verkauf 10%"])
		self.assertEqual(doc.grand_total, 230)
		self.assertEqual(doc.taxes[0].tax_amount, 30)
		self.assertEqual([row.rate for row in doc._item_wise_tax_details], [20, 10])

	def test_mixed_oss_sales_total_226_on_3511(self):
		doc = self.calculate("Sales", "DE OSS Verkauf", ["DE OSS 19%", "DE OSS 7%"])
		self.assertEqual(doc.grand_total, 226)
		self.assertEqual(doc.taxes[0].account_head, "3511 - TEST")
		self.assertEqual(doc.taxes[0].tax_amount, 26)

	def test_eu_purchase_reverse_charge_totals_100_with_positive_rates(self):
		for header, item, accounts in (
			("EU Waren Einkauf", "EU Erwerb 20%", ("2501", "3501")),
			("EU Dienstleistung Einkauf", "EU Dienstleistung Einkauf 20%", ("2508", "3508")),
			("RC Einkauf", "RC Einkauf 20%", ("2502", "3502")),
		):
			with self.subTest(header=header):
				doc = self.calculate("Purchase", header, [item])
				self.assertEqual(doc.grand_total, 100)
				self.assertEqual(doc.taxes_and_charges_added, 20)
				self.assertEqual(doc.taxes_and_charges_deducted, 20)
				self.assertEqual([row.account_head for row in doc.taxes], [f"{number} - TEST" for number in accounts])
				self.assertEqual([row.tax_amount for row in doc.taxes], [20, 20])
				self.assertEqual([row.rate for row in doc._item_wise_tax_details], [20, 20])
				self.assertEqual([row.amount for row in doc._item_wise_tax_details], [20, -20])

	def test_four_point_nine_percent_sales_and_purchase_totals_104_90(self):
		for tax_type, header, item in (("Sales", "AT Verkauf", "AT Verkauf 4,9%"), ("Purchase", "AT Einkauf", "AT Einkauf 4,9%")):
			with self.subTest(tax_type=tax_type):
				doc = self.calculate(tax_type, header, [item])
				self.assertEqual(doc.grand_total, 104.9)
				self.assertEqual(doc.taxes[0].tax_amount, 4.9)

	def test_tax_free_eu_sales_need_no_item_template(self):
		for header in ("EU Waren Verkauf", "EU Dienstleistung Verkauf"):
			with self.subTest(header=header):
				doc = self.calculate("Sales", header, [None])
				self.assertEqual(doc.grand_total, 100)
				self.assertEqual(doc.total_taxes_and_charges, 0)
				self.assertEqual(doc.taxes, [])

	def test_exempt_and_taxable_austrian_items_can_share_one_invoice(self):
		doc = self.calculate("Sales", "AT Verkauf", ["AT Verkauf 20%", "AT Verkauf befreit"])
		self.assertEqual(doc.grand_total, 220)
		self.assertEqual(doc.taxes[0].tax_amount, 20)
