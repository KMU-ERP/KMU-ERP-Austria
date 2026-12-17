"""Exercise the same before_submit path for all native sales and purchase documents."""

import json
from unittest.mock import patch

import frappe

from kmu_erp_austria.setup import country_tax_rules as rules
from kmu_erp_austria.setup import tax_templates as templates
from kmu_erp_austria.setup import third_country as tc
from kmu_erp_austria.setup.test_country_tax_rules import CountryTaxRulesTestCase
from kmu_erp_austria.setup.vat_territory import vat_territory


class TestThirdCountrySelection(CountryTaxRulesTestCase):
	def setUp(self):
		super().setUp()
		self.enterContext(patch.object(tc, "frappe", self.framework))
		self.enterContext(patch.object(tc, "_", side_effect=lambda text: text))
		self.enterContext(
			patch.object(templates, "_get_account", side_effect=lambda company, number: f"{number} - AT")
		)
		self.addresses["Delivery"] = "Switzerland"

	def make(self, title, doctype=None):
		sales = title in (tc.EXPORT_GOODS, tc.EXPORT_SERVICES)
		doctype = doctype or ("Sales Invoice" if sales else "Purchase Invoice")
		definitions = templates.AT_SALES_TEMPLATES if sales else templates.AT_PURCHASE_TEMPLATES
		spec = next(entry for entry in definitions if entry["title"] == title)
		doc = self.document(doctype, title, "Switzerland", kmu_third_country_basis=tc.BASES[title][0])
		kind = "Sales" if sales else "Purchase"
		self.templates[doc.taxes_and_charges] = frappe._dict(
			doctype=f"{kind} Taxes and Charges Template",
			name=doc.taxes_and_charges,
			title=title,
			company=self.company,
			disabled=0,
			tax_category="",
		)
		doc.set(
			"taxes",
			[
				frappe._dict(
					account_head=entry["account_number"] + " - AT",
					rate=entry["rate"],
					description=entry["description"],
					tax_amount=entry["rate"],
					charge_type="On Net Total",
					category="Total" if not sales else None,
					add_deduct_tax=entry.get("add_deduct_tax"),
				)
				for entry in spec["rates"]
			],
		)
		doc.set("grand_total", 100)
		doc.set("net_total", 100)
		doc.set("items", [frappe._dict(idx=1, net_amount=100)])
		return doc

	def reject(self, doc, text):
		with self.assertRaisesRegex(frappe.ValidationError, text):
			rules.validate_country_tax_selection(doc)

	def test_all_four_templates_are_valid_only_with_explicit_confirmation(self):
		for doctypes, titles in (
			(rules.SALES_DOCTYPES, (tc.EXPORT_GOODS, tc.EXPORT_SERVICES)),
			(rules.PURCHASE_DOCTYPES, (tc.IMPORT_GOODS, tc.IMPORT_SERVICES)),
		):
			for doctype in doctypes:
				for title in titles:
					with self.subTest(doctype=doctype, title=title):
						doc = self.make(title, doctype)
						rules.validate_country_tax_selection(doc)
						if doctype.endswith(" Invoice"):
							self.assertEqual(doc.kmu_third_country_vat_country, "Switzerland")
						doc.set("kmu_third_country_basis", "")
						self.reject(doc, "Confirm the applicable")

	def test_country_snapshot_is_server_derived_and_immutable_after_submission(self):
		doc = self.make(tc.EXPORT_GOODS)
		doc.set("kmu_third_country_vat_country", "Canada")
		rules.validate_country_tax_selection(doc)
		self.assertEqual(doc.kmu_third_country_vat_country, "Switzerland")
		doc.previous = frappe._dict(docstatus=1)
		self.addresses["Delivery"] = "Austria"
		rules.validate_country_tax_selection(doc)
		self.assertEqual(doc.kmu_third_country_vat_country, "Switzerland")
		doc = self.document(title="Österreich", kmu_third_country_vat_country="Canada")
		rules.validate_country_tax_selection(doc)
		self.assertIsNone(doc.kmu_third_country_vat_country)

	def test_individual_business_customer_requires_an_explicit_business_group(self):
		doc = self.make(tc.EXPORT_SERVICES)
		self.parties[("Customer", "Party")].set("customer_type", "Individual")
		self.reject(doc, "private customers")
		doc.set("customer_group", "Geschäftskunden")
		rules.validate_country_tax_selection(doc)

	def test_country_follows_goods_not_billing_and_requires_a_destination(self):
		doc = self.make(tc.EXPORT_GOODS)
		self.addresses["Billing"] = "Austria"
		rules.validate_country_tax_selection(doc)
		doc.set("shipping_address_name", None)
		self.reject(doc, "third-country address")
		doc.set("shipping_address_name", "Delivery")
		doc.set("dispatch_address_name", "Delivery")
		self.reject(doc, "dispatch from Austria")
		doc.set("dispatch_address_name", "Billing")
		rules.validate_country_tax_selection(doc)
		doc = self.make(tc.IMPORT_GOODS)
		doc.set("dispatch_address", "Delivery")
		self.addresses["Delivery"] = "Germany"
		self.reject(doc, "third-country address")
		self.addresses.update(Billing="Germany", Delivery="Switzerland")
		rules.validate_country_tax_selection(doc)
		self.assertEqual(doc.kmu_third_country_vat_country, "Switzerland")

	def test_import_destination_and_mismatched_eu_purchase_dispatch_are_rejected(self):
		doc = self.make(tc.IMPORT_GOODS)
		self.addresses.update(Vienna="Austria", Munich="Germany")
		doc.set("shipping_address", "Munich")
		self.reject(doc, "delivery to Austria")
		doc.set("shipping_address", "Vienna")
		rules.validate_country_tax_selection(doc)
		doc = self.document(doctype="Purchase Invoice", dispatch_address="Delivery")
		self.reject(doc, "dispatch from another EU")
		doc.set("dispatch_address", "Munich")
		rules.validate_country_tax_selection(doc)

	def test_lead_cannot_confirm_a_third_country_customer_treatment(self):
		doc = self.make(tc.EXPORT_SERVICES, "Quotation")
		doc.set("quotation_to", "Lead")
		self.reject(doc, "customer or supplier")

	def test_service_to_private_customer_needs_a_documented_exception(self):
		doc = self.make(tc.EXPORT_SERVICES)
		doc.set("customer_group", "Privatkunden")
		self.reject(doc, "private customers")
		doc.set("kmu_third_country_basis", tc.SPECIAL_CONFIRMED)
		doc.set("kmu_third_country_reason", "  ")
		self.reject(doc, "legal basis")
		doc.set("kmu_third_country_reason", "Beratung gemäß § 3a Abs. 14, Zürich")
		rules.validate_country_tax_selection(doc)
		self.addresses["Billing"] = "Austria"
		self.reject(doc, "third-country address")

	def test_old_category_auto_add_disabled_and_wrong_company_are_rejected(self):
		doc = self.make(tc.EXPORT_GOODS)
		doc.set("tax_category", "EU Waren Verkauf")
		self.reject(doc, "old Tax Category")
		doc.set("tax_category", "")
		self.framework.db.get_single_value.return_value = 1
		self.reject(doc, "Automatically add")
		self.framework.db.get_single_value.return_value = 0
		template = self.templates[doc.taxes_and_charges]
		template.disabled = 1
		self.reject(doc, "disabled")
		template.disabled = 0
		template.company = "Other company"
		self.reject(doc, "document company")
		self.framework.db.commit.assert_not_called()

	def test_zero_tax_requires_the_correct_account_rate_description_and_amount(self):
		for title in (tc.EXPORT_GOODS, tc.EXPORT_SERVICES, tc.IMPORT_GOODS):
			for field, value in (
				("rate", 20),
				("account_head", "3512 - AT"),
				("description", "Other"),
				("tax_amount", 1),
				("included_in_print_rate", 1),
				("charge_type", "Actual"),
			):
				with self.subTest(title=title, field=field):
					doc = self.make(title)
					doc.taxes[0][field] = value
					self.reject(doc, "third-country|Third-country")
			doc = self.make(title)
			doc.items[0].item_tax_rate = json.dumps({doc.taxes[0].account_head: 20})
			self.reject(doc, "effective")
			doc.set("taxes", [])
			self.reject(doc, "accounts")

	def test_reverse_charge_keeps_the_invoice_balance_with_matching_reduced_rates(self):
		doc = self.make(tc.IMPORT_SERVICES)
		doc.items[0].item_tax_rate = json.dumps({"2502 - AT": 10, "3502 - AT": 10})
		for tax in doc.taxes:
			tax.tax_amount = 10
		rules.validate_country_tax_selection(doc)
		doc.taxes[0].tax_amount = 9
		self.reject(doc, "amount payable")
		doc.taxes[0].tax_amount = 10
		doc.items[0].item_tax_rate = json.dumps({"2502 - AT": 10, "3502 - AT": 20})
		self.reject(doc, "effective")
		doc.items[0].item_tax_rate = json.dumps({"2502 - AT": 0, "3502 - AT": 0})
		self.reject(doc, "effective")
		for field, value in (
			("add_deduct_tax", "Add"),
			("description", "Other"),
			("rate", 10),
			("category", "Valuation"),
			("account_head", "2502 - AT"),
		):
			doc = self.make(tc.IMPORT_SERVICES)
			doc.taxes[1][field] = value
			self.reject(doc, "accounts")

	def test_inconsistent_invoice_total_and_invalid_saved_rate_map_are_rejected(self):
		doc = self.make(tc.IMPORT_SERVICES)
		doc.set("grand_total", 90)
		self.reject(doc, "net amount")
		doc.set("grand_total", 100)
		for invalid in ("[]", "invalid"):
			doc.items[0].item_tax_rate = invalid
			self.reject(doc, "effective")

	def test_effective_item_rate_must_match_the_actual_signed_tax_details(self):
		doc = self.make(tc.IMPORT_SERVICES)
		doc.set(
			"_item_wise_tax_details",
			[frappe._dict(item=doc.items[0], rate=10, amount=amount) for amount in (10, -10)],
		)
		self.reject(doc, "amounts on item")
		doc.items[0].item_tax_rate = json.dumps({"2502 - AT": 10, "3502 - AT": 10})
		for tax in doc.taxes:
			tax.tax_amount = 10
		rules.validate_country_tax_selection(doc)

	def test_offsets_across_different_items_do_not_balance_an_incorrect_tax_pair(self):
		doc = self.make(tc.IMPORT_SERVICES)
		doc.set(
			"_item_wise_tax_details",
			[
				frappe._dict(item=frappe._dict(idx=idx), rate=20, amount=amount)
				for idx, amount in ((1, 20), (1, -10), (2, 10), (2, -20))
			],
		)
		self.reject(doc, "amounts on item")

	def test_special_vat_territories(self):
		for country, zipcode, goods, expected in (
			("United Kingdom", "bt2 8ab", True, "EU"),
			("United Kingdom", "GB-BT1 1AA", True, "EU"),
			("United Kingdom", "BT1", False, "Third Country"),
			("United Kingdom", "", True, None),
			("Northern Ireland", None, True, "EU"),
			("Monaco", None, False, "EU"),
			("Spain", "35001", True, "Third Country"),
			("Spain", "ES-38001", False, "Third Country"),
			("Spain", "28001", True, "EU"),
			("Switzerland", "8000", True, "Third Country"),
			(None, None, False, None),
		):
			with self.subTest(country=country, code=zipcode, goods=goods):
				self.assertEqual(vat_territory(country, zipcode, goods=goods), expected)
