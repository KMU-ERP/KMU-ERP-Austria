from __future__ import annotations

import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export.doctype.bmd_party_mapping.bmd_party_mapping import BMDPartyMapping
from kmu_erp_austria.bmd_export.services import party_numbering as numbering

COMPANY = "Numbering Test Company"


class TestBMDPartyNumbering(unittest.TestCase):
	def setUp(self):
		self.settings = {COMPANY: self.make_settings()}
		self.mappings = []
		self.db = Mock()
		self.db.get_value.side_effect = self.get_settings
		self.db.get_values.side_effect = self.get_mappings
		self.db.set_value.side_effect = self.set_counter
		self.enterContext(patch.object(frappe, "db", self.db))
		self.clear_cache = self.enterContext(patch.object(numbering, "clear_document_cache"))
		self.enterContext(patch.object(numbering, "_", side_effect=lambda value: value))
		self.enterContext(patch.object(frappe, "throw", side_effect=self.throw))

	@staticmethod
	def throw(message, *args, **kwargs):
		raise frappe.ValidationError(message)

	def make_settings(self, company=COMPANY, **values):
		return frappe._dict(
			{
				"name": company,
				"company": company,
				"customer_account_start": "200000",
				"customer_account_end": "299999",
				"customer_account_counter": "199999",
				"supplier_account_start": "300000",
				"supplier_account_end": "399999",
				"supplier_account_counter": "299999",
				**values,
			}
		)

	def get_settings(self, doctype, filters, fieldname, **kwargs):
		self.assertEqual(doctype, "BMD Export Settings")
		self.assertTrue(kwargs.get("for_update"), "Every numbering read must lock the settings row")
		row = self.settings.get(filters["company"])
		return frappe._dict(deepcopy(row)) if row else None

	def get_mappings(self, doctype, filters, fieldname, **kwargs):
		self.assertEqual(doctype, "BMD Party Mapping")
		self.assertTrue(kwargs.get("for_update"), "Use a current locking read after a concurrent request")
		return [frappe._dict(deepcopy(row)) for row in self.mappings if row.company == filters["company"]]

	def set_counter(self, doctype, name, fieldname, value, **kwargs):
		self.assertEqual(doctype, "BMD Export Settings")
		self.assertIs(kwargs.get("update_modified"), False)
		self.settings[name][fieldname] = value

	def mapping(self, number, party_type="Supplier", party="Supplier A", company=COMPANY, **values):
		row = frappe._dict(
			{
				"name": f"MAP-{len(self.mappings)}",
				"company": company,
				"party_type": party_type,
				"party": party,
				"bmd_person_account": number,
				"active": 1,
				**values,
			}
		)
		self.mappings.append(row)
		return row

	def new_mapping_doc(self, **values):
		doc = object.__new__(BMDPartyMapping)
		doc.__dict__.update(
			{
				"name": "NEW-MAPPING",
				"company": COMPANY,
				"party_type": "Supplier",
				"party": "Supplier New",
				"bmd_person_account": None,
				"__islocal": 1,
				"active": 1,
				"priority": 0,
				"valid_from": None,
				"valid_to": None,
				**values,
			}
		)
		return doc

	def test_customer_and_supplier_counters_are_independent_and_persistent(self):
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300000")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Customer"), "200000")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300001")
		self.assertEqual(self.settings[COMPANY].customer_account_counter, "200000")
		self.assertEqual(self.settings[COMPANY].supplier_account_counter, "300001")
		self.db.commit.assert_not_called()
		self.clear_cache.assert_called_with("BMD Export Settings", COMPANY)

	def test_company_numbers_are_independent(self):
		self.settings["Another Company"] = self.make_settings("Another Company")
		self.mapping("399999", company="Another Company")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300000")
		self.assertEqual(self.settings["Another Company"].supplier_account_counter, "299999")

	def test_next_number_from_counter_skips_all_occupied_numbers(self):
		self.settings[COMPANY].supplier_account_counter = "300004"
		self.mapping("300005", active=0)
		self.mapping("00300006", party_type="Customer", active=0)
		self.mapping("300008", party_type="Customer")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300007")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300009")

	def test_import_raises_counter_to_highest_in_range_and_never_lowers_it(self):
		self.mapping("300034", active=0)
		self.mapping("300099", party_type="Customer")
		self.assertEqual(
			numbering.update_counter(COMPANY, "Supplier", ["00300012", "300055", "700000"]), "300055"
		)
		self.assertEqual(numbering.update_counter(COMPANY, "Supplier", ["300001"]), "300055")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300056")
		self.assertEqual(self.settings[COMPANY].customer_account_counter, "199999")

	def test_out_of_range_legacy_numbers_do_not_change_counter(self):
		self.mapping("700042")
		self.assertEqual(numbering.update_counter(COMPANY, "Supplier", ["800001"]), "299999")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "300000")

	def test_maximum_ten_digit_account_number_is_supported_without_int_overflow(self):
		self.settings[COMPANY].update(
			supplier_account_start="9999999998",
			supplier_account_end="9999999999",
			supplier_account_counter="9999999997",
		)
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "9999999998")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Supplier"), "9999999999")
		with self.assertRaisesRegex(frappe.ValidationError, "exhausted"):
			numbering.allocate_account_number(COMPANY, "Supplier")
		self.assertEqual(self.settings[COMPANY].supplier_account_counter, "9999999999")

	def test_exhausted_range_does_not_write_counter(self):
		self.settings[COMPANY].supplier_account_counter = "399999"
		with self.assertRaisesRegex(frappe.ValidationError, "exhausted"):
			numbering.allocate_account_number(COMPANY, "Supplier")
		self.db.set_value.assert_not_called()

	def test_invalid_numbers_party_types_and_missing_settings_are_rejected(self):
		fullwidth_number = "\N{FULLWIDTH DIGIT THREE}" + "\N{FULLWIDTH DIGIT ZERO}" * 5
		for number in ("0", "-1", "3.1", "3e5", fullwidth_number, "10000000000", True, None):
			with self.subTest(number=number), self.assertRaises(frappe.ValidationError):
				numbering.update_counter(COMPANY, "Supplier", [number])
		for party_type in ("Employee", "supplier", ""):
			with self.subTest(party_type=party_type), self.assertRaises(frappe.ValidationError):
				numbering.allocate_account_number(COMPANY, party_type)
		with self.assertRaisesRegex(frappe.ValidationError, "Create BMD Export Settings"):
			numbering.allocate_account_number("Missing Company", "Customer")
		self.db.set_value.assert_not_called()

	def test_new_blank_mapping_allocates_but_existing_blank_mapping_is_invalid(self):
		with patch(
			"kmu_erp_austria.bmd_export.doctype.bmd_party_mapping.bmd_party_mapping.overlapping_mapping_exists",
			return_value=False,
		):
			doc = self.new_mapping_doc()
			doc.validate()
			self.assertEqual(doc.bmd_person_account, "300000")
			doc.on_update()
			self.assertEqual(self.settings[COMPANY].supplier_account_counter, "300000")
		self.db.set_value.reset_mock()
		with self.assertRaises(frappe.ValidationError):
			numbering.validate_party_mapping_number(self.new_mapping_doc(__islocal=0))
		self.db.set_value.assert_not_called()

	def test_explicit_legacy_number_is_preserved_and_does_not_advance_counter(self):
		doc = self.new_mapping_doc(bmd_person_account=" 00700042 ")
		numbering.validate_party_mapping_number(doc)
		self.assertEqual(doc.bmd_person_account, "00700042")
		doc.on_update()
		self.assertEqual(self.settings[COMPANY].supplier_account_counter, "299999")

	def test_same_numeric_number_cannot_be_assigned_to_another_party(self):
		for party_type, party in (("Supplier", "Supplier Other"), ("Customer", "Supplier New")):
			with self.subTest(party_type=party_type):
				self.mappings = []
				self.mapping("00300042", party_type=party_type, party=party, active=0)
				with self.assertRaisesRegex(frappe.ValidationError, "already assigned"):
					numbering.validate_party_mapping_number(self.new_mapping_doc(bmd_person_account="300042"))

	def test_same_party_may_reuse_account_in_another_dated_mapping(self):
		self.mapping("300042", party="Supplier New")
		doc = self.new_mapping_doc(bmd_person_account="300042", valid_from="2027-01-01")
		numbering.validate_party_mapping_number(doc)
		self.assertEqual(doc.bmd_person_account, "300042")

	def settings_doc(self, **values):
		doc = Mock()
		doc.company = COMPANY
		data = self.make_settings(**values)
		doc.get.side_effect = data.get
		doc.set.side_effect = data.__setitem__
		return doc, data

	def test_settings_ranges_must_be_valid_disjoint_and_counter_within_range(self):
		for values in (
			{"supplier_account_start": "400000"},
			{"supplier_account_start": "200000", "supplier_account_counter": "199999"},
			{"supplier_account_counter": "299998"},
			{"supplier_account_counter": "400000"},
			{"supplier_account_end": "10000000000"},
		):
			with self.subTest(values=values), self.assertRaises(frappe.ValidationError):
				numbering.validate_party_numbering_settings(self.settings_doc(**values)[0])

	def test_settings_can_reset_counter_but_cannot_exclude_issued_accounts(self):
		self.settings[COMPANY].supplier_account_counter = "300050"
		numbering.validate_party_numbering_settings(self.settings_doc(supplier_account_counter="300049")[0])
		self.mapping("300005", active=0)
		with self.assertRaisesRegex(frappe.ValidationError, "already assigned"):
			numbering.validate_party_numbering_settings(
				self.settings_doc(supplier_account_start="300010", supplier_account_counter="300050")[0]
			)
		with self.assertRaisesRegex(frappe.ValidationError, "last assigned"):
			numbering.validate_party_numbering_settings(
				self.settings_doc(supplier_account_start="300051", supplier_account_counter="300050")[0]
			)

	def test_settings_may_extend_range_while_preserving_legacy_accounts(self):
		self.mapping("700042")
		doc, values = self.settings_doc(supplier_account_end="499999")
		numbering.validate_party_numbering_settings(doc)
		self.assertEqual(values.supplier_account_end, "499999")
		self.assertEqual(values.supplier_account_counter, "299999")

	def test_unused_default_range_can_be_changed_before_first_number_is_issued(self):
		self.mapping("700042", party_type="Customer")
		doc, values = self.settings_doc(
			customer_account_start="100000", customer_account_end="199999", customer_account_counter="99999"
		)
		numbering.validate_party_numbering_settings(doc)
		self.assertEqual(values.customer_account_counter, "99999")
		self.assertEqual(values.customer_account_start, "100000")

	def test_initial_range_with_existing_numbers_cannot_be_replaced(self):
		self.mapping("200042", party_type="Customer")
		doc, _values = self.settings_doc(
			customer_account_start="100000", customer_account_end="199999", customer_account_counter="99999"
		)
		with self.assertRaises(frappe.ValidationError):
			numbering.validate_party_numbering_settings(doc)

	def test_settings_counter_can_be_lower_than_existing_in_range_mappings(self):
		self.mapping("300055", active=0)
		numbering.validate_party_numbering_settings(self.settings_doc()[0])
		doc, values = self.settings_doc(supplier_account_counter="300055")
		numbering.validate_party_numbering_settings(doc)
		self.assertEqual(values.supplier_account_counter, "300055")

	def test_reset_after_fictitious_customer_account_allocates_low_free_numbers(self):
		self.settings[COMPANY].customer_account_counter = "299999"
		self.mapping("299999", party_type="Customer", party="Fictitious advance account")
		self.mapping("200000", party_type="Customer", active=0)
		self.mapping("00200001", party_type="Supplier", active=0)
		doc, values = self.settings_doc(customer_account_counter="199999")
		numbering.validate_party_numbering_settings(doc)
		self.settings[COMPANY].customer_account_counter = values.customer_account_counter
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Customer"), "200002")
		self.assertEqual(numbering.update_counter(COMPANY, "Customer", ["200002"]), "200002")
		self.assertEqual(numbering.allocate_account_number(COMPANY, "Customer"), "200003")

	def test_editing_unchanged_special_mapping_does_not_undo_reset(self):
		doc = self.new_mapping_doc(party_type="Customer", bmd_person_account="299999", __islocal=0)
		previous = frappe._dict(company=COMPANY, party_type="Customer", bmd_person_account="299999")
		with patch.object(doc, "get_doc_before_save", return_value=previous):
			doc.on_update()
		self.assertEqual(self.settings[COMPANY].customer_account_counter, "199999")
		self.db.set_value.assert_not_called()


if __name__ == "__main__":
	unittest.main()
