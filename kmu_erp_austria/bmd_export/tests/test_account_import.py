from __future__ import annotations

import io
import unittest
from unittest.mock import patch
from uuid import uuid4

import frappe
from openpyxl import Workbook

from kmu_erp_austria.bmd_export.services import account_import


LONG_ACCOUNT_NAME = (
	"Einzelwertberichtigungen zu Forderungen aus Lieferforderungen und Leistungen gegenüber "
	"Unternehmen, mit denen ein Beteiligungsverhältnis besteht"
)


@unittest.skipUnless(getattr(frappe.local, "site", None), "requires an initialized Frappe site")
class TestBMDAccountImport(unittest.TestCase):
	def setUp(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		self.company = frappe.db.get_value("Company", {}, "name")
		if not self.company:
			self.skipTest("requires an existing Company")

		# Keep the import and its assertions in a transaction without creating ERPNext fixtures.
		savepoint = f"bmd_account_import_{uuid4().hex}"
		frappe.db.savepoint(savepoint)
		self.addCleanup(frappe.db.rollback, save_point=savepoint)
		while True:
			self.account_number = f"{uuid4().int % 10**10:010d}"
			if not frappe.db.exists(
				"BMD Account", {"company": self.company, "account_number": self.account_number}
			):
				break

	def test_csv_import_preserves_account_name_longer_than_140_characters(self):
		content = (
			f"Kto-Nr;Kontobezeichnung\r\n{self.account_number};{LONG_ACCOUNT_NAME}\r\n"
		).encode("utf-8-sig")
		self.assert_import_preserves_name("kontenplan.csv", content)

	def test_xlsx_import_preserves_account_name_longer_than_140_characters(self):
		workbook = Workbook()
		workbook.active.append(["Kto-Nr", "Kontobezeichnung"])
		workbook.active.append([self.account_number, LONG_ACCOUNT_NAME])
		content = io.BytesIO()
		workbook.save(content)
		workbook.close()
		self.assert_import_preserves_name("kontenplan.xlsx", content.getvalue())

	def assert_import_preserves_name(self, filename: str, content: bytes):
		self.assertGreater(len(LONG_ACCOUNT_NAME), 140)
		file_url = f"/private/files/{filename}"
		with patch.object(account_import, "_file", return_value=(filename, content)):
			preview = account_import.preview_accounts(self.company, file_url)
			self.assertEqual(preview[0]["status"], "New")
			self.assertEqual(preview[0]["account_name"], LONG_ACCOUNT_NAME)

			result = account_import.import_accounts(self.company, file_url, source="BMD regression test")
			self.assertEqual(result, {"created": 1, "skipped": 0, "total": 1})
			name = frappe.db.get_value(
				"BMD Account", {"company": self.company, "account_number": self.account_number}, "name"
			)
			self.assertIsNotNone(name)
			account = frappe.get_doc("BMD Account", name)
			self.assertEqual(account.account_number, self.account_number)
			self.assertEqual(account.account_name, LONG_ACCOUNT_NAME)
			self.assertEqual(
				frappe.db.get_value("BMD Account", name, "account_name"), LONG_ACCOUNT_NAME
			)

			# Importing the same chart again must leave the existing full name intact.
			result = account_import.import_accounts(self.company, file_url, source="BMD regression test")
			self.assertEqual(result, {"created": 0, "skipped": 1, "total": 1})
			account.reload()
			self.assertEqual(account.account_name, LONG_ACCOUNT_NAME)
