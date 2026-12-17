from __future__ import annotations

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export import api
from kmu_erp_austria.bmd_export.services import naming


class TestBMDFilenamePreview(unittest.TestCase):
	def setUp(self):
		self.role = self.enterContext(patch.object(api, "require_manager_role"))
		self.enterContext(patch.object(naming, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(api, "_", side_effect=lambda text: text))

	def test_sales_preview_keeps_existing_default_context(self):
		filename = api.preview_document_filename("{{ invoice_number }}-{{ party_name }}")
		self.assertEqual(filename, "AR-2026-0042-Musterkunde.pdf")

	def test_purchase_preview_uses_supplier_invoice_number_and_name(self):
		filename = api.preview_document_filename(
			"ER-{{ bill_no or voucher_name }}-{{ party_name }}_{{ attachment_no }}",
			voucher_type="Purchase Invoice",
		)
		self.assertEqual(filename, "ER-2026-0042-Musterlieferant_1.pdf")

	def test_purchase_invoice_number_follows_selected_source(self):
		for source, expected in (
			("ERPNext Name", "ACC-PINV-2026-0042.pdf"),
			("Supplier Invoice Number", "2026-0042.pdf"),
		):
			with self.subTest(source=source):
				filename = api.preview_document_filename(
					"{{ invoice_number }}", voucher_type="Purchase Invoice", purchase_belegnr_source=source
				)
				self.assertEqual(filename, expected)

	def test_blank_supplier_number_falls_back_to_internal_name(self):
		filename = api.preview_document_filename(
			"ER-{{ bill_no or voucher_name }}",
			voucher_type="Purchase Invoice",
			context_json=json.dumps({"bill_no": ""}),
		)
		self.assertEqual(filename, "ER-ACC-PINV-2026-0042.pdf")

	def test_original_filename_variables_match_attachment_extension(self):
		filename = api.preview_document_filename(
			"{{ original_stem }}-{{ extension }}", original_filename="scan.JPG"
		)
		self.assertEqual(filename, "scan-jpg.JPG")

	def test_preview_uses_selected_profile_delimiter_and_encoding(self):
		profile = SimpleNamespace(encoding="cp1252", delimiter=",", check_permission=Mock())
		with patch.object(frappe, "get_doc", return_value=profile) as get_profile:
			filename = api.preview_document_filename(
				"{{ party_name }}",
				voucher_type="Purchase Invoice",
				export_profile="Profile",
				context_json=json.dumps({"party_name": "Supplier, Ltd"}),
			)
			self.assertEqual(filename, "Supplier- Ltd.pdf")
			get_profile.assert_called_once_with("BMD Export Profile", "Profile")
			profile.check_permission.assert_called_once_with("read")
			with self.assertRaises(ValueError):
				api.preview_document_filename(
					"{{ party_name }}",
					export_profile="Profile",
					context_json=json.dumps({"party_name": "😀"}),
				)

	def test_preview_does_not_bypass_role_or_profile_permissions(self):
		self.role.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			api.preview_document_filename("test", voucher_type="Purchase Invoice")
		self.role.side_effect = None
		profile = SimpleNamespace(check_permission=Mock(side_effect=frappe.PermissionError))
		with patch.object(frappe, "get_doc", return_value=profile), self.assertRaises(frappe.PermissionError):
			api.preview_document_filename("test", export_profile="Profile")

	def test_invalid_or_ambiguous_context_is_rejected_before_rendering(self):
		with (
			patch.object(frappe, "throw", side_effect=frappe.ValidationError),
			patch.object(api, "render_filename_stem") as render,
		):
			for context in ("[]", '{"party_name":"A","party_name":"B"}', '{"number":Infinity}', "invalid"):
				with self.subTest(context=context), self.assertRaises(frappe.ValidationError):
					api.preview_document_filename("test", context_json=context)
		render.assert_not_called()

	def test_unsupported_invoice_type_is_rejected(self):
		with patch.object(frappe, "throw", side_effect=ValueError), self.assertRaises(ValueError):
			api.preview_document_filename("test", voucher_type="Journal Entry")


if __name__ == "__main__":
	unittest.main()
