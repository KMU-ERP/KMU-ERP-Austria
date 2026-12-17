from __future__ import annotations

import io
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import frappe
from openpyxl import Workbook

from kmu_erp_austria.bmd_export.services import party_import


class TestPartyImportPlanning(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(party_import, "_", side_effect=lambda message: message))
		self.state = {"start": 300000, "end": 399999, "current_counter": 299999}
		self.enterContext(patch.object(party_import, "_state", return_value=self.state))
		self.parties = [
			frappe._dict(name="SUP-1", supplier_name="Supplier One", disabled=0),
			frappe._dict(name="SUP-2", supplier_name="Supplier Two", disabled=0),
		]
		self.mappings = []
		self.enterContext(
			patch.object(
				party_import,
				"_visible_rows",
				side_effect=lambda doctype, **kwargs: self.mappings
				if doctype == "BMD Party Mapping"
				else self.parties,
			)
		)

	def preview(self, text, **kwargs):
		with patch.object(party_import, "_file", return_value=("suppliers.csv", text.encode("utf-8-sig"))):
			return party_import.preview_party_accounts(
				"Test Company", "Supplier", "/private/files/suppliers.csv", **kwargs
			)

	def test_unsorted_accounts_set_counter_to_highest_number_without_writes(self):
		with patch.object(frappe, "get_doc") as get_doc:
			result = self.preview("konto;nachname\n300042;Supplier One\n300007;Supplier Two\n")
		self.assertEqual(result["new"], 2)
		self.assertEqual(result["proposed_counter"], "300042")
		self.assertEqual(result["current_counter"], "299999")
		self.assertEqual([row["party"] for row in result["rows"]], ["SUP-1", "SUP-2"])
		get_doc.assert_not_called()

	def test_existing_mapping_is_preserved_and_counter_never_moves_backwards(self):
		self.state["current_counter"] = 300100
		self.mappings = [
			frappe._dict(name="MAP", party_type="Supplier", party="SUP-1", bmd_person_account="300042")
		]
		result = self.preview("konto;erpnext_id\n0300042;SUP-1\n")
		self.assertEqual(result["existing"], 1)
		self.assertEqual(result["proposed_counter"], "300100")
		self.assertEqual(result["rows"][0]["account_number"], "0300042")

	def test_conflicting_mapping_and_duplicate_numeric_accounts_are_rejected(self):
		self.mappings = [
			frappe._dict(name="MAP", party_type="Supplier", party="SUP-1", bmd_person_account="300042")
		]
		result = self.preview("konto;erpnext_id\n300043;SUP-1\n0300042;SUP-2\n")
		self.assertEqual(result["invalid"], 2)
		self.mappings.clear()
		result = self.preview("konto;erpnext_id\n300042;SUP-1\n0300042;SUP-2\n")
		self.assertEqual(result["invalid"], 1)

	def test_out_of_range_fractional_and_short_rows_have_actionable_errors(self):
		for value in ("200001", "300001.5", "٣٠٠٠٠١", "10000000000", ""):
			with self.subTest(value=value):
				result = self.preview(f"konto;erpnext_id\n{value};SUP-1\n")
				self.assertEqual(result["invalid"], 1)
				self.assertTrue(result["rows"][0]["error"])
		result = self.preview("konto;erpnext_id\n300001\n")
		self.assertEqual(result["invalid"], 1)

	def test_ambiguous_names_require_explicit_id(self):
		self.parties[1].supplier_name = "Supplier One"
		self.assertEqual(self.preview("konto;nachname\n300001;Supplier One\n")["invalid"], 1)
		self.assertEqual(self.preview("konto;erpnext_id\n300001;SUP-1\n")["invalid"], 0)

	def test_missing_parties_are_created_only_when_explicitly_selected(self):
		text = "konto;nachname;uidnummer\n300001;New Supplier;ATU12345678\n"
		self.assertEqual(self.preview(text)["invalid"], 1)
		result = self.preview(text, create_missing=1)
		self.assertEqual(result["invalid"], 0)
		self.assertTrue(result["rows"][0]["create_party"])
		self.assertEqual(result["rows"][0]["tax_id"], "ATU12345678")

	def test_erpnext_source_preserves_existing_mappings_and_previews_free_numbers(self):
		self.mappings = [
			frappe._dict(name="MAP", party_type="Supplier", party="SUP-1", bmd_person_account="300010")
		]
		result = party_import.preview_party_accounts("Test Company", "Supplier", source="ERPNext")
		self.assertEqual(result["existing"], 1)
		self.assertEqual(result["rows"][1]["account_number"], "300000")
		self.assertEqual(result["proposed_counter"], "300000")

	def test_invalid_plan_does_not_insert_or_update_counter(self):
		with (
			patch.object(frappe, "db", new=Mock()),
			patch.object(frappe, "clear_document_cache"),
			patch.object(frappe, "get_doc") as get_doc,
			patch.object(party_import, "update_counter") as update_counter,
			patch.object(
				party_import, "_file", return_value=("suppliers.csv", b"konto;erpnext_id\n200001;SUP-1\n")
			),
		):
			with self.assertRaises(ValueError):
				party_import.import_party_accounts("Test Company", "Supplier", "file")
			get_doc.assert_not_called()
			update_counter.assert_not_called()
			frappe.db.rollback.assert_called_once()

	def test_xlsx_integral_numbers_and_text_leading_zeros_are_preserved(self):
		book = Workbook()
		book.active.append(["Konto", "Nachname"])
		book.active.append([300001, "Supplier One"])
		book.active.append(["0300002", "Supplier Two"])
		content = io.BytesIO()
		book.save(content)
		book.close()
		with patch.object(party_import, "_file", return_value=("suppliers.xlsx", content.getvalue())):
			result = party_import.preview_party_accounts("Test Company", "Supplier", "file")
		self.assertEqual(result["invalid"], 0)
		self.assertEqual([row["account_number"] for row in result["rows"]], ["300001", "0300002"])

	def test_duplicate_headers_and_fractional_excel_values_are_rejected(self):
		with self.assertRaises(ValueError):
			party_import._read_rows("file.csv", b"konto;kontonummer;name\n300001;300002;Party\n")
		with self.assertRaises(ValueError):
			party_import._number(300001.5)
		self.assertEqual(party_import._number(300001.0), "300001")

	def test_windows_encoding_and_first_name_are_supported(self):
		rows = party_import._read_rows(
			"file.csv", "konto;vorname;nachname\n300001;Jörg;Müller\n".encode("cp1252")
		)
		self.assertEqual(rows[0]["party_name"], "Jörg Müller")

	def test_address_columns_parse_excel_postcodes_without_decimal_suffix(self):
		rows = party_import._read_rows(
			"suppliers.csv",
			"konto;name;straße;adresszusatz;plz;ort;land;bundesland\n300001;Supplier One;Hauptstraße 1;Stock 2;00101;Wien;AT;Wien\n".encode(),
		)
		self.assertEqual(
			rows[0]["address"],
			{
				"address_line1": "Hauptstraße 1",
				"address_line2": "Stock 2",
				"pincode": "00101",
				"city": "Wien",
				"country": "AT",
				"state": "Wien",
			},
		)
		self.assertEqual(party_import._address_text(1010.0), "1010")
		with self.assertRaises(ValueError):
			party_import._read_rows("bad.csv", b"konto;name;strasse;address_line1\n300001;Party;A;B\n")

	def test_address_preview_defaults_country_and_reuses_identical_address(self):
		text = "konto;erpnext_id;strasse;plz;ort;land\n300001;SUP-1;Hauptstrasse 1;1010;Wien;\n"
		with (
			patch.object(
				party_import, "_country_lookup", return_value={"at": "Austria", "austria": "Austria"}
			),
			patch.object(frappe, "get_cached_value", return_value="Austria"),
			patch.object(party_import, "_linked_addresses", return_value={}) as linked,
		):
			result = self.preview(text)
			self.assertEqual(result["new_addresses"], 1)
			self.assertEqual(result["rows"][0]["address"]["country"], "Austria")
			address = frappe._dict(name="ADDR", **result["rows"][0]["address"])
			linked.return_value = {"SUP-1": [address]}
			result = self.preview(text)
			self.assertEqual((result["new_addresses"], result["existing_addresses"]), (0, 1))

	def test_incomplete_or_unknown_country_address_blocks_preview(self):
		with (
			patch.object(party_import, "_country_lookup", return_value={"at": "Austria"}),
			patch.object(frappe, "get_cached_value", return_value="Austria"),
			patch.object(party_import, "_linked_addresses", return_value={}),
		):
			for values in ("Street;;AT", ";Vienna;AT", "Street;Vienna;XX"):
				with self.subTest(values=values):
					result = self.preview("konto;erpnext_id;strasse;ort;land\n300001;SUP-1;" + values + "\n")
					self.assertEqual(result["invalid"], 1)
					self.assertEqual(result["new_addresses"], 0)

	def test_erpnext_import_does_not_raise_reset_counter_to_existing_special_account(self):
		self.mappings = [
			frappe._dict(name="SPECIAL", party_type="Supplier", party="SUP-1", bmd_person_account="399999")
		]
		result = party_import.preview_party_accounts("Test Company", "Supplier", source="ERPNext")
		self.assertEqual(result["rows"][0]["status"], "Existing")
		self.assertEqual(result["rows"][1]["account_number"], "300000")
		self.assertEqual(result["proposed_counter"], "300000")


class TestPartyImportCountryAliases(unittest.TestCase):
	def setUp(self):
		self.countries = [frappe._dict(name="Austria", code="at"), frappe._dict(name="Germany", code="DE")]
		self.get_all = self.enterContext(patch.object(frappe, "get_all", return_value=self.countries))
		# Reproduce an English session and a German translation cache which has
		# no dynamic country translations, without altering that shared cache.
		self.enterContext(patch.object(frappe.local, "lang", "en", create=True))
		self.enterContext(patch.object(party_import, "_", side_effect=lambda message, **kwargs: message))

	def test_german_country_names_resolve_with_english_session_and_untranslated_cache(self):
		lookup = party_import._country_lookup()
		for alias, country in (
			("österreich", "Austria"),
			("deutschland", "Germany"),
			("at", "Austria"),
			("de", "Germany"),
			("austria", "Austria"),
			("germany", "Germany"),
		):
			with self.subTest(alias=alias):
				self.assertEqual(lookup[alias], country)
		rows = party_import._read_rows(
			"suppliers.csv",
			"konto;name;strasse;ort;land\n300001;Supplier;Street;Wien; Österreich \n".encode(),
		)
		rows[0]["party"] = "SUP-1"
		party_import._plan_address(rows[0], lookup, "Austria", {})
		self.assertEqual((rows[0]["address"]["country"], rows[0]["address_status"]), ("Austria", "New"))
		self.assertEqual(frappe.local.lang, "en")
		self.get_all.assert_called_once_with("Country", fields=["name", "code"])

	def test_native_country_ids_and_records_without_iso_codes_are_preserved(self):
		self.get_all.return_value = [
			frappe._dict(name="Österreich", code="at"),
			frappe._dict(name="Custom Territory", code=None),
		]
		lookup = party_import._country_lookup()
		self.assertEqual(lookup["österreich"], "Österreich")
		self.assertEqual(lookup["at"], "Österreich")
		self.assertEqual(lookup["custom territory"], "Custom Territory")

	def test_unknown_country_still_rejects_address(self):
		row = {"party": "SUP-1", "address": {"address_line1": "Street", "city": "Wien", "country": "XX"}}
		with self.assertRaisesRegex(ValueError, "Unknown address country: XX"):
			party_import._plan_address(row, party_import._country_lookup(), "Austria", {})
		self.assertNotIn("address_status", row)


@unittest.skipUnless(getattr(frappe.local, "site", None), "requires an initialized Frappe site")
class TestPartyImportTransactions(unittest.TestCase):
	def setUp(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		self.company = frappe.db.get_value("BMD Export Settings", {}, "name")
		if not self.company:
			self.skipTest("requires existing export settings")
		savepoint = f"party_import_test_{uuid4().hex}"
		frappe.db.savepoint(savepoint)
		self.addCleanup(frappe.clear_document_cache, "BMD Export Settings", self.company)
		self.addCleanup(frappe.db.rollback, save_point=savepoint)
		self.settings = frappe.get_doc("BMD Export Settings", self.company)
		# Keep transaction tests usable on sites whose imported special account
		# has advanced a counter to the end of the range.
		for prefix, party_type in (("customer", "Customer"), ("supplier", "Supplier")):
			start = int(self.settings.get(f"{prefix}_account_start"))
			end = int(self.settings.get(f"{prefix}_account_end"))
			if int(self.settings.get(f"{prefix}_account_counter")) >= end - 1000:
				numbers = [
					int(v)
					for v in frappe.get_all(
						"BMD Party Mapping",
						filters={"company": self.company, "party_type": party_type},
						pluck="bmd_person_account",
					)
					if v.isascii() and v.isdigit() and start <= int(v) < end - 1000
				]
				self.settings.set(f"{prefix}_account_counter", str(max(numbers, default=start - 1)))
		self.settings.save()

		self.group = frappe.db.get_value("Supplier Group", {"is_group": 0}, "name")
		self.supplier = frappe.get_doc(
			{
				"doctype": "Supplier",
				"supplier_name": f"BMD Import Test {uuid4().hex}",
				"supplier_type": "Company",
				"supplier_group": self.group,
			}
		).insert()
		self.number = str(int(self.settings.supplier_account_counter) + 10)
		if int(self.number) > int(self.settings.supplier_account_end):
			self.skipTest("requires an unexhausted supplier range")

	def test_real_import_is_repeatable_and_updates_only_supplier_counter(self):
		from kmu_erp_austria.bmd_export import api

		text = f"konto;erpnext_id\n{self.number};{self.supplier.name}\n".encode()
		with patch.object(party_import, "_file", return_value=("suppliers.csv", text)):
			preview = api.preview_party_import(self.company, "Supplier", "file")
			self.assertEqual(preview["new"], 1)
			self.assertEqual(
				frappe.db.get_value("BMD Export Settings", self.company, "supplier_account_counter"),
				self.settings.supplier_account_counter,
			)
			first = api.import_party_accounts(self.company, "Supplier", "file")
			second = api.import_party_accounts(self.company, "Supplier", "file")
		self.assertEqual(first["created"], 1)
		self.assertEqual(second["created"], 0)
		self.assertEqual(first["counter"], self.number)
		self.assertEqual(second["counter"], self.number)
		self.assertEqual(
			frappe.db.get_value("BMD Export Settings", self.company, "customer_account_counter"),
			self.settings.customer_account_counter,
		)

	def test_failure_after_first_mapping_rolls_back_mapping_and_counter(self):
		new_party = f"Missing BMD Party {uuid4().hex}"
		text = f"konto;nachname\n{self.number};{self.supplier.supplier_name}\n{int(self.number) + 1};{new_party}\n".encode()
		with patch.object(party_import, "_file", return_value=("suppliers.csv", text)):
			with self.assertRaises(frappe.LinkValidationError):
				party_import.import_party_accounts(
					self.company,
					"Supplier",
					"file",
					create_missing=1,
					party_group="Missing Test Supplier Group",
					skip_invalid=1,
				)
		self.assertFalse(
			frappe.db.exists("BMD Party Mapping", {"company": self.company, "party": self.supplier.name})
		)
		self.assertEqual(
			frappe.db.get_value("BMD Export Settings", self.company, "supplier_account_counter"),
			self.settings.supplier_account_counter,
		)
		self.assertFalse(frappe.db.exists("Supplier", {"supplier_name": new_party}))

	def test_new_blank_mapping_gets_next_number_and_existing_erp_import_is_idempotent(self):
		mapping = frappe.get_doc(
			{
				"doctype": "BMD Party Mapping",
				"company": self.company,
				"party_type": "Supplier",
				"party": self.supplier.name,
				"active": 1,
			}
		).insert()
		self.assertEqual(mapping.bmd_person_account, str(int(self.settings.supplier_account_counter) + 1))
		# Use the existing ERP source only for this test party, preserving permissions/query implementation.
		original = party_import._visible_rows

		def visible(doctype, **kwargs):
			if doctype == "Supplier":
				kwargs["filters"] = {"name": self.supplier.name}
			return original(doctype, **kwargs)

		with patch.object(party_import, "_visible_rows", side_effect=visible):
			result = party_import.import_party_accounts(self.company, "Supplier", source="ERPNext")
		self.assertEqual(result["created"], 0)
		self.assertEqual(result["existing"], 1)
		self.assertEqual(result["counter"], mapping.bmd_person_account)

	def test_customer_file_creates_missing_customer_and_updates_only_customer_counter(self):
		from kmu_erp_austria.bmd_export import api

		name = f"BMD Customer Import Test {uuid4().hex}"
		number = str(int(self.settings.customer_account_counter) + 10)
		group = frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
		territory = frappe.db.get_value("Territory", {"is_group": 0}, "name")
		text = f"konto;name;uidnummer;strasse;plz;ort;land\n{number};{name};ATU12345678;Kundenstrasse 1;1010;Wien;AT\n".encode()
		with patch.object(party_import, "_file", return_value=("customers.csv", text)):
			preview = api.preview_party_import(self.company, "Customer", "file", create_missing=1)
			self.assertTrue(preview["rows"][0]["create_party"])
			self.assertFalse(frappe.db.exists("Customer", {"customer_name": name}))
			result = api.import_party_accounts(
				self.company, "Customer", "file", create_missing=1, party_group=group, territory=territory
			)
		customer = frappe.db.get_value(
			"Customer",
			{"customer_name": name},
			["name", "tax_id", "customer_group", "territory"],
			as_dict=True,
		)
		self.assertEqual((result["created"], result["parties_created"], result["counter"]), (1, 1, number))
		self.assertEqual(
			(customer.tax_id, customer.customer_group, customer.territory), ("ATU12345678", group, territory)
		)
		self.assertEqual(result["addresses_created"], 1)
		addresses = party_import._linked_addresses("Customer")[customer.name]
		self.assertEqual(len(addresses), 1)
		self.assertEqual(
			(addresses[0].address_line1, addresses[0].city, addresses[0].country),
			("Kundenstrasse 1", "Wien", "Austria"),
		)

		self.assertEqual(
			frappe.db.get_value(
				"BMD Party Mapping",
				{"company": self.company, "party_type": "Customer", "party": customer.name},
				"bmd_person_account",
			),
			number,
		)
		self.assertEqual(
			frappe.db.get_value("BMD Export Settings", self.company, "supplier_account_counter"),
			self.settings.supplier_account_counter,
		)

	def test_erpnext_import_assigns_next_account_to_unmapped_supplier(self):
		original = party_import._visible_rows

		def visible(doctype, **kwargs):
			if doctype == "Supplier":
				kwargs["filters"] = {"name": self.supplier.name}
			return original(doctype, **kwargs)

		with patch.object(party_import, "_visible_rows", side_effect=visible):
			result = party_import.import_party_accounts(self.company, "Supplier", source="ERPNext")
		self.assertEqual(result["created"], 1)
		self.assertEqual(result["counter"], str(int(self.settings.supplier_account_counter) + 1))
		self.assertEqual(
			frappe.db.get_value(
				"BMD Party Mapping",
				{"company": self.company, "party": self.supplier.name},
				"bmd_person_account",
			),
			result["counter"],
		)

	def test_import_api_requires_manager_role(self):
		from kmu_erp_austria.bmd_export import api

		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			api.preview_party_import(self.company, "Supplier", source="ERPNext")
		with self.assertRaises(frappe.PermissionError):
			api.import_party_accounts(self.company, "Supplier", source="ERPNext")

	def test_existing_supplier_mapping_import_adds_address_once(self):
		from kmu_erp_austria.bmd_export import api

		frappe.get_doc(
			{
				"doctype": "BMD Party Mapping",
				"company": self.company,
				"party_type": "Supplier",
				"party": self.supplier.name,
				"bmd_person_account": self.number,
				"active": 1,
			}
		).insert()
		text = f"konto;erpnext_id;strasse;plz;ort;land\n{self.number};{self.supplier.name};Lieferantenstrasse 1;00101;Wien;Österreich\n".encode()
		with patch.object(party_import, "_file", return_value=("suppliers.csv", text)):
			preview = api.preview_party_import(self.company, "Supplier", "file")
			self.assertEqual((preview["new"], preview["new_addresses"]), (0, 1))
			first = api.import_party_accounts(self.company, "Supplier", "file")
			second = api.import_party_accounts(self.company, "Supplier", "file")
		self.assertEqual((first["created"], first["addresses_created"]), (0, 1))
		self.assertEqual((second["addresses_created"], second["addresses_existing"]), (0, 1))
		addresses = party_import._linked_addresses("Supplier")[self.supplier.name]
		self.assertEqual(len(addresses), 1)
		self.assertEqual(
			(addresses[0].country, addresses[0].pincode, addresses[0].is_primary_address),
			("Austria", "00101", 1),
		)

	def test_existing_preferred_address_is_preserved(self):
		original = frappe.get_doc(
			{
				"doctype": "Address",
				"address_title": self.supplier.supplier_name,
				"address_type": "Billing",
				"address_line1": "Original Street 1",
				"city": "Linz",
				"country": "Austria",
				"is_primary_address": 1,
				"links": [{"link_doctype": "Supplier", "link_name": self.supplier.name}],
			}
		).insert()
		text = f"konto;erpnext_id;strasse;ort;land\n{self.number};{self.supplier.name};New Street 2;Wien;AT\n".encode()
		with patch.object(party_import, "_file", return_value=("file.csv", text)):
			result = party_import.import_party_accounts(self.company, "Supplier", "file")
		self.assertEqual(result["addresses_created"], 1)
		addresses = party_import._linked_addresses("Supplier")[self.supplier.name]
		self.assertEqual(len(addresses), 2)
		self.assertEqual(
			frappe.db.get_value("Address", original.name, ["address_line1", "is_primary_address"]),
			("Original Street 1", 1),
		)
		self.assertEqual(sum(a.is_primary_address for a in addresses), 1)

	def test_failure_after_address_creation_rolls_back_all_changes(self):
		missing = f"Missing Address Test {uuid4().hex}"
		text = f"konto;nachname;strasse;ort;land\n{self.number};{self.supplier.supplier_name};Street 1;Wien;AT\n{int(self.number) + 1};{missing};Street 2;Wien;AT\n".encode()
		with patch.object(party_import, "_file", return_value=("file.csv", text)):
			with self.assertRaises(frappe.LinkValidationError):
				party_import.import_party_accounts(
					self.company,
					"Supplier",
					"file",
					create_missing=1,
					party_group="Missing Test Supplier Group",
					skip_invalid=1,
				)
		self.assertFalse(party_import._linked_addresses("Supplier").get(self.supplier.name))
		self.assertFalse(
			frappe.db.exists("BMD Party Mapping", {"company": self.company, "party": self.supplier.name})
		)
		self.assertEqual(
			frappe.db.get_value("BMD Export Settings", self.company, "supplier_account_counter"),
			self.settings.supplier_account_counter,
		)

	def test_partial_import_skips_incomplete_address_and_counter_uses_only_valid_rows(self):
		from kmu_erp_austria.bmd_export import api

		missing = f"Skipped Supplier {uuid4().hex}"
		high_number = str(int(self.number) + 100)
		text = f"konto;name;strasse;ort;land\n{high_number};{missing};Incomplete Street;;AT\n{self.number};{self.supplier.supplier_name};Complete Street;Wien;AT\n".encode()
		with patch.object(party_import, "_file", return_value=("file.csv", text)):
			preview = api.preview_party_import(self.company, "Supplier", "file", create_missing=1)
			self.assertEqual((preview["invalid"], preview["new"]), (1, 1))
			self.assertEqual(preview["proposed_counter"], self.number)
			self.assertEqual(preview["rows"][0]["address"]["address_line1"], "Incomplete Street")
			with self.assertRaises(frappe.ValidationError):
				api.import_party_accounts(self.company, "Supplier", "file", create_missing=1)
			# A group is not required for the invalid missing supplier, since it is skipped.
			result = api.import_party_accounts(
				self.company, "Supplier", "file", create_missing=1, skip_invalid="1"
			)
		self.assertEqual(
			(
				result["created"],
				result["parties_created"],
				result["addresses_created"],
				result["imported"],
				result["skipped"],
			),
			(1, 0, 1, 1, 1),
		)
		self.assertEqual(result["counter"], self.number)
		self.assertEqual(
			(result["skipped_rows"][0]["row"], result["skipped_rows"][0]["party_name"]), (2, missing)
		)
		self.assertFalse(frappe.db.exists("Supplier", {"supplier_name": missing}))
		self.assertFalse(
			frappe.db.exists(
				"BMD Party Mapping", {"company": self.company, "bmd_person_account": high_number}
			)
		)

	def test_customer_partial_import_can_be_repeated_after_address_correction(self):
		from kmu_erp_austria.bmd_export import api

		good = f"Good Customer {uuid4().hex}"
		bad = f"Incomplete Customer {uuid4().hex}"
		number = int(self.settings.customer_account_counter) + 10
		group = frappe.db.get_value("Customer Group", {"is_group": 0}, "name")
		text = f"konto;name;strasse;ort;land\n{number};{good};Street 1;Wien;AT\n{number + 1};{bad};Street 2;;AT\n"
		with patch.object(party_import, "_file", return_value=("file.csv", text.encode())):
			first = api.import_party_accounts(
				self.company, "Customer", "file", create_missing=1, party_group=group, skip_invalid=1
			)
		self.assertEqual((first["parties_created"], first["skipped"], first["counter"]), (1, 1, str(number)))
		self.assertFalse(frappe.db.exists("Customer", {"customer_name": bad}))
		corrected = text.replace("Street 2;;AT", "Street 2;Linz;AT")
		with patch.object(party_import, "_file", return_value=("file.csv", corrected.encode())):
			second = api.import_party_accounts(
				self.company, "Customer", "file", create_missing=1, party_group=group, skip_invalid=1
			)
		self.assertEqual(
			(
				second["parties_created"],
				second["existing"],
				second["addresses_created"],
				second["addresses_existing"],
				second["skipped"],
			),
			(1, 1, 1, 1, 0),
		)
		self.assertEqual(second["counter"], str(number + 1))

	def test_all_invalid_rows_do_not_write_even_when_skipping_enabled(self):
		text = f"konto;erpnext_id;strasse;ort;land\n{self.number};{self.supplier.name};Street;;AT\n".encode()
		with patch.object(party_import, "_file", return_value=("file.csv", text)):
			with self.assertRaises(ValueError):
				party_import.import_party_accounts(self.company, "Supplier", "file", skip_invalid=1)
		self.assertFalse(
			frappe.db.exists("BMD Party Mapping", {"company": self.company, "party": self.supplier.name})
		)
		self.assertEqual(
			frappe.db.get_value("BMD Export Settings", self.company, "supplier_account_counter"),
			self.settings.supplier_account_counter,
		)

	def test_customer_and_supplier_import_without_group_uses_default_or_stays_empty(self):
		from kmu_erp_austria.bmd_export import api

		for party_type, settings_type in (("Customer", "Selling Settings"), ("Supplier", "Buying Settings")):
			prefix = party_type.lower()
			group = frappe.db.get_value(f"{party_type} Group", {"is_group": 0}, "name")
			self.addCleanup(frappe.clear_document_cache, settings_type, settings_type)
			for default in (None, group):
				with self.subTest(party_type=party_type, default=default):
					frappe.db.set_single_value(settings_type, f"{prefix}_group", default)
					name = f"Optional Group {party_type} {uuid4().hex}"
					number = (
						int(
							frappe.db.get_value(
								"BMD Export Settings", self.company, f"{prefix}_account_counter"
							)
						)
						+ 10
					)
					text = f"konto;name;strasse;ort;land\n{number};{name};Test Street 1;Wien;AT\n".encode()
					with patch.object(party_import, "_file", return_value=("file.csv", text)):
						result = api.import_party_accounts(self.company, party_type, "file", create_missing=1)
					self.assertEqual((result["parties_created"], result["addresses_created"]), (1, 1))
					party = frappe.db.get_value(
						party_type, {f"{prefix}_name": name}, ["name", f"{prefix}_group"], as_dict=True
					)
					self.assertEqual(party.get(f"{prefix}_group") or None, default)

	def test_selected_group_takes_precedence_over_erpnext_default(self):
		groups = frappe.get_all("Supplier Group", filters={"is_group": 0}, pluck="name", limit_page_length=2)
		if len(groups) < 2:
			self.skipTest("requires two supplier groups")
		frappe.db.set_single_value("Buying Settings", "supplier_group", groups[0])
		self.addCleanup(frappe.clear_document_cache, "Buying Settings", "Buying Settings")
		name = f"Explicit Group {uuid4().hex}"
		text = f"konto;name\n{self.number};{name}\n".encode()
		with patch.object(party_import, "_file", return_value=("file.csv", text)):
			party_import.import_party_accounts(
				self.company, "Supplier", "file", create_missing=1, party_group=groups[1]
			)
		self.assertEqual(
			frappe.db.get_value("Supplier", {"supplier_name": name}, "supplier_group"), groups[1]
		)

	def test_saved_manual_counter_reset_survives_new_mapping_and_erpnext_import(self):
		self.settings.customer_account_counter = str(int(self.settings.customer_account_start) - 1)
		self.settings.supplier_account_counter = str(int(self.settings.supplier_account_start) - 1)
		self.settings.save()
		mapping = frappe.get_doc(
			{
				"doctype": "BMD Party Mapping",
				"company": self.company,
				"party_type": "Supplier",
				"party": self.supplier.name,
				"active": 1,
			}
		).insert()
		self.assertLess(int(mapping.bmd_person_account), int(self.settings.supplier_account_end))
		counter = frappe.db.get_value("BMD Export Settings", self.company, "supplier_account_counter")
		self.assertEqual(counter, mapping.bmd_person_account)
		original = party_import._visible_rows

		def visible(doctype, **kwargs):
			if doctype == "Supplier":
				kwargs["filters"] = {"name": self.supplier.name}
			return original(doctype, **kwargs)

		with patch.object(party_import, "_visible_rows", side_effect=visible):
			result = party_import.import_party_accounts(self.company, "Supplier", source="ERPNext")
		self.assertEqual(result["counter"], counter)

	def test_create_mapping_button_allocates_once_for_customer_and_supplier(self):
		from kmu_erp_austria.bmd_export import api

		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": f"BMD Button Test {uuid4().hex}",
				"customer_type": "Company",
			}
		).insert()
		for party_type, party in (("Customer", customer.name), ("Supplier", self.supplier.name)):
			with self.subTest(party_type=party_type):
				first = api.create_party_mapping(self.company, party_type, party)
				self.assertFalse(first["existing"])
				mapping = frappe.get_doc("BMD Party Mapping", first["name"])
				self.assertEqual(
					(mapping.company, mapping.party_type, mapping.party), (self.company, party_type, party)
				)
				counter_field = f"{party_type.lower()}_account_counter"
				self.assertEqual(
					frappe.db.get_value("BMD Export Settings", self.company, counter_field),
					first["account_number"],
				)
				second = api.create_party_mapping(self.company, party_type, party)
				self.assertTrue(second["existing"])
				self.assertEqual(second["name"], first["name"])
				self.assertEqual(
					frappe.db.get_value("BMD Export Settings", self.company, counter_field),
					first["account_number"],
				)

	def test_create_mapping_button_rejects_disabled_partner_and_guest(self):
		from kmu_erp_austria.bmd_export import api

		self.supplier.disabled = 1
		self.supplier.save()
		with self.assertRaises(frappe.ValidationError):
			api.create_party_mapping(self.company, "Supplier", self.supplier.name)
		self.assertFalse(
			frappe.db.exists("BMD Party Mapping", {"company": self.company, "party": self.supplier.name})
		)
		frappe.set_user("Guest")
		with self.assertRaises(frappe.PermissionError):
			api.create_party_mapping(self.company, "Supplier", self.supplier.name)


if __name__ == "__main__":
	unittest.main()
