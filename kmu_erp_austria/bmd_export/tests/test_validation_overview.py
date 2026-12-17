from __future__ import annotations

import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export.report.bmd_missing_mappings import bmd_missing_mappings as report
from kmu_erp_austria.bmd_export.services import exporter
from kmu_erp_austria.bmd_export.services.documents import DocumentValidationError
from kmu_erp_austria.bmd_export.services.mapping_checks import InvoiceValidationErrors
from kmu_erp_austria.bmd_export.services.transform import TransformError


class TestBMDValidationOverview(unittest.TestCase):
	def test_mapping_ledger_and_attachment_errors_are_checked_independently(self):
		invoice = SimpleNamespace(company="Test Company", posting_date=date(2026, 9, 1))
		settings = SimpleNamespace(company=invoice.company)
		profile = SimpleNamespace(encoding="utf-8-sig", delimiter=";")
		mapping_issue = {"code": "MISSING_MAPPING", "message": "Missing supplier.", "context": {}}
		used_names = {"buchungen.csv"}

		def unreadable_attachment(_invoice, _settings, _encoding, _delimiter, names):
			names.add("failed-invoice.pdf")
			raise DocumentValidationError("ATTACHMENT_REQUIRED", "Missing attachment.")

		with (
			patch.object(exporter, "load_invoice", return_value=invoice),
			patch.object(exporter, "collect_mapping_errors", return_value=[mapping_issue]),
			patch.object(exporter, "MappingResolver"),
			patch.object(exporter, "build_booking_lines") as build,
			patch.object(
				exporter,
				"reconcile_gl",
				side_effect=TransformError("GL_RECONCILIATION_FAILED", "Ledger mismatch."),
			) as ledger,
			patch.object(exporter, "collect_attachments", side_effect=unreadable_attachment) as attachments,
			patch.object(exporter, "mapping_snapshot") as snapshot,
		):
			with self.assertRaises(InvoiceValidationErrors) as raised:
				exporter.export_invoice("Purchase Invoice", "INV-1", settings, profile, used_names)

			self.assertEqual(
				[issue["code"] for issue in raised.exception.errors],
				["MISSING_MAPPING", "GL_RECONCILIATION_FAILED", "ATTACHMENT_REQUIRED"],
			)
			ledger.assert_called_once_with(invoice)
			attachments.assert_called_once()
			build.assert_not_called()
			snapshot.assert_not_called()
		self.assertEqual(used_names, {"buchungen.csv"})

	def test_attachment_access_errors_are_not_converted_into_setup_tasks(self):
		invoice = SimpleNamespace(company="Test Company", posting_date=date(2026, 9, 1))
		with (
			patch.object(exporter, "load_invoice", return_value=invoice),
			patch.object(
				exporter,
				"collect_mapping_errors",
				return_value=[{"code": "MISSING_MAPPING", "message": "Missing supplier.", "context": {}}],
			),
			patch.object(exporter, "MappingResolver"),
			patch.object(exporter, "reconcile_gl"),
			patch.object(exporter, "collect_attachments", side_effect=frappe.PermissionError),
		):
			with self.assertRaises(frappe.PermissionError):
				exporter.export_invoice(
					"Purchase Invoice",
					"INV-1",
					SimpleNamespace(company=invoice.company),
					SimpleNamespace(encoding="utf-8-sig", delimiter=";"),
					set(),
				)

	def test_report_preserves_every_issue_and_invoice_link(self):
		issues = [
			{"code": "MISSING_MAPPING", "message": "Missing supplier.", "context": {"party": "Supplier-1"}},
			{"code": "ATTACHMENT_REQUIRED", "message": "Missing attachment.", "context": {}},
		]
		settings = SimpleNamespace(export_profile="Profile", csv_filename="buchungen.csv")
		db = Mock()
		db.get_value.return_value = date(2026, 9, 1)
		with (
			patch.object(report, "require_company"),
			patch.object(report, "require_export_role"),
			patch.object(report, "_", side_effect=lambda text: text),
			patch.object(frappe, "get_doc", side_effect=[settings, Mock()]),
			patch.object(frappe, "db", new=db),
			patch.object(report, "select_invoices", return_value=[("Purchase Invoice", "INV-1")]) as select,
			patch.object(report, "export_invoice", side_effect=InvoiceValidationErrors(issues)),
		):
			columns, rows, message = report.execute(
				{
					"company": "Test Company",
					"from_date": "2026-09-01",
					"to_date": "2026-09-30",
					"voucher_type": "Purchase Invoice",
				}
			)
			self.assertEqual(len(rows), 2)
			self.assertTrue(all(row["voucher_name"] == "INV-1" for row in rows))
			self.assertEqual([row["error_code"] for row in rows], [issue["code"] for issue in issues])
			self.assertEqual(select.call_args.args[3:5], (False, True))
			self.assertTrue(select.call_args.kwargs["allow_reexport"])
			self.assertIn("attachments", message)
			self.assertIn("voucher_name", [column["fieldname"] for column in columns])


if __name__ == "__main__":
	unittest.main()
