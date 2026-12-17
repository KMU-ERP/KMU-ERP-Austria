from __future__ import annotations

import unittest
from unittest.mock import patch
from uuid import uuid4

import frappe

from kmu_erp_austria.bmd_export.doctype.bmd_tax_code.bmd_tax_code import validate_tax_code
from kmu_erp_austria.bmd_export.setup import ensure_bmd_tax_codes


class TestTaxCodeValues(unittest.TestCase):
	def test_numeric_codes_and_leading_zeros(self):
		for value, expected in [("1", "1"), (" 0042 ", "0042"), ("9999", "9999")]:
			self.assertEqual(validate_tax_code(value), expected)

	def test_invalid_codes_are_rejected(self):
		with patch("kmu_erp_austria.bmd_export.doctype.bmd_tax_code.bmd_tax_code._", side_effect=lambda x: x):
			for value in ("", "10000", "VAT", "1.5", "-1", "\N{ARABIC-INDIC DIGIT ONE}"):
				with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
					validate_tax_code(value)


@unittest.skipUnless(getattr(frappe.local, "site", None), "requires an initialized Frappe site")
class TestTaxCodeCatalogue(unittest.TestCase):
	def setUp(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		point = f"tax_codes_{uuid4().hex}"
		frappe.db.savepoint(point)
		self.addCleanup(frappe.db.rollback, save_point=point)

	def test_seed_is_repeatable_and_preserves_user_descriptions(self):
		code = frappe.get_doc("BMD Tax Code", "1")
		code.description = "Custom sales tax description"
		code.save()
		before = frappe.db.count("BMD Tax Code")
		ensure_bmd_tax_codes()
		ensure_bmd_tax_codes()
		self.assertEqual(frappe.db.count("BMD Tax Code"), before)
		self.assertEqual(frappe.db.get_value("BMD Tax Code", "1", "description"), code.description)

	def test_code_is_the_export_identifier_and_link_search_includes_description(self):
		meta = frappe.get_meta("BMD Tax Code")
		self.assertIn("description", meta.search_fields)
		for code in ("1", "2", "19", "79", "99"):
			doc = frappe.get_doc("BMD Tax Code", code)
			self.assertEqual(doc.name, doc.tax_code)
			self.assertTrue(doc.description)
		field = frappe.get_meta("BMD Tax Mapping").get_field("bmd_tax_code")
		self.assertEqual((field.fieldtype, field.options), ("Link", "BMD Tax Code"))

	def test_custom_codes_can_be_managed_but_identifier_is_fixed(self):
		code = next(str(n) for n in range(9999, 9900, -1) if not frappe.db.exists("BMD Tax Code", str(n)))
		doc = frappe.get_doc(
			{"doctype": "BMD Tax Code", "tax_code": code, "description": "Custom tax treatment"}
		).insert()
		self.assertEqual(doc.name, code)
		doc.description = "Updated custom tax treatment"
		doc.save()
		doc.tax_code = str(int(code) - 1)
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_existing_mappings_are_linked_and_unknown_code_is_rejected(self):
		mappings = frappe.get_all("BMD Tax Mapping", fields=["name", "bmd_tax_code"])
		if not mappings:
			self.skipTest("requires existing tax mappings")
		for row in mappings:
			if row.bmd_tax_code:
				self.assertTrue(frappe.db.exists("BMD Tax Code", row.bmd_tax_code))
		doc = frappe.get_doc("BMD Tax Mapping", mappings[0].name)
		unknown = next(str(n) for n in range(9999, 9900, -1) if not frappe.db.exists("BMD Tax Code", str(n)))
		doc.bmd_tax_code = unknown
		with self.assertRaises(frappe.LinkValidationError):
			doc.save()

	def test_used_code_cannot_be_deleted(self):
		code = frappe.db.get_value("BMD Tax Mapping", {"bmd_tax_code": ["!=", ""]}, "bmd_tax_code")
		if not code:
			self.skipTest("requires a linked tax code")
		with self.assertRaises(frappe.LinkExistsError):
			frappe.delete_doc("BMD Tax Code", code)
