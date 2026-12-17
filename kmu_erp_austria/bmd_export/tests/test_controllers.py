from __future__ import annotations

import unittest

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date

from kmu_erp_austria.bmd_export.setup import ensure_bmd_export_defaults


@unittest.skipUnless(getattr(frappe.local, "site", None), "requires an initialized Frappe site")
class TestBMDControllers(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert(
			ignore_permissions=True, ignore_if_duplicate=True
		)
		company = frappe.get_doc(
			{
				"doctype": "Company",
				"company_name": "Company For Testing",
				"abbr": "CFT",
				"default_currency": "EUR",
				"country": "Austria",
			}
		).insert(ignore_permissions=True, ignore_if_duplicate=True)
		self.company = company.name
		ensure_bmd_export_defaults()

	def make_batch(self, **values):
		return frappe.get_doc(
			{
				"doctype": "BMD Export Batch",
				"company": self.company,
				"from_date": "2026-01-01",
				"to_date": "2026-01-31",
				"include_sales_invoices": 1,
				"include_purchase_invoices": 1,
				**values,
			}
		).insert()

	def test_insert_cannot_spoof_completed_status_or_requester(self):
		batch = self.make_batch(status="Completed", requested_by="Guest")
		self.assertEqual(batch.status, "Draft")
		self.assertEqual(batch.requested_by, "Administrator")

	def test_draft_requester_cannot_be_changed_by_a_normal_save(self):
		batch = self.make_batch()
		batch.requested_by = "Guest"
		with self.assertRaises(frappe.ValidationError):
			batch.save()
		batch.reload()
		self.assertEqual(batch.requested_by, "Administrator")
		self.assertEqual(batch.status, "Draft")

	def test_draft_request_time_cannot_be_changed_by_a_normal_save(self):
		batch = self.make_batch()
		requested_at = batch.requested_at
		batch.requested_at = add_to_date(requested_at, minutes=1)
		with self.assertRaises(frappe.ValidationError):
			batch.save()
		batch.reload()
		self.assertEqual(batch.requested_at, requested_at)

	def test_unchanged_request_fields_allow_draft_saves_and_workflow_transitions(self):
		batch = self.make_batch()
		requested_at = batch.requested_at
		# REST transmits datetimes as strings; this is the same recorded instant.
		batch.requested_at = str(requested_at)
		batch.to_date = "2026-02-01"
		batch.save()
		batch.transition("Validating")
		batch.transition("Invalid")
		batch.transition("Validating")
		batch.transition("Ready")
		batch.transition("Generating")
		batch.transition("Completed")
		batch.reload()
		batch.requested_at = str(requested_at)
		batch.transition("Superseded")
		batch.reload()
		self.assertEqual(batch.requested_by, "Administrator")
		self.assertEqual(batch.requested_at, requested_at)
		self.assertEqual(batch.status, "Superseded")

	def test_status_changes_require_workflow_and_follow_state_machine(self):
		batch = self.make_batch()
		batch.status = "Validating"
		with self.assertRaises(frappe.ValidationError):
			batch.save()
		batch.reload()
		batch.transition("Validating")
		self.assertEqual(batch.status, "Validating")
		batch.transition("Invalid")
		self.assertEqual(batch.status, "Invalid")
		with self.assertRaises(frappe.ValidationError):
			batch.transition("Completed")

	def test_app_standard_profile_is_immutable(self):
		profile = frappe.get_doc("BMD Export Profile", "BMD NTCS Standard")
		profile.delimiter = ","
		with self.assertRaises(frappe.ValidationError):
			profile.save()

	def test_user_cannot_create_another_standard_profile(self):
		profile = frappe.get_doc(
			{
				"doctype": "BMD Export Profile",
				"profile_name": "Unauthorized Standard Profile",
				"is_active": 1,
				"is_standard": 1,
				"delimiter": ";",
				"encoding": "utf-8-sig",
				"decimal_separator": ".",
				"date_format": "%d.%m.%Y",
				"line_ending": "CRLF",
				"money_precision": 2,
				"tax_rate_precision": 3,
				"exchange_rate_precision": 8,
				"quantity_precision": 6,
				"columns": [{"field_name": "text"}],
			}
		)
		with self.assertRaises(frappe.ValidationError):
			profile.insert()
