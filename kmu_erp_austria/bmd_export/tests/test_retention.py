from __future__ import annotations

import json
import unittest
from datetime import datetime
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.bmd_export.services import retention


class TestBMDArtifactRetention(unittest.TestCase):
	def setUp(self):
		self.batch = frappe._dict(
			name="BMD-EXP-TEST",
			company="Test Company",
			completed_at=datetime(2026, 8, 1),
			csv_file="/private/files/export.csv",
			zip_file="/private/files/export.zip",
			retention_log="[]",
		)
		self.db = Mock()
		self.db.get_value.side_effect = self.get_value
		self.enterContext(patch.object(frappe, "db", new=self.db))
		self.enterContext(patch.object(frappe, "get_all", return_value=[self.batch]))
		self.delete = self.enterContext(patch.object(frappe, "delete_doc"))
		self.enterContext(patch.object(retention, "now_datetime", return_value=datetime(2026, 10, 8)))

	def get_value(self, doctype, filters, fieldname):
		if doctype == "BMD Export Settings":
			return 30
		self.assertEqual(doctype, "File")
		self.assertEqual(fieldname, "name")
		self.assertEqual(filters["attached_to_doctype"], "BMD Export Batch")
		self.assertEqual(filters["attached_to_name"], self.batch.name)
		self.assertEqual(filters["is_private"], 1)
		return "CSV-FILE" if filters["file_url"] == self.batch.csv_file else "ZIP-FILE"

	def test_cleanup_deletes_only_attached_private_files_and_leaves_commit_to_scheduler(self):
		retention.cleanup_expired_artifacts()

		self.assertEqual(
			self.delete.call_args_list,
			[
				call("File", "CSV-FILE", ignore_permissions=True),
				call("File", "ZIP-FILE", ignore_permissions=True),
			],
		)
		values = self.db.set_value.call_args.args[2]
		self.assertIsNone(values["csv_file"])
		self.assertIsNone(values["zip_file"])
		self.assertEqual(len(json.loads(values["retention_log"])[0]["artifacts"]), 2)
		self.db.commit.assert_not_called()

	def test_corrupt_audit_log_is_rejected_before_removing_any_file(self):
		for invalid in ("{", "{}"):
			self.batch.retention_log = invalid
			with self.subTest(log=invalid), self.assertRaises(ValueError):
				retention.cleanup_expired_artifacts()
		self.delete.assert_not_called()
		self.db.set_value.assert_not_called()

	def test_audit_update_failure_is_propagated_without_partial_commit(self):
		self.db.set_value.side_effect = RuntimeError("audit update failed")

		with self.assertRaisesRegex(RuntimeError, "audit update failed"):
			retention.cleanup_expired_artifacts()

		self.db.commit.assert_not_called()

	def test_unexpired_files_are_retained(self):
		self.batch.completed_at = datetime(2026, 10, 1)

		retention.cleanup_expired_artifacts()

		self.delete.assert_not_called()
		self.db.set_value.assert_not_called()
		self.db.commit.assert_not_called()


if __name__ == "__main__":
	unittest.main()
