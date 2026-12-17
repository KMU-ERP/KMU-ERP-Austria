# ruff: noqa: RUF001
"""The native selector receives complete context in every supported UI flow."""

from __future__ import annotations

import unittest
from copy import deepcopy
from datetime import date
from unittest.mock import patch

import frappe

from kmu_erp_austria.setup import native_tax_context as context


class NativeTaxContextTestCase(unittest.TestCase):
	def setUp(self):
		self.company = "Austrian Company"
		self.enabled = self.enterContext(patch.object(context, "setup_enabled", return_value=True))
		self.framework = self.enterContext(patch.object(context, "frappe"))
		self.framework.get_cached_value.return_value = "Commercial"
		self.permission = self.enterContext(patch.object(context, "require_party_permission"))
		self.address_permission = self.enterContext(patch.object(context, "require_permission"))
		self.address_names = self.enterContext(patch.object(context, "get_party_address_names"))
		self.address_names.return_value = (None, None)
		self.address_details = self.enterContext(patch.object(context, "get_tax_rule_party_details"))
		self.address_details.return_value = {}
		self.select = self.enterContext(patch.object(context, "get_tax_template", return_value="Selected"))
		self.native_taxes = self.enterContext(patch.object(context.native_party, "set_taxes"))
		self.native_details = self.enterContext(patch.object(context.native_party, "get_party_details"))

	def select_taxes(self, **overrides):
		values = {
			"party": "Party",
			"party_type": "Customer",
			"posting_date": "2026-10-15",
			"company": self.company,
		}
		values.update(overrides)
		return context.set_taxes(**values)

	def selected_args(self):
		return self.select.call_args.args[1]

	def test_unconfigured_company_delegates_all_arguments_unchanged(self):
		self.enabled.return_value = False
		self.native_taxes.return_value = "Native"
		self.assertEqual(
			self.select_taxes(
				customer_group="Custom",
				supplier_group="Vendor",
				tax_category="Category",
				billing_address="Billing",
				shipping_address="Shipping",
				use_for_shopping_cart=1,
			),
			"Native",
		)
		self.native_taxes.assert_called_once_with(
			"Party",
			"Customer",
			"2026-10-15",
			self.company,
			"Custom",
			"Vendor",
			"Category",
			"Billing",
			"Shipping",
			1,
		)
		self.permission.assert_not_called()
		self.select.assert_not_called()

	def test_missing_master_group_and_addresses_are_explicit_empty_criteria(self):
		self.framework.get_cached_value.return_value = None
		self.assertEqual(self.select_taxes(), "Selected")
		args = self.selected_args()
		for field in (*context.ADDRESS_FIELDS, "customer_group", "supplier_group", "item", "item_group"):
			self.assertIn(field, args)
			self.assertEqual(args[field], "", field)
		self.assertEqual(args["customer"], "Party")
		self.assertEqual(args["supplier"], "")
		self.assertEqual(args["tax_type"], "Sales")
		self.assertEqual(args["company"], self.company)
		self.assertEqual(args["tax_category"], "")
		self.native_taxes.assert_not_called()

	def test_supplier_group_is_loaded_from_master_when_document_has_no_group_field(self):
		self.framework.get_cached_value.return_value = "Lieferanten – Dienstleistungen"
		self.select_taxes(party_type="Supplier")
		self.framework.get_cached_value.assert_called_once_with("Supplier", "Party", "supplier_group")
		args = self.selected_args()
		self.assertEqual(args["supplier_group"], "Lieferanten – Dienstleistungen")
		self.assertEqual(args["customer_group"], "")
		self.assertEqual(args["supplier"], "Party")
		self.assertEqual(args["customer"], "")
		self.assertEqual(args["tax_type"], "Purchase")

	def test_explicit_custom_document_group_is_preserved(self):
		self.select_taxes(customer_group="Wholesale Custom")
		self.assertEqual(self.selected_args()["customer_group"], "Wholesale Custom")
		self.framework.get_cached_value.assert_not_called()

	def test_empty_party_does_not_query_an_unfiltered_party_master(self):
		self.select_taxes(party=None)
		self.framework.get_cached_value.assert_not_called()
		self.assertEqual(self.selected_args()["customer"], "")
		self.assertEqual(self.selected_args()["customer_group"], "")

	def test_native_default_address_resolution_is_used_when_neither_address_is_supplied(self):
		self.select_taxes()
		self.address_names.assert_called_once_with("Party", "Customer", None)
		self.address_details.assert_called_once_with(
			"Party", "Customer", {"billing_address": None, "shipping_address": None}
		)

	def test_one_explicit_address_does_not_fetch_the_other_default(self):
		self.address_names.return_value = ("Chosen Billing", None)
		self.address_details.return_value = {"billing_country": "Germany", "billing_city": "Berlin"}
		self.select_taxes(billing_address="Chosen Billing")
		self.address_names.assert_called_once_with(
			"Party", "Customer", {"billing_address": "Chosen Billing", "shipping_address": None}
		)
		self.assertEqual(self.selected_args()["billing_country"], "Germany")
		self.assertEqual(self.selected_args()["shipping_country"], "")

	def test_all_address_fields_are_preserved_and_none_values_are_normalized(self):
		self.address_details.return_value = {
			"billing_country": "Austria",
			"billing_city": "Wien",
			"billing_zipcode": "1010",
			"billing_county": None,
			"shipping_country": "Germany",
			"shipping_state": "Berlin",
		}
		self.select_taxes()
		args = self.selected_args()
		self.assertEqual(args["billing_country"], "Austria")
		self.assertEqual(args["billing_city"], "Wien")
		self.assertEqual(args["billing_zipcode"], "1010")
		self.assertEqual(args["billing_county"], "")
		self.assertEqual(args["shipping_country"], "Germany")
		self.assertEqual(args["shipping_state"], "Berlin")

	def test_confirmed_business_goods_can_use_billing_destination_without_shipping(self):
		self.address_details.return_value = {"billing_country": "Germany", "billing_city": "Berlin"}
		self.select_taxes(customer_group="Geschäftskunden – Waren")
		self.assertEqual(self.selected_args()["shipping_country"], "Germany")
		self.assertEqual(self.selected_args()["shipping_city"], "Berlin")

	def test_business_goods_requires_actual_third_country_destination_and_handles_exceptions(self):
		for country, zipcode, expected in (
			("Switzerland", "8000", "Switzerland"),
			("United Kingdom", "BT1 3AB", ""),
			("United Kingdom", "GB BT1 3AB", ""),
			("United Kingdom", "", ""),
			("United Kingdom", "SW1A 1AA", "United Kingdom"),
			("Spain", "35001", ""),
			("Spain", "28001", "Spain"),
		):
			with self.subTest(country=country, zipcode=zipcode):
				self.address_details.return_value = {
					"billing_country": "Austria",
					"shipping_country": country,
					"shipping_zipcode": zipcode,
				}
				self.select_taxes(customer_group="Geschäftskunden – Waren")
				self.assertEqual(self.selected_args()["shipping_country"], expected)
		self.address_details.return_value = {"billing_country": "Switzerland"}
		self.select_taxes(customer_group="Geschäftskunden – Waren")
		self.assertEqual(self.selected_args()["shipping_country"], "")

	def test_business_goods_does_not_replace_an_actual_shipping_country(self):
		self.address_details.return_value = {"billing_country": "Germany", "shipping_country": "Austria"}
		self.select_taxes(customer_group="Geschäftskunden – Waren")
		self.assertEqual(self.selected_args()["shipping_country"], "Austria")

	def test_private_oss_profile_requires_actual_delivery_destination(self):
		self.address_details.return_value = {"billing_country": "Germany"}
		self.select_taxes(customer_group="Privatkunden – Warenversand")
		self.assertEqual(self.selected_args()["shipping_country"], "")

	def test_permission_denial_precedes_party_or_address_lookup(self):
		self.permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			self.select_taxes()
		self.framework.get_cached_value.assert_not_called()
		self.address_names.assert_not_called()
		self.select.assert_not_called()

	def test_address_permissions_are_checked_before_reading_details(self):
		self.address_names.return_value = ("Billing", "Delivery")
		self.address_permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			self.select_taxes()
		self.address_details.assert_not_called()
		self.select.assert_not_called()

	def test_duplicate_billing_and_shipping_address_needs_one_permission_check(self):
		self.address_names.return_value = ("Shared", "Shared")
		self.select_taxes()
		self.address_permission.assert_called_once_with("Address", "Shared", "read")

	def test_native_date_category_and_cart_filter_are_preserved(self):
		self.select_taxes(posting_date=None, tax_category="Custom Tax Category", use_for_shopping_cart="1")
		self.assertIsNone(self.select.call_args.args[0])
		self.assertEqual(self.selected_args()["tax_category"], "Custom Tax Category")
		self.assertEqual(self.selected_args()["use_for_shopping_cart"], 1)

	def test_false_cart_value_keeps_native_unfiltered_semantics(self):
		self.select_taxes(use_for_shopping_cart=0)
		self.assertNotIn("use_for_shopping_cart", self.selected_args())

	def test_lead_and_prospect_do_not_receive_customer_or_supplier_group_defaults(self):
		for party_type in ("Lead", "Prospect", "CRM Deal"):
			with self.subTest(party_type=party_type):
				self.select_taxes(party_type=party_type)
				args = self.selected_args()
				self.assertEqual(args["tax_type"], "Sales")
				for field in ("customer", "supplier", "customer_group", "supplier_group"):
					self.assertEqual(args[field], "")
		self.framework.get_cached_value.assert_not_called()

	def test_party_details_unconfigured_return_is_untouched(self):
		self.enabled.return_value = False
		details = {"taxes_and_charges": "Native", "customer_name": "Name"}
		self.native_details.return_value = details
		self.assertIs(context.get_party_details("Party", company=self.company), details)
		self.select.assert_not_called()

	def test_party_details_preserves_native_dates_and_form_flags(self):
		self.native_details.return_value = {}
		posting_date = date(2026, 10, 15)
		bill_date = date(2026, 10, 14)
		context.get_party_details(
			"Party",
			company=self.company,
			posting_date=posting_date,
			bill_date=bill_date,
			ignore_permissions="0",
			fetch_payment_terms_template="1",
		)
		args = self.native_details.call_args.args
		self.assertEqual(args[4:6], (posting_date, bill_date))
		self.assertEqual(args[9:11], ("0", "1"))
		self.assertEqual(self.select.call_args.args[0], posting_date)

	def test_empty_party_returns_native_result_without_normalizing(self):
		details = {}
		self.native_details.return_value = details
		self.assertIs(context.get_party_details(company=self.company), details)
		self.select.assert_not_called()

	def test_party_details_corrects_only_automatic_tax_default(self):
		details = {
			"customer_address": "Billing",
			"shipping_address_name": "Delivery",
			"customer_group": "Custom",
			"tax_category": "Category",
			"taxes_and_charges": "Incorrect Native Default",
			"customer_name": "Name",
			"contact_display": "Contact",
			"payment_terms_template": "Payment Terms",
		}
		before = deepcopy(details)
		self.native_details.return_value = details
		self.address_names.return_value = ("Billing", "Delivery")
		out = context.get_party_details("Party", company=self.company)
		self.assertEqual(out, {**before, "taxes_and_charges": "Selected"})
		self.assertEqual(self.selected_args()["customer_group"], "Custom")
		self.assertEqual(self.selected_args()["tax_category"], "Category")

	def test_wrong_native_default_without_correct_match_clears_selector_and_rows(self):
		self.native_details.return_value = {"taxes_and_charges": "Wrong", "customer_name": "Name"}
		self.select.return_value = None
		out = context.get_party_details("Party", company=self.company)
		self.assertEqual(out, {"taxes_and_charges": None, "customer_name": "Name", "taxes": []})

	def test_no_default_does_not_introduce_tax_row_mutation(self):
		self.native_details.return_value = {"customer_name": "Name"}
		self.select.return_value = None
		out = context.get_party_details("Party", company=self.company)
		self.assertEqual(out, {"customer_name": "Name", "taxes_and_charges": None})

	def test_supplier_details_use_supplier_billing_and_native_dispatch_context(self):
		self.native_details.return_value = {
			"supplier_address": "Supplier Billing",
			"dispatch_address": "Supplier Dispatch",
			"shipping_address": "Our Warehouse",
			"supplier_group": "Custom Supplier Group",
		}
		context.get_party_details("Party", party_type="Supplier", company=self.company)
		self.address_names.assert_called_once_with(
			"Party",
			"Supplier",
			{"billing_address": "Supplier Billing", "shipping_address": "Supplier Dispatch"},
		)
		self.assertEqual(self.selected_args()["supplier_group"], "Custom Supplier Group")

	def test_party_details_forwards_native_options_unchanged(self):
		self.enabled.return_value = False
		self.native_details.return_value = {}
		values = (
			"Party",
			"Account",
			"Supplier",
			self.company,
			"2026-10-15",
			"2026-10-14",
			"Price List",
			"USD",
			"Purchase Receipt",
			True,
			False,
			"Party Address",
			"Company Address",
			"Shipping",
			"Dispatch",
			"POS",
		)
		context.get_party_details(*values)
		self.native_details.assert_called_once_with(*values)


if __name__ == "__main__":
	unittest.main()
