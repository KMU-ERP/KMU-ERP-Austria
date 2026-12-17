from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria import hooks, install
from kmu_erp_austria.bmd_export import setup


class TestBMDSetupHooks(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "db", new=Mock()))
		self.enterContext(
			patch.object(
				frappe,
				"local",
				new=SimpleNamespace(flags=frappe._dict(in_install=True, in_uninstall=False)),
			)
		)
		self.print_formats = self.enterContext(
			patch("kmu_erp_austria.setup.print_formats.ensure_print_formats")
		)
		self.print_alias = self.enterContext(patch.object(install, "ensure_print_formats"))
		self.address_templates = self.enterContext(
			patch("kmu_erp_austria.setup.address_templates.ensure_address_templates")
		)
		self.address_alias = self.enterContext(patch.object(install, "ensure_address_templates"))
		self.letter_heads = self.enterContext(patch.object(install, "import_letter_head"))

	def test_sources_are_installed_before_any_company_exists(self):
		with (
			patch.object(frappe.db, "exists", return_value=True),
			patch.object(frappe, "get_all", return_value=[]),
			patch.object(setup, "ensure_bmd_tax_codes"),
			patch.object(setup, "ensure_standard_profile"),
			patch.object(setup, "ensure_purchase_voucher_field") as ensure_voucher,
			patch(
				"kmu_erp_austria.bmd_export.services.account_suggestion_sources.ensure_account_suggestion_sources"
			) as ensure_sources,
			patch(
				"kmu_erp_austria.bmd_export.services.account_suggestions.ensure_account_suggestion_rules"
			) as ensure_rules,
		):
			setup.ensure_bmd_export_defaults()
		ensure_sources.assert_called_once_with()
		ensure_voucher.assert_called_once_with()
		ensure_rules.assert_not_called()

	def test_install_initializes_defaults_before_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch("kmu_erp_austria.bmd_export.desktop.ensure_bmd_desktop_settings") as ensure_desktop,
			patch.object(install, "app_setup") as app_setup,
			patch.object(install, "ensure_tax_configuration") as ensure_tax_alias,
			patch("kmu_erp_austria.setup.tax_setup.ensure_tax_configuration") as ensure_taxes,
			patch.object(install, "register_account_plan_in_wizard") as register_alias,
			patch("kmu_erp_austria.setup.account_plan.register_account_plan_in_wizard") as register_chart,
			patch.object(frappe, "is_setup_complete", return_value=False),
		):
			for hook in hooks.after_install:
				frappe.get_attr(hook)()

		ensure_defaults.assert_called_once_with()
		ensure_desktop.assert_called_once_with()
		app_setup.assert_not_called()
		ensure_taxes.assert_called_once_with()
		ensure_tax_alias.assert_not_called()
		register_chart.assert_called_once_with()
		register_alias.assert_not_called()
		self.print_formats.assert_called_once_with()
		self.address_templates.assert_called_once_with()

	def test_migrate_initializes_defaults_before_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch("kmu_erp_austria.bmd_export.desktop.ensure_bmd_desktop_settings") as ensure_desktop,
			patch.object(install, "app_setup") as app_setup,
			patch.object(install, "ensure_tax_configuration") as ensure_taxes,
			patch("kmu_erp_austria.setup.tax_setup.ensure_tax_configuration"),
			patch.object(install, "register_account_plan_in_wizard") as register_chart,
			patch("kmu_erp_austria.setup.account_plan.register_account_plan_in_wizard") as register_dotted,
			patch.object(frappe, "is_setup_complete", return_value=False),
		):
			for hook in hooks.after_migrate:
				frappe.get_attr(hook)()

		ensure_defaults.assert_called_once_with()
		ensure_desktop.assert_called_once_with()
		app_setup.assert_not_called()
		ensure_taxes.assert_called_once_with()
		register_chart.assert_called_once_with()
		register_dotted.assert_not_called()
		self.print_alias.assert_called_once_with()
		self.address_alias.assert_called_once_with()
		self.letter_heads.assert_called_once_with()

	def test_migrate_still_configures_companies_after_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch.object(install, "app_setup") as app_setup,
			patch.object(install, "ensure_tax_configuration") as ensure_taxes,
			patch.object(install, "register_account_plan_in_wizard") as register_chart,
			patch.object(frappe, "is_setup_complete", return_value=True),
		):
			install.after_migrate()

		ensure_defaults.assert_called_once_with()
		app_setup.assert_called_once_with()
		ensure_taxes.assert_called_once_with()
		register_chart.assert_called_once_with()
		self.print_alias.assert_called_once_with()
		self.address_alias.assert_called_once_with()
		self.letter_heads.assert_called_once_with()

	def test_migrate_refreshes_registered_chart_when_app_setup_is_already_complete(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults"),
			patch.object(install, "is_app_setup_completed", return_value=True),
			patch.object(install, "_import_account_plan") as import_accounts,
			patch.object(install, "_import_configurations") as import_configuration,
			patch.object(install, "mark_app_setup_completed") as mark_setup,
			patch.object(install, "register_account_plan_in_wizard") as register_chart,
			patch.object(install, "ensure_tax_configuration") as ensure_taxes,
			patch.object(frappe, "is_setup_complete", return_value=True),
		):
			install.after_migrate()

		register_chart.assert_called_once_with()
		ensure_taxes.assert_called_once_with()
		import_accounts.assert_not_called()
		import_configuration.assert_not_called()
		mark_setup.assert_not_called()
		self.print_alias.assert_called_once_with()
		self.address_alias.assert_called_once_with()
		self.letter_heads.assert_called_once_with()


class TestPurchaseVoucherField(unittest.TestCase):
	def test_setup_creates_module_owned_upload_without_overwriting_existing_fields(self):
		with patch.object(setup, "create_custom_fields") as create:
			setup.ensure_purchase_voucher_field()
		fields = create.call_args.args[0]["Purchase Invoice"]
		self.assertEqual(len(fields), 1)
		self.assertEqual(fields[0]["fieldname"], "custom_kmu_voucher")
		self.assertEqual(fields[0]["fieldtype"], "Attach")
		self.assertEqual(fields[0]["module"], "BMD Export")
		self.assertEqual(fields[0]["allow_on_submit"], 1)
		self.assertFalse(create.call_args.kwargs["update"])

	def test_module_deletion_removes_only_owned_field_and_is_repeatable(self):
		with (
			patch.object(frappe, "db", new=Mock()) as db,
			patch.object(frappe, "delete_doc") as delete,
		):
			db.get_value.side_effect = ["Purchase Invoice-custom_kmu_voucher", None]
			self.assertEqual(
				hooks.doc_events["Module Def"]["on_trash"],
				"kmu_erp_austria.bmd_export.setup.remove_purchase_voucher_field",
			)
			callback = setup.remove_purchase_voucher_field
			callback(SimpleNamespace(name="Other Module"))
			db.get_value.assert_not_called()
			callback(SimpleNamespace(name="BMD Export"))
			callback(SimpleNamespace(name="BMD Export"))
			self.assertEqual(
				db.get_value.call_args.args,
				(
					"Custom Field",
					{
						"dt": "Purchase Invoice",
						"fieldname": "custom_kmu_voucher",
						"module": "BMD Export",
					},
				),
			)
			delete.assert_called_once_with(
				"Custom Field",
				"Purchase Invoice-custom_kmu_voucher",
				ignore_permissions=True,
			)


class TestBMDStandardProfile(unittest.TestCase):
	def setUp(self):
		self.db = Mock()
		self.enterContext(patch.object(frappe, "db", new=self.db))
		self.get_doc = self.enterContext(patch.object(frappe, "get_doc"))

	def test_new_standard_profile_uses_decimal_comma(self):
		self.db.exists.return_value = False

		setup.ensure_standard_profile()

		values = self.get_doc.call_args.args[0]
		self.assertEqual(values["profile_name"], setup.STANDARD_PROFILE)
		self.assertEqual(values["delimiter"], ";")
		self.assertEqual(values["decimal_separator"], ",")
		self.assertTrue(self.get_doc.return_value.flags.bmd_setup)
		self.get_doc.return_value.insert.assert_called_once_with(ignore_permissions=True)
		self.db.set_value.assert_not_called()

	def test_legacy_app_standard_profile_gets_decimal_comma(self):
		self.db.exists.return_value = True
		self.db.get_value.return_value = SimpleNamespace(
			is_standard=1,
			delimiter=";",
			decimal_separator=".",
		)

		setup.ensure_standard_profile()

		self.db.set_value.assert_called_once_with(
			"BMD Export Profile",
			setup.STANDARD_PROFILE,
			"decimal_separator",
			",",
		)
		self.get_doc.assert_not_called()

	def test_setup_preserves_customer_formats_and_is_idempotent(self):
		for is_standard, delimiter, decimal_separator in (
			(0, ";", "."),
			(1, ",", "."),
			(1, ";", ","),
		):
			with self.subTest(
				is_standard=is_standard, delimiter=delimiter, decimal_separator=decimal_separator
			):
				self.db.exists.return_value = True
				self.db.get_value.return_value = SimpleNamespace(
					is_standard=is_standard,
					delimiter=delimiter,
					decimal_separator=decimal_separator,
				)

				setup.ensure_standard_profile()

				self.db.set_value.assert_not_called()
				self.get_doc.assert_not_called()
