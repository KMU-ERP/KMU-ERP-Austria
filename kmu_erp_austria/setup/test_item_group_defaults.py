"""Regression tests for native, non-destructive Austrian Item Group defaults."""

import csv
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.setup import item_group_defaults as setup

DATA_PATH = Path(__file__).resolve().parents[1] / "data"


class Row(frappe._dict):
	def set(self, field, value):
		self[field] = value


class GroupDocument:
	def __init__(self, name, *, taxes=(), defaults=(), parent="Products", is_group=0):
		self.name = self.item_group_name = name
		self.parent_item_group = parent
		self.is_group = is_group
		self.taxes = [Row(row) for row in taxes]
		self.item_group_defaults = [Row(row) for row in defaults]
		self.save = Mock()
		self.insert = Mock()

	def get(self, field, default=None):
		return getattr(self, field, default)

	def append(self, field, row):
		getattr(self, field).append(Row(row))

	def remove(self, row):
		self.taxes.remove(row)


class TestItemGroupSeedData(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.groups = json.loads((DATA_PATH / "item_groups.json").read_text(encoding="utf8"))
		cls.by_group = {group["item_group_name"]: group for group in cls.groups}
		with (DATA_PATH / "item_group_defaults.csv").open(encoding="utf8", newline="") as source:
			cls.defaults = {row["Item Group"]: row for row in csv.DictReader(source, delimiter=";")}

	def test_json_reader_rejects_unbundled_or_traversal_filenames_before_resolving_paths(self):
		with patch.object(setup, "frappe") as framework:
			for filename in ("../site_config.json", "/etc/passwd", "unrelated.json"):
				with self.subTest(filename=filename), self.assertRaises(ValueError):
					setup._read_json(filename)
			framework.get_app_path.assert_not_called()

	def test_seed_cannot_overwrite_child_tables_through_fixture_import(self):
		self.assertFalse((DATA_PATH.parent / "fixtures" / "item_group.json").exists())
		seen = set()
		for group in self.groups:
			with self.subTest(group=group["item_group_name"]):
				self.assertEqual(set(group), {"doctype", "item_group_name", "parent_item_group", "is_group"})
				if group["parent_item_group"]:
					self.assertIn(group["parent_item_group"], seen)
				seen.add(group["item_group_name"])

	def test_mixed_parents_have_no_blanket_tax_templates(self):
		for name in (
			"Products",
			"Services",
			"Consumable",
			"Raw Material",
			"Sub Assemblies",
			"Grundnahrungsmittel",
			"Milch & Milchmischgetränke",
			"Bücher & Druckerzeugnisse",
			"Kunstgegenstände & Sammlerstücke",
			"Landwirtschaftliche Produkte & Futtermittel",
			"Lebende Tiere & Pflanzen",
			"Gemeinnützige Leistungen",
			"Kranken- & Pflegeanstalten",
			"Kulturelle Leistungen Theater Museum",
			"Vermietung Gewerblich",
		):
			with self.subTest(group=name):
				row = self.defaults.get(name, {})
				self.assertFalse(any(row.get(category) for category in setup.TAX_CATEGORIES))

	def test_goods_have_separate_native_purchase_and_sales_assignments(self):
		row = self.defaults["Arzneimittel"]
		self.assertEqual(row["AT Verkauf"], "AT Verkauf 10%")
		self.assertEqual(row["DE OSS Verkauf"], "DE OSS 19%")
		self.assertEqual(row["AT Einkauf"], "AT Einkauf 10%")
		self.assertEqual(row["EU Waren Einkauf"], "EU Erwerb 10%")
		self.assertEqual(row["EU Dienstleistung Einkauf"], "")

	def test_services_do_not_infer_oss_or_supplier_tax_from_own_sales(self):
		for name, row in self.defaults.items():
			parent = self.by_group[name]["parent_item_group"]
			if parent != "Services":
				continue
			with self.subTest(group=name):
				if name != "Elektronische Publikation":
					self.assertEqual(row["DE OSS Verkauf"], "")
				self.assertEqual(row["AT Einkauf"], "")
				self.assertEqual(row["EU Waren Einkauf"], "")
				self.assertEqual(row["EU Dienstleistung Einkauf"], "")
		self.assertEqual(self.defaults["Elektronische Publikation"]["DE OSS Verkauf"], "DE OSS 7%")
		self.assertEqual(self.by_group["Speisen in der Gastronomie"]["parent_item_group"], "Services")
		self.assertEqual(
			self.defaults["Dienstleistungsbezug 13%"]["EU Dienstleistung Einkauf"],
			"EU Dienstleistung Einkauf 13%",
		)

	def test_four_point_nine_subgroups_are_explicit_and_have_no_invented_revenue_account(self):
		for row in self.defaults.values():
			if row["AT Verkauf"] == "AT Verkauf 4,9%":
				self.assertIn("4,9%", row["Item Group"])
				self.assertEqual(row["AT Einkauf"], "AT Einkauf 4,9%")
				self.assertEqual(row["EU Waren Einkauf"], "EU Erwerb 4,9%")
				self.assertEqual(row["Revenue Account"], "")

	def test_plant_based_drinks_use_standard_rate_and_accounts(self):
		row = self.defaults["Milch & Milchmischgetränke (pflanzlich)"]
		self.assertEqual((row["Revenue Account"], row["Expense Account"]), ("4000", "5000"))
		self.assertEqual(row["AT Verkauf"], "AT Verkauf 20%")
		self.assertEqual(row["DE OSS Verkauf"], "DE OSS 19%")

	def test_every_seed_assignment_has_a_readable_canonical_category_and_template(self):
		from kmu_erp_austria.setup import tax_templates

		titles = {template["title"] for template in tax_templates.ITEM_TAX_TEMPLATES}
		for name, row in self.defaults.items():
			for category in setup.TAX_CATEGORIES:
				with self.subTest(group=name, category=category):
					self.assertIn(category, tax_templates.TAX_CATEGORIES)
					if row[category]:
						self.assertIn(row[category], titles)
						self.assertNotIn("_", row[category])

	def test_special_purchase_groups_only_assign_their_explicit_business_category(self):
		for name, category, title in (
			("Reverse Charge Einkauf 20%", "RC Einkauf", "RC Einkauf 20%"),
			("Einkauf mit deutscher Vorsteuer 19%", "DE Einkauf", "DE Einkauf 19%"),
			("Einkauf mit deutscher Vorsteuer 7%", "DE Einkauf", "DE Einkauf 7%"),
		):
			with self.subTest(group=name):
				row = self.defaults[name]
				self.assertEqual(self.by_group[name]["parent_item_group"], "Einkauf Sonderfälle")
				self.assertEqual(
					{key: row[key] for key in setup.TAX_CATEGORIES if row[key]}, {category: title}
				)
				self.assertEqual((row["Revenue Account"], row["Expense Account"]), ("", ""))
		self.assertTrue(self.by_group["Einkauf Sonderfälle"]["is_group"])
		self.assertFalse(
			any(self.defaults["Einkauf Sonderfälle"].get(category) for category in setup.TAX_CATEGORIES)
		)


class TestItemGroupDefaultPreservation(unittest.TestCase):
	def setUp(self):
		self.frappe = self.enterContext(patch.object(setup, "frappe"))
		self.enterContext(patch.object(setup, "_", side_effect=lambda message: message))
		self.company = "Austria A"
		self.group = GroupDocument("Arzneimittel")
		self.frappe.db.exists.return_value = True
		self.frappe.db.get_value.side_effect = self.value
		self.templates = {}

	def value(self, doctype, name_or_filters, field="name", **kwargs):
		if doctype == "Item Tax Template":
			if isinstance(name_or_filters, dict):
				return f"{name_or_filters['title']} - {name_or_filters['company']}"
			return self.templates.get(name_or_filters, {}).get(field)
		if doctype == "Account":
			if isinstance(name_or_filters, dict):
				return f"Account {name_or_filters['account_number']} ({name_or_filters['company']})"
			if field == "account_number":
				return name_or_filters.split(" - ", 1)[0]
			return frappe._dict(account_number=name_or_filters.split(" - ", 1)[0], company=self.company)
		return None

	def legacy(self, *, valid_from=None, minimum=0, maximum=0, tax_rate=10, title="AT USt 10%"):
		template = frappe._dict(
			title=title,
			company=self.company,
			disabled=0,
			taxes=[
				frappe._dict(tax_type="35010 - A", tax_rate=tax_rate),
				frappe._dict(tax_type="25010 - A", tax_rate=tax_rate),
			],
		)
		self.templates["Legacy A"] = template
		self.frappe.get_doc.return_value = template
		self.group.taxes = [
			Row(
				item_tax_template="Legacy A",
				tax_category="Österreich",
				valid_from=valid_from,
				minimum_net_rate=minimum,
				maximum_net_rate=maximum,
			)
		]
		return {"taxes": {"Österreich": "AT USt 10%"}}

	def test_assignment_uses_company_title_lookup_and_is_idempotent(self):
		self.assertTrue(setup._assign_tax(self.group, self.company, "AT Einkauf", "AT Einkauf 10%"))
		template = self.group.taxes[0].item_tax_template
		self.templates[template] = {"company": self.company}
		self.assertFalse(setup._assign_tax(self.group, self.company, "AT Einkauf", "AT Einkauf 10%"))
		self.assertEqual(len(self.group.taxes), 1)
		self.assertNotIn("company", self.group.taxes[0])

	def test_existing_custom_or_dated_assignment_prevents_competing_same_company_rows(self):
		self.group.taxes = [
			Row(
				item_tax_template="Custom",
				tax_category="AT Verkauf",
				valid_from="2026-07-01",
				maximum_net_rate=80,
			)
		]
		self.templates["Custom"] = {"company": self.company}
		original = dict(self.group.taxes[0])
		self.assertFalse(setup._assign_tax(self.group, self.company, "AT Verkauf", "AT Verkauf 10%"))
		self.assertEqual(dict(self.group.taxes[0]), original)

	def test_separate_company_can_share_category_without_overwriting_other_company(self):
		self.group.taxes = [Row(item_tax_template="Other Company", tax_category="AT Verkauf")]
		self.templates["Other Company"] = {"company": "Austria B"}
		self.assertTrue(setup._assign_tax(self.group, self.company, "AT Verkauf", "AT Verkauf 10%"))
		self.assertEqual(self.group.taxes[0].item_tax_template, "Other Company")
		self.assertEqual(len(self.group.taxes), 2)

	def test_pristine_legacy_group_tax_is_removed_but_other_company_rows_remain(self):
		legacy = self.legacy()
		self.group.taxes.append(Row(item_tax_template="Company B", tax_category="Österreich"))
		self.templates["Company B"] = {"company": "Austria B"}
		self.assertEqual(setup._remove_legacy_group_taxes(self.group, self.company, legacy), (True, set()))
		self.assertEqual(len(self.group.taxes), 1)
		self.assertEqual(self.group.taxes[0].item_tax_template, "Company B")

	def test_custom_legacy_rate_dates_and_limits_are_preserved_and_block_new_defaults(self):
		for options in (
			{"valid_from": "2026-07-01"},
			{"minimum": 1},
			{"maximum": 80},
			{"tax_rate": 0},
			{"title": "Custom AT"},
		):
			with self.subTest(options=options):
				legacy = self.legacy(**options)
				before = dict(self.group.taxes[0])
				changed, blocked = setup._remove_legacy_group_taxes(self.group, self.company, legacy)
				self.assertFalse(changed)
				self.assertIn("AT Verkauf", blocked)
				self.assertEqual(dict(self.group.taxes[0]), before)

	def test_custom_account_defaults_are_not_overwritten(self):
		self.group.item_group_defaults = [
			Row(company=self.company, income_account="Custom income", expense_account="Custom expense")
		]
		spec = {"Revenue Account": "4030", "Expense Account": "5030"}
		self.assertFalse(setup._assign_accounts(self.group, self.company, spec, {}))
		self.assertEqual(self.group.item_group_defaults[0].income_account, "Custom income")

	def test_accounts_are_resolved_by_number_instead_of_translated_name(self):
		self.assertTrue(
			setup._assign_accounts(
				self.group, self.company, {"Revenue Account": "4030", "Expense Account": "5030"}, {}
			)
		)
		self.assertEqual(self.group.item_group_defaults[0].income_account, "Account 4030 (Austria A)")
		self.frappe.db.get_value.assert_any_call(
			"Account",
			{"company": self.company, "account_number": "4030", "is_group": 0, "disabled": 0},
			"name",
		)

	def test_disabled_accounts_are_not_new_defaults_and_existing_custom_choices_remain(self):
		original_lookup = self.frappe.db.get_value.side_effect
		self.frappe.db.get_value.side_effect = (
			lambda doctype, filters, field="name", **kwargs: None
			if doctype == "Account" and isinstance(filters, dict) and filters.get("disabled") == 0
			else original_lookup(doctype, filters, field, **kwargs)
		)
		spec = {"Revenue Account": "4030", "Expense Account": "5030"}
		self.assertFalse(setup._assign_accounts(self.group, self.company, spec, {}))
		self.assertEqual(self.group.item_group_defaults, [])
		self.group.item_group_defaults = [
			Row(
				company=self.company,
				income_account="Existing disabled custom income",
				expense_account="Custom expense",
			)
		]
		self.assertFalse(setup._assign_accounts(self.group, self.company, spec, {}))
		self.assertEqual(self.group.item_group_defaults[0].income_account, "Existing disabled custom income")

	def test_only_recognized_unmodified_plant_drink_accounts_are_corrected(self):
		self.group.name = "Milch & Milchmischgetränke (pflanzlich)"
		legacy = {"income_account_number": "4030", "expense_account_number": "5030"}
		self.group.item_group_defaults = [
			Row(
				company=self.company,
				income_account="Account 4030 (Austria A)",
				expense_account="Account 5030 (Austria A)",
			)
		]
		self.assertTrue(
			setup._assign_accounts(
				self.group, self.company, {"Revenue Account": "4000", "Expense Account": "5000"}, legacy
			)
		)
		self.assertEqual(self.group.item_group_defaults[0].income_account, "Account 4000 (Austria A)")
		self.group.item_group_defaults[0].income_account = "Custom income"
		self.assertFalse(
			setup._assign_accounts(
				self.group, self.company, {"Revenue Account": "4000", "Expense Account": "5000"}, legacy
			)
		)

	def test_custom_fields_and_additional_account_defaults_prevent_plant_account_replacement(self):
		self.group.name = "Milch & Milchmischgetränke (pflanzlich)"
		legacy = {"income_account_number": "4030", "expense_account_number": "5030"}
		for field in (
			"default_price_list",
			"default_discount_account",
			"deferred_revenue_account",
			"custom_routing",
		):
			with self.subTest(field=field):
				row = Row(
					company=self.company,
					income_account="Account 4030 (Austria A)",
					expense_account="Account 5030 (Austria A)",
				)
				row[field] = "Individual configuration"
				if field.startswith("custom_"):
					row.meta = SimpleNamespace(get_custom_fields=lambda: [SimpleNamespace(fieldname=field)])
				self.group.item_group_defaults = [row]
				before = dict(row)
				self.assertFalse(
					setup._assign_accounts(
						self.group,
						self.company,
						{"Revenue Account": "4000", "Expense Account": "5000"},
						legacy,
					)
				)
				self.assertEqual(dict(row), before)

	def test_custom_fields_on_legacy_row_template_or_detail_preserve_all_configuration(self):
		for target in ("row", "template", "detail"):
			with self.subTest(target=target):
				legacy = self.legacy()
				template = self.templates["Legacy A"]
				doc = {"row": self.group.taxes[0], "template": template, "detail": template.taxes[0]}[target]
				doc.custom_scope = "Company-specific treatment"
				doc.meta = SimpleNamespace(
					get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_scope")]
				)
				before = [dict(row) for row in self.group.taxes]
				modified, blocked = setup._remove_legacy_group_taxes(self.group, self.company, legacy)
				self.assertFalse(modified)
				self.assertIn("AT Verkauf", blocked)
				self.assertEqual([dict(row) for row in self.group.taxes], before)
				self.assertEqual(
					setup._direct_legacy_tax_targets(
						frappe._dict(item_group="Services"), self.group.taxes[0], template, "Österreich"
					),
					[],
				)

	def test_group_checks_all_legacy_rows_before_removing_pristine_row(self):
		legacy = self.legacy()
		custom = frappe._dict(title="Custom AT", company=self.company, taxes=[], disabled=0)
		self.templates["Custom legacy"] = custom
		self.group.taxes.append(
			Row(item_tax_template="Custom legacy", tax_category="Österreich", valid_from="2027-01-01")
		)
		self.frappe.get_doc.side_effect = lambda doctype, name: self.templates[name]
		for reverse in (False, True):
			with self.subTest(reverse=reverse):
				if reverse:
					self.group.taxes.reverse()
				before = [dict(row) for row in self.group.taxes]
				self.assertEqual(
					setup._remove_legacy_group_taxes(self.group, self.company, legacy),
					(False, setup.LEGACY_AT_CATEGORIES),
				)
				self.assertEqual([dict(row) for row in self.group.taxes], before)

	def test_public_setup_scopes_companies_and_does_not_commit(self):
		self.frappe.get_all.return_value = ["Austria A", "Germany"]
		self.frappe.db.get_value.side_effect = (
			lambda doctype, company, field: "Austria" if company == "Austria A" else "Germany"
		)
		with (
			patch.object(setup, "ensure_item_groups"),
			patch.object(setup, "_assign_defaults") as assign,
			patch.object(setup, "migrate_legacy_item_taxes") as migrate,
		):
			setup.import_item_group_defaults()
		assign.assert_called_once_with("Austria A")
		migrate.assert_called_once_with("Austria A")
		self.frappe.db.commit.assert_not_called()

	def test_direct_purchase_only_template_retains_purchase_intent(self):
		self.legacy(title="AT VSt 20%", tax_rate=20)
		template = self.templates["Legacy A"]
		template.taxes = [frappe._dict(tax_type="25020 - A", tax_rate=20)]
		item = frappe._dict(item_group="Custom Group", is_stock_item=0)
		self.assertEqual(
			setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"),
			[
				("AT Einkauf", "AT Einkauf 20%"),
			],
		)
		item.is_stock_item = 1
		self.assertEqual(
			setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"),
			[
				("AT Einkauf", "AT Einkauf 20%"),
				("EU Waren Einkauf", "EU Erwerb 20%"),
			],
		)

	def test_direct_shared_legacy_rate_is_preserved_separately_for_sales_and_purchase(self):
		self.legacy()
		template = self.templates["Legacy A"]
		item = frappe._dict(item_group="Services", is_stock_item=0)
		self.assertEqual(
			setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"),
			[
				("AT Verkauf", "AT Verkauf 10%"),
				("AT Einkauf", "AT Einkauf 10%"),
			],
		)
		item.is_stock_item = 1
		self.assertIn(
			("EU Waren Einkauf", "EU Erwerb 10%"),
			setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"),
		)

	def test_live_legacy_at_output_placeholders_and_matching_input_are_recognized(self):
		item = frappe._dict(item_group="Services", is_stock_item=0)
		for rate in (20, 13, 10):
			with self.subTest(rate=rate):
				self.legacy(title=f"AT USt {rate}%", tax_rate=rate)
				template = self.templates["Legacy A"]
				template.taxes = [
					frappe._dict(tax_type=f"350{value:02d} - A", tax_rate=rate if value == rate else 0)
					for value in (20, 13, 10, 0)
				]
				template.taxes.append(frappe._dict(tax_type=f"250{rate:02d} - A", tax_rate=rate))
				self.assertEqual(
					setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"),
					[
						("AT Verkauf", f"AT Verkauf {rate}%"),
						("AT Einkauf", f"AT Einkauf {rate}%"),
					],
				)
				template.taxes[0].tax_rate = 7
				self.assertEqual(
					setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"), []
				)

	def test_live_purchase_only_placeholder_shape_keeps_purchase_intent(self):
		self.legacy(title="AT VSt 20%", tax_rate=20)
		template = self.templates["Legacy A"]
		template.taxes = [
			frappe._dict(tax_type=f"250{value:02d} - A", tax_rate=20 if value == 20 else 0)
			for value in (0, 10, 13, 20)
		]
		item = frappe._dict(item_group="Custom Group", is_stock_item=0)
		self.assertEqual(
			setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"),
			[
				("AT Einkauf", "AT Einkauf 20%"),
			],
		)
		template.taxes.pop(0)
		self.assertEqual(
			setup._direct_legacy_tax_targets(item, self.group.taxes[0], template, "Österreich"), []
		)

	def test_direct_item_migration_keeps_legacy_choice_when_custom_target_is_not_equivalent(self):
		self.legacy()
		template = self.templates["Legacy A"]
		self.group.item_group = "Services"
		self.group.is_stock_item = 0
		self.group.taxes.append(
			Row(item_tax_template="Custom", tax_category="AT Verkauf", valid_from="2026-07-01")
		)
		self.templates["Custom"] = {"company": self.company}
		self.frappe.get_all.return_value = [self.group.name]
		self.frappe.get_doc.side_effect = lambda doctype, name: self.group if doctype == "Item" else template
		before = [dict(row) for row in self.group.taxes]
		result = setup.migrate_legacy_item_taxes(self.company)
		self.assertEqual(
			result,
			{"changed": [], "unresolved": [{"item": self.group.name, "item_tax_template": "Legacy A"}]},
		)
		self.assertEqual([dict(row) for row in self.group.taxes], before)
		self.group.save.assert_not_called()
		self.frappe.db.commit.assert_not_called()
		self.assertEqual(setup.migrate_legacy_item_taxes(self.company), result)

	def test_existing_equivalent_undated_target_allows_safe_direct_migration(self):
		self.legacy()
		template = self.templates["Legacy A"]
		self.group.item_group = "Services"
		self.group.taxes.append(
			Row(item_tax_template="AT Verkauf 10% - Austria A", tax_category="AT Verkauf")
		)
		self.templates["AT Verkauf 10% - Austria A"] = {"company": self.company}
		self.frappe.get_all.return_value = [self.group.name]
		self.frappe.get_doc.side_effect = lambda doctype, name: self.group if doctype == "Item" else template
		result = setup.migrate_legacy_item_taxes(self.company)
		self.assertEqual(result, {"changed": [self.group.name], "unresolved": []})
		self.assertEqual([row.tax_category for row in self.group.taxes], ["AT Verkauf", "AT Einkauf"])
		self.group.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(setup.migrate_legacy_item_taxes(self.company), {"changed": [], "unresolved": []})
		self.group.save.assert_called_once()

	def test_dated_limited_or_custom_equivalent_target_keeps_direct_legacy_available(self):
		for field, value in (
			("valid_from", "2027-01-01"),
			("minimum_net_rate", 1),
			("maximum_net_rate", 50),
			("custom_scope", "Individual"),
		):
			with self.subTest(field=field):
				self.legacy()
				template = self.templates["Legacy A"]
				self.group.item_group = "Services"
				row = Row(
					item_tax_template="AT Verkauf 10% - Austria A",
					tax_category="AT Verkauf",
					**{field: value},
				)
				if field.startswith("custom_"):
					row.meta = SimpleNamespace(get_custom_fields=lambda: [SimpleNamespace(fieldname=field)])
				self.group.taxes.append(row)
				self.templates[row.item_tax_template] = {"company": self.company}
				self.frappe.get_all.return_value = [self.group.name]
				self.frappe.get_doc.side_effect = (
					lambda doctype, name: self.group if doctype == "Item" else template
				)
				before = [dict(tax) for tax in self.group.taxes]
				result = setup.migrate_legacy_item_taxes(self.company)
				self.assertFalse(result["changed"])
				self.assertEqual(len(result["unresolved"]), 1)
				self.assertEqual([dict(tax) for tax in self.group.taxes], before)
				self.group.save.assert_not_called()

	def test_multiple_legacy_item_choices_are_not_collapsed_to_first_rate(self):
		self.legacy()
		other = frappe._dict(
			title="AT USt 20%",
			company=self.company,
			disabled=0,
			taxes=[frappe._dict(tax_type="35020 - A", tax_rate=20)],
		)
		self.templates["Legacy other"] = other
		self.group.taxes.append(Row(item_tax_template="Legacy other", tax_category="Österreich"))
		self.group.item_group = "Services"
		self.frappe.get_all.return_value = [self.group.name]
		self.frappe.get_doc.side_effect = (
			lambda doctype, name: self.group if doctype == "Item" else self.templates[name]
		)
		before = [dict(row) for row in self.group.taxes]
		result = setup.migrate_legacy_item_taxes(self.company)
		self.assertFalse(result["changed"])
		self.assertEqual(
			[row["item_tax_template"] for row in result["unresolved"]], ["Legacy A", "Legacy other"]
		)
		self.assertEqual([dict(row) for row in self.group.taxes], before)
		self.group.save.assert_not_called()

	def test_other_company_legacy_item_choice_does_not_block_or_change_this_company(self):
		self.legacy()
		self.group.item_group = "Services"
		foreign = frappe._dict(title="AT USt 20%", company="Austria B", disabled=0, taxes=[])
		self.templates["Foreign legacy"] = foreign
		foreign_row = Row(
			item_tax_template="Foreign legacy", tax_category="Österreich", valid_from="2027-01-01"
		)
		self.group.taxes.append(foreign_row)
		self.frappe.get_all.return_value = [self.group.name]
		self.frappe.get_doc.side_effect = (
			lambda doctype, name: self.group if doctype == "Item" else self.templates[name]
		)
		before = dict(foreign_row)
		result = setup.migrate_legacy_item_taxes(self.company)
		self.assertEqual(result, {"changed": [self.group.name], "unresolved": []})
		self.assertEqual(dict(foreign_row), before)
		self.assertEqual(
			[row.tax_category for row in self.group.taxes], ["Österreich", "AT Verkauf", "AT Einkauf"]
		)
		self.assertIs(self.group.taxes[0], foreign_row)
		self.group.save.assert_called_once_with(ignore_permissions=True)

	def test_incomplete_replacement_keeps_legacy_direct_item_row(self):
		self.legacy()
		template = self.templates["Legacy A"]
		self.group.item_group = "Services"
		self.group.is_stock_item = 0
		self.frappe.get_all.return_value = [self.group.name]
		self.frappe.get_doc.side_effect = lambda doctype, name: self.group if doctype == "Item" else template
		original_lookup = self.frappe.db.get_value.side_effect
		self.frappe.db.get_value.side_effect = (
			lambda doctype, filters, field="name", **kwargs: None
			if doctype == "Item Tax Template"
			and isinstance(filters, dict)
			and filters["title"] == "AT Einkauf 10%"
			else original_lookup(doctype, filters, field, **kwargs)
		)
		result = setup.migrate_legacy_item_taxes(self.company)
		self.assertEqual(
			result,
			{"changed": [], "unresolved": [{"item": self.group.name, "item_tax_template": "Legacy A"}]},
		)
		self.assertEqual(self.group.taxes[0].item_tax_template, "Legacy A")
		self.group.save.assert_not_called()

	def test_native_group_seeding_promotes_mixed_parent_preserves_custom_location_and_moves_restaurant(self):
		specs = [
			{"item_group_name": "All Item Groups", "parent_item_group": "", "is_group": 1},
			{"item_group_name": "Products", "parent_item_group": "All Item Groups", "is_group": 1},
			{"item_group_name": "Services", "parent_item_group": "All Item Groups", "is_group": 1},
			{"item_group_name": "Grundnahrungsmittel", "parent_item_group": "Products", "is_group": 1},
			{
				"item_group_name": "Grundnahrungsmittel (AT 4,9%, DE 7%)",
				"parent_item_group": "Grundnahrungsmittel",
				"is_group": 0,
			},
			{"item_group_name": "Speisen in der Gastronomie", "parent_item_group": "Services", "is_group": 0},
		]
		registry = {
			"Root": GroupDocument("Root", parent="", is_group=1),
			"Products": GroupDocument("Products", parent="Root", is_group=1),
			"Services": GroupDocument("Services", parent="Root", is_group=1),
			"Grundnahrungsmittel": GroupDocument("Grundnahrungsmittel", parent="Custom location"),
			"Speisen in der Gastronomie": GroupDocument("Speisen in der Gastronomie"),
		}

		def document(payload, name=None):
			if name is not None:
				return registry[name]
			doc = GroupDocument(
				payload["item_group_name"], parent=payload["parent_item_group"], is_group=payload["is_group"]
			)
			doc.insert.side_effect = lambda **kwargs: registry.setdefault(doc.name, doc)
			return doc

		self.frappe.get_all.return_value = [
			frappe._dict(name=name, parent_item_group=doc.parent_item_group) for name, doc in registry.items()
		]
		self.frappe.db.exists.side_effect = lambda doctype, name: name in registry
		self.frappe.get_doc.side_effect = document
		with patch.object(setup, "_read_json", return_value=specs):
			setup.ensure_item_groups()
			setup.ensure_item_groups()
		self.assertEqual(registry["Grundnahrungsmittel"].parent_item_group, "Custom location")
		self.assertTrue(registry["Grundnahrungsmittel"].is_group)
		registry["Grundnahrungsmittel"].save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(registry["Speisen in der Gastronomie"].parent_item_group, "Services")
		registry["Speisen in der Gastronomie"].save.assert_called_once_with(ignore_permissions=True)
		registry["Grundnahrungsmittel (AT 4,9%, DE 7%)"].insert.assert_called_once_with(
			ignore_permissions=True
		)
		self.frappe.db.commit.assert_not_called()


class TestPartialItemGroupDefaultAssignments(unittest.TestCase):
	def setUp(self):
		from kmu_erp_austria.setup.tax_templates import ITEM_TAX_TEMPLATES

		self.frappe = self.enterContext(patch.object(setup, "frappe"))
		self.enterContext(patch.object(setup, "_", side_effect=lambda message: message))
		self.messages = self.enterContext(patch.object(setup.click, "echo"))
		self.company = "Austria A"
		self.group = GroupDocument("Arzneimittel")
		self.groups = {self.group.name: self.group}
		self.templates = {}
		self.disabled_categories = set()
		self.missing_categories = set()
		self.legacy_defaults = []
		self.enterContext(
			patch.object(setup, "_read_json", side_effect=lambda filename: self.legacy_defaults)
		)
		for template in ITEM_TAX_TEMPLATES:
			self.template(template["title"])
		self.frappe.db.exists.side_effect = self.exists
		self.frappe.db.get_value.side_effect = self.value
		self.frappe.get_doc.side_effect = self.document
		temporary = tempfile.TemporaryDirectory()
		self.addCleanup(temporary.cleanup)
		self.csv_path = Path(temporary.name) / "defaults.csv"
		self.frappe.get_app_path.return_value = str(self.csv_path)

	def template(self, title, *, disabled=0):
		name = f"{title} - {self.company}"
		self.templates[name] = frappe._dict(
			name=name, title=title, company=self.company, disabled=disabled, taxes=[]
		)
		return self.templates[name]

	def exists(self, doctype, name):
		if doctype == "Item Group":
			return name in self.groups
		if doctype == "Tax Category":
			return name not in self.missing_categories
		return False

	def value(self, doctype, name_or_filters, field="name", **kwargs):
		if doctype == "Tax Category":
			self.assertEqual(field, "disabled")
			return name_or_filters in self.disabled_categories
		if doctype == "Item Tax Template":
			if isinstance(name_or_filters, dict):
				template = self.templates.get(f"{name_or_filters['title']} - {name_or_filters['company']}")
				return template.name if template and not template.disabled else None
			return self.templates.get(name_or_filters, {}).get(field)
		if doctype == "Account" and isinstance(name_or_filters, str):
			return frappe._dict(account_number=name_or_filters.split(" - ", 1)[0], company=self.company)
		return None

	def document(self, doctype, name):
		return self.groups[name] if doctype == "Item Group" else self.templates[name]

	def csv(self, **taxes):
		with self.csv_path.open("w", encoding="utf8", newline="") as source:
			writer = csv.DictWriter(
				source,
				fieldnames=["Item Group", "Revenue Account", "Expense Account", *setup.TAX_CATEGORIES],
				delimiter=";",
			)
			writer.writeheader()
			writer.writerow({"Item Group": self.group.name, **taxes})

	def legacy(self, *, valid_from=None):
		template = self.template("AT USt 10%")
		template.taxes = [
			frappe._dict(tax_type="35010 - A", tax_rate=10),
			frappe._dict(tax_type="25010 - A", tax_rate=10),
		]
		row = Row(item_tax_template=template.name, tax_category="Österreich", valid_from=valid_from)
		self.group.taxes = [row]
		self.legacy_defaults = [{"item_group": self.group.name, "taxes": {"Österreich": "AT USt 10%"}}]
		return row

	def test_missing_target_does_not_block_available_category_assignments(self):
		del self.templates[f"AT Einkauf 10% - {self.company}"]
		self.csv(
			**{"AT Verkauf": "AT Verkauf 10%", "DE OSS Verkauf": "DE OSS 19%", "AT Einkauf": "AT Einkauf 10%"}
		)
		setup._assign_defaults(self.company)
		self.assertEqual([row.tax_category for row in self.group.taxes], ["AT Verkauf", "DE OSS Verkauf"])
		self.group.save.assert_called_once_with(ignore_permissions=True)
		message = self.messages.call_args.args[0]
		for value in (self.company, self.group.name, "AT Einkauf", "AT Einkauf 10%"):
			self.assertIn(value, message)
		self.frappe.db.commit.assert_not_called()

	def test_partial_replacement_keeps_pristine_legacy_until_all_targets_are_available(self):
		legacy = self.legacy()
		before = dict(legacy)
		missing = self.templates.pop(f"AT Einkauf 10% - {self.company}")
		self.csv(
			**{
				"AT Verkauf": "AT Verkauf 10%",
				"AT Einkauf": "AT Einkauf 10%",
				"EU Waren Einkauf": "EU Erwerb 10%",
			}
		)
		setup._assign_defaults(self.company)
		self.assertEqual(
			[row.tax_category for row in self.group.taxes], ["Österreich", "AT Verkauf", "EU Waren Einkauf"]
		)
		self.assertEqual(dict(legacy), before)
		setup._assign_defaults(self.company)
		self.assertEqual(len(self.group.taxes), 3)
		self.group.save.assert_called_once_with(ignore_permissions=True)
		self.templates[missing.name] = missing
		setup._assign_defaults(self.company)
		self.assertEqual(
			{row.tax_category for row in self.group.taxes}, {"AT Verkauf", "AT Einkauf", "EU Waren Einkauf"}
		)
		self.assertEqual(self.group.save.call_count, 2)
		self.assertEqual(self.templates[legacy.item_tax_template].taxes[0].tax_rate, 10)
		setup._assign_defaults(self.company)
		self.assertEqual(self.group.save.call_count, 2)

	def test_custom_legacy_row_still_blocks_its_business_categories_during_partial_setup(self):
		legacy = self.legacy(valid_from="2026-07-01")
		before = dict(legacy)
		del self.templates[f"AT Einkauf 10% - {self.company}"]
		self.csv(
			**{"AT Verkauf": "AT Verkauf 10%", "AT Einkauf": "AT Einkauf 10%", "DE OSS Verkauf": "DE OSS 19%"}
		)
		setup._assign_defaults(self.company)
		self.assertEqual([row.tax_category for row in self.group.taxes], ["Österreich", "DE OSS Verkauf"])
		self.assertEqual(dict(legacy), before)
		self.group.save.assert_called_once_with(ignore_permissions=True)
		setup._assign_defaults(self.company)
		self.group.save.assert_called_once()

	def test_custom_or_dated_target_keeps_legacy_group_choice_available(self):
		for field, value in (
			("valid_from", "2027-01-01"),
			("minimum_net_rate", 1),
			("maximum_net_rate", 50),
			("custom_scope", "Individual"),
		):
			with self.subTest(field=field):
				legacy = self.legacy()
				self.group.save.reset_mock()
				row = Row(
					item_tax_template=f"AT Verkauf 10% - {self.company}",
					tax_category="AT Verkauf",
					**{field: value},
				)
				if field.startswith("custom_"):
					row.meta = SimpleNamespace(get_custom_fields=lambda: [SimpleNamespace(fieldname=field)])
				self.group.taxes.append(row)
				before = [dict(tax) for tax in self.group.taxes]
				self.csv(**{"AT Verkauf": "AT Verkauf 10%", "AT Einkauf": "AT Einkauf 10%"})
				setup._assign_defaults(self.company)
				self.assertEqual([dict(tax) for tax in self.group.taxes[:2]], before)
				self.assertIs(self.group.taxes[0], legacy)
				self.assertEqual(
					[tax.tax_category for tax in self.group.taxes], ["Österreich", "AT Verkauf", "AT Einkauf"]
				)
				self.group.save.assert_called_once_with(ignore_permissions=True)
				setup._assign_defaults(self.company)
				self.group.save.assert_called_once()

	def test_blank_mixed_group_matrix_preserves_legacy_selection_inherited_by_child_articles(self):
		self.group = GroupDocument("Grundnahrungsmittel", parent="Products", is_group=1)
		child = GroupDocument("Existing food subgroup", parent=self.group.name)
		self.groups = {doc.name: doc for doc in (self.group, child)}
		legacy = self.legacy()
		before = dict(legacy)
		self.csv()
		expected = {
			"unresolved": [
				{
					"item_group": self.group.name,
					"tax_category": "Österreich",
					"item_tax_template": legacy.item_tax_template,
				}
			]
		}
		self.assertEqual(setup._assign_defaults(self.company), expected)
		self.assertEqual(setup._assign_defaults(self.company), expected)
		self.assertEqual(self.group.taxes, [legacy])
		self.assertEqual(dict(legacy), before)
		self.group.save.assert_not_called()
		self.frappe.db.commit.assert_not_called()
		self.assertIn("no equivalent group replacement", self.messages.call_args.args[0])
		with patch.object(frappe, "logger", return_value=Mock()):
			from erpnext.stock import get_item_details
		with (
			patch.object(get_item_details.frappe, "get_cached_value", return_value=[0, self.company]),
			patch.object(
				get_item_details.frappe, "get_cached_doc", side_effect=lambda doctype, name: self.groups[name]
			),
			patch("frappe.utils.nestedset.get_ancestors_of", return_value=[self.group.name]),
		):
			ctx = frappe._dict(company=self.company, tax_category="Österreich", posting_date="2026-10-08")
			for group in (self.group, child):
				with self.subTest(group=group.name):
					item = frappe._dict(item_group=group.name, taxes=[])
					self.assertEqual(
						get_item_details.get_item_tax_template(ctx, item), legacy.item_tax_template
					)

	def test_blank_fresh_mixed_group_matrix_adds_no_blanket_tax_or_unresolved_choice(self):
		self.group = GroupDocument("Grundnahrungsmittel", parent="Products", is_group=1)
		self.groups = {self.group.name: self.group}
		self.legacy_defaults = [{"item_group": self.group.name, "taxes": {"Österreich": "AT USt 10%"}}]
		self.csv()
		self.assertEqual(setup._assign_defaults(self.company), {"unresolved": []})
		self.assertEqual(self.group.taxes, [])
		self.group.save.assert_not_called()
		self.messages.assert_not_called()

	def test_disabled_category_is_not_assigned_and_does_not_block_other_available_categories(self):
		self.disabled_categories.add("EU Waren Einkauf")
		self.csv(**{"AT Verkauf": "AT Verkauf 10%", "EU Waren Einkauf": "EU Erwerb 10%"})
		self.assertIsNone(setup._target_template(self.company, "EU Waren Einkauf", "EU Erwerb 10%"))
		setup._assign_defaults(self.company)
		self.assertEqual([row.tax_category for row in self.group.taxes], ["AT Verkauf"])
		self.assertIn("EU Waren Einkauf", self.messages.call_args.args[0])
		self.assertIn("EU Erwerb 10%", self.messages.call_args.args[0])
		self.group.save.assert_called_once_with(ignore_permissions=True)
		self.frappe.throw.assert_not_called()

	def test_disabled_template_keeps_legacy_choice_and_available_assignments_are_repeatable(self):
		legacy = self.legacy()
		self.templates[f"AT Einkauf 10% - {self.company}"].disabled = 1
		self.csv(**{"AT Verkauf": "AT Verkauf 10%", "AT Einkauf": "AT Einkauf 10%"})
		setup._assign_defaults(self.company)
		setup._assign_defaults(self.company)
		self.assertEqual([row.tax_category for row in self.group.taxes], ["Österreich", "AT Verkauf"])
		self.assertIs(self.group.taxes[0], legacy)
		self.assertEqual(self.templates[f"AT Einkauf 10% - {self.company}"].disabled, 1)
		self.group.save.assert_called_once_with(ignore_permissions=True)
		self.frappe.throw.assert_not_called()

	def test_existing_dated_custom_and_disabled_same_category_rows_remain_unchanged(self):
		custom = self.template("Custom sales template", disabled=1)
		self.group.taxes = [
			Row(
				item_tax_template=custom.name,
				tax_category="AT Verkauf",
				valid_from="2026-07-01",
				maximum_net_rate=50,
			)
		]
		before = dict(self.group.taxes[0])
		self.csv(
			**{"AT Verkauf": "AT Verkauf 10%", "RC Einkauf": "RC Einkauf 20%", "DE Einkauf": "DE Einkauf 19%"}
		)
		setup._assign_defaults(self.company)
		self.assertEqual(dict(self.group.taxes[0]), before)
		self.assertEqual(
			[row.tax_category for row in self.group.taxes], ["AT Verkauf", "RC Einkauf", "DE Einkauf"]
		)
		self.assertEqual(custom.disabled, 1)
		self.group.save.assert_called_once_with(ignore_permissions=True)
		setup._assign_defaults(self.company)
		self.group.save.assert_called_once()

	def test_fully_unavailable_targets_preserve_legacy_without_saving_or_reenabling(self):
		legacy = self.legacy()
		self.disabled_categories.add("AT Verkauf")
		self.templates[f"AT Einkauf 10% - {self.company}"].disabled = 1
		self.csv(**{"AT Verkauf": "AT Verkauf 10%", "AT Einkauf": "AT Einkauf 10%"})
		setup._assign_defaults(self.company)
		self.assertEqual(self.group.taxes, [legacy])
		self.group.save.assert_not_called()
		self.assertEqual(self.messages.call_count, 2)
		self.frappe.db.commit.assert_not_called()

	def test_real_special_purchase_seed_rows_assign_only_rc_or_german_purchase_tax(self):
		cases = (
			("Reverse Charge Einkauf 20%", "RC Einkauf", "RC Einkauf 20%"),
			("Einkauf mit deutscher Vorsteuer 19%", "DE Einkauf", "DE Einkauf 19%"),
			("Einkauf mit deutscher Vorsteuer 7%", "DE Einkauf", "DE Einkauf 7%"),
		)
		self.groups = {name: GroupDocument(name, parent="Einkauf Sonderfälle") for name, *_ in cases}
		self.frappe.get_app_path.return_value = str(DATA_PATH / "item_group_defaults.csv")
		setup._assign_defaults(self.company)
		setup._assign_defaults(self.company)
		for name, category, title in cases:
			with self.subTest(group=name):
				doc = self.groups[name]
				self.assertEqual(len(doc.taxes), 1)
				self.assertEqual(
					(doc.taxes[0].tax_category, doc.taxes[0].item_tax_template),
					(category, f"{title} - {self.company}"),
				)
				self.assertEqual(doc.item_group_defaults, [])
				doc.save.assert_called_once_with(ignore_permissions=True)
		self.messages.assert_not_called()
		self.frappe.db.commit.assert_not_called()


class TestNativeItemTaxSelection(unittest.TestCase):
	def test_native_erpnext_selects_direct_item_before_group_by_company_and_category(self):
		with patch.object(frappe, "logger", return_value=Mock()):
			from erpnext.stock import get_item_details

		ctx = frappe._dict(company="Austria A", tax_category="AT Verkauf", posting_date="2026-10-01")
		item = frappe._dict(
			item_group="Arzneimittel", taxes=[Row(item_tax_template="Item custom", tax_category="AT Verkauf")]
		)
		group = GroupDocument(
			"Arzneimittel", taxes=[{"item_tax_template": "AT Verkauf 10% - A", "tax_category": "AT Verkauf"}]
		)
		with (
			patch.object(get_item_details.frappe, "get_cached_value", return_value=[0, "Austria A"]),
			patch.object(get_item_details.frappe, "get_cached_doc", return_value=group) as cached_group,
			patch("frappe.utils.nestedset.get_ancestors_of", return_value=[]),
		):
			self.assertEqual(get_item_details.get_item_tax_template(ctx, item), "Item custom")
			cached_group.assert_not_called()
			item.taxes = []
			self.assertEqual(get_item_details.get_item_tax_template(ctx, item), "AT Verkauf 10% - A")
			ctx.tax_category = "EU Waren Verkauf"
			self.assertIsNone(get_item_details.get_item_tax_template(ctx, item))
			ctx.tax_category = "AT Verkauf"
			ctx.company = "Austria B"
			self.assertIsNone(get_item_details.get_item_tax_template(ctx, item))
