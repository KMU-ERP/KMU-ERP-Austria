"""Migration safety without connecting to or modifying an installed site."""

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.setup import simplified_tax_migration as migration


class DocumentMeta:
	def get_custom_fields(self):
		return []

	def has_field(self, field):
		return field == "disabled"


class Document(frappe._dict):
	def __init__(self, **values):
		super().__init__(**values)
		self.flags = frappe._dict()
		self.setdefault("meta", DocumentMeta())
		self.save = Mock()

	def set(self, field, value):
		self[field] = value

	def append(self, field, row):
		self.setdefault(field, []).append(Document(**row))

	def remove(self, row):
		self.taxes.remove(row)


def report():
	return {key: [] for key in ("items", "masters", "deleted", "disabled", "preserved")}


class MigrationTestCase(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(migration, "frappe"))
		self.framework.LinkExistsError = frappe.LinkExistsError
		self.framework.ValidationError = frappe.ValidationError
		self.framework.generate_hash.return_value = "fixed"
		self.framework.get_doc.side_effect = self.get_document
		self.framework.get_cached_value.side_effect = self.value
		self.docs = {}
		self.accounts = {}
		self.profile = self.enterContext(
			patch(
				"kmu_erp_austria.setup.tax_templates.ensure_item_tax_profile",
				create=True,
				return_value="Österreich 10% - A",
			)
		)
		fields = [
			SimpleNamespace(fieldname=field, fieldtype=kind)
			for field, kind in (
				("company", "Link"),
				("income_account", "Link"),
				("expense_account", "Link"),
				("default_warehouse", "Link"),
				("buying_cost_center", "Link"),
				("selling_cost_center", "Link"),
				("custom_business_unit", "Data"),
				("layout", "Section Break"),
			)
		]
		self.framework.get_meta.return_value = SimpleNamespace(fields=fields)

	def get_document(self, doctype, name):
		return self.docs[(doctype, name)]

	def value(self, doctype, name, fields, **kwargs):
		if doctype == "Company":
			return "Austria"
		if doctype == "Account":
			account = self.accounts.get(name)
			return account if isinstance(fields, list) else account.get(fields) if account else None
		if doctype == "Item Tax Template":
			return self.docs[(doctype, name)].get(fields)
		return None

	def template(self, title, numbers, rate, company="A", name=None):
		name = name or f"{title} - {company}"
		rows = []
		for number in numbers:
			account = f"{number} - {company}"
			self.accounts[account] = frappe._dict(account_number=number, company=company)
			rows.append(Document(tax_type=account, tax_rate=rate))
		doc = Document(doctype="Item Tax Template", name=name, title=title, company=company, taxes=rows)
		self.docs[(doc.doctype, name)] = doc
		return name

	def group(self, name="Arzneimittel", taxes=(), defaults=(), parent=None):
		doc = Document(
			doctype="Item Group",
			name=name,
			parent_item_group=parent,
			taxes=[Document(**row) for row in taxes],
			item_group_defaults=[Document(**row) for row in defaults],
		)
		self.docs[(doc.doctype, name)] = doc
		return doc

	def item(self, group="Arzneimittel", taxes=(), defaults=()):
		doc = Document(
			doctype="Item",
			name="ITEM",
			item_group=group,
			taxes=[Document(**row) for row in taxes],
			item_defaults=[Document(**row) for row in defaults],
		)
		self.docs[(doc.doctype, doc.name)] = doc
		return doc


class TestItemDefaults(MigrationTestCase):
	def test_all_companies_and_custom_default_values_survive_with_item_precedence(self):
		group = self.group(
			defaults=[
				{
					"company": "A",
					"income_account": "4030 - A",
					"expense_account": "5030 - A",
					"default_warehouse": "Warehouse - A",
					"buying_cost_center": "Purchase - A",
					"selling_cost_center": "Sales - A",
					"custom_business_unit": "Division A",
					"layout": "ignored",
				},
				{"company": "B", "expense_account": "Cost - B", "default_warehouse": "Warehouse - B"},
			]
		)
		item = self.item(defaults=[{"company": "A", "income_account": "Own revenue - A"}])
		changes = migration._default_changes(item, group)
		self.assertEqual(len(changes), 2)
		self.assertIs(changes[0][0], item.item_defaults[0])
		self.assertEqual(
			changes[0][1],
			{
				"company": "A",
				"expense_account": "5030 - A",
				"default_warehouse": "Warehouse - A",
				"buying_cost_center": "Purchase - A",
				"selling_cost_center": "Sales - A",
				"custom_business_unit": "Division A",
			},
		)
		self.assertEqual(
			changes[1],
			(None, {"company": "B", "expense_account": "Cost - B", "default_warehouse": "Warehouse - B"}),
		)
		self.assertEqual(item.item_defaults[0].income_account, "Own revenue - A")
		item.save.assert_not_called()

	def test_duplicate_company_defaults_do_not_guess_a_winner(self):
		group = self.group(
			defaults=[
				{"company": "A", "income_account": "First"},
				{"company": "A", "income_account": "Second"},
			]
		)
		with self.assertRaises(migration.UnclearTaxConfiguration):
			migration._default_changes(self.item(), group)

	def test_ancestor_defaults_fill_gaps_without_overriding_child_or_item(self):
		self.group(
			name="Products",
			defaults=[
				{
					"company": "A",
					"income_account": "Parent revenue",
					"expense_account": "Parent cost",
					"default_warehouse": "Parent warehouse",
				},
				{"company": "B", "income_account": "Parent revenue B"},
			],
		)
		group = self.group(parent="Products", defaults=[{"company": "A", "income_account": "Child revenue"}])
		item = self.item(defaults=[{"company": "A", "expense_account": "Own cost"}])
		changes = migration._default_changes(item, group)
		self.assertEqual(
			changes[0][1],
			{"company": "A", "income_account": "Child revenue", "default_warehouse": "Parent warehouse"},
		)
		self.assertEqual(changes[1], (None, {"company": "B", "income_account": "Parent revenue B"}))


class TestItemProfiles(MigrationTestCase):
	def test_country_matrix_is_combined_by_account_without_inventing_missing_cases(self):
		at = self.template("AT Verkauf 10%", ("3500",), 10)
		de = self.template("DE OSS 7%", ("3511",), 7)
		purchase = self.template("AT Einkauf 13%", ("2500",), 13)
		group = self.group(
			taxes=[
				{"tax_category": "AT Verkauf", "item_tax_template": at},
				{"tax_category": "DE OSS Verkauf", "item_tax_template": de},
			]
		)
		item = self.item(taxes=[{"tax_category": "AT Einkauf", "item_tax_template": purchase}])
		profiles, consumed, retained = migration._item_profiles(item, group, True)
		self.profile.assert_called_once_with(
			"A", {"2500": Decimal(13), "3500": Decimal(10), "3511": Decimal(7)}
		)
		self.assertEqual(profiles, ["Österreich 10% - A"])
		self.assertEqual(consumed, item.taxes)
		self.assertEqual(retained, [])

	def test_item_choice_precedes_group_choice_for_the_same_category(self):
		at10 = self.template("AT Verkauf 10%", ("3500",), 10)
		at13 = self.template("AT Verkauf 13%", ("3500",), 13)
		group = self.group(taxes=[{"tax_category": "AT Verkauf", "item_tax_template": at10}])
		item = self.item(taxes=[{"tax_category": "AT Verkauf", "item_tax_template": at13}])
		migration._item_profiles(item, group, True)
		self.profile.assert_called_once_with("A", {"3500": Decimal(13)})

	def test_exemption_is_preserved_as_explicit_zero(self):
		template = self.template("AT Verkauf befreit", ("3500",), 0)
		group = self.group(taxes=[{"tax_category": "AT Verkauf", "item_tax_template": template}])
		migration._item_profiles(self.item(), group, True)
		self.profile.assert_called_once_with("A", {"3500": Decimal(0)})

	def test_normal_rate_uses_document_default_without_creating_item_assignment(self):
		template = self.template("AT Verkauf 20%", ("3500",), 20)
		self.profile.return_value = None
		group = self.group(taxes=[{"tax_category": "AT Verkauf", "item_tax_template": template}])
		item = self.item()
		migration._migrate_item(item.name, {group.name}, "Allgemein", set(), report())
		self.assertEqual(item.taxes, [])
		self.assertEqual(item.item_group, "Allgemein")
		self.assertTrue(item.flags.dont_update_variants)

	def test_dated_or_custom_group_tax_assignment_keeps_the_item_unchanged(self):
		template = self.template("AT Verkauf 10%", ("3500",), 10)
		for extra in ({"valid_from": "2027-01-01"}, {"maximum_net_rate": 100}):
			with self.subTest(extra=extra):
				group = self.group(
					taxes=[{"tax_category": "AT Verkauf", "item_tax_template": template, **extra}]
				)
				item = self.item()
				result = report()
				migration._migrate_item(item.name, {group.name}, "Allgemein", set(), result)
				self.assertEqual(item.item_group, group.name)
				self.assertTrue(result["preserved"])
				item.save.assert_not_called()
		self.profile.assert_not_called()

	def test_technical_profile_failure_never_removes_the_original_choice(self):
		template = self.template("AT Verkauf 10%", ("3500",), 10)
		group = self.group(taxes=[{"tax_category": "AT Verkauf", "item_tax_template": template}])
		item = self.item()
		self.profile.side_effect = ValueError("Required tax account is disabled")
		result = report()
		migration._migrate_item(item.name, {group.name}, "Allgemein", set(), result)
		self.assertEqual(item.item_group, group.name)
		self.assertEqual(result["preserved"][0]["reason"], "Required tax account is disabled")
		item.save.assert_not_called()

	def test_active_old_draft_keeps_its_category_choice_after_group_change(self):
		template = self.template("AT Verkauf 10%", ("3500",), 10)
		group = self.group(taxes=[{"tax_category": "AT Verkauf", "item_tax_template": template}])
		item = self.item()
		result = report()
		migration._migrate_item(item.name, {group.name}, "Allgemein", {"AT Verkauf"}, result)
		self.assertEqual(item.item_group, "Allgemein")
		self.assertEqual(
			[(row.item_tax_template, row.tax_category) for row in item.taxes],
			[(template, "AT Verkauf"), ("Österreich 10% - A", "")],
		)
		self.assertEqual(result["items"], [item.name])
		item.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(group.taxes[0].item_tax_template, template)

	def test_repeated_migration_with_open_draft_is_idempotent(self):
		template = self.template("AT Verkauf 10%", ("3500",), 10)
		self.template("Österreich 10%", ("3500",), 10)
		group = self.group(name="Allgemein")
		item = self.item(
			group="Allgemein",
			taxes=[
				{"tax_category": "AT Verkauf", "item_tax_template": template},
				{"tax_category": "", "item_tax_template": "Österreich 10% - A"},
			],
		)
		result = report()
		migration._migrate_item(item.name, {"Arzneimittel"}, group.name, {"AT Verkauf"}, result)
		self.assertEqual(result["items"], [])
		item.save.assert_not_called()
		self.profile.assert_not_called()

	def test_repeat_with_active_subset_reuses_the_full_original_profile_without_creating_a_partial(self):
		legacy = self.template("AT Verkauf 10%", ("3500",), 10)
		full = self.template("Österreich 10% Deutschland 7%", ("3500", "3511"), 10)
		self.docs[("Item Tax Template", full)].taxes[1].tax_rate = 7
		group = self.group(name="Allgemein")
		item = self.item(
			group="Allgemein",
			taxes=[
				{"tax_category": "AT Verkauf", "item_tax_template": legacy},
				{"tax_category": "", "item_tax_template": full},
			],
		)
		result = report()
		migration._migrate_item(item.name, {"Arzneimittel"}, group.name, {"AT Verkauf"}, result)
		self.assertEqual(result["preserved"], [])
		self.assertEqual(result["items"], [])
		self.profile.assert_not_called()
		item.save.assert_not_called()

	def test_existing_incompatible_profile_is_rejected_before_any_new_profile_is_created(self):
		legacy = self.template("AT Verkauf 10%", ("3500",), 10)
		custom = self.template("Own custom profile", ("3500",), 13)
		group = self.group(name="Allgemein")
		item = self.item(
			group="Allgemein",
			taxes=[
				{"tax_category": "AT Verkauf", "item_tax_template": legacy},
				{"tax_category": "", "item_tax_template": custom},
			],
		)
		result = report()
		migration._migrate_item(item.name, set(), group.name, set(), result)
		self.assertTrue(result["preserved"])
		self.profile.assert_not_called()
		item.save.assert_not_called()
		self.framework.db.rollback.assert_called_once_with(save_point="simplify_item_tax_fixed")

	def test_legacy_placeholders_cannot_overwrite_the_selected_positive_rate(self):
		name = self.template("DE MwSt 19%", ("35019", "35000", "35007"), 0)
		doc = self.docs[("Item Tax Template", name)]
		doc.taxes[0].tax_rate = 19
		with patch.object(migration.cleanup, "_matches_legacy_item_template", return_value=True):
			self.assertEqual(migration._recognized_item_rates(doc), {"3511": Decimal(19)})

	def test_custom_rate_or_account_and_not_applicable_are_not_recognized(self):
		for title, accounts, rate in (("AT Verkauf 19%", ("3500",), 19), ("AT Verkauf 10%", ("3501",), 10)):
			with self.subTest(title=title):
				name = self.template(title, accounts, rate)
				self.assertIsNone(migration._recognized_item_rates(self.docs[("Item Tax Template", name)]))
		name = self.template("AT Verkauf 10%", ("3500",), 10)
		self.docs[("Item Tax Template", name)].taxes[0].not_applicable = 1
		self.assertIsNone(migration._recognized_item_rates(self.docs[("Item Tax Template", name)]))


class TestRetirement(MigrationTestCase):
	def test_comments_and_versions_do_not_prevent_native_retirement_of_an_unused_rule(self):
		rule = Document(doctype="Tax Rule", name="DE Einkauf - A")
		with patch.object(
			migration.cleanup,
			"_get_linked_references",
			return_value=[
				{"reference_doctype": "Comment", "reference_docname": "COMMENT-1"},
				{"reference_doctype": "Version", "reference_docname": "VERSION-1"},
			],
		):
			result = report()
			migration._retire(rule, result)
			self.framework.delete_doc.assert_called_once_with("Tax Rule", rule.name, ignore_permissions=True)
			self.assertEqual(result["deleted"], [{"doctype": "Tax Rule", "name": rule.name}])

	def test_category_audit_records_do_not_count_as_an_active_tax_configuration(self):
		category = Document(doctype="Tax Category", name="AT Verkauf")
		self.docs[(category.doctype, category.name)] = category
		self.framework.db.exists.return_value = True
		with (
			patch.object(migration, "LEGACY_CATEGORIES", {category.name}),
			patch.object(
				migration.cleanup,
				"_get_linked_references",
				return_value=[
					{"reference_doctype": "Comment", "reference_docname": "COMMENT-1"},
					{"reference_doctype": "Version", "reference_docname": "VERSION-1"},
				],
			),
			patch.object(migration.cleanup, "_has_active_references") as active,
		):
			self.assertEqual(migration._active_legacy_categories(), set())
			active.assert_not_called()

	def test_fresh_stock_settings_use_neutral_group_and_preserve_other_existing_groups(self):
		self.framework.get_meta.return_value = SimpleNamespace(has_field=lambda field: field == "item_group")
		for current, expected in (
			(None, "Allgemein"),
			("", "Allgemein"),
			("Arzneimittel", "Allgemein"),
			("Products", "Products"),
			("Own assortment", "Own assortment"),
		):
			with self.subTest(current=current):
				settings = Document(doctype="Stock Settings", name="Stock Settings", item_group=current)
				self.framework.get_doc.side_effect = None
				self.framework.get_doc.return_value = settings
				result = report()
				migration._update_stock_group({"Arzneimittel"}, "Allgemein", result)
				self.assertEqual(settings.item_group, expected)
				if current != expected:
					settings.save.assert_called_once_with(ignore_permissions=True)
					self.assertEqual(
						result["masters"], [{"doctype": "Stock Settings", "name": "Stock Settings"}]
					)
				else:
					settings.save.assert_not_called()

	def test_fresh_install_before_wizard_creates_native_root_and_neutral_leaf(self):
		self.framework.db.exists.return_value = False
		self.framework.db.get_value.return_value = None
		created = []

		def new_document(values):
			created.append(values)
			result = Document(**values, name=values["item_group_name"])
			result.insert = Mock(return_value=result)
			return result

		self.framework.get_doc.side_effect = new_document
		self.assertEqual(migration.ensure_neutral_item_group(), "Allgemein")
		self.assertEqual(
			created,
			[
				{
					"doctype": "Item Group",
					"item_group_name": "All Item Groups",
					"parent_item_group": "",
					"is_group": 1,
				},
				{
					"doctype": "Item Group",
					"item_group_name": "Allgemein",
					"parent_item_group": "All Item Groups",
					"is_group": 0,
				},
			],
		)

	def test_history_referenced_groups_and_open_document_templates_are_preserved(self):
		group = self.group()
		group.meta.has_field = lambda field: False
		template = Document(doctype="Item Tax Template", name="Old 10%", disabled=0)
		references = [{"reference_doctype": "Sales Invoice", "reference_docname": "INV-1"}]
		with (
			patch.object(migration.cleanup, "_get_linked_references", return_value=references),
			patch.object(migration.cleanup, "_has_active_references", return_value=True),
			patch.object(migration.cleanup, "_disable_document") as disable,
		):
			result = report()
			migration._retire(group, result)
			migration._retire(template, result)
			self.assertEqual(len(result["preserved"]), 2)
			disable.assert_not_called()
		self.framework.delete_doc.assert_not_called()

	def test_unused_master_uses_native_delete_with_rollback_for_nested_set_failures(self):
		group = self.group()
		self.framework.delete_doc.side_effect = frappe.LinkExistsError
		with (
			patch.object(migration.cleanup, "_get_linked_references", return_value=[]),
			patch.object(migration.cleanup, "_rollback_attempt") as rollback,
		):
			result = report()
			migration._retire(group, result)
			self.framework.delete_doc.assert_called_once_with(
				"Item Group", group.name, ignore_permissions=True
			)
			rollback.assert_called_once_with("simplify_tax_fixed", group)
			self.assertEqual(result["preserved"], [{"doctype": "Item Group", "name": group.name}])

	def test_historical_only_template_is_disabled_without_rewriting_history(self):
		template = Document(doctype="Item Tax Template", name="Old 10%", disabled=0)

		def disable(doc):
			doc.disabled = 1

		with (
			patch.object(
				migration.cleanup,
				"_get_linked_references",
				return_value=[{"reference_doctype": "Sales Invoice", "reference_docname": "INV-1"}],
			),
			patch.object(migration.cleanup, "_has_active_references", return_value=False),
			patch.object(migration.cleanup, "_disable_document", side_effect=disable),
		):
			result = report()
			migration._retire(template, result)
			self.assertEqual(result["disabled"], [{"doctype": "Item Tax Template", "name": template.name}])
		self.framework.delete_doc.assert_not_called()

	def test_non_austrian_company_never_reads_or_writes_tax_masters(self):
		self.framework.get_cached_value.return_value = "Germany"
		self.framework.get_cached_value.side_effect = None
		self.assertEqual(migration.migrate_simplified_tax_setup("German Company"), report())
		self.framework.get_all.assert_not_called()
		self.framework.get_doc.assert_not_called()


if __name__ == "__main__":
	unittest.main()
