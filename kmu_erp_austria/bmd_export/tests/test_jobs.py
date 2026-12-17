from __future__ import annotations

import json
import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export.services import jobs
from kmu_erp_austria.bmd_export.services.mapping import MappingResolutionError
from kmu_erp_austria.bmd_export.services.mapping_checks import InvoiceValidationErrors


class TestBMDPreviewValidation(unittest.TestCase):
	def setUp(self):
		self.batch = SimpleNamespace(
			name="BMD-EXP-TEST",
			company="Test Company",
			status="Draft",
			from_date=date(2026, 9, 1),
			to_date=date(2026, 9, 30),
			include_sales_invoices=0,
			include_purchase_invoices=1,
			supersedes=None,
		)

		def transition(status, **values):
			self.batch.status = status
			for fieldname, value in values.items():
				setattr(self.batch, fieldname, value)

		self.batch.transition = Mock(side_effect=transition)
		self.db = Mock()
		self.db.get_value.return_value = date(2026, 9, 15)
		self.enterContext(patch.object(frappe, "db", new=self.db))
		self.enterContext(patch.object(frappe, "get_doc", return_value=self.batch))
		self.enterContext(patch.object(jobs, "require_batch"))
		self.enterContext(patch.object(jobs, "_clear_items"))
		self.enterContext(patch.object(jobs, "_progress"))
		self.enterContext(patch.object(jobs, "_", side_effect=lambda text: text))
		self.enterContext(
			patch.object(
				jobs,
				"_settings",
				return_value=(SimpleNamespace(csv_filename="buchungen.csv", max_booking_rows=100), Mock()),
			)
		)
		self.enterContext(patch.object(jobs, "settings_snapshot", return_value={}))
		self.enterContext(patch.object(jobs, "mapping_snapshot", return_value=[]))
		self.insert_item = self.enterContext(patch.object(jobs, "_insert_item"))
		self.vouchers = self.enterContext(
			patch.object(
				jobs,
				"select_invoices",
				return_value=[
					("Purchase Invoice", "ACC-PINV-2026-00001"),
					("Purchase Invoice", "ACC-PINV-2026-00002"),
				],
			)
		)
		self.export_invoice = self.enterContext(patch.object(jobs, "export_invoice"))

	def test_invoice_errors_are_visible_and_successful_revalidation_clears_them(self):
		self.export_invoice.side_effect = [
			MappingResolutionError(
				"MISSING_MAPPING",
				"Missing party mapping.",
				{"party_type": "Supplier", "party": "Example Supplier"},
			),
			MappingResolutionError(
				"MISSING_MAPPING",
				"Missing Cost Center dimension mapping.",
				{"source_type": "Cost Center", "source_field": "", "source_value": "Main - TC"},
			),
		]

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Invalid")
		self.assertEqual(result["voucher_count"], 2)
		self.assertEqual(
			self.batch.error_message,
			"ACC-PINV-2026-00001: Missing party mapping. (Supplier, Example Supplier)\n"
			"ACC-PINV-2026-00002: Missing Cost Center dimension mapping. (Cost Center, Main - TC)",
		)
		self.assertEqual(json.loads(self.batch.validation_log), result["errors"])
		self.assertEqual(self.insert_item.call_count, 2)
		self.assertTrue(all(call.args[0]["status"] == "Invalid" for call in self.insert_item.call_args_list))

		self.export_invoice.side_effect = None
		self.export_invoice.return_value = SimpleNamespace(
			invoice=SimpleNamespace(doctype="Purchase Invoice", posting_date=date(2026, 9, 15)),
			rows=[{"satzart": 0}],
			attachments=[],
			used_mappings=set(),
			net_total=Decimal("10"),
			tax_total=Decimal("2"),
			gross_total=Decimal("12"),
			fingerprint="unchanged",
			warnings=[],
			account_preview=[],
		)

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Ready")
		self.assertEqual(result["errors"], [])
		self.assertEqual(self.batch.error_message, "")
		self.assertEqual(self.batch.validation_log, "[]")
		self.assertEqual(self.batch.booking_line_count, 2)
		self.assertEqual(self.batch.gross_total, Decimal("24"))
		self.db.commit.assert_not_called()

	def test_empty_selection_has_a_readable_error_without_invoice_context(self):
		self.vouchers.return_value = []

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Invalid")
		self.assertEqual(result["voucher_count"], 0)
		self.assertEqual(result["errors"][0]["code"], "NO_VOUCHERS")
		self.assertEqual(self.batch.error_message, "No unexported invoices match the selection.")
		self.assertEqual(json.loads(self.batch.validation_log), result["errors"])
		self.export_invoice.assert_not_called()
		self.insert_item.assert_not_called()
		self.db.commit.assert_not_called()

	def test_all_errors_for_one_invoice_are_saved_in_batch_and_item(self):
		self.vouchers.return_value = [("Purchase Invoice", "INV-1")]
		issues = [
			{"code": "MISSING_MAPPING", "message": "Missing supplier.", "context": {"party": "Supplier-1"}},
			{"code": "MISSING_MAPPING", "message": "Missing tax.", "context": {"rate": "20"}},
			{"code": "ATTACHMENT_REQUIRED", "message": "Missing attachment.", "context": {}},
		]
		self.export_invoice.side_effect = InvoiceValidationErrors(issues)

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Invalid")
		self.assertEqual(result["voucher_count"], 1)
		self.assertEqual(len(result["errors"]), 3)
		self.assertTrue(all(issue["voucher_name"] == "INV-1" for issue in result["errors"]))
		self.assertEqual(json.loads(self.batch.validation_log), result["errors"])
		self.assertEqual(self.insert_item.call_count, 1)
		self.assertEqual(json.loads(self.insert_item.call_args.args[0]["errors_json"]), result["errors"])

	def successful_export(self, voucher_name, source_account, target_account, reason="Item Default"):
		return SimpleNamespace(
			invoice=SimpleNamespace(doctype="Purchase Invoice", posting_date=date(2026, 9, 15)),
			rows=[{"satzart": 0, "gkonto": target_account}],
			attachments=[],
			used_mappings={f"MAP-{target_account}"},
			net_total=Decimal("10"),
			tax_total=Decimal("2"),
			gross_total=Decimal("12"),
			fingerprint=f"fingerprint-{voucher_name}",
			warnings=[],
			account_preview=[
				{
					"voucher_type": "Purchase Invoice",
					"voucher_name": voucher_name,
					"item_row": f"ITEM-{voucher_name}",
					"item_code": "RING-CLIPS" if reason == "Item Default" else "SERVICE",
					"erpnext_account": "3310 - C" if reason == "Item Default" else source_account,
					"bmd_source_account": source_account,
					"bmd_account": target_account,
					"source_reason": reason,
				}
			],
		)

	def test_account_preview_is_preserved_per_invoice_and_aggregated_for_batch(self):
		stock = self.successful_export("ACC-PINV-2026-00001", "5000 - C", "5000")
		service = self.successful_export("ACC-PINV-2026-00002", "5700 - C", "5700", "Invoice")
		self.export_invoice.side_effect = [stock, service]

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Ready")
		self.assertEqual(
			json.loads(self.batch.account_preview_json), stock.account_preview + service.account_preview
		)
		self.assertEqual(
			[json.loads(call.args[0]["account_preview_json"]) for call in self.insert_item.call_args_list],
			[stock.account_preview, service.account_preview],
		)
		self.assertEqual(json.loads(self.batch.account_preview_json)[0]["erpnext_account"], "3310 - C")
		self.assertEqual(json.loads(self.batch.account_preview_json)[0]["bmd_source_account"], "5000 - C")

	def test_revalidation_removes_stale_preview_if_invoice_selection_fails(self):
		self.batch.status = "Ready"
		self.batch.account_preview_json = '[{"bmd_account":"obsolete"}]'
		self.vouchers.side_effect = RuntimeError("Invoice selection failed.")

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Invalid")
		self.assertEqual(json.loads(self.batch.account_preview_json), [])
		self.export_invoice.assert_not_called()
		self.insert_item.assert_not_called()
		self.db.commit.assert_not_called()

	def test_revalidation_keeps_only_current_successful_invoice_accounts(self):
		self.batch.status = "Ready"
		self.batch.account_preview_json = '[{"bmd_account":"obsolete"}]'
		stock = self.successful_export("ACC-PINV-2026-00001", "5000 - C", "5000")
		self.export_invoice.side_effect = [
			stock,
			InvoiceValidationErrors(
				[
					{
						"code": "MISSING_MAPPING",
						"message": "Missing account mapping.",
						"context": {"erpnext_account": "5700 - C"},
					}
				]
			),
		]

		result = jobs.validate_batch(self.batch.name)

		self.assertEqual(result["status"], "Invalid")
		self.assertEqual(json.loads(self.batch.account_preview_json), stock.account_preview)
		self.assertEqual(self.insert_item.call_args_list[0].args[0]["status"], "Valid")
		self.assertEqual(self.insert_item.call_args_list[1].args[0]["status"], "Invalid")
		self.assertNotIn("account_preview_json", self.insert_item.call_args_list[1].args[0])


class TestBMDGenerationErrors(unittest.TestCase):
	def setUp(self):
		self.batch = SimpleNamespace(
			doctype="BMD Export Batch",
			name="BMD-EXP-TEST",
			company="Test Company",
			status="Generating",
			requested_by="Administrator",
			supersedes=None,
		)

		def transition(status, **values):
			self.batch.status = status
			for fieldname, value in values.items():
				setattr(self.batch, fieldname, value)

		self.batch.transition = Mock(side_effect=transition)
		self.db = Mock()
		self.enterContext(patch.object(frappe, "db", new=self.db))
		self.get_doc = self.enterContext(patch.object(frappe, "get_doc", return_value=self.batch))
		self.enterContext(
			patch.object(
				frappe,
				"get_all",
				return_value=[
					SimpleNamespace(
						name="BMD-ITEM-1",
						voucher_type="Sales Invoice",
						voucher_name="ACC-SINV-2026-00001-1",
						fingerprint="unchanged",
					)
				],
			)
		)
		self.lock = Mock()
		self.lock.acquire.return_value = True
		cache = Mock()
		cache.lock.return_value = self.lock
		self.enterContext(patch.object(frappe, "cache", new=cache))
		self.original_user = frappe.session.user
		self.set_user = self.enterContext(patch.object(frappe, "set_user"))
		self.enterContext(patch.object(jobs, "require_batch"))
		self.enterContext(patch.object(jobs, "_progress"))
		self.enterContext(patch.object(jobs, "_", side_effect=lambda text: text))
		self.enterContext(
			patch.object(
				jobs,
				"_settings",
				return_value=(SimpleNamespace(csv_filename="buchungen.csv"), Mock()),
			)
		)
		self.notify_status = self.enterContext(patch.object(jobs, "_notify_status"))
		self.export_invoice = self.enterContext(patch.object(jobs, "export_invoice"))
		self.save_file = self.enterContext(patch.object(jobs, "save_file"))

	def test_worker_preserves_invoice_codes_and_print_format_context(self):
		issues = [
			{
				"code": "PDF_GENERATION_FAILED",
				"message": "Unable to generate the Sales Invoice PDF: broken image links",
				"context": {"print_format": "Sales Print"},
			},
			{
				"code": "MISSING_MAPPING",
				"message": "Missing tax mapping.",
				"context": {"account": "35020 - Umsatzsteuer 20% - KEA", "rate": "20"},
			},
		]
		self.export_invoice.side_effect = InvoiceValidationErrors(issues)

		with self.assertRaises(InvoiceValidationErrors) as raised:
			jobs.generate_batch(self.batch.name)

		self.assertEqual(self.batch.status, "Failed")
		errors = json.loads(self.batch.validation_log)
		self.assertEqual([error["code"] for error in errors], ["PDF_GENERATION_FAILED", "MISSING_MAPPING"])
		self.assertEqual(errors[0]["context"], {"print_format": "Sales Print"})
		self.assertEqual(errors[1]["context"], issues[1]["context"])
		self.assertTrue(all(error["voucher_type"] == "Sales Invoice" for error in errors))
		self.assertTrue(all(error["voucher_name"] == "ACC-SINV-2026-00001-1" for error in errors))
		self.assertEqual(raised.exception.errors, errors)
		self.assertNotIn("voucher_name", issues[0])
		self.assertEqual(
			self.batch.error_message,
			"ACC-SINV-2026-00001-1: Unable to generate the Sales Invoice PDF: broken image links (Sales Print)\n"
			"ACC-SINV-2026-00001-1: Missing tax mapping. (35020 - Umsatzsteuer 20% - KEA, 20)",
		)
		self.db.rollback.assert_called_once()
		self.db.commit.assert_called_once()
		self.notify_status.assert_called_once_with(self.batch)
		self.save_file.assert_not_called()
		self.lock.release.assert_called_once()
		self.assertEqual(self.set_user.call_args.args, (self.original_user,))

	def test_non_validation_error_retains_failure_status_and_message(self):
		error = RuntimeError("PDF engine unavailable.")
		self.export_invoice.side_effect = error

		with self.assertRaises(RuntimeError) as raised:
			jobs.generate_batch(self.batch.name)

		self.assertIs(raised.exception, error)
		self.assertEqual(self.batch.status, "Failed")
		self.assertEqual(self.batch.error_message, "PDF engine unavailable.")
		self.assertEqual(
			json.loads(self.batch.validation_log),
			[{"code": "RuntimeError", "message": "PDF engine unavailable.", "context": {}}],
		)
		self.db.rollback.assert_called_once()
		self.db.commit.assert_called_once()
		self.lock.release.assert_called_once()

	def test_changed_stock_account_fingerprint_requires_fresh_preview(self):
		self.export_invoice.return_value = SimpleNamespace(fingerprint="changed-item-default")

		with self.assertRaisesRegex(ValueError, "Preview fingerprint changed.*validate again"):
			jobs.generate_batch(self.batch.name)

		self.assertEqual(self.batch.status, "Failed")
		self.assertIn("validate again", self.batch.error_message)
		self.save_file.assert_not_called()
		self.db.rollback.assert_called_once()
		self.db.commit.assert_called_once()
		self.lock.release.assert_called_once()

	def test_lock_contention_does_not_fail_another_workers_batch(self):
		self.lock.acquire.return_value = False

		with self.assertRaisesRegex(RuntimeError, "already being generated"):
			jobs.generate_batch(self.batch.name)

		self.assertEqual(self.batch.status, "Generating")
		self.batch.transition.assert_not_called()
		self.export_invoice.assert_not_called()
		self.save_file.assert_not_called()
		self.db.commit.assert_not_called()
		self.db.rollback.assert_not_called()
		self.lock.release.assert_not_called()
		self.get_doc.assert_not_called()

	def test_disabled_or_missing_requester_cannot_generate_files(self):
		for enabled in (0, None):
			with self.subTest(enabled=enabled):
				self.batch.status = "Generating"
				self.batch.requested_by = "disabled@example.invalid"
				self.db.get_value.return_value = enabled
				self.set_user.reset_mock()
				with self.assertRaises(frappe.PermissionError):
					jobs.generate_batch(self.batch.name)
				self.assertEqual(self.batch.status, "Failed")
				self.export_invoice.assert_not_called()
				self.save_file.assert_not_called()
				self.set_user.assert_called_once_with(self.original_user)

	def test_guest_or_empty_requester_cannot_generate_files(self):
		for user in ("Guest", "", None):
			with self.subTest(user=user):
				self.batch.status = "Generating"
				self.batch.requested_by = user
				self.set_user.reset_mock()
				with self.assertRaises(frappe.PermissionError):
					jobs.generate_batch(self.batch.name)
				self.assertEqual(self.batch.status, "Failed")
				self.export_invoice.assert_not_called()
				self.save_file.assert_not_called()
				self.set_user.assert_called_once_with(self.original_user)

	def test_successful_generation_commits_artifacts_before_unlocking_and_restores_user(self):
		self.batch.requested_by = "exporter@example.invalid"
		self.db.get_value.return_value = 1
		self.export_invoice.return_value = SimpleNamespace(
			fingerprint="unchanged", rows=[{"satzart": 0}], attachments=[]
		)
		self.save_file.return_value = SimpleNamespace(file_url="/private/files/export.zip")
		self.enterContext(patch.object(jobs, "render_csv", return_value=b"csv"))
		self.enterContext(patch.object(jobs, "build_zip", return_value=b"zip"))
		item_doc = SimpleNamespace(flags=SimpleNamespace(), save=Mock())
		self.enterContext(
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda doctype, _name, **_kwargs: self.batch
				if doctype == "BMD Export Batch"
				else item_doc,
			)
		)
		events = Mock()
		events.attach_mock(self.db.commit, "commit")
		events.attach_mock(self.lock.release, "release")

		jobs.generate_batch(self.batch.name)

		self.assertEqual(self.batch.status, "Completed")
		self.db.get_value.assert_called_once_with("User", self.batch.requested_by, "enabled")
		self.assertEqual(
			[call.args[0] for call in self.set_user.call_args_list],
			[self.batch.requested_by, self.original_user],
		)
		self.assertEqual(events.mock_calls, [unittest.mock.call.commit(), unittest.mock.call.release()])
		self.db.rollback.assert_not_called()
		self.lock.release.assert_called_once()

	def test_worker_uses_a_locking_read_before_checking_requester(self):
		self.export_invoice.side_effect = RuntimeError("PDF failed")
		events = Mock()
		events.attach_mock(self.lock.acquire, "acquire")
		events.attach_mock(self.get_doc, "get_doc")

		with self.assertRaisesRegex(RuntimeError, "PDF failed"):
			jobs.generate_batch(self.batch.name)

		self.assertEqual(
			events.mock_calls[:2],
			[
				unittest.mock.call.acquire(blocking=True),
				unittest.mock.call.get_doc("BMD Export Batch", self.batch.name, for_update=True),
			],
		)


if __name__ == "__main__":
	unittest.main()
