from __future__ import annotations

import unittest
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.bmd_export import api
from kmu_erp_austria.bmd_export.services.account_mapping import auto_map_accounts

COMPANY = "Mapping Test Company"


class TestBMDAutomaticAccountMapping(unittest.TestCase):
	def setUp(self):
		self.rows = {"Account": [], "BMD Account": [], "BMD Account Mapping": []}
		self.hidden_rows = {"Account": [], "BMD Account": [], "BMD Account Mapping": []}
		self.inserted = []
		self.get_list = self.enterContext(patch.object(frappe, "get_list", side_effect=self.list_rows))
		self.enterContext(patch.object(frappe, "get_all", side_effect=self.all_rows))
		self.get_doc = self.enterContext(patch.object(frappe, "get_doc", side_effect=self.new_mapping))
		self.enterContext(
			patch("kmu_erp_austria.bmd_export.services.account_mapping._", side_effect=lambda text: text)
		)

	def list_rows(self, doctype, **kwargs):
		rows = self.filtered_rows(doctype, self.rows[doctype], kwargs)
		if kwargs.get("run") is False:
			query = Mock()
			query.for_update.return_value = query
			query.run.return_value = rows
			return query
		return rows

	def all_rows(self, doctype, **kwargs):
		return self.filtered_rows(doctype, self.rows[doctype] + self.hidden_rows[doctype], kwargs)

	def filtered_rows(self, doctype, rows, kwargs):
		filters = kwargs.get("filters", {})
		return [row for row in rows if all(row.get(key) == value for key, value in filters.items())]

	def new_mapping(self, values):
		self.assertEqual(values["doctype"], "BMD Account Mapping")
		doc = Mock()

		def insert(*args, **kwargs):
			self.assertFalse(kwargs.get("ignore_permissions"))
			row = frappe._dict({"name": f"AUTO-{len(self.inserted) + 1}", **values})
			self.rows["BMD Account Mapping"].append(row)
			self.inserted.append(row)
			return doc

		doc.insert.side_effect = insert
		return doc

	def account(self, number, name="ERP Account", **values):
		row = frappe._dict(
			{
				"name": name,
				"company": COMPANY,
				"account_number": number,
				"account_name": "Account label",
				"is_group": 0,
				"disabled": 0,
				**values,
			}
		)
		self.rows["Account"].append(row)
		return row

	def bmd_account(self, number, name="BMD Account", **values):
		row = frappe._dict(
			{
				"name": name,
				"company": COMPANY,
				"account_number": number,
				"account_name": "Account label",
				"active": 1,
				**values,
			}
		)
		self.rows["BMD Account"].append(row)
		return row

	def mapping(self, **values):
		row = frappe._dict(
			{
				"name": "EXISTING",
				"company": COMPANY,
				"erpnext_account": "ERP Account",
				"bmd_account": "BMD Account",
				"active": 1,
				"priority": 0,
				"valid_from": None,
				"valid_to": None,
				"country": None,
				"tax_category": None,
				"item_group": None,
				**values,
			}
		)
		self.rows["BMD Account Mapping"].append(row)
		return row

	def test_exact_number_match_wins_over_leading_zero_alternatives(self):
		self.account("004000")
		self.bmd_account("004000", name="Exact BMD Account")
		self.bmd_account("4000", name="Normalized BMD Account")

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["created"], 1)
		self.assertEqual(result["unmapped"], [])
		self.assertEqual(self.inserted[0]["bmd_account"], "Exact BMD Account")
		self.assertEqual(self.inserted[0]["company"], COMPANY)
		self.assertEqual(self.inserted[0]["erpnext_account"], "ERP Account")
		self.assertEqual(self.inserted[0]["active"], 1)
		for field in ("valid_from", "valid_to", "country", "tax_category", "item_group"):
			self.assertEqual(self.inserted[0].get(field), "", "Generic rules must suppress user defaults")

	def test_unique_leading_zero_match_is_idempotent(self):
		self.account("4000")
		self.bmd_account("004000")

		first = auto_map_accounts(COMPANY)
		second = auto_map_accounts(COMPANY)

		self.assertEqual(
			first, {"company": COMPANY, "total": 1, "created": 1, "already_mapped": 0, "unmapped": []}
		)
		self.assertEqual(
			second, {"company": COMPANY, "total": 1, "created": 0, "already_mapped": 1, "unmapped": []}
		)
		self.assertEqual(len(self.inserted), 1)

	def test_only_enabled_leaf_accounts_of_selected_company_are_considered(self):
		self.account("4000", name="Eligible")
		self.account("4000", name="Group", is_group=1)
		self.account("4000", name="Disabled", disabled=1)
		self.account("4000", name="Other Company", company="Another Company")
		self.bmd_account("4000")

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["total"], 1)
		self.assertEqual(result["created"], 1)
		self.assertEqual(self.inserted[0]["erpnext_account"], "Eligible")

	def test_missing_numbers_unmatched_numbers_and_inactive_targets_are_reported(self):
		self.account("", name="Missing Number")
		self.account("4000", name="No Matching Number")
		self.account("5000", name="Inactive Target")
		self.bmd_account("6000")
		self.bmd_account("005000", name="Inactive BMD", active=0)

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["created"], 0)
		self.assertEqual(result["already_mapped"], 0)
		self.assertEqual(result["total"], 3)
		self.assertEqual(
			{row["erpnext_account"]: row["reason_code"] for row in result["unmapped"]},
			{
				"Missing Number": "MISSING_ACCOUNT_NUMBER",
				"No Matching Number": "NO_MATCH",
				"Inactive Target": "INACTIVE_BMD_ACCOUNT",
			},
		)
		for row in result["unmapped"]:
			self.assertTrue(row["reason"])
			self.assertEqual(row["account_name"], "Account label")
		self.assertEqual(self.inserted, [])

	def test_ambiguous_normalized_bmd_numbers_are_not_guessed(self):
		self.account("4000")
		self.bmd_account("04000", name="BMD A")
		self.bmd_account("004000", name="BMD B")

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["unmapped"][0]["reason_code"], "AMBIGUOUS_ACCOUNT_NUMBER")
		self.assertEqual(self.inserted, [])

	def test_ambiguous_normalized_erp_numbers_are_not_guessed(self):
		self.account("04000", name="ERP A")
		self.account("004000", name="ERP B")
		self.bmd_account("4000")

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["created"], 0)
		self.assertEqual(len(result["unmapped"]), 2)
		self.assertTrue(all(row["reason_code"] == "AMBIGUOUS_ACCOUNT_NUMBER" for row in result["unmapped"]))
		self.assertEqual(self.inserted, [])

	def test_hidden_number_collisions_prevent_automatic_mapping(self):
		account = self.account("4000")
		bmd_account = self.bmd_account("004000")
		for doctype, template in (("Account", account), ("BMD Account", bmd_account)):
			with self.subTest(hidden_doctype=doctype):
				self.hidden_rows = {"Account": [], "BMD Account": [], "BMD Account Mapping": []}
				self.hidden_rows[doctype].append(
					frappe._dict({**template, "name": "Hidden Account", "account_number": "04000"})
				)

				result = auto_map_accounts(COMPANY)

				self.assertEqual(result["total"], 1)
				self.assertEqual(len(result["unmapped"]), 1)
				self.assertEqual(result["unmapped"][0]["erpnext_account"], "ERP Account")
				self.assertEqual(result["unmapped"][0]["reason_code"], "AMBIGUOUS_ACCOUNT_NUMBER")
				self.assertEqual(self.inserted, [])

	def test_existing_unrestricted_mapping_is_kept_even_if_numbers_differ(self):
		self.account("4000")
		self.bmd_account("5000")
		existing = self.mapping(priority=7)

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["already_mapped"], 1)
		self.assertEqual(result["unmapped"], [])
		self.assertEqual(existing["priority"], 7)
		self.assertEqual(self.inserted, [])

	def test_existing_hidden_mapping_is_preserved(self):
		self.account("4000")
		self.bmd_account("4000")
		existing = self.mapping()
		self.rows["BMD Account Mapping"].remove(existing)
		self.hidden_rows["BMD Account Mapping"].append(existing)

		result = auto_map_accounts(COMPANY)

		self.assertEqual(result["created"], 0)
		self.assertEqual(result["unmapped"][0]["reason_code"], "EXISTING_MAPPING")
		self.assertEqual(self.inserted, [])

	def test_other_existing_mappings_are_preserved_for_manual_review(self):
		self.account("4000")
		self.bmd_account("4000")
		cases = (
			{"active": 0},
			{"country": "Austria"},
			{"tax_category": "Domestic"},
			{"item_group": "Products"},
			{"valid_from": "2026-01-01"},
			{"valid_to": "2026-12-31"},
			{"bmd_account": "Missing BMD Account"},
		)
		for values in cases:
			with self.subTest(values=values):
				self.rows["BMD Account Mapping"] = []
				existing = self.mapping(**values)
				original = dict(existing)

				result = auto_map_accounts(COMPANY)

				self.assertEqual(result["created"], 0)
				self.assertEqual(result["already_mapped"], 0)
				self.assertEqual(result["unmapped"][0]["reason_code"], "EXISTING_MAPPING")
				self.assertEqual(dict(existing), original)
				self.assertEqual(self.inserted, [])


class TestBMDAutomaticAccountMappingAPI(unittest.TestCase):
	def setUp(self):
		self.require_manager = self.enterContext(patch.object(api, "require_manager_role"))
		self.require_company = self.enterContext(patch.object(api, "require_company"))
		self.has_permission = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
		self.db = Mock()
		self.enterContext(patch.object(frappe, "db", new=self.db))
		self.db.get_value.return_value = COMPANY
		self.map_accounts = self.enterContext(patch.object(api, "auto_map_account_rows"))

	def test_endpoint_requires_post_and_authenticated_user(self):
		self.assertSequenceEqual(
			frappe.allowed_http_methods_for_whitelisted_func[api.auto_map_accounts], ["POST"]
		)
		self.assertNotIn(api.auto_map_accounts, frappe.guest_methods)

	def test_permissions_are_checked_before_mapping(self):
		expected = {"created": 1}
		self.map_accounts.return_value = expected

		result = api.auto_map_accounts(COMPANY)

		self.assertEqual(result, expected)
		self.require_manager.assert_called_once_with()
		self.require_company.assert_called_once_with(COMPANY)
		self.assertEqual(
			self.has_permission.call_args_list,
			[
				call("Account", ptype="read", throw=True),
				call("BMD Account", ptype="read", throw=True),
				call("BMD Account Mapping", ptype="read", throw=True),
				call("BMD Account Mapping", ptype="create", throw=True),
			],
		)
		self.db.get_value.assert_called_once_with("Company", COMPANY, "name", for_update=True)
		self.map_accounts.assert_called_once_with(COMPANY)

	def test_any_failed_authorization_prevents_mapping(self):
		for guard in (self.require_manager, self.require_company):
			with self.subTest(guard=guard):
				guard.side_effect = frappe.PermissionError
				with self.assertRaises(frappe.PermissionError):
					api.auto_map_accounts(COMPANY)
				self.map_accounts.assert_not_called()
				guard.side_effect = None

		for denied in (
			("Account", "read"),
			("BMD Account", "read"),
			("BMD Account Mapping", "read"),
			("BMD Account Mapping", "create"),
		):
			with self.subTest(denied=denied):

				def permission(doctype, ptype, **kwargs):
					if (doctype, ptype) == denied:
						raise frappe.PermissionError
					return True

				self.has_permission.side_effect = permission
				with self.assertRaises(frappe.PermissionError):
					api.auto_map_accounts(COMPANY)
				self.map_accounts.assert_not_called()
