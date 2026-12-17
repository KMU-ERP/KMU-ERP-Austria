# ruff: noqa: RUF001
# En dashes are intentional in the German tax template names.

from __future__ import annotations

import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import call, patch

import frappe

from kmu_erp_austria.setup import country_tax_rules as rules


class NativeDocument:
	def __init__(self, values, previous=None):
		self.values = frappe._dict(values)
		self.previous = previous
		self._group_field = (
			"customer_group"
			if values.get("doctype") in rules.SALES_DOCTYPES
			else "supplier_group"
			if values.get("doctype") in ("Purchase Order", "Purchase Invoice")
			else None
		)
		self.meta = SimpleNamespace(has_field=self._has_field)

	def _has_field(self, field):
		return field == self._group_field

	def __getattr__(self, key):
		return self.values.get(key)

	def get(self, key, default=None):
		return self.values.get(key, default)

	def update(self, values):
		self.values.update(values)

	def set(self, key, value):
		self.values[key] = value

	def get_doc_before_save(self):
		return self.previous


class CountryTaxRulesTestCase(unittest.TestCase):
	def setUp(self):
		self.company = "Austrian Company"
		self.framework = self.enterContext(patch.object(rules, "frappe"))
		self.enterContext(patch.object(rules, "_", side_effect=lambda text: text))
		self.fields = {f"Tax Rule-{rules.RULE_MARKER}"}
		self.globals = {f"{rules.SETUP_KEY}:{self.company}": "1"}
		self.companies = [frappe._dict(name=self.company, country="Austria", kmu_oss_enabled=0)]
		self.parties = {}
		self.addresses = {"Billing": "Germany", "Delivery": "Germany"}
		self.templates = {}
		for tax_type in ("Sales", "Purchase"):
			for title in (
				"Österreich",
				"Deutschland",
				"EU – Waren",
				"EU – Dienstleistungen",
				"Reverse Charge",
			):
				name = f"{tax_type} {title} - AT"
				self.templates[name] = frappe._dict(
					name=name,
					doctype=f"{tax_type} Taxes and Charges Template",
					company=self.company,
					title=title,
					tax_category="",
					disabled=0,
				)
		self.framework.db.exists.side_effect = self.exists
		self.framework.db.get_global.side_effect = self.globals.get
		self.framework.db.set_global.side_effect = self.globals.__setitem__
		self.framework.db.get_value.side_effect = self.get_value
		self.framework.db.get_single_value.return_value = 0
		self.framework.get_cached_value.side_effect = self.get_cached_value
		self.framework.delete_doc.side_effect = self.delete_custom_field
		self.framework.throw.side_effect = self.throw

	@staticmethod
	def throw(message, *args, **kwargs):
		raise frappe.ValidationError(message)

	@staticmethod
	def matches(values, filters):
		if isinstance(filters, str):
			return values.get("name") == filters
		for key, expected in (filters or {}).items():
			value = values.get(key)
			if isinstance(expected, list) and expected[0] == "in":
				if value not in expected[1]:
					return False
			elif isinstance(expected, list) and expected[0] == "!=":
				if (value or "") == expected[1]:
					return False
			elif value != expected:
				return False
		return True

	def exists(self, doctype, name):
		if doctype == "Custom Field":
			return name in self.fields
		return (doctype, name) in self.parties

	def get_value(self, doctype, filters, fieldname, **kwargs):
		if doctype == "Address":
			return self.addresses.get(filters)
		if doctype.endswith("Taxes and Charges Template"):
			row = next(
				(
					row
					for row in self.templates.values()
					if row.doctype == doctype and self.matches(row, filters)
				),
				None,
			)
			if not row:
				return None
			return (
				frappe._dict({field: row.get(field) for field in fieldname})
				if isinstance(fieldname, list)
				else row.get(fieldname)
			)
		self.fail(f"Unexpected value lookup: {doctype}, {filters}, {fieldname}")

	def delete_custom_field(self, doctype, name, **kwargs):
		self.assertEqual(doctype, "Custom Field")
		self.fields.remove(name)

	def get_cached_value(self, doctype, name, fieldname):
		if doctype == "Company":
			return next(company.get(fieldname) for company in self.companies if company.name == name)
		return self.parties[(doctype, name)].get(fieldname)

	def party(self, party_type="Customer", vat_id="DE123456789", name="Party"):
		party = NativeDocument(
			{
				"doctype": party_type,
				"name": name,
				"tax_id": vat_id,
				"customer_group" if party_type == "Customer" else "supplier_group": (
					"Commercial" if party_type == "Customer" else "Distributor"
				),
			}
		)
		self.parties[(party_type, name)] = party
		return party

	def document(self, doctype="Sales Invoice", title="EU – Waren", country="Germany", **values):
		is_sales = doctype in rules.SALES_DOCTYPES
		self.party("Customer" if is_sales else "Supplier")
		self.addresses["Billing"] = country
		party_values = (
			{"quotation_to": "Customer", "party_name": "Party"}
			if doctype == "Quotation"
			else {"customer": "Party"}
			if is_sales
			else {"supplier": "Party"}
		)
		group_values = (
			{"customer_group": "Commercial"}
			if is_sales
			else {"supplier_group": "Distributor"}
			if doctype in ("Purchase Order", "Purchase Invoice")
			else {}
		)
		return NativeDocument(
			{
				"doctype": doctype,
				"company": self.company,
				"customer_address": "Billing" if is_sales else None,
				"supplier_address": None if is_sales else "Billing",
				"shipping_address_name": "Delivery",
				"taxes_and_charges": f"{'Sales' if is_sales else 'Purchase'} {title} - AT" if title else None,
				"tax_category": "",
				"docstatus": 0,
				"is_return": 0,
				"items": [{"net_amount": 100}],
				"taxes": [{"rate": 20, "tax_amount": 20}],
				"grand_total": 120,
				**party_values,
				**group_values,
				**values,
			}
		)


class TestCountryTaxInstallation(CountryTaxRulesTestCase):
	def test_fresh_install_adds_only_missing_fields_without_updating_existing_custom_fields(self):
		self.fields.clear()
		with patch.object(rules, "create_custom_fields") as create:
			rules.ensure_tax_selection_fields()
			definitions = create.call_args.args[0]
			self.assertEqual(
				set(definitions), {"Company", "Tax Rule", *rules.SALES_DOCTYPES, *rules.PURCHASE_DOCTYPES}
			)
			for doctype in rules.SALES_DOCTYPES + rules.PURCHASE_DOCTYPES:
				fields = {f["fieldname"]: f for f in definitions[doctype]}
				self.assertTrue(fields["kmu_third_country_basis"]["no_copy"])
				self.assertEqual("kmu_third_country_reason" in fields, doctype in rules.SALES_DOCTYPES)
				self.assertEqual("kmu_third_country_vat_country" in fields, doctype.endswith(" Invoice"))
				self.assertTrue(all(f["print_hide"] for f in fields.values()))
			self.assertEqual(definitions["Company"][1]["options"], "KMU Third Country Rule")
			self.assertEqual(create.call_args.kwargs, {"update": False})
			self.assertEqual(definitions["Company"][0]["default"], "0")
			self.assertEqual(definitions["Tax Rule"][0]["fieldname"], rules.RULE_MARKER)
			self.fields.update(
				f"{doctype}-{field['fieldname']}"
				for doctype, fields in definitions.items()
				for field in fields
			)
			create.reset_mock()
			rules.ensure_tax_selection_fields()
			create.assert_not_called()

	def test_update_preserves_existing_company_configuration_and_installs_only_missing_fields(self):
		self.fields = {"Company-kmu_oss_enabled"}
		with patch.object(rules, "create_custom_fields") as create:
			rules.ensure_tax_selection_fields()
			definitions = create.call_args.args[0]
			self.assertEqual(
				set(definitions), {"Company", "Tax Rule", *rules.SALES_DOCTYPES, *rules.PURCHASE_DOCTYPES}
			)
			self.assertEqual([f["fieldname"] for f in definitions["Company"]], ["kmu_third_country_rules"])
			self.assertFalse(create.call_args.kwargs["update"])

	def test_auto_add_is_disabled_once_and_later_settings_are_not_silently_reset(self):
		rules.configure_item_tax_settings()
		self.framework.db.set_single_value.assert_called_once_with(
			"Accounts Settings", "add_taxes_from_item_tax_template", 0
		)
		self.assertEqual(self.globals[rules.SETUP_KEY], "1")
		self.framework.db.set_single_value.reset_mock()
		rules.configure_item_tax_settings()
		self.framework.db.set_single_value.assert_not_called()
		with self.assertRaisesRegex(frappe.ValidationError, "Automatically add"):
			rules.validate_item_tax_settings(frappe._dict(add_taxes_from_item_tax_template=1))

	def test_unconfigured_install_does_not_reject_vanilla_accounts_settings(self):
		rules.validate_item_tax_settings(frappe._dict(add_taxes_from_item_tax_template=1))
		self.framework.throw.assert_not_called()

	def test_company_setup_must_be_explicit_even_when_global_prerequisite_is_enabled(self):
		self.globals[rules.SETUP_KEY] = "1"
		self.globals[f"{rules.SETUP_KEY}:{self.company}"] = "0"
		self.assertFalse(rules.setup_enabled(self.company))
		self.assertFalse(rules.setup_enabled(None))
		self.globals[f"{rules.SETUP_KEY}:{self.company}"] = "1"
		self.assertTrue(rules.setup_enabled(self.company))

	def test_retirement_removes_only_the_two_party_custom_fields_and_is_repeatable(self):
		retired = {"Customer-kmu_eu_tax_treatment", "Supplier-kmu_eu_tax_treatment"}
		retained = {
			"Company-kmu_oss_enabled",
			f"Tax Rule-{rules.RULE_MARKER}",
			"Customer-custom_notes",
			"Supplier-custom_notes",
		}
		self.fields = retired | retained
		for party_type, old_choice in (("Customer", "EU Goods"), ("Supplier", "EU Services")):
			party = self.party(party_type)
			party.update({"kmu_eu_tax_treatment": old_choice, "tax_category": "Existing category"})
		before = {key: deepcopy(party.values) for key, party in self.parties.items()}

		rules.retire_legacy_party_tax_fields()

		self.assertEqual(self.fields, retained)
		self.assertEqual({key: party.values for key, party in self.parties.items()}, before)
		self.assertEqual(
			self.framework.delete_doc.call_args_list,
			[
				call("Custom Field", "Customer-kmu_eu_tax_treatment", ignore_permissions=True),
				call("Custom Field", "Supplier-kmu_eu_tax_treatment", ignore_permissions=True),
			],
		)
		self.framework.get_all.assert_not_called()
		self.framework.get_doc.assert_not_called()
		self.framework.db.set_value.assert_not_called()
		self.framework.db.sql.assert_not_called()
		self.framework.db.commit.assert_not_called()
		self.framework.delete_doc.reset_mock()
		rules.retire_legacy_party_tax_fields()
		self.framework.delete_doc.assert_not_called()

	def test_fresh_install_retirement_does_not_delete_or_recreate_absent_party_fields(self):
		rules.retire_legacy_party_tax_fields()
		self.framework.delete_doc.assert_not_called()
		with patch.object(rules, "create_custom_fields") as create:
			rules.ensure_tax_selection_fields()
			self.assertNotIn("Customer", create.call_args.args[0])
			self.assertNotIn("Supplier", create.call_args.args[0])

	def test_customer_supplier_and_address_updates_no_longer_manage_tax_rules(self):
		from kmu_erp_austria import hooks

		for doctype in ("Customer", "Supplier", "Address"):
			with self.subTest(doctype=doctype):
				self.assertNotIn(doctype, hooks.doc_events)


class TestCountryTaxValidation(CountryTaxRulesTestCase):
	def test_valid_native_documents_keep_erpnext_tax_values_unchanged(self):
		for doctype in rules.SALES_DOCTYPES + rules.PURCHASE_DOCTYPES:
			with self.subTest(doctype=doctype):
				doc = self.document(doctype, "Österreich", "Austria")
				before = deepcopy(doc.values)
				rules.validate_country_tax_selection(doc, "before_submit")
				self.assertEqual(doc.values, before)
		self.framework.get_doc.assert_not_called()
		self.framework.db.set_value.assert_not_called()

	def test_eu_missing_billing_address_unknown_country_and_missing_template_are_rejected(self):
		for changes in (
			{"customer_address": None},
			{"country": None},
			{"title": None, "taxes": []},
			{"taxes_and_charges": "Deleted template"},
		):
			with self.subTest(changes=changes):
				with self.assertRaises(frappe.ValidationError):
					rules.validate_country_tax_selection(self.document(**changes), "before_submit")

	def test_manually_selected_domestic_template_does_not_require_an_address(self):
		for changes in ({"customer_address": None}, {"country": None}):
			with self.subTest(changes=changes):
				doc = self.document(title="Österreich", **changes)
				rules.validate_country_tax_selection(doc)
		self.framework.throw.assert_not_called()

	def test_explicit_native_tax_rows_without_a_template_preserve_manual_workflow(self):
		doc = self.document(
			title=None, customer_address=None, taxes=[{"account_head": "Manual VAT", "rate": 5}]
		)
		before = deepcopy(doc.values)
		rules.validate_country_tax_selection(doc)
		self.assertEqual(doc.values, before)
		self.framework.throw.assert_not_called()

	def test_austrian_vat_can_be_selected_for_foreign_b2c_and_other_applicable_transactions(self):
		for country in ("Germany", "France", "United States"):
			with self.subTest(country=country):
				doc = self.document(title="Österreich", country=country)
				before = deepcopy(doc.values)
				rules.validate_country_tax_selection(doc)
				self.assertEqual(doc.values, before)
		self.framework.throw.assert_not_called()

	def test_eu_templates_require_foreign_eu_country_and_party_vat_id(self):
		for country in ("Austria", "United States", "Unknown"):
			with self.subTest(country=country):
				with self.assertRaisesRegex(frappe.ValidationError, "another EU member"):
					rules.validate_country_tax_selection(self.document(country=country))
		doc = self.document()
		self.parties[("Customer", "Party")].set("tax_id", "")
		with self.assertRaisesRegex(frappe.ValidationError, "VAT ID"):
			rules.validate_country_tax_selection(doc)

	def test_oss_sales_require_german_delivery_country_and_confirmed_company_flag(self):
		doc = self.document(title="Deutschland", country="Austria")
		with self.assertRaisesRegex(frappe.ValidationError, "confirmed OSS"):
			rules.validate_country_tax_selection(doc)
		self.companies[0].kmu_oss_enabled = 1
		rules.validate_country_tax_selection(doc)
		self.addresses["Delivery"] = "France"
		with self.assertRaisesRegex(frappe.ValidationError, "German delivery"):
			rules.validate_country_tax_selection(doc)

	def test_eu_goods_require_delivery_to_another_eu_state(self):
		for country in ("Austria", "United States"):
			with self.subTest(shipping_country=country):
				doc = self.document(country="Germany")
				self.addresses["Delivery"] = country
				with self.assertRaisesRegex(frappe.ValidationError, "delivery to another EU member"):
					rules.validate_country_tax_selection(doc)
		self.addresses["Delivery"] = "France"
		rules.validate_country_tax_selection(self.document(country="Germany"))

	def test_eu_goods_can_use_billing_country_when_no_separate_shipping_address_is_selected(self):
		doc = self.document(country="Germany", shipping_address_name=None)
		rules.validate_country_tax_selection(doc)
		self.framework.throw.assert_not_called()

	def test_oss_requires_actual_shipping_address_without_billing_address_fallback(self):
		self.companies[0].kmu_oss_enabled = 1
		doc = self.document(title="Deutschland", country="Germany", shipping_address_name=None)
		with self.assertRaisesRegex(frappe.ValidationError, "German delivery"):
			rules.validate_country_tax_selection(doc)

	def test_foreign_templates_require_a_native_party_group(self):
		for doctype in rules.SALES_DOCTYPES + rules.PURCHASE_DOCTYPES:
			with self.subTest(doctype=doctype):
				doc = self.document(doctype)
				is_sales = doctype in rules.SALES_DOCTYPES
				party_type = "Customer" if is_sales else "Supplier"
				group_field = "customer_group" if is_sales else "supplier_group"
				self.parties[(party_type, "Party")].set(group_field, None)
				doc.set(group_field, None)
				with self.assertRaisesRegex(frappe.ValidationError, "Assign a customer or supplier group"):
					rules.validate_country_tax_selection(doc)

	def test_blank_document_group_is_rejected_even_if_master_has_a_group(self):
		for doctype in (*rules.SALES_DOCTYPES, "Purchase Order", "Purchase Invoice"):
			with self.subTest(doctype=doctype):
				doc = self.document(doctype)
				group_field = "customer_group" if doctype in rules.SALES_DOCTYPES else "supplier_group"
				doc.set(group_field, None)
				with self.assertRaisesRegex(frappe.ValidationError, "Assign a customer or supplier group"):
					rules.validate_country_tax_selection(doc)

	def test_selected_document_group_supports_manual_eu_template_without_changing_document(self):
		doc = self.document(customer_group="Explicit native group")
		self.parties[("Customer", "Party")].set("customer_group", None)
		before = deepcopy(doc.values)
		rules.validate_country_tax_selection(doc)
		self.assertEqual(doc.values, before)

	def test_supplier_quotation_and_purchase_receipt_use_master_group_without_document_group_field(self):
		for doctype in ("Supplier Quotation", "Purchase Receipt"):
			with self.subTest(doctype=doctype):
				doc = self.document(doctype)
				self.assertFalse(doc.meta.has_field("supplier_group"))
				self.assertNotIn("supplier_group", doc.values)
				before = deepcopy(doc.values)
				rules.validate_country_tax_selection(doc)
				self.assertEqual(doc.values, before)

	def test_customer_quotation_uses_native_party_name_for_vat_id_validation(self):
		doc = self.document("Quotation")
		self.assertNotIn("customer", doc.values)
		self.assertEqual((doc.quotation_to, doc.party_name), ("Customer", "Party"))
		self.parties[("Customer", "Party")].set("tax_id", "")
		with self.assertRaisesRegex(frappe.ValidationError, "VAT ID"):
			rules.validate_country_tax_selection(doc)

	def test_lead_and_prospect_quotations_require_a_customer_for_managed_eu_and_oss_templates(self):
		self.companies[0].kmu_oss_enabled = 1
		for party_type in ("Lead", "Prospect"):
			for title in ("EU – Waren", "EU – Dienstleistungen", "Deutschland"):
				with self.subTest(party_type=party_type, title=title):
					doc = self.document(
						"Quotation", title=title, quotation_to=party_type, party_name="Prospective party"
					)
					with self.assertRaisesRegex(frappe.ValidationError, "customer or supplier"):
						rules.validate_country_tax_selection(doc)

	def test_lead_quotations_keep_domestic_custom_template_and_explicit_manual_tax_workflow(self):
		for title in ("Österreich", "Private quotation template", None):
			with self.subTest(title=title):
				doc = self.document(
					"Quotation",
					title=title,
					quotation_to="Lead",
					party_name="Potential customer",
					customer_address=None,
				)
				if title == "Private quotation template":
					self.templates[doc.taxes_and_charges] = frappe._dict(
						name=doc.taxes_and_charges,
						doctype="Sales Taxes and Charges Template",
						company=self.company,
						title=title,
						tax_category="",
						disabled=0,
					)
				before = deepcopy(doc.values)
				rules.validate_country_tax_selection(doc)
				self.assertEqual(doc.values, before)

	def test_readable_template_titles_keep_managed_validation_and_do_not_bypass_vat_id_checks(self):
		from kmu_erp_austria.setup.tax_templates import DOCUMENT_TEMPLATE_TITLE_ALIASES

		self.companies[0].kmu_oss_enabled = 1
		for tax_type, aliases in DOCUMENT_TEMPLATE_TITLE_ALIASES.items():
			for old_title, new_title in aliases.items():
				with self.subTest(tax_type=tax_type, title=new_title):
					is_sales = tax_type == "Sales"
					doctype = "Sales Invoice" if is_sales else "Purchase Invoice"
					doc = self.document(doctype, title=new_title, country="Germany")
					self.templates[doc.taxes_and_charges] = frappe._dict(
						name=doc.taxes_and_charges,
						doctype=f"{tax_type} Taxes and Charges Template",
						company=self.company,
						title=new_title,
						tax_category="",
						disabled=0,
					)
					rules.validate_country_tax_selection(doc)
					if old_title.startswith("EU –"):
						party_type = "Customer" if is_sales else "Supplier"
						self.parties[(party_type, "Party")].set("tax_id", "")
						with self.assertRaisesRegex(frappe.ValidationError, "VAT ID"):
							rules.validate_country_tax_selection(doc)

	def test_german_purchase_requires_german_supplier_billing_country(self):
		rules.validate_country_tax_selection(self.document("Purchase Invoice", "Deutschland", "Germany"))
		with self.assertRaisesRegex(frappe.ValidationError, "German supplier"):
			rules.validate_country_tax_selection(self.document("Purchase Invoice", "Deutschland", "Austria"))

	def test_legacy_category_template_and_user_authored_native_template_keep_existing_workflow(self):
		for title, category in (("Österreich", "AT Verkauf"), ("Private cross-border template", "")):
			with self.subTest(title=title, category=category):
				doc = self.document(title=title, customer_address=None)
				self.templates[doc.taxes_and_charges] = frappe._dict(
					name=doc.taxes_and_charges,
					doctype="Sales Taxes and Charges Template",
					title=title,
					tax_category=category,
					disabled=0,
				)
				rules.validate_country_tax_selection(doc)
		self.framework.throw.assert_not_called()

	def test_legacy_document_category_cannot_bypass_checks_for_a_new_category_free_template(self):
		doc = self.document(tax_category="EU Waren Verkauf")
		with self.assertRaises(frappe.ValidationError):
			rules.validate_country_tax_selection(doc)

	def test_linked_returns_and_submitted_documents_bypass_new_selection_checks(self):
		for is_return, return_against, previous in (
			(1, "Original Invoice", None),
			(0, None, NativeDocument({"docstatus": 1})),
		):
			with self.subTest(is_return=is_return):
				doc = self.document(
					title=None, customer_address=None, is_return=is_return, return_against=return_against
				)
				doc.previous = previous
				rules.validate_country_tax_selection(doc)
		self.framework.throw.assert_not_called()

	def test_companies_without_explicit_setup_and_lead_quotations_keep_vanilla_workflow(self):
		doc = self.document(title=None, customer_address=None)
		self.globals.clear()
		rules.validate_country_tax_selection(doc)
		self.globals[f"{rules.SETUP_KEY}:{self.company}"] = "1"
		doc = self.document(
			"Quotation",
			title=None,
			quotation_to="Lead",
			party_name="Prospective party",
			customer_address=None,
		)
		rules.validate_country_tax_selection(doc)
		self.framework.throw.assert_not_called()

	def test_shared_item_tax_auto_add_is_rejected_without_recalculating_or_rewriting(self):
		doc = self.document()
		before = deepcopy(doc.values)
		self.framework.db.get_single_value.return_value = 1
		with self.assertRaisesRegex(frappe.ValidationError, "Automatically add"):
			rules.validate_country_tax_selection(doc)
		self.assertEqual(doc.values, before)
		self.framework.db.set_single_value.assert_not_called()

	def test_disabled_managed_template_is_rejected_before_submit(self):
		doc = self.document()
		self.templates[doc.taxes_and_charges].disabled = 1
		with self.assertRaises(frappe.ValidationError):
			rules.validate_country_tax_selection(doc, "before_submit")
