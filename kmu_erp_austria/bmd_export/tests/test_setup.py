from __future__ import annotations

import unittest
from unittest.mock import patch

import frappe

from kmu_erp_austria import hooks, install
from kmu_erp_austria.bmd_export import setup


class TestBMDSetupHooks(unittest.TestCase):
	def test_sources_are_installed_before_any_company_exists(self):
		with (
			patch.object(frappe.db, "exists", return_value=True),
			patch.object(frappe, "get_all", return_value=[]),
			patch.object(setup, "ensure_bmd_tax_codes"),
			patch("kmu_erp_austria.bmd_export.services.account_suggestion_sources.ensure_account_suggestion_sources") as ensure_sources,
			patch("kmu_erp_austria.bmd_export.services.account_suggestions.ensure_account_suggestion_rules") as ensure_rules,
		):
			setup.ensure_bmd_export_defaults()
		ensure_sources.assert_called_once_with()
		ensure_rules.assert_not_called()

	def test_install_initializes_defaults_before_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch.object(install, "app_setup") as app_setup,
			patch.object(frappe, "is_setup_complete", return_value=False),
		):
			frappe.get_attr(hooks.after_install)()

		ensure_defaults.assert_called_once_with()
		app_setup.assert_not_called()

	def test_migrate_initializes_defaults_before_erpnext_setup(self):
		with (
			patch("kmu_erp_austria.bmd_export.setup.ensure_bmd_export_defaults") as ensure_defaults,
			patch.object(install, "app_setup") as app_setup,
			patch.object(frappe, "is_setup_complete", return_value=False),
		):
			for hook in hooks.after_migrate:
				frappe.get_attr(hook)()

		ensure_defaults.assert_called_once_with()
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
