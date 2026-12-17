"""Readable Tax Rule names use native insertion and preserve user configuration."""

import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe
from frappe.model.naming import append_number_if_name_exists

from kmu_erp_austria.setup import tax_templates
from kmu_erp_austria.setup.test_item_group_tax_matrix import (
	LEGACY_PURCHASE_TEMPLATES,
	LEGACY_SALES_TEMPLATES,
)


class RuleDocument(frappe._dict):
	def __init__(self, values):
		super().__init__(values)
		self.meta = SimpleNamespace(get_custom_fields=self.get_custom_fields)
		self.insert = Mock()
		self.save = Mock()
		self.db_insert = Mock()

	def get_custom_fields(self):
		return []


class TaxRuleNamingTestCase(unittest.TestCase):
	def setUp(self):
		self.company = "Austrian Company"
		self.abbreviations = {
			self.company: "KEA",
			"Other Austrian Company": "OTHER",
			"Company Without Abbreviation": None,
		}
		self.framework = self.enterContext(patch.object(tax_templates, "frappe"))
		self.enterContext(patch("frappe.model.naming.frappe", self.framework))
		self.native_name = self.enterContext(
			patch.object(
				tax_templates,
				"append_number_if_name_exists",
				wraps=append_number_if_name_exists,
			)
		)
		self.framework.get_cached_value.side_effect = self.cached_value
		self.framework.db.get_value.side_effect = self.get_value
		self.framework.db.exists.side_effect = self.exists
		self.framework.db.REGEX_CHARACTER = "REGEXP"
		self.framework.db.sql.side_effect = self.select_names
		self.framework.get_all.side_effect = self.get_all
		self.framework.get_doc.side_effect = self.get_doc
		self.native_rename = self.enterContext(
			patch.object(
				tax_templates,
				"rename_doc",
				autospec=True,
				side_effect=self.rename_doc,
			)
		)
		self.rules = {}
		self.created = []
		self.template_titles = {
			(f"{tax_type} Taxes and Charges Template", f"{tpl['title']} - KEA"): tpl["title"]
			for tax_type, templates in (
				("Sales", LEGACY_SALES_TEMPLATES),
				("Purchase", LEGACY_PURCHASE_TEMPLATES),
			)
			for tpl in templates
		}

	def cached_value(self, doctype, name, field):
		self.assertEqual((doctype, field), ("Company", "abbr"))
		return self.abbreviations[name]

	def get_value(self, doctype, name, field):
		self.assertIn(doctype, ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"))
		self.assertEqual(field, "title")
		return self.template_titles.get((doctype, name))

	def exists(self, doctype, filters):
		self.assertEqual(doctype, "Tax Rule")
		name = filters if isinstance(filters, str) else filters["name"]
		return name in self.rules

	def select_names(self, query, regex):
		# The real Frappe collision helper performs this read-only SELECT.
		self.assertTrue(query.lstrip().upper().startswith("SELECT"))
		names = sorted(
			(name for name in self.rules if re.fullmatch(regex, name)),
			key=lambda name: (len(name), name),
			reverse=True,
		)
		return [(name,) for name in names[:1]]

	def get_all(self, doctype, *, filters, fields):
		self.assertEqual(doctype, "Tax Rule")
		return [
			frappe._dict({field: doc.get(field) for field in fields})
			for doc in self.rules.values()
			if all(doc.get(field) == value for field, value in filters.items())
		]

	def get_doc(self, doctype_or_values, name=None):
		if isinstance(doctype_or_values, str):
			self.assertEqual(doctype_or_values, "Tax Rule")
			return self.rules[name]
		self.assertEqual(doctype_or_values["doctype"], "Tax Rule")
		doc = RuleDocument(doctype_or_values)
		self.created.append(doc)

		def insert(*, ignore_permissions, set_name):
			self.assertTrue(ignore_permissions)
			self.assertNotIn(set_name, self.rules)
			doc.name = set_name
			self.rules[set_name] = doc
			return doc

		doc.insert.side_effect = insert
		return doc

	def rename_doc(self, doctype, old, new, **kwargs):
		self.assertEqual(doctype, "Tax Rule")
		self.assertEqual(kwargs, {"ignore_permissions": True, "show_alert": False})
		self.assertNotIn(new, self.rules)
		doc = self.rules.pop(old)
		doc.name = new
		self.rules[new] = doc
		return new

	def rule(
		self,
		*,
		name="ACC-TAX-RULE-2026-00001",
		company=None,
		tax_type="Sales",
		category="AT Verkauf",
		template="AT Verkauf - KEA",
		**values,
	):
		field = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
		doc = RuleDocument(
			{
				"doctype": "Tax Rule",
				"name": name,
				"company": company or self.company,
				"tax_type": tax_type,
				"tax_category": category,
				"priority": 1,
				"use_for_shopping_cart": 0,
				"from_date": None,
				"to_date": None,
				**{field: template},
				**values,
			}
		)
		self.rules[name] = doc
		return doc

	def create_sales_rule(self):
		return tax_templates._create_tax_rule(self.company, "Sales", "AT Verkauf", "AT Verkauf - KEA")


class TestReadableNativeTaxRuleCreation(TaxRuleNamingTestCase):
	def test_every_category_uses_company_suffix_and_native_set_name(self):
		for tax_type, templates in (
			("Sales", LEGACY_SALES_TEMPLATES),
			("Purchase", LEGACY_PURCHASE_TEMPLATES),
		):
			for template in templates:
				category = template["tax_category"]
				with self.subTest(category=category):
					name = tax_templates._create_tax_rule(
						self.company, tax_type, category, f"{category} - KEA"
					)
					self.assertEqual(name, f"{category} - KEA")
					doc = self.rules[name]
					doc.insert.assert_called_once_with(ignore_permissions=True, set_name=name)
					self.assertEqual(
						(doc.company, doc.tax_category, doc.tax_type), (self.company, category, tax_type)
					)
					self.assertEqual((doc.priority, doc.use_for_shopping_cart), (1, 0))
					self.assertFalse(any(doc.get(field) for field in tax_templates.TAX_RULE_FILTER_FIELDS))
					self.assertFalse(doc.from_date or doc.to_date)
					doc.db_insert.assert_not_called()
		self.assertEqual(len(self.rules), 9)
		self.native_rename.assert_not_called()
		self.framework.db.commit.assert_not_called()
		self.framework.db.sql.assert_not_called()

	def test_company_names_stay_distinct_without_cross_company_rule_reuse(self):
		for company, abbr in ((self.company, "KEA"), ("Other Austrian Company", "OTHER")):
			name = tax_templates._create_tax_rule(company, "Sales", "AT Verkauf", f"AT Verkauf - {abbr}")
			self.assertEqual(name, f"AT Verkauf - {abbr}")
			self.assertEqual(self.rules[name].company, company)
		self.assertEqual(len(self.rules), 2)

	def test_missing_abbreviation_falls_back_to_company_name(self):
		name = tax_templates._tax_rule_name("Company Without Abbreviation", "AT Verkauf")
		self.assertEqual(name, "AT Verkauf - Company Without Abbreviation")
		self.native_name.assert_called_once_with("Tax Rule", name)

	def test_real_native_collision_helper_preserves_occupied_name_and_selects_suffix(self):
		occupied = self.rule(
			name="AT Verkauf - KEA", company="Other Austrian Company", category="Other category"
		)
		self.rule(name="AT Verkauf - KEA-9", company="Other Austrian Company", category="Other category")
		name = self.create_sales_rule()
		self.assertEqual(name, "AT Verkauf - KEA-10")
		self.assertIs(self.rules["AT Verkauf - KEA"], occupied)
		self.native_name.assert_called_once_with("Tax Rule", "AT Verkauf - KEA")
		self.native_rename.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_creation_is_repeatable_without_duplicate_rules_or_writes(self):
		self.assertEqual(self.create_sales_rule(), "AT Verkauf - KEA")
		self.assertIsNone(self.create_sales_rule())
		self.assertEqual(len(self.created), 1)
		self.created[0].insert.assert_called_once()
		self.created[0].save.assert_not_called()
		self.native_rename.assert_not_called()


class TestReadableNativeTaxRuleMigration(TaxRuleNamingTestCase):
	def test_multiple_unrestricted_rules_keep_names_and_native_tie_order(self):
		for extra_values in (
			{"from_date": "2026-07-01"},
			{"to_date": "2026-12-31"},
			{"priority": 2},
			{"name": "Custom unrestricted rule"},
		):
			with self.subTest(extra_values=extra_values):
				self.rules.clear()
				original = self.rule()
				other = self.rule(**{"name": "ACC-TAX-RULE-2026-00002", **extra_values})
				before = {name: dict(doc) for name, doc in self.rules.items()}
				self.assertIsNone(self.create_sales_rule())
				self.assertEqual({name: dict(doc) for name, doc in self.rules.items()}, before)
				original.save.assert_not_called()
				other.save.assert_not_called()
		self.native_rename.assert_not_called()
		self.framework.get_doc.assert_not_called()
		self.native_name.assert_not_called()
		self.assertFalse(self.created)

	def test_specific_rule_keeps_default_name_and_native_tie_order(self):
		original = self.rule()
		specific = self.rule(name="ACC-TAX-RULE-2026-00002", customer="Specific customer")
		self.assertIsNone(self.create_sales_rule())
		self.assertEqual(original.name, "ACC-TAX-RULE-2026-00001")
		self.assertEqual((specific.name, specific.customer), ("ACC-TAX-RULE-2026-00002", "Specific customer"))
		self.assertEqual(len(self.rules), 2)
		self.assertFalse(self.created)
		self.native_rename.assert_not_called()

	def test_item_filter_and_companyless_rule_cannot_change_native_tie_order_by_rename(self):
		for company in (self.company, "", None):
			with self.subTest(company=company):
				self.rules.clear()
				original = self.rule()
				other = self.rule(name="ACC-TAX-RULE-2026-00002", item="Specific item")
				other.company = company
				before = {name: dict(doc) for name, doc in self.rules.items()}
				self.assertIsNone(self.create_sales_rule())
				self.assertEqual({name: dict(doc) for name, doc in self.rules.items()}, before)
				self.assertEqual(original.name, "ACC-TAX-RULE-2026-00001")
		self.native_rename.assert_not_called()
		self.assertFalse(self.created)

	def test_other_company_rule_cannot_block_or_be_changed_by_scoped_rename(self):
		original = self.rule()
		other = self.rule(name="ACC-TAX-RULE-2026-00002", company="Other Austrian Company")
		before = dict(other)
		self.assertEqual(self.create_sales_rule(), "AT Verkauf - KEA")
		self.assertEqual(original.name, "AT Verkauf - KEA")
		self.assertEqual(dict(other), before)
		other.save.assert_not_called()

	def test_series_rule_referring_to_selected_custom_document_template_is_preserved(self):
		for tax_type, category in (("Sales", "AT Verkauf"), ("Purchase", "AT Einkauf")):
			with self.subTest(tax_type=tax_type):
				self.rules.clear()
				template = f"Custom {tax_type} template - KEA"
				self.template_titles[(f"{tax_type} Taxes and Charges Template", template)] = (
					f"Custom {tax_type} template"
				)
				doc = self.rule(tax_type=tax_type, category=category, template=template)
				before = dict(doc)
				self.assertIsNone(tax_templates._create_tax_rule(self.company, tax_type, category, template))
				self.assertEqual(dict(doc), before)
				doc.save.assert_not_called()
				doc.insert.assert_not_called()
		self.native_rename.assert_not_called()
		self.assertFalse(self.created)

	def test_new_rule_using_custom_document_template_still_gets_readable_name(self):
		for tax_type, category in (("Sales", "AT Verkauf"), ("Purchase", "AT Einkauf")):
			with self.subTest(tax_type=tax_type):
				template = f"Custom {tax_type} template - KEA"
				self.template_titles[(f"{tax_type} Taxes and Charges Template", template)] = (
					f"Custom {tax_type} template"
				)
				name = tax_templates._create_tax_rule(self.company, tax_type, category, template)
				self.assertEqual(name, f"{category} - KEA")
				field = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
				self.assertEqual(self.rules[name][field], template)
				self.rules[name].insert.assert_called_once_with(ignore_permissions=True, set_name=name)
		self.native_rename.assert_not_called()

	def test_unresolvable_document_template_does_not_rename_existing_rule(self):
		doc = self.rule()
		self.template_titles.clear()
		self.assertIsNone(self.create_sales_rule())
		self.assertEqual(doc.name, "ACC-TAX-RULE-2026-00001")
		self.native_rename.assert_not_called()
		self.assertFalse(self.created)

	def test_pristine_native_series_rules_are_renamed_for_all_nine_categories(self):
		for index, (tax_type, template) in enumerate(
			[("Sales", tpl) for tpl in LEGACY_SALES_TEMPLATES]
			+ [("Purchase", tpl) for tpl in LEGACY_PURCHASE_TEMPLATES],
			start=1,
		):
			category = template["tax_category"]
			old_name = f"ACC-TAX-RULE-2026-{index:05d}"
			doc = self.rule(name=old_name, tax_type=tax_type, category=category, template=f"{category} - KEA")
			before = {field: value for field, value in doc.items() if field != "name"}
			with self.subTest(category=category):
				name = tax_templates._create_tax_rule(self.company, tax_type, category, f"{category} - KEA")
				self.assertEqual(name, f"{category} - KEA")
				self.assertEqual({field: value for field, value in doc.items() if field != "name"}, before)
				self.assertNotIn(old_name, self.rules)
				doc.insert.assert_not_called()
				doc.save.assert_not_called()
		self.assertEqual(len(self.rules), 9)
		self.assertEqual(self.native_rename.call_count, 9)
		self.framework.db.commit.assert_not_called()
		self.framework.db.set_value.assert_not_called()

	def test_dated_priority_shopping_cart_and_changed_template_rules_keep_original_names(self):
		for field, value in (
			("from_date", "2026-07-01"),
			("to_date", "2026-12-31"),
			("priority", 2),
			("priority", 0),
			("priority", None),
			("use_for_shopping_cart", 1),
			("sales_tax_template", "Custom sales template"),
			("purchase_tax_template", "Additional custom purchase template"),
		):
			with self.subTest(field=field, value=value):
				self.rules.clear()
				doc = self.rule(**{field: value})
				before = dict(doc)
				self.assertIsNone(self.create_sales_rule())
				self.assertEqual(dict(doc), before)
				doc.save.assert_not_called()
				doc.insert.assert_not_called()
		self.native_rename.assert_not_called()
		self.assertFalse(self.created)
		self.framework.db.commit.assert_not_called()

	def test_custom_names_and_malformed_series_names_remain_unchanged(self):
		for name in (
			"AT Verkauf - KEA",
			"My Austrian sales rule",
			"AT_Verkauf",
			"ACC-TAX-RULE-2026-1",
			"ACC-TAX-RULE-2026-00001-custom",
			"acc-tax-rule-2026-00001",
		):
			with self.subTest(name=name):
				self.rules.clear()
				doc = self.rule(name=name)
				self.assertIsNone(self.create_sales_rule())
				self.assertEqual(doc.name, name)
		self.native_rename.assert_not_called()
		self.assertFalse(self.created)

	def test_every_specific_filter_preserves_rule_while_allowing_generic_category_default(self):
		for field in tax_templates.TAX_RULE_FILTER_FIELDS:
			with self.subTest(field=field):
				self.rules.clear()
				doc = self.rule(**{field: "Specific condition"})
				old_name = doc.name
				self.assertEqual(self.create_sales_rule(), "AT Verkauf - KEA")
				self.assertEqual((doc.name, doc[field]), (old_name, "Specific condition"))
				self.assertIsNone(self.create_sales_rule())
				self.assertEqual(len(self.rules), 2)
		self.native_rename.assert_not_called()

	def test_nonempty_custom_fields_preserve_series_rule_and_empty_fields_allow_rename(self):
		for value in ("Custom scope", 7, None, "", 0):
			with self.subTest(value=value):
				self.rules.clear()
				doc = self.rule(custom_scope=value)
				doc.meta = SimpleNamespace(
					get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_scope")]
				)
				name = self.create_sales_rule()
				if value:
					self.assertIsNone(name)
					self.assertEqual(doc.name, "ACC-TAX-RULE-2026-00001")
				else:
					self.assertEqual(name, "AT Verkauf - KEA")
				self.assertEqual(doc.custom_scope, value)
		self.assertFalse(self.created)

	def test_collision_during_rename_uses_native_suffix_without_merging_or_forcing(self):
		original = self.rule()
		occupied = self.rule(
			name="AT Verkauf - KEA", company="Other Austrian Company", category="Other category"
		)
		name = self.create_sales_rule()
		self.assertEqual(name, "AT Verkauf - KEA-1")
		self.assertIs(self.rules[name], original)
		self.assertIs(self.rules["AT Verkauf - KEA"], occupied)
		self.native_rename.assert_called_once_with(
			"Tax Rule",
			"ACC-TAX-RULE-2026-00001",
			name,
			ignore_permissions=True,
			show_alert=False,
		)
		self.assertIsNone(self.create_sales_rule())
		self.assertEqual(self.native_rename.call_count, 1)
		self.assertFalse(self.created)
		self.framework.db.commit.assert_not_called()

	def test_new_and_existing_records_keep_native_company_category_query_scope(self):
		self.rule()
		self.create_sales_rule()
		query = self.framework.get_all.call_args_list[0]
		self.assertEqual(
			query.kwargs["filters"],
			{
				"company": self.company,
				"tax_type": "Sales",
				"tax_category": "AT Verkauf",
			},
		)
		for field in (
			*tax_templates.TAX_RULE_FILTER_FIELDS,
			"from_date",
			"to_date",
			"priority",
			"use_for_shopping_cart",
			"sales_tax_template",
			"purchase_tax_template",
		):
			self.assertIn(field, query.kwargs["fields"])
		shared_query = self.framework.get_all.call_args_list[1]
		self.assertEqual(shared_query.kwargs["filters"], {"tax_type": "Sales", "tax_category": "AT Verkauf"})
		self.assertEqual(shared_query.kwargs["fields"], ["name", "company"])


if __name__ == "__main__":
	unittest.main()
