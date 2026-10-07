from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria import hooks, install
from kmu_erp_austria.bmd_export import setup


class TestBMDSetupHooks(unittest.TestCase):
	def test_sources_are_installed_before_any_company_exists(self):
		with (
			patch.object(frappe.db, "exists", return_value=True),
			patch.object(frappe, "get_all", return_value=[]),
			patch.object(setup, "ensure_bmd_tax_codes"),
			patch.object(setup, "ensure_standard_profile"),
			patch("kmu_erp_austria.bmd_export.services.account_suggestion_sources.ensure_account_suggestion_sources") as ensure_sources,
			patch("kmu_erp_austria.bmd_export.services.account_suggestions.ensure_account_suggestion_rules") as ensure_rules,
		):
			setup.ensure_bmd_export_defaults()
		ensure_sources.assert_called_once_with()
		ensure_rules.assert_not_called()

	def test_install_initializes_defaults_before_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch("kmu_erp_austria.bmd_export.desktop.ensure_bmd_desktop_settings") as ensure_desktop,
			patch.object(install, "app_setup") as app_setup,
			patch.object(frappe, "is_setup_complete", return_value=False),
		):
			for hook in hooks.after_install:
				frappe.get_attr(hook)()

		ensure_defaults.assert_called_once_with()
		ensure_desktop.assert_called_once_with()
		app_setup.assert_not_called()

	def test_migrate_initializes_defaults_before_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch("kmu_erp_austria.bmd_export.desktop.ensure_bmd_desktop_settings") as ensure_desktop,
			patch.object(install, "app_setup") as app_setup,
			patch.object(frappe, "is_setup_complete", return_value=False),
		):
			for hook in hooks.after_migrate:
				frappe.get_attr(hook)()

		ensure_defaults.assert_called_once_with()
		ensure_desktop.assert_called_once_with()
		app_setup.assert_not_called()

	def test_migrate_still_configures_companies_after_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch.object(install, "app_setup") as app_setup,
			patch.object(frappe, "is_setup_complete", return_value=True),
		):
			install.after_migrate()

		ensure_defaults.assert_called_once_with()
		app_setup.assert_called_once_with()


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
			is_standard=1, delimiter=";", decimal_separator=".",
		)

		setup.ensure_standard_profile()

		self.db.set_value.assert_called_once_with(
			"BMD Export Profile", setup.STANDARD_PROFILE, "decimal_separator", ",",
		)
		self.get_doc.assert_not_called()

	def test_setup_preserves_customer_formats_and_is_idempotent(self):
		for is_standard, delimiter, decimal_separator in (
			(0, ";", "."),
			(1, ",", "."),
			(1, ";", ","),
		):
			with self.subTest(is_standard=is_standard, delimiter=delimiter, decimal_separator=decimal_separator):
				self.db.exists.return_value = True
				self.db.get_value.return_value = SimpleNamespace(
					is_standard=is_standard, delimiter=delimiter, decimal_separator=decimal_separator,
				)

				setup.ensure_standard_profile()

				self.db.set_value.assert_not_called()
				self.get_doc.assert_not_called()
