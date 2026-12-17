"""The BMD manager action only proposes missing, inactive mappings."""

import unittest
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.bmd_export.services import third_country_mappings as proposals


class TestThirdCountryMappings(unittest.TestCase):
	def setUp(self):
		self.company = "Test Austria"
		self.manager = self.enterContext(patch.object(proposals, "require_manager_role"))
		self.access = self.enterContext(patch.object(proposals, "require_company"))
		self.framework = self.enterContext(patch.object(proposals, "frappe"))
		self.enabled = self.enterContext(patch.object(proposals, "setup_enabled", return_value=True))
		self.template = self.enterContext(
			patch.object(proposals, "safe_group_template", return_value="Template")
		)
		self.enterContext(
			patch.object(proposals, "_get_account", side_effect=lambda company, number: f"{number} - AT")
		)
		self.framework.db.exists.return_value = None
		self.settings = Mock()
		self.proposed = []
		self.framework.get_doc.side_effect = self.get_doc

	def get_doc(self, values, name=None):
		if values == "BMD Export Settings":
			self.assertEqual(name, self.company)
			return self.settings
		doc = Mock()
		self.proposed.append((values, doc))
		return doc

	def test_access_checks_run_before_generating_any_proposals(self):
		for guard in (
			self.manager,
			self.access,
			self.settings.check_permission,
			self.framework.has_permission,
		):
			with self.subTest(check=guard):
				guard.side_effect = frappe.PermissionError
				with self.assertRaises(frappe.PermissionError):
					proposals.prepare_third_country_mappings(self.company)
				guard.side_effect = None
		self.manager.assert_called_with()
		self.access.assert_called_with(self.company)
		self.settings.check_permission.assert_called_with("write")
		self.framework.has_permission.assert_called_once_with("BMD Tax Mapping", ptype="create", throw=True)
		self.template.assert_not_called()
		self.assertEqual(self.proposed, [])

	def test_unconfigured_company_and_missing_accounts_do_not_generate_mappings(self):
		self.enabled.return_value = False
		self.framework.throw.side_effect = frappe.ValidationError
		with self.assertRaises(frappe.ValidationError):
			proposals.prepare_third_country_mappings(self.company)
		self.template.assert_not_called()
		self.enabled.return_value = True
		self.template.side_effect = lambda company, direction, title: title == proposals.EXPORT_GOODS
		with patch.object(proposals, "_get_account", return_value=None):
			self.assertEqual(proposals.prepare_third_country_mappings(self.company), 0)
		self.assertEqual(self.proposed, [])

	def test_only_inactive_company_scoped_account_proposals_with_balanced_pairs(self):
		self.assertEqual(proposals.prepare_third_country_mappings(self.company), 9)
		self.enabled.assert_called_once_with(self.company)
		rows = {}
		for data, doc in self.proposed:
			doc.insert.assert_called_once_with()
			self.assertEqual(data["doctype"], "BMD Tax Mapping")
			self.assertEqual(data["company"], self.company)
			self.assertEqual(data["country_group"], "Third Country")
			self.assertFalse(data["active"])
			self.assertFalse(data["tax_included_in_gross"])
			rows[data["erp_tax_account"], data["tax_rate"]] = data
		for number, code in (("3522", "5"), ("3523", "82"), ("2510", "80")):
			row = rows[f"{number} - AT", 0]
			self.assertEqual((row["bmd_tax_code"], row["sign_rule"]), (code, "Zero"))
		for rate in (20, 13, 10):
			debit, credit = rows["2502 - AT", rate], rows["3502 - AT", rate]
			self.assertFalse(debit["export_tax"])
			self.assertTrue(credit["export_tax"])
			self.assertEqual((credit["bmd_tax_code"], credit["sign_rule"]), ("19", "Output-side Tax"))
		self.framework.db.commit.assert_not_called()

	def test_preserves_existing_mappings_and_skips_unavailable_templates(self):
		self.template.side_effect = lambda company, direction, title: title != proposals.IMPORT_SERVICES
		self.framework.db.exists.return_value = "Existing mapping"
		self.assertEqual(proposals.prepare_third_country_mappings(self.company), 0)
		self.assertEqual(self.proposed, [])
		self.assertEqual(self.framework.db.exists.call_count, 3)
		self.assertIn(
			call(
				"BMD Tax Mapping",
				{
					"company": self.company,
					"erp_tax_account": "3522 - AT",
					"tax_rate": 0,
					"country_group": "Third Country",
					"transaction_type": ["in", ["Sales", "Both"]],
					"country": ["is", "not set"],
					"tax_category": ["is", "not set"],
				},
			),
			self.framework.db.exists.call_args_list,
		)
