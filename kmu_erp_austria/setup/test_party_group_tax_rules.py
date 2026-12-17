# ruff: noqa: RUF001
"""Native group tax defaults preserve party choices and customer configuration."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.setup import party_group_tax_rules as rules
from kmu_erp_austria.setup.vat_territory import EU_COUNTRIES


class GroupRuleDocument:
	def __init__(self, values, records):
		self.values = frappe._dict(values)
		self.records = records
		self.custom_fields = []
		self.meta = SimpleNamespace(get_custom_fields=self._get_custom_fields)
		self.insert = Mock(side_effect=self._insert)
		self.save = Mock(return_value=self)

	def _get_custom_fields(self):
		return self.custom_fields

	def __getattr__(self, field):
		return self.values.get(field)

	def get(self, field, default=None):
		return self.values.get(field, default)

	def update(self, values):
		self.values.update(values)

	def _insert(self, *, ignore_permissions, set_name=None):
		self.values.name = set_name or self.customer_group_name or self.supplier_group_name
		key = (self.doctype, self.name)
		if key in self.records:
			raise AssertionError(f"Attempted to overwrite {key}")
		self.records[key] = self
		return self


class PartyGroupRulesTestCase(unittest.TestCase):
	def setUp(self):
		self.company = "Austrian Company"
		self.framework = self.enterContext(patch.object(rules, "frappe"))
		self.framework._dict = frappe._dict
		self.framework._.side_effect = lambda text, **kwargs: text
		self.austrian = self.enterContext(patch.object(rules, "is_austrian_company", return_value=True))
		self.safe_template = self.enterContext(
			patch.object(rules, "safe_group_template", side_effect=self.template_name)
		)
		self.naming = self.enterContext(
			patch.object(rules, "_tax_rule_name", side_effect=lambda company, label: f"{label} - {company}")
		)
		self.records = {}
		self.globals = {}
		self.oss_enabled = 0
		self.framework.get_doc.side_effect = self.get_doc
		self.framework.get_all.side_effect = self.get_all
		self.framework.db.get_value.side_effect = self.get_value
		self.framework.db.exists.side_effect = self.exists
		self.framework.db.get_global.side_effect = self.globals.get
		self.framework.db.set_global.side_effect = self.globals.__setitem__
		self.framework.get_cached_value.side_effect = self.cached_value
		self.framework.delete_doc.side_effect = self.delete_doc
		for doctype, root, field in (
			("Customer Group", "Kundenwurzel", "customer_group_name"),
			("Supplier Group", "Lieferantenwurzel", "supplier_group_name"),
		):
			self.add_record(doctype, root, **{field: root, "is_group": 1})

	@staticmethod
	def template_name(company, tax_type, title):
		return f"{tax_type} {title} - {company}"

	@staticmethod
	def matches(values, filters):
		if isinstance(filters, str):
			return values.get("name") == filters
		for field, expected in (filters or {}).items():
			actual = values.get(field)
			if isinstance(expected, list):
				operator, operand = expected
				if operator == "is":
					if bool(actual) != (operand == "set"):
						return False
				elif operator == "in":
					if actual not in operand:
						return False
				elif operator == "!=":
					if actual == operand:
						return False
				else:
					raise AssertionError(f"Unsupported test filter {expected}")
			elif actual != expected:
				return False
		return True

	def add_record(self, doctype, name, **values):
		doc = GroupRuleDocument({"doctype": doctype, "name": name, **values}, self.records)
		self.records[(doctype, name)] = doc
		return doc

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			return GroupRuleDocument(doctype, self.records)
		return self.records[(doctype, name)]

	def get_all(self, doctype, *, filters=None, fields=None, pluck=None):
		rows = [
			doc.values
			for (kind, _name), doc in self.records.items()
			if kind == doctype and self.matches(doc.values, filters)
		]
		if pluck:
			return [row.get(pluck) for row in rows]
		return [frappe._dict({field: row.get(field) for field in fields}) for row in rows]

	def get_value(self, doctype, filters, fieldname="name", **kwargs):
		doc = next(
			(
				doc
				for (kind, _name), doc in self.records.items()
				if kind == doctype and self.matches(doc.values, filters)
			),
			None,
		)
		return doc.get(fieldname) if doc else None

	def exists(self, doctype, filters):
		return self.get_value(doctype, filters)

	def cached_value(self, doctype, name, field):
		self.assertEqual((doctype, field), ("Company", "kmu_oss_enabled"))
		return self.oss_enabled

	def delete_doc(self, doctype, name, **kwargs):
		return self.records.pop((doctype, name))

	def tax_rules(self):
		return [doc for (doctype, _name), doc in self.records.items() if doctype == "Tax Rule"]

	def oss_rule(self):
		return next(
			doc
			for doc in self.tax_rules()
			if doc.customer_group == "Privatkunden – Warenversand" and doc.shipping_country == "Germany"
		)

	def values(self):
		return {key: deepcopy(doc.values) for key, doc in self.records.items()}


class TestNativeGroupTaxSetup(PartyGroupRulesTestCase):
	def test_install_creates_native_leaf_groups_under_actual_roots_and_explicit_eu_rules(self):
		self.add_record("Country", "Switzerland")
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(set(report["groups"]), set(rules.CUSTOMER_GROUPS + rules.SUPPLIER_GROUPS))
		for doctype, names, parent, root in (
			("Customer Group", rules.CUSTOMER_GROUPS, "parent_customer_group", "Kundenwurzel"),
			("Supplier Group", rules.SUPPLIER_GROUPS, "parent_supplier_group", "Lieferantenwurzel"),
		):
			for name in names:
				group = self.records[(doctype, name)]
				self.assertEqual((group.is_group, group.get(parent)), (0, root))
				group.insert.assert_called_once_with(ignore_permissions=True)
		countries = EU_COUNTRIES - {"Austria"}
		contexts = (
			("Sales", "Geschäftskunden – Waren", "EU – Waren"),
			("Sales", "Geschäftskunden – Dienstleistungen", "EU – Dienstleistungen"),
			("Purchase", "Lieferanten – Waren", "EU – Waren"),
			("Purchase", "Lieferanten – Dienstleistungen", "EU – Dienstleistungen"),
		)
		self.assertEqual(len(self.tax_rules()), 4 * len(countries) + 2)
		for tax_type, group, title in contexts:
			group_field = "customer_group" if tax_type == "Sales" else "supplier_group"
			template_field = "sales_tax_template" if tax_type == "Sales" else "purchase_tax_template"
			country_field = (
				"shipping_country" if (tax_type, title) == ("Sales", "EU – Waren") else "billing_country"
			)
			found = [
				doc
				for doc in self.tax_rules()
				if doc.get(group_field) == group and doc.get(country_field) in countries
			]
			self.assertEqual({doc.get(country_field) for doc in found}, countries)
			for doc in found:
				self.assertEqual(doc.company, self.company)
				self.assertEqual(doc.tax_type, tax_type)
				self.assertEqual(doc.get(template_field), self.template_name(self.company, tax_type, title))
				self.assertEqual(doc.tax_category, "")
				self.assertEqual(doc.get(rules.RULE_MARKER), 1)
				self.assertFalse(doc.customer or doc.supplier or doc.item or doc.item_group)
				self.assertFalse(
					doc.get("billing_country" if country_field == "shipping_country" else "shipping_country")
				)
				self.assertFalse(doc.from_date or doc.to_date)
				self.assertEqual(doc.priority, -10)
				self.assertEqual(doc.use_for_shopping_cart, 0)
				doc.insert.assert_called_once_with(ignore_permissions=True, set_name=doc.name)
		self.framework.db.commit.assert_not_called()
		self.framework.db.set_value.assert_not_called()

	def enable_cases(self, country, **flags):
		return self.add_record(
			"KMU Third Country Rule",
			country,
			parent=self.company,
			parentfield="kmu_third_country_rules",
			parenttype="Company",
			country=country,
			**flags,
		)

	def test_explicit_third_country_cases_are_company_and_group_specific_and_repeatable(self):
		self.enable_cases("Switzerland", export_goods=1, export_services=1, import_goods=1, import_services=1)
		self.enable_cases("Canada", export_services=1)
		self.enable_cases("Germany", export_goods=1)
		rules.ensure_party_group_tax_rules(self.company)
		owned = [row for row in self.tax_rules() if row.get(rules.THIRD_COUNTRY_SIGNATURE)]
		self.assertEqual(len(owned), 5)
		for _field, kind, group, title in rules.THIRD_COUNTRY_CASES:
			with self.subTest(title=title):
				template = self.template_name(self.company, kind, title)
				matches = [
					row
					for row in owned
					if row.sales_tax_template == template or row.purchase_tax_template == template
				]
				expected = {"Switzerland", "Canada"} if title == rules.EXPORT_SERVICES else {"Switzerland"}
				attribute = (
					"shipping_country"
					if title in (rules.EXPORT_GOODS, rules.IMPORT_GOODS)
					else "billing_country"
				)
				self.assertEqual({row.get(attribute) for row in matches}, expected)
				for row in matches:
					self.assertEqual(row.customer_group or row.supplier_group, group)
					self.assertEqual(row.get(rules.THIRD_COUNTRY_SIGNATURE), rules._signature(row))
					self.assertEqual(row.priority, -9 if title == rules.IMPORT_GOODS else -10)
		self.assertFalse(any(rules.ensure_party_group_tax_rules(self.company).values()))
		rules.ensure_party_group_tax_rules("Second Company")
		self.assertEqual(len([row for row in self.tax_rules() if row.get(rules.THIRD_COUNTRY_SIGNATURE)]), 5)

	def test_unavailable_optional_template_does_not_create_a_rule_for_its_case(self):
		self.enable_cases("Switzerland", export_goods=1, import_goods=1)
		self.safe_template.side_effect = (
			lambda company, kind, title: None
			if title == rules.EXPORT_GOODS
			else self.template_name(company, kind, title)
		)
		rules.ensure_party_group_tax_rules(self.company)
		owned = [row for row in self.tax_rules() if row.get(rules.THIRD_COUNTRY_SIGNATURE)]
		self.assertEqual(len(owned), 1)
		self.assertEqual(
			owned[0].purchase_tax_template, self.template_name(self.company, "Purchase", rules.IMPORT_GOODS)
		)

	def test_third_country_opt_out_only_removes_unchanged_owned_rules(self):
		row = self.enable_cases("Switzerland", export_goods=1, import_goods=1)
		rules.ensure_party_group_tax_rules(self.company)
		existing = [doc for doc in self.tax_rules() if doc.get(rules.THIRD_COUNTRY_SIGNATURE)]
		existing[0].update({"priority": 50})
		row.update({"export_goods": 0, "import_goods": 0})
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(report["removed"], [existing[1].name])
		self.assertIn(existing[0].name, report["preserved"])
		self.assertEqual(existing[0].priority, 50)
		self.assertFalse(rules.ensure_party_group_tax_rules(self.company)["removed"])

	def test_country_settings_reject_duplicate_and_ineligible_countries(self):
		self.framework._.side_effect = lambda text, **_kwargs: text
		self.framework.throw.side_effect = frappe.ValidationError("Invalid country")
		for countries in (("France",), ("Monaco",), ("Northern Ireland",), ("Canada", "Canada")):
			with self.subTest(countries=countries), self.assertRaises(frappe.ValidationError):
				rules.validate_third_country_rules(
					frappe._dict(
						country="Austria",
						kmu_third_country_rules=[
							frappe._dict(country=country, export_goods=1) for country in countries
						],
					)
				)

	def test_domestic_delivery_rules_override_foreign_billing_for_explicit_goods_groups(self):
		rules.ensure_party_group_tax_rules(self.company)
		domestic = [doc for doc in self.tax_rules() if doc.shipping_country == "Austria"]
		self.assertEqual(
			{doc.customer_group for doc in domestic},
			{"Geschäftskunden – Waren", "Privatkunden – Warenversand"},
		)
		for doc in domestic:
			self.assertEqual(doc.billing_country, "")
			self.assertEqual(doc.sales_tax_template, self.template_name(self.company, "Sales", "Österreich"))
			self.assertEqual(doc.priority, -10)

	def test_rule_registry_fits_native_default_value_text_column_with_and_without_oss(self):
		for enabled in (0, 1):
			with self.subTest(oss_enabled=enabled):
				self.oss_enabled = enabled
				rules.ensure_party_group_tax_rules(self.company)
				encoded = self.globals[f"{rules.RULES_KEY}:{self.company}"]
				self.assertLess(len(encoded.encode("utf-8")), 64 * 1024)
				self.assertEqual(len(json.loads(encoded)), 4 * len(EU_COUNTRIES - {"Austria"}) + 2 + enabled)

	def test_update_is_repeatable_without_resaving_groups_rules_or_registries(self):
		rules.ensure_party_group_tax_rules(self.company)
		before = self.values()
		self.framework.db.set_global.reset_mock()
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(report, {key: [] for key in ("groups", "rules", "removed", "preserved")})
		self.assertEqual(self.values(), before)
		self.framework.db.set_global.assert_not_called()
		self.framework.delete_doc.assert_not_called()
		for doc in self.records.values():
			doc.save.assert_not_called()
			self.assertLessEqual(doc.insert.call_count, 1)

	def test_standard_roots_are_created_if_install_has_no_group_trees(self):
		self.records.clear()
		rules.ensure_party_group_tax_rules(self.company)
		for doctype, root in (
			("Customer Group", "All Customer Groups"),
			("Supplier Group", "All Supplier Groups"),
		):
			self.assertEqual(self.records[(doctype, root)].is_group, 1)

	def test_unowned_existing_group_and_commercial_defaults_are_not_adopted_or_changed(self):
		group = self.add_record(
			"Customer Group",
			"Geschäftskunden – Waren",
			is_group=0,
			default_price_list="Wholesale",
			payment_terms="30 days",
			accounts=[{"company": self.company, "account": "Private receivables"}],
			credit_limits=[{"company": self.company, "credit_limit": 5000}],
		)
		before = deepcopy(group.values)
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertIn("Customer Group: Geschäftskunden – Waren", report["preserved"])
		self.assertEqual(group.values, before)
		self.assertFalse(any(doc.customer_group == group.name for doc in self.tax_rules()))
		self.assertEqual(len(self.tax_rules()), 3 * len(EU_COUNTRIES - {"Austria"}) + 1)
		group.save.assert_not_called()
		group.insert.assert_not_called()

	def test_existing_parties_are_never_regrouped_or_given_new_commercial_defaults(self):
		for doctype, group_field, group in (
			("Customer", "customer_group", "Existing wholesale"),
			("Supplier", "supplier_group", "Existing purchasing"),
		):
			self.add_record(
				doctype,
				"Existing party",
				**{group_field: group},
				tax_id="DE123456789",
				default_price_list="Negotiated",
				payment_terms="14 days",
				tax_category="Manual category",
			)
		before = {
			key: deepcopy(doc.values)
			for key, doc in self.records.items()
			if key[0] in ("Customer", "Supplier")
		}
		rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual({key: doc.values for key, doc in self.records.items() if key in before}, before)
		for key in before:
			self.records[key].save.assert_not_called()
		self.framework.db.set_value.assert_not_called()
		self.assertFalse(
			any(call.args[0] in ("Customer", "Supplier") for call in self.framework.get_all.call_args_list)
		)

	def test_generic_groups_and_non_eu_countries_have_no_foreign_default(self):
		rules.ensure_party_group_tax_rules(self.company)
		generic = {
			"Privatkunden",
			"Privatkunden – Warenversand",
			"Geschäftskunden",
			"Lieferanten – Sonderfälle",
		}
		for doc in self.tax_rules():
			country = doc.billing_country or doc.shipping_country
			if country != "Austria":
				self.assertNotIn(doc.customer_group or doc.supplier_group, generic)
				self.assertIn(country, EU_COUNTRIES - {"Austria"})

	def test_foreign_company_does_not_create_groups_rules_or_registries(self):
		self.austrian.return_value = False
		before = self.values()
		report = rules.ensure_party_group_tax_rules("German Company")
		self.assertEqual(report, {key: [] for key in ("groups", "rules", "removed", "preserved")})
		self.assertEqual(self.values(), before)
		self.framework.get_all.assert_not_called()
		self.framework.db.set_global.assert_not_called()

	def test_missing_or_customized_tax_template_cannot_become_a_default(self):
		self.safe_template.side_effect = lambda company, tax_type, title: (
			None
			if (tax_type, title) == ("Sales", "EU – Waren")
			else self.template_name(company, tax_type, title)
		)
		rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(len(self.tax_rules()), 3 * len(EU_COUNTRIES - {"Austria"}) + 2)
		self.assertFalse(
			any(
				doc.customer_group == "Geschäftskunden – Waren" and doc.shipping_country != "Austria"
				for doc in self.tax_rules()
			)
		)


class TestNativeGroupTaxUpdateSafety(PartyGroupRulesTestCase):
	def test_manual_or_dated_rule_owns_its_existing_native_context_at_any_priority(self):
		for company, priority, from_date in ((self.company, 99, None), (None, 0, "2026-01-01")):
			with self.subTest(company=company, priority=priority, from_date=from_date):
				self.records = {key: doc for key, doc in self.records.items() if key[0] != "Tax Rule"}
				self.globals.pop(f"{rules.RULES_KEY}:{self.company}", None)
				manual = self.add_record(
					"Tax Rule",
					"Manual goods rule",
					company=company,
					tax_type="Sales",
					tax_category="",
					customer_group="Geschäftskunden – Waren",
					shipping_country="Germany",
					sales_tax_template="Private template",
					priority=priority,
					from_date=from_date,
				)
				before = deepcopy(manual.values)
				rules.ensure_party_group_tax_rules(self.company)
				found = [
					doc
					for doc in self.tax_rules()
					if doc.customer_group == "Geschäftskunden – Waren" and doc.shipping_country == "Germany"
				]
				self.assertEqual(found, [manual])
				self.assertEqual(manual.values, before)
				manual.save.assert_not_called()

	def test_customized_app_rule_and_unrelated_legacy_party_rule_are_preserved(self):
		rules.ensure_party_group_tax_rules(self.company)
		managed = self.tax_rules()[0]
		managed.update({"sales_tax_template": "Private tax template", "priority": 30})
		legacy = self.add_record(
			"Tax Rule",
			"KMU Country Tax legacy",
			company=self.company,
			tax_type="Sales",
			customer="Existing customer",
			billing_country="Germany",
			sales_tax_template="Existing choice",
			**{rules.RULE_MARKER: 1},
		)
		before = self.values()
		rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(self.values(), before)
		self.assertIs(self.records[("Tax Rule", legacy.name)], legacy)
		self.framework.delete_doc.assert_not_called()

	def test_existing_eu_rules_survive_customized_disabled_or_unavailable_template(self):
		rules.ensure_party_group_tax_rules(self.company)
		before = self.values()
		self.safe_template.side_effect = lambda company, tax_type, title: (
			None
			if (tax_type, title) == ("Sales", "EU – Waren")
			else self.template_name(company, tax_type, title)
		)
		rules.ensure_party_group_tax_rules(self.company)
		unavailable = {
			doc.name
			for doc in self.tax_rules()
			if doc.customer_group == "Geschäftskunden – Waren" and doc.shipping_country != "Austria"
		}
		self.assertEqual(len(unavailable), len(EU_COUNTRIES - {"Austria"}))
		self.assertEqual(self.values(), before)
		self.framework.delete_doc.assert_not_called()

	def test_existing_rules_survive_owned_leaf_being_converted_to_a_group_branch(self):
		rules.ensure_party_group_tax_rules(self.company)
		self.records[("Customer Group", "Geschäftskunden – Waren")].update({"is_group": 1})
		before = self.values()
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertIn("Customer Group: Geschäftskunden – Waren", report["preserved"])
		self.assertEqual(self.values(), before)
		self.framework.delete_doc.assert_not_called()

	def test_rule_sets_remain_distinct_for_multiple_austrian_companies(self):
		rules.ensure_party_group_tax_rules(self.company)
		rules.ensure_party_group_tax_rules("Second Austrian Company")
		self.assertEqual(len(self.tax_rules()), 8 * len(EU_COUNTRIES - {"Austria"}) + 4)
		self.assertEqual({doc.company for doc in self.tax_rules()}, {self.company, "Second Austrian Company"})
		self.assertIn(f"{rules.RULES_KEY}:{self.company}", self.globals)
		self.assertIn(f"{rules.RULES_KEY}:Second Austrian Company", self.globals)

	def test_oss_requires_company_flag_and_actual_shipping_country_group(self):
		rules.ensure_party_group_tax_rules(self.company)
		self.assertFalse(
			any(
				doc.customer_group == "Privatkunden – Warenversand" and doc.shipping_country == "Germany"
				for doc in self.tax_rules()
			)
		)
		self.oss_enabled = 1
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(len(report["rules"]), 1)
		oss = self.oss_rule()
		self.assertEqual(oss.customer_group, "Privatkunden – Warenversand")
		self.assertEqual(oss.sales_tax_template, self.template_name(self.company, "Sales", "Deutschland"))
		self.assertEqual(oss.billing_country, "")
		self.assertEqual(oss.priority, -10)
		self.assertNotIn(oss.customer_group, ("Privatkunden", "Geschäftskunden"))

	def test_disabling_oss_retires_only_unchanged_registered_rule_and_preserves_manual_rules(self):
		self.oss_enabled = 1
		rules.ensure_party_group_tax_rules(self.company)
		oss = self.oss_rule()
		manual = self.add_record(
			"Tax Rule",
			"Manual OSS",
			company=self.company,
			tax_type="Sales",
			customer="Confirmed customer",
			shipping_country="Germany",
			sales_tax_template="Manual choice",
			**{rules.RULE_MARKER: 1},
		)
		self.oss_enabled = 0
		report = rules.ensure_party_group_tax_rules(self.company)
		self.assertEqual(report["removed"], [oss.name])
		self.assertNotIn(("Tax Rule", oss.name), self.records)
		self.assertIs(self.records[("Tax Rule", manual.name)], manual)
		self.framework.delete_doc.assert_called_once_with("Tax Rule", oss.name, ignore_permissions=True)
		registry = json.loads(self.globals[f"{rules.RULES_KEY}:{self.company}"])
		self.assertNotIn(oss.name, registry)

	def test_missing_oss_template_does_not_retire_rule_while_company_flag_remains_enabled(self):
		self.oss_enabled = 1
		rules.ensure_party_group_tax_rules(self.company)
		oss = self.oss_rule()
		self.safe_template.side_effect = lambda company, tax_type, title: (
			None
			if (tax_type, title) == ("Sales", "Deutschland")
			else self.template_name(company, tax_type, title)
		)
		rules.ensure_party_group_tax_rules(self.company)
		self.assertIs(self.records[("Tax Rule", oss.name)], oss)
		self.framework.delete_doc.assert_not_called()

	def test_disabling_oss_preserves_customized_registered_rule(self):
		for custom_field in (False, True):
			with self.subTest(custom_field=custom_field):
				self.oss_enabled = 1
				rules.ensure_party_group_tax_rules(self.company)
				oss = self.oss_rule()
				if custom_field:
					oss.custom_fields = [SimpleNamespace(fieldname="custom_business_unit")]
					oss.update({"custom_business_unit": "Division A"})
				else:
					oss.update({"priority": 50})
				self.oss_enabled = 0
				report = rules.ensure_party_group_tax_rules(self.company)
				self.assertIn(oss.name, report["preserved"])
				self.assertIs(self.records[("Tax Rule", oss.name)], oss)
				self.framework.delete_doc.assert_not_called()
				if not custom_field:
					oss.update({"priority": -10})


class TestSafeNativeGroupTemplate(unittest.TestCase):
	def test_only_active_category_free_unchanged_native_template_is_eligible(self):
		from kmu_erp_austria.setup.tax_templates import document_template_title

		for tax_type, title in (
			("Sales", "EU – Waren"),
			("Sales", "EU – Dienstleistungen"),
			("Purchase", "EU – Waren"),
			("Purchase", "EU – Dienstleistungen"),
			("Sales", "Österreich"),
			("Sales", "Deutschland"),
			*((kind, title) for _flag, kind, _group, title in rules.THIRD_COUNTRY_CASES),
		):
			for exists, unchanged in ((False, True), (True, False), (True, True)):
				with self.subTest(tax_type=tax_type, title=title, exists=exists, unchanged=unchanged):
					with (
						patch.object(rules, "frappe") as framework,
						patch.object(rules, "_document_template_matches", return_value=unchanged) as matches,
					):
						framework.db.get_value.return_value = "Verified template" if exists else None
						native = framework.get_doc.return_value
						self.assertEqual(
							rules.safe_group_template("AT", tax_type, title),
							"Verified template" if exists and unchanged else None,
						)
						framework.db.get_value.assert_called_once_with(
							f"{tax_type} Taxes and Charges Template",
							{
								"company": "AT",
								"title": document_template_title(tax_type, title),
								"disabled": 0,
								"tax_category": ["is", "not set"],
							},
							"name",
						)
						if exists:
							self.assertEqual(matches.call_args.args[:3], (native, "AT", tax_type))
							self.assertEqual(
								matches.call_args.args[3]["title"], document_template_title(tax_type, title)
							)
						else:
							framework.get_doc.assert_not_called()
							matches.assert_not_called()
