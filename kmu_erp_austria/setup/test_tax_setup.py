"""Safety and lifecycle regression coverage for Austrian native tax provisioning."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.setup import account_plan, default_accounts, tax_accounts, tax_setup


class AccountDocument:
	def __init__(self, values):
		self.values = dict(values)
		self.__dict__.update(values)
		self.disabled = values.get("disabled", 0)
		self.tax_rate = values.get("tax_rate", 0)
		self.save = Mock()
		self.insert = Mock()


class TestTaxAccountProvisioning(unittest.TestCase):
	def setUp(self):
		self.company = "Austrian Company"
		self.frappe = self.enterContext(patch.object(tax_accounts, "frappe"))
		self.enterContext(patch.object(tax_accounts.click, "echo"))
		self.records = {}
		for root_type in ("Asset", "Liability"):
			self.add(
				name=f"{root_type} root",
				company=self.company,
				root_type=root_type,
				is_group=1,
				account_type="",
				parent_account="",
				account_number="",
				disabled=0,
			)
		self.created = []
		self.frappe.db.get_value.side_effect = self.lookup
		self.frappe.db.exists.side_effect = lambda doctype, filters: bool(self.lookup(doctype, filters))
		self.frappe.get_doc.side_effect = self.document
		self.frappe.get_cached_value.return_value = "EUR"

	def add(self, **values):
		doc = AccountDocument(values)
		self.records[doc.name] = doc
		return doc

	def lookup(self, doctype, filters, field="name", *, as_dict=False):
		self.assertEqual(doctype, "Account")
		if isinstance(filters, str):
			doc = self.records.get(filters)
		else:
			doc = next(
				(
					record
					for record in self.records.values()
					if all(
						getattr(record, key, None) in (None, "")
						if value == ["is", "not set"]
						else getattr(record, key, None) == value
						for key, value in filters.items()
					)
				),
				None,
			)
		if not doc:
			return None
		if isinstance(field, list):
			return frappe._dict({key: getattr(doc, key, None) for key in field})
		return getattr(doc, field, None)

	def document(self, doctype_or_values, name=None):
		if isinstance(doctype_or_values, str):
			self.assertEqual(doctype_or_values, "Account")
			return self.records[name]
		values = dict(doctype_or_values)
		self.created.append(values)
		parent = self.records[values["parent_account"]]
		doc = AccountDocument(
			{**values, "name": f"Translated ledger {values['account_number']}", "root_type": parent.root_type}
		)
		doc.insert.side_effect = lambda **kwargs: self.records.setdefault(doc.name, doc)
		return doc

	def tax(self, number, expected_root, *, rate=0, **overrides):
		return self.add(
			**{
				"name": f"Existing {number}",
				"company": self.company,
				"root_type": expected_root,
				"is_group": 0,
				"disabled": 0,
				"account_type": "Tax",
				"account_number": number,
				"tax_rate": rate,
				"parent_account": f"{expected_root} root",
				**overrides,
			}
		)

	def test_missing_chart_skips_without_creating_or_committing(self):
		self.records.clear()
		self.assertFalse(tax_accounts.ensure_tax_accounts(self.company))
		self.frappe.get_doc.assert_not_called()
		self.frappe.db.commit.assert_not_called()

	def test_new_tax_ledgers_are_native_zero_rate_leaves_under_matching_roots(self):
		self.assertTrue(tax_accounts.ensure_tax_accounts(self.company))
		self.assertEqual(
			{row["account_number"] for row in self.created}, {spec[0] for spec in tax_accounts.TAX_ACCOUNTS}
		)
		for row in self.created:
			with self.subTest(number=row["account_number"]):
				self.assertEqual(row["doctype"], "Account")
				self.assertEqual(row["company"], self.company)
				self.assertEqual(row["account_type"], "Tax")
				self.assertEqual(row["is_group"], 0)
				self.assertEqual(row["tax_rate"], 0)
				self.assertEqual(row["account_currency"], "EUR")
				expected_root = "Asset" if row["account_number"].startswith("25") else "Liability"
				self.assertEqual(row["parent_account"], f"{expected_root} root")
				self.assertNotIn("ignore_mandatory", row)
		for doc in self.records.values():
			if doc.account_type == "Tax":
				doc.insert.assert_called_once_with(ignore_permissions=True)
		self.frappe.db.commit.assert_not_called()

	def test_existing_shared_accounts_get_zero_rate_once_without_renaming(self):
		input_tax = self.tax("2500", "Asset", rate=20, account_name="Custom Vorsteuer label")
		output_tax = self.tax("3500", "Liability", rate=10, account_name="Custom Umsatzsteuer label")
		self.assertTrue(tax_accounts.ensure_tax_accounts(self.company))
		self.assertTrue(tax_accounts.ensure_tax_accounts(self.company))
		self.assertEqual((input_tax.tax_rate, output_tax.tax_rate), (0, 0))
		self.assertEqual(input_tax.account_name, "Custom Vorsteuer label")
		self.assertEqual(output_tax.account_name, "Custom Umsatzsteuer label")
		input_tax.save.assert_called_once_with(ignore_permissions=True)
		output_tax.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(len(self.created), len(tax_accounts.TAX_ACCOUNTS) - 2)

	def test_optional_ledger_conflicts_preserve_existing_rates_and_do_not_block_other_setup(self):
		accounts = (
			self.tax("2510", "Asset", account_name="Other input tax"),
			self.tax("3522", "Liability", rate=11, account_name="Private account"),
			self.tax("3523", "Liability", disabled=1),
		)
		for _ in range(2):
			self.assertTrue(tax_accounts.ensure_tax_accounts(self.company))
		for account in accounts:
			account.save.assert_not_called()
			account.insert.assert_not_called()
		self.assertEqual(accounts[1].tax_rate, 11)
		self.assertEqual(len(self.created), len(tax_accounts.TAX_ACCOUNTS) - 3)

	def test_conflicting_numbered_accounts_abort_before_other_accounts_change(self):
		for conflict in (
			{"is_group": 1},
			{"disabled": 1},
			{"root_type": "Asset"},
			{"account_type": "Payable"},
		):
			with self.subTest(conflict=conflict):
				self.records = {name: doc for name, doc in self.records.items() if name.endswith(" root")}
				input_tax = self.tax("2500", "Asset", rate=20)
				conflicting = self.tax("3500", "Liability", **conflict)
				before = dict(conflicting.values)
				self.assertFalse(tax_accounts.ensure_tax_accounts(self.company))
				self.assertEqual(input_tax.tax_rate, 20)
				self.assertEqual(conflicting.values, before)
				input_tax.save.assert_not_called()
				conflicting.save.assert_not_called()
				self.assertFalse(self.created)

	def test_tax_group_parent_is_preferred_and_new_ledgers_inherit_its_root(self):
		self.add(
			name="Tax assets",
			company=self.company,
			root_type="Asset",
			is_group=1,
			account_type="",
			parent_account="Asset root",
			account_number="",
			disabled=0,
		)
		self.tax("2500", "Asset", parent_account="Tax assets")
		self.assertTrue(tax_accounts.ensure_tax_accounts(self.company))
		self.assertEqual(
			{row["parent_account"] for row in self.created if row["account_number"].startswith("25")},
			{"Tax assets"},
		)

	def test_unsafe_tax_parent_is_not_reused(self):
		for override in (
			{"company": "Other Company"},
			{"root_type": "Liability"},
			{"is_group": 0},
			{"disabled": 1},
		):
			with self.subTest(parent=override):
				self.add(
					**{
						"name": "Unsafe parent",
						"company": self.company,
						"root_type": "Asset",
						"is_group": 1,
						"account_type": "",
						"parent_account": "Asset root",
						"account_number": "",
						"disabled": 0,
						**override,
					}
				)
				self.tax("2500", "Asset", parent_account="Unsafe parent")
				self.assertEqual(tax_accounts._tax_parent(self.company, "Asset"), "Asset root")

	def test_missing_valid_root_does_not_create_account_under_another_root(self):
		del self.records["Asset root"]
		self.assertFalse(tax_accounts.ensure_tax_accounts(self.company))
		self.assertFalse(self.created)

	def test_rate_specific_legacy_accounts_remain_unchanged_during_provisioning(self):
		legacy = self.tax("25020", "Asset", rate=20, account_name="Vorsteuer 20%")
		self.assertTrue(tax_accounts.ensure_tax_accounts(self.company))
		self.assertEqual(legacy.tax_rate, 20)
		legacy.save.assert_not_called()
		self.assertIn(legacy.name, self.records)


class TestTaxSetupLifecycle(unittest.TestCase):
	def setUp(self):
		self.frappe = self.enterContext(patch.object(tax_setup, "frappe"))
		self.operations = Mock()
		for name in (
			"retire_legacy_party_tax_fields",
			"ensure_tax_selection_fields",
			"ensure_neutral_item_group",
			"ensure_tax_accounts",
			"import_tax_templates",
			"configure_item_tax_settings",
			"migrate_simplified_tax_setup",
			"retire_legacy_tax_setup",
			"ensure_party_group_tax_rules",
		):
			operation = self.enterContext(patch.object(tax_setup, name))
			self.operations.attach_mock(operation, name)
		self.operations.ensure_tax_accounts.return_value = True
		self.operations.migrate_simplified_tax_setup.return_value = {"preserved": []}
		self.frappe.get_all.return_value = ["AT"]
		self.ready = self.enterContext(patch.object(tax_setup, "_templates_ready", return_value=True))
		self.enabled = self.enterContext(patch.object(tax_setup, "setup_enabled", return_value=False))

	def test_configured_company_updates_templates_and_groups_without_revisiting_old_item_tax_rows(self):
		self.frappe.get_cached_value.return_value = "Austria"
		self.enabled.return_value = True
		tax_setup.ensure_tax_configuration(company="AT")
		self.operations.ensure_tax_accounts.assert_called_once_with("AT")
		self.operations.import_tax_templates.assert_called_once_with(company="AT")
		self.operations.ensure_party_group_tax_rules.assert_called_once_with("AT")
		self.operations.migrate_simplified_tax_setup.assert_not_called()
		self.operations.retire_legacy_tax_setup.assert_not_called()
		self.frappe.db.set_global.assert_not_called()
		self.frappe.db.commit.assert_not_called()

	def test_initial_shared_master_migration_is_not_repeated_by_the_next_update(self):
		self.frappe.get_cached_value.return_value = "Austria"
		configured = set()
		self.enabled.side_effect = lambda name: name in configured
		self.frappe.db.set_global.side_effect = lambda key, value: configured.add(key.split(":", 1)[1])
		tax_setup.ensure_tax_configuration(company="AT")
		tax_setup.ensure_tax_configuration(company="AT")
		self.operations.migrate_simplified_tax_setup.assert_called_once_with("AT")
		self.operations.retire_legacy_tax_setup.assert_called_once_with("AT")
		self.assertEqual(self.operations.import_tax_templates.call_count, 2)
		self.assertEqual(self.operations.ensure_party_group_tax_rules.call_count, 2)
		self.frappe.db.set_global.assert_called_once_with(f"{tax_setup.SETUP_KEY}:AT", "1")

	def test_adding_a_company_migrates_only_its_initial_setup_after_every_chart_is_ready(self):
		self.frappe.get_all.return_value = ["AT", "New AT"]
		self.frappe.get_cached_value.return_value = "Austria"
		self.enabled.side_effect = lambda name: name == "AT"
		tax_setup.ensure_tax_configuration(company="New AT")
		self.operations.migrate_simplified_tax_setup.assert_called_once_with("New AT")
		self.operations.retire_legacy_tax_setup.assert_called_once_with("New AT")
		self.operations.ensure_party_group_tax_rules.assert_has_calls([call("AT"), call("New AT")])
		calls = self.operations.mock_calls
		self.assertLess(
			calls.index(call.import_tax_templates(company="AT")),
			calls.index(call.migrate_simplified_tax_setup("New AT")),
		)
		self.assertLess(
			calls.index(call.import_tax_templates(company="New AT")),
			calls.index(call.migrate_simplified_tax_setup("New AT")),
		)

	def test_company_scope_and_order_builds_templates_before_assignments_and_retirement(self):
		self.frappe.get_all.return_value = ["AT", "DE", "Legacy AT"]
		self.frappe.get_cached_value.side_effect = lambda doctype, name, field: {
			"AT": "Austria",
			"DE": "Germany",
			"Legacy AT": "Österreich",
		}[name]
		tax_setup.ensure_tax_configuration()
		self.assertEqual(
			self.operations.mock_calls,
			[
				call.retire_legacy_party_tax_fields(),
				call.ensure_tax_selection_fields(),
				call.ensure_neutral_item_group(),
				call.ensure_tax_accounts("AT"),
				call.import_tax_templates(company="AT"),
				call.ensure_tax_accounts("Legacy AT"),
				call.import_tax_templates(company="Legacy AT"),
				call.configure_item_tax_settings(),
				call.migrate_simplified_tax_setup("AT"),
				call.retire_legacy_tax_setup("AT"),
				call.ensure_party_group_tax_rules("AT"),
				call.migrate_simplified_tax_setup("Legacy AT"),
				call.retire_legacy_tax_setup("Legacy AT"),
				call.ensure_party_group_tax_rules("Legacy AT"),
			],
		)
		self.frappe.db.commit.assert_not_called()

	def test_missing_or_conflicting_accounts_skip_templates_defaults_and_retirement(self):
		self.frappe.get_cached_value.return_value = "Austria"
		self.operations.ensure_tax_accounts.return_value = False
		tax_setup.ensure_tax_configuration(company="AT")
		self.assertEqual(
			self.operations.mock_calls,
			[
				call.retire_legacy_party_tax_fields(),
				call.ensure_tax_selection_fields(),
				call.ensure_neutral_item_group(),
				call.ensure_tax_accounts("AT"),
			],
		)
		self.frappe.get_all.assert_called_once_with("Company", pluck="name")

	def test_explicit_foreign_company_cannot_receive_austrian_defaults(self):
		self.frappe.get_cached_value.return_value = "Germany"
		tax_setup.ensure_tax_configuration(company="DE")
		self.assertEqual(
			self.operations.mock_calls,
			[
				call.retire_legacy_party_tax_fields(),
				call.ensure_tax_selection_fields(),
				call.ensure_neutral_item_group(),
			],
		)

	def test_customized_country_template_prevents_destructive_migration(self):
		self.frappe.get_cached_value.return_value = "Austria"
		self.ready.return_value = False
		tax_setup.ensure_tax_configuration(company="AT")
		self.operations.migrate_simplified_tax_setup.assert_not_called()
		self.operations.configure_item_tax_settings.assert_not_called()
		self.frappe.db.set_global.assert_not_called()

	def test_saved_austrian_company_prepares_all_companies_before_global_migration(self):
		self.frappe.get_all.return_value = ["AT", "Second AT", "DE"]
		self.frappe.get_cached_value.side_effect = lambda doctype, name, field: (
			"Germany" if name == "DE" else "Austria"
		)
		tax_setup.ensure_tax_configuration(company="AT")
		calls = self.operations.mock_calls
		self.assertLess(
			calls.index(call.import_tax_templates(company="Second AT")),
			calls.index(call.migrate_simplified_tax_setup("AT")),
		)
		self.operations.ensure_tax_accounts.assert_has_calls([call("AT"), call("Second AT")])
		self.assertEqual(self.operations.ensure_tax_accounts.call_count, 2)

	def test_one_unsafe_company_blocks_all_global_master_changes(self):
		self.frappe.get_all.return_value = ["AT", "Second AT"]
		self.frappe.get_cached_value.return_value = "Austria"
		self.ready.side_effect = lambda name: name != "Second AT"
		tax_setup.ensure_tax_configuration(company="AT")
		self.operations.import_tax_templates.assert_has_calls([call(company="AT"), call(company="Second AT")])
		self.operations.configure_item_tax_settings.assert_not_called()
		self.operations.migrate_simplified_tax_setup.assert_not_called()
		self.operations.retire_legacy_tax_setup.assert_not_called()
		self.operations.ensure_party_group_tax_rules.assert_not_called()
		self.frappe.db.set_global.assert_not_called()

	def test_missing_accounts_in_another_company_also_block_global_migration(self):
		self.frappe.get_all.return_value = ["AT", "Second AT"]
		self.frappe.get_cached_value.return_value = "Austria"
		self.operations.ensure_tax_accounts.side_effect = lambda name: name != "Second AT"
		tax_setup.ensure_tax_configuration(company="AT")
		self.operations.migrate_simplified_tax_setup.assert_not_called()
		self.operations.configure_item_tax_settings.assert_not_called()
		self.frappe.db.set_global.assert_not_called()

	def test_company_controller_hook_targets_only_the_saved_company(self):
		with patch.object(tax_setup, "ensure_tax_configuration") as ensure:
			tax_setup.on_company_update(SimpleNamespace(name="New Company"), "on_update")
		ensure.assert_called_once_with(company="New Company")


class TestAustrianChartTaxAccounts(unittest.TestCase):
	def test_wizard_registration_replaces_stale_chart_with_current_shared_tax_accounts(self):
		source = Path(__file__).resolve().parents[1] / "data" / "at_standard_kontenplan.json"
		original = source.read_bytes()
		with tempfile.TemporaryDirectory(prefix="kmu-chart-registration-") as directory:
			destination = Path(directory) / "at_kmu_standard_kontenplan.json"
			destination.write_text('{"tree": {"Umsatzsteuer 20%": {"account_number": "35020"}}}')
			with (
				patch.object(
					account_plan.frappe,
					"get_app_path",
					side_effect=[str(source), directory, str(source), directory],
				),
				patch.object(account_plan.click, "echo"),
			):
				account_plan.register_account_plan_in_wizard()
				self.assertEqual(destination.read_bytes(), original)
				registered = json.loads(destination.read_text(encoding="utf8"))
				tax_accounts = {}

				def visit(node):
					if not isinstance(node, dict):
						return
					for label, child in node.items():
						if isinstance(child, dict) and child.get("account_number"):
							tax_accounts[str(child["account_number"])] = label
						visit(child)

				visit(registered["tree"])
				self.assertEqual(tax_accounts["2500"], "Vorsteuer")
				self.assertEqual(tax_accounts["3500"], "Umsatzsteuer")
				self.assertNotIn("35020", tax_accounts)
				# Registration remains safe when repeated by another lifecycle hook.
				account_plan.register_account_plan_in_wizard()
				self.assertEqual(destination.read_bytes(), original)
		self.assertEqual(source.read_bytes(), original)

	def test_chart_has_single_shared_ledgers_and_no_obsolete_rate_splits(self):
		path = Path(__file__).resolve().parents[1] / "data" / "at_standard_kontenplan.json"
		chart = json.loads(path.read_text(encoding="utf8"))
		accounts = {}

		def visit(node, root_type=None):
			if not isinstance(node, dict):
				return
			root_type = node.get("root_type", root_type)
			if node.get("account_number"):
				number = str(node["account_number"])
				self.assertNotIn(number, accounts)
				accounts[number] = (node, root_type)
			for child in node.values():
				visit(child, root_type)

		visit(chart["tree"])
		for number, root_type in (("2500", "Asset"), ("3500", "Liability")):
			with self.subTest(account_number=number):
				account, actual_root = accounts[number]
				self.assertEqual(actual_root, root_type)
				self.assertEqual(account["account_type"], "Tax")
				self.assertFalse(account.get("is_group"))
				self.assertEqual(account.get("tax_rate", 0), 0)
		obsolete = {f"{prefix}{rate:02d}" for prefix in ("250", "350") for rate in (0, 7, 10, 13, 19, 20)}
		self.assertFalse(obsolete.intersection(accounts))
		self.assertTrue({"2501", "2502", "2508", "2511", "3501", "3502", "3508", "3511"} <= accounts.keys())


class TestCompanyDefaultPreservation(unittest.TestCase):
	def setUp(self):
		self.frappe = self.enterContext(patch.object(default_accounts, "frappe"))
		self.enterContext(patch.object(default_accounts.click, "echo"))
		self.company = frappe._dict(
			name="AT", country="Austria", default_currency="EUR", default_income_account="Custom income"
		)
		self.company.set = lambda field, value: self.company.__setitem__(field, value)
		self.company.save = Mock()
		self.frappe.db.exists.return_value = True
		self.frappe.get_doc.return_value = self.company

	def test_missing_defaults_use_active_company_account_numbers_preserving_existing_fields(self):
		self.frappe.db.get_value.side_effect = lambda doctype, filters, field, **kwargs: (
			frappe._dict(
				name="Translated cash ledger",
				account_currency="EUR",
			)
			if filters["account_number"] == "2700"
			else None
		)
		default_accounts.set_default_accounts_to_company("AT")
		self.assertEqual(self.company.default_income_account, "Custom income")
		self.assertEqual(self.company.default_cash_account, "Translated cash ledger")
		self.frappe.db.get_value.assert_any_call(
			"Account",
			{
				"company": "AT",
				"account_number": "2700",
				"is_group": 0,
				"disabled": 0,
				"root_type": "Asset",
				"account_type": "Cash",
			},
			["name", "account_currency"],
			as_dict=True,
		)
		self.company.save.assert_called_once_with(ignore_permissions=True)
		self.frappe.db.commit.assert_not_called()

	def test_no_matching_accounts_or_second_run_cannot_overwrite_nonempty_defaults(self):
		self.frappe.db.get_value.return_value = None
		default_accounts.set_default_accounts_to_company("AT")
		self.company.save.assert_not_called()
		for spec in default_accounts.DEFAULT_ACCOUNTS:
			self.company[spec["field_name"]] = f"Custom {spec['field_name']}"
		self.frappe.db.get_value.reset_mock()
		default_accounts.set_default_accounts_to_company("AT")
		self.frappe.db.get_value.assert_not_called()
		self.company.save.assert_not_called()

	def test_other_country_and_missing_company_are_untouched(self):
		self.company.country = "Germany"
		default_accounts.set_default_accounts_to_company("AT")
		self.frappe.db.get_value.assert_not_called()
		self.company.save.assert_not_called()
		self.frappe.db.exists.return_value = False
		self.frappe.get_doc.reset_mock()
		default_accounts.set_default_accounts_to_company("Missing")
		self.frappe.get_doc.assert_not_called()

	def test_same_number_with_wrong_root_or_party_clearing_type_is_not_a_default(self):
		self.company.default_income_account = None
		accounts = {
			"2700": frappe._dict(name="Cash liability", root_type="Liability", account_type="Cash"),
			"2000": frappe._dict(name="Ordinary asset", root_type="Asset", account_type="Current Asset"),
			"3300": frappe._dict(name="Ordinary liability", root_type="Liability", account_type="Liability"),
			"5050": frappe._dict(name="Inventory", root_type="Asset", account_type="Stock"),
			"4000": frappe._dict(name="Expense", root_type="Expense", account_type="Expense Account"),
			"3310": frappe._dict(name="Payable", root_type="Liability", account_type="Payable"),
		}

		def lookup(doctype, filters, fields, **kwargs):
			candidate = accounts.get(filters["account_number"])
			if not candidate or any(
				candidate.get(key) != value
				for key, value in filters.items()
				if key in {"root_type", "account_type"}
			):
				return None
			return frappe._dict(name=candidate.name, account_currency="EUR")

		self.frappe.db.get_value.side_effect = lookup
		default_accounts.set_default_accounts_to_company("AT")
		self.company.save.assert_not_called()
		for field in (
			"default_cash_account",
			"default_receivable_account",
			"default_payable_account",
			"default_expense_account",
			"default_income_account",
			"stock_received_but_not_billed",
		):
			self.assertFalse(self.company.get(field))

	def test_foreign_currency_candidate_is_skipped_while_valid_company_currency_default_is_added(self):
		def lookup(doctype, filters, fields, **kwargs):
			if filters["account_number"] == "2700":
				return frappe._dict(name="Foreign cash", account_currency="USD")
			if filters["account_number"] == "2000":
				return frappe._dict(name="Local receivable", account_currency="EUR")

		self.frappe.db.get_value.side_effect = lookup
		default_accounts.set_default_accounts_to_company("AT")
		self.assertFalse(self.company.default_cash_account)
		self.assertEqual(self.company.default_receivable_account, "Local receivable")
		self.company.save.assert_called_once_with(ignore_permissions=True)
		self.frappe.db.commit.assert_not_called()
		self.frappe.db.set_value.assert_not_called()

	def test_empty_legacy_account_currency_uses_native_company_currency_fallback(self):
		self.frappe.db.get_value.side_effect = lambda doctype, filters, field, **kwargs: (
			frappe._dict(
				name="Legacy cash",
				account_currency=None,
			)
			if filters["account_number"] == "2700"
			else None
		)
		default_accounts.set_default_accounts_to_company("AT")
		self.assertEqual(self.company.default_cash_account, "Legacy cash")
		self.company.save.assert_called_once_with(ignore_permissions=True)

	def test_existing_individual_defaults_are_not_validated_or_replaced_by_setup(self):
		for spec in default_accounts.DEFAULT_ACCOUNTS:
			self.company[spec["field_name"]] = f"Chosen {spec['field_name']}"
		before = dict(self.company)
		default_accounts.set_default_accounts_to_company("AT")
		self.assertEqual(dict(self.company), before)
		self.frappe.db.get_value.assert_not_called()
		self.company.save.assert_not_called()


class TestChartImportPreservation(unittest.TestCase):
	def setUp(self):
		self.frappe = self.enterContext(patch.object(account_plan, "frappe"))
		self.enterContext(patch.object(account_plan.click, "echo"))
		self.create_charts = self.enterContext(patch.object(account_plan, "create_charts"))
		self.frappe.get_app_path.return_value = str(
			Path(__file__).resolve().parents[1] / "data" / "at_standard_kontenplan.json"
		)
		self.flags = frappe._dict(allow_unverified_charts=False, ignore_update_nsm="Original NSM flag")
		self.frappe.local.flags = self.flags

	def test_existing_charts_are_preserved_and_only_empty_austrian_charts_are_imported(self):
		self.frappe.get_all.return_value = ["Existing AT", "Existing DE", "New AT", "New DE"]
		self.frappe.get_cached_value.side_effect = lambda doctype, company, field: (
			"Austria" if company.endswith("AT") else "Germany"
		)
		self.frappe.db.exists.side_effect = lambda doctype, filters: filters["company"].startswith("Existing")
		account_plan.import_account_plan_for_companies()
		self.create_charts.assert_called_once()
		self.assertEqual(self.create_charts.call_args.args, ("New AT",))
		self.assertIn("custom_chart", self.create_charts.call_args.kwargs)
		self.frappe.db.sql.assert_not_called()
		self.frappe.db.delete.assert_not_called()
		self.assertIs(self.flags.allow_unverified_charts, False)
		self.assertEqual(self.flags.ignore_update_nsm, "Original NSM flag")
		self.frappe.db.commit.assert_not_called()

	def test_import_error_restores_native_nsm_flag_without_bypassing_account_validation(self):
		self.frappe.get_all.return_value = ["New AT"]
		self.frappe.get_cached_value.return_value = "Austria"
		self.frappe.db.exists.return_value = False

		def fail_import(*args, **kwargs):
			self.assertIs(self.flags.allow_unverified_charts, False)
			self.flags.ignore_update_nsm = True
			raise RuntimeError("Invalid chart")

		self.create_charts.side_effect = fail_import
		with self.assertRaisesRegex(RuntimeError, "Invalid chart"):
			account_plan.import_account_plan_for_companies()
		self.assertIs(self.flags.allow_unverified_charts, False)
		self.assertEqual(self.flags.ignore_update_nsm, "Original NSM flag")
		self.frappe.db.commit.assert_not_called()
