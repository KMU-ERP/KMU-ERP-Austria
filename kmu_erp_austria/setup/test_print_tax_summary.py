"""Verify effective-rate summaries and the native, read-only rendering boundary."""

import json
import logging
import unittest
from copy import deepcopy
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.model.base_document import BaseDocument
from frappe.utils.jinja_globals import resolve_class
from frappe.www.printview import get_visible_columns
from jinja2 import Environment, FileSystemLoader

from kmu_erp_austria.setup.print_rendering import (
	PRINT_FORMAT_DOCTYPES,
	get_print_tax_rows,
	pdf_body_html,
)


def tax_row(name="VAT", account="3500 - TEST", description="Umsatzsteuer Österreich", amount=30, **values):
	return frappe._dict(
		{
			"name": name,
			"account_head": account,
			"description": description,
			"rate": 0,
			"charge_type": "On Net Total",
			"tax_amount": amount,
			"tax_amount_after_discount_amount": amount,
			**values,
		}
	)


def document(taxes=None, details=None, **values):
	return frappe._dict(
		{
			"doctype": "Sales Invoice",
			"currency": "EUR",
			"conversion_rate": 1,
			"taxes": taxes or [],
			"item_wise_tax_details": details or [],
			"items": [],
			"precision": lambda *args: 2,
			**values,
		}
	)


def detail(tax, rate, amount):
	return frappe._dict(tax_row=tax.name, rate=rate, amount=amount)


class SourceField(frappe._dict):
	def as_dict(self):
		return frappe._dict(self)


class RenderDocument(BaseDocument):
	"""Keep Frappe's actual child-table construction and visibility methods."""

	def __init__(self, values):
		self._table_fieldnames = {
			"Sales Invoice": {"taxes": "Sales Taxes and Charges"},
			"Purchase Order": {"taxes": "Purchase Taxes and Charges", "items": "Purchase Order Item"},
		}.get(values["doctype"], {})
		self._non_computed_table_fieldnames = self._table_fieldnames
		self.flags = frappe._dict()
		super().__init__(values)

	def precision(self, *args):
		return 2

	def get_formatted(self, fieldname, *args, **kwargs):
		value = self.get(fieldname)
		return f"{value:.2f} EUR" if isinstance(value, int | float) else str(value or "")


class TestPrintTaxSummary(unittest.TestCase):
	def test_mixed_effective_rates_sum_all_items_instead_of_the_account_placeholder(self):
		tax = tax_row(amount=50)
		doc = document([tax], [detail(tax, 20, 20), detail(tax, 10, 10), detail(tax, 20, 20)])
		rows = get_print_tax_rows(doc)
		self.assertEqual(
			[(row["description"], row["tax_amount_after_discount_amount"]) for row in rows],
			[("Umsatzsteuer Österreich (20%)", 40), ("Umsatzsteuer Österreich (10%)", 10)],
		)
		self.assertEqual([row["idx"] for row in rows], [1, 2])

	def test_oss_rates_and_regimes_are_preserved_even_when_rates_match(self):
		at = tax_row(amount=10)
		oss = tax_row("OSS", "3511 - TEST", "Umsatzsteuer Deutschland \u2013 OSS", 26)
		foreign = tax_row("OTHER", "3512 - TEST", "Umsatzsteuer anderes Land \u2013 OSS", 10)
		doc = document(
			[at, oss, foreign],
			[
				detail(at, 10, 10),
				detail(oss, 19, 19),
				detail(oss, 7, 7),
				detail(foreign, 10, 10),
			],
		)
		rows = get_print_tax_rows(doc)
		self.assertEqual(len(rows), 4)
		self.assertEqual([row["rate"] for row in rows], [10, 19, 7, 10])
		self.assertIn("Deutschland \u2013 OSS (19%)", rows[1]["description"])
		self.assertIn("anderes Land \u2013 OSS (10%)", rows[3]["description"])

	def test_duplicate_account_rows_are_combined_and_discounted_totals_are_authoritative(self):
		first = tax_row("FIRST", amount=27)
		second = tax_row("SECOND", amount=9)
		doc = document(
			[first, second], [detail(first, 20, 20), detail(first, 10, 10), detail(second, 20, 10)]
		)
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [27, 9])
		self.assertEqual(sum(row["tax_amount_after_discount_amount"] for row in rows), 36)

	def test_foreign_currency_details_are_converted_and_reconciled_to_each_saved_row(self):
		first, second = tax_row(amount=0.03), tax_row("SECOND", amount=0.05)
		doc = document(
			[first, second],
			[
				detail(first, 20, 0.009),
				detail(first, 10, 0.006),
				detail(second, 13, 0.025),
			],
			conversion_rate=0.5,
		)
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [0.02, 0.01, 0.05])
		self.assertEqual(
			sum(Decimal(str(row["tax_amount_after_discount_amount"])) for row in rows), Decimal("0.08")
		)

	def test_credit_note_preserves_negative_amounts_and_fractional_rates(self):
		tax = tax_row(amount=-14.9)
		doc = document([tax], [detail(tax, 4.9, -4.9), detail(tax, 10, -10)])
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [-4.9, -10])
		self.assertIn("(4,9%)", rows[0]["description"])

	def test_rounding_adjustment_on_last_exempt_detail_is_allocated_to_taxable_rates(self):
		for conversion_rate, amount, taxable, exempt in ((1, 20.01, 20, 0.01), (0.95, 20, 18.99, 0.01)):
			with self.subTest(conversion_rate=conversion_rate):
				tax = tax_row(amount=amount)
				rows = get_print_tax_rows(
					document(
						[tax],
						[detail(tax, 20, taxable), detail(tax, 0, exempt)],
						conversion_rate=conversion_rate,
					)
				)
				self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [amount, 0])
				self.assertEqual([row["rate"] for row in rows], [20, 0])

	def test_nonzero_tax_with_only_zero_rate_details_does_not_claim_a_zero_percent_tax(self):
		tax = tax_row(amount=0.01)
		rows = get_print_tax_rows(document([tax], [detail(tax, 0, 0.01)]))
		self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich")
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 0.01)

	def test_transient_details_work_for_unsaved_documents_and_persisted_snapshots_take_priority(self):
		tax = tax_row(amount=30)
		transient = [frappe._dict(tax=tax, rate=20, amount=20), frappe._dict(tax=tax, rate=10, amount=10)]
		doc = document([tax], _item_wise_tax_details=transient)
		self.assertEqual([row["rate"] for row in get_print_tax_rows(doc)], [20, 10])
		doc.item_wise_tax_details = [detail(tax, 13, 30)]
		self.assertEqual([row["rate"] for row in get_print_tax_rows(doc)], [13])

	def test_legacy_json_snapshots_use_transaction_currency_and_saved_item_mapping_supports_discounts(self):
		tax = tax_row(amount=27)
		tax.item_wise_tax_detail = json.dumps({"ITEM-A": [20, 20], "ITEM-B": [10, 10]})
		doc = document([tax], conversion_rate=2)
		self.assertEqual(
			[row["tax_amount_after_discount_amount"] for row in get_print_tax_rows(doc)], [18, 9]
		)
		tax.item_wise_tax_detail = ""
		doc.items = [
			frappe._dict(net_amount=100, item_tax_rate=json.dumps({tax.account_head: 20})),
			frappe._dict(net_amount=100, item_tax_rate=json.dumps({tax.account_head: 10})),
		]
		self.assertEqual(
			[row["tax_amount_after_discount_amount"] for row in get_print_tax_rows(doc)], [18, 9]
		)

	def test_unknown_placeholder_rate_and_real_actual_charges_do_not_claim_zero_percent(self):
		tax, shipping = tax_row(amount=30), tax_row("SHIPPING", "Shipping - TEST", "Versandkosten", 12)
		shipping.charge_type = "Actual"
		doc = document([tax, shipping])
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["description"] for row in rows], ["Umsatzsteuer Österreich", "Versandkosten"])
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [30, 12])

	def test_quantity_based_charges_keep_the_description_without_a_percentage_unit(self):
		tax = tax_row(description="Verpackung je Stück", amount=10, rate=5, charge_type="On Item Quantity")
		rows = get_print_tax_rows(document([tax], [detail(tax, 5, 10)]))
		self.assertEqual(rows[0]["description"], "Verpackung je Stück")
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 10)

	def test_malformed_snapshots_are_ignored_and_explicit_not_applicable_rates_are_respected(self):
		tax = tax_row(amount=10)
		tax.item_wise_tax_detail = "invalid json"
		doc = document([tax], [detail(tax, "NaN", "Infinity")])
		doc.items = [frappe._dict(net_amount=100, item_tax_rate=json.dumps({tax.account_head: "N/A"}))]
		self.assertEqual(get_print_tax_rows(doc)[0]["description"], "Umsatzsteuer Österreich")

	def test_explicit_reverse_charge_and_intra_community_categories_have_distinct_zero_rows(self):
		for category, text in (
			("EU Dienstleistung Verkauf", "Reverse Charge"),
			("RC Verkauf", "Reverse Charge"),
			("Reverse Charge Inland", "Reverse Charge"),
			("EU Waren Verkauf", "Steuerfreie innergemeinschaftliche Lieferung"),
		):
			with self.subTest(category=category):
				rows = get_print_tax_rows(document(tax_category=category))
				self.assertEqual(len(rows), 1)
				self.assertIn(text, rows[0]["description"])
				self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 0)
		self.assertEqual(
			get_print_tax_rows(
				document(tax_category="AT Verkauf", tax_id="DE123", shipping_country="Germany")
			),
			[],
		)

	def test_explicit_zero_item_rate_is_kept_beside_taxable_items(self):
		tax = tax_row(amount=20)
		rows = get_print_tax_rows(document([tax], [detail(tax, 20, 20), detail(tax, 0, 0)]))
		self.assertEqual(
			[row["description"] for row in rows],
			["Umsatzsteuer Österreich (20%)", "Umsatzsteuer Österreich (0%)"],
		)

	def test_existing_zero_tax_row_shows_zero_rate_and_explicit_reverse_charge_category(self):
		tax = tax_row(amount=0)
		rows = get_print_tax_rows(document([tax], tax_category="EU Dienstleistung Verkauf"))
		self.assertEqual(
			rows[0]["description"], "Reverse Charge: Steuerschuldnerschaft des Leistungsempfängers (0%)"
		)
		rows = get_print_tax_rows(document([tax], tax_category="AT Verkauf"))
		self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich (0%)")

	def test_actual_shipping_does_not_suppress_explicit_reverse_charge_or_exemption_notice(self):
		shipping = tax_row("SHIPPING", "Shipping - TEST", "Versandkosten", 12, charge_type="Actual")
		for category, text in (
			("EU Dienstleistung Verkauf", "Reverse Charge"),
			("EU Waren Verkauf", "Steuerfreie innergemeinschaftliche Lieferung"),
		):
			with self.subTest(category=category):
				doc = document([shipping], tax_category=category)
				original = deepcopy(doc)
				rows = get_print_tax_rows(doc)
				self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [12, 0])
				self.assertEqual(rows[0]["description"], "Versandkosten")
				self.assertIn(text, rows[1]["description"])
				self.assertEqual(doc, original)

	def test_purchase_reverse_charge_keeps_both_signed_components_and_omits_valuation(self):
		add = tax_row("INPUT", "2502 - TEST", "Vorsteuer Reverse Charge", 20)
		deduct = tax_row("OUTPUT", "3502 - TEST", "Umsatzsteuer Reverse Charge", 20)
		deduct.add_deduct_tax = "Deduct"
		valuation = tax_row("VALUE", amount=5)
		valuation.category = "Valuation"
		doc = document([add, deduct, valuation], [detail(add, 20, 20), detail(deduct, 20, -20)])
		doc.doctype = "Purchase Order"
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [20, -20])
		self.assertEqual(sum(row["tax_amount_after_discount_amount"] for row in rows), 0)

	def test_quotation_alternatives_do_not_contribute_to_legacy_rate_fallback(self):
		tax = tax_row(amount=20)
		doc = document([tax])
		doc.doctype = "Quotation"
		doc.items = [
			frappe._dict(net_amount=100, item_tax_rate={tax.account_head: 20}),
			frappe._dict(net_amount=100, item_tax_rate={tax.account_head: 10}, is_alternative=1),
		]
		self.assertEqual([row["rate"] for row in get_print_tax_rows(doc)], [20])


class TestNativePrintRendering(unittest.TestCase):
	def setUp(self):
		# Import the genuine native renderer without creating bench log files.
		with patch.object(frappe, "logger", return_value=logging.getLogger("test-native-print")):
			from frappe.utils import pdf

		fields = {
			"Sales Invoice": [
				SourceField(fieldname="taxes", fieldtype="Table", options="Sales Taxes and Charges")
			],
			"Sales Taxes and Charges": [
				SourceField(fieldname="description", fieldtype="Small Text", label="Steuer"),
				SourceField(
					fieldname="tax_amount_after_discount_amount", fieldtype="Currency", label="Steuerbetrag"
				),
			],
			"Purchase Order": [
				SourceField(fieldname="items", fieldtype="Table", options="Purchase Order Item"),
				SourceField(fieldname="taxes", fieldtype="Table", options="Purchase Taxes and Charges"),
			],
			"Purchase Order Item": [
				SourceField(fieldname="supplier_part_no", fieldtype="Data", label="Lieferantenartikelnummer")
			],
			"Purchase Taxes and Charges": [],
		}
		self.metadata = {
			doctype: SimpleNamespace(
				get_field={field.fieldname: field for field in definitions}.get,
				fields=definitions,
				istable=int(doctype not in {"Sales Invoice", "Purchase Order"}),
				is_submittable=0,
				_table_doctypes={
					field.fieldname: field.options for field in definitions if field.fieldtype == "Table"
				},
			)
			for doctype, definitions in fields.items()
		}
		self.addCleanup(patch.stopall)
		patch.object(frappe, "get_meta", side_effect=self.metadata.__getitem__).start()
		patch("frappe.model.base_document.get_controller", return_value=RenderDocument).start()
		self.doc = RenderDocument(
			{
				"doctype": "Sales Invoice",
				"name": "INVOICE-001",
				"currency": "EUR",
				"conversion_rate": 1,
				"taxes": [dict(tax_row())],
				"item_wise_tax_details": [dict(detail(tax_row(), 20, 20)), dict(detail(tax_row(), 10, 10))],
				"print_templates": {"taxes": "templates/print_formats/includes/taxes.html"},
				"select_print_heading": None,
				"print_heading": None,
				"sub_heading": None,
			}
		)
		self.doc.meta = self.metadata["Sales Invoice"]
		self.doc.flags.original_flag = "retained"
		self.print_format = frappe._dict(
			name="Ausgangsrechnung - KMU ERP Austria",
			custom_format=0,
			print_format_builder=1,
			format_data=json.dumps(
				[
					{"fieldtype": "Section Break", "label": "Umsatzsteuer"},
					{
						"fieldname": "taxes",
						"visible_columns": [
							{"fieldname": "description"},
							{"fieldname": "tax_amount_after_discount_amount"},
						],
					},
				]
			),
		)
		self.args = {
			"doc": self.doc,
			"meta": self.doc.meta,
			"layout": [],
			"no_letterhead": True,
			"print_settings": frappe._dict(),
		}

	def native_template(self):
		# Match native Frappe rendering of HTML fields using only bundled
		# templates and trusted test fixtures, never request input.
		environment = Environment(  # nosemgrep: bandit.B701
			loader=FileSystemLoader(frappe.get_app_path("frappe")), autoescape=False
		)
		environment.filters["len"] = len
		environment.globals.update(
			{
				"_": lambda value, **kwargs: value or "",
				"resolve_class": resolve_class,
				"get_visible_columns": get_visible_columns,
				"frappe": SimpleNamespace(get_meta=self.metadata.__getitem__),
			}
		)
		return environment.get_template("templates/print_formats/standard.html")

	def test_native_standard_template_prints_aggregated_child_rows_without_changing_source(self):
		template = self.native_template()
		source_taxes = self.doc.taxes
		original_values = deepcopy([row.__dict__ for row in source_taxes])
		html = pdf_body_html(template, self.args, print_format=self.print_format)
		for text in (
			"Umsatzsteuer Österreich (20%)",
			"Umsatzsteuer Österreich (10%)",
			"20.00 EUR",
			"10.00 EUR",
			'data-fieldname="taxes"',
		):
			self.assertIn(text, html)
		self.assertNotIn("(0%)", html)
		self.assertIs(self.doc.taxes, source_taxes)
		self.assertEqual([row.__dict__ for row in self.doc.taxes], original_values)
		self.assertIn("taxes", self.doc.print_templates)
		self.assertEqual(self.args["layout"], [])

	def test_native_number_is_labeled_once_above_dates_and_absent_from_header(self):
		self.doc.posting_date = "2026-10-09"
		print_format = frappe._dict(
			self.print_format,
			format_data=json.dumps(
				[
					{"fieldtype": "Section Break"},
					{"fieldtype": "Column Break"},
					{"fieldtype": "Column Break"},
					{"fieldname": "name", "fieldtype": "Data", "label": "Rechnungsnummer"},
					{"fieldname": "posting_date", "fieldtype": "Data", "label": "Rechnungsdatum"},
				]
			),
		)
		html = pdf_body_html(self.native_template(), self.args, print_format=print_format)
		self.assertEqual(html.count("INVOICE-001"), 1)
		self.assertIn("Rechnungsnummer: ", html)
		self.assertLess(html.index("Rechnungsnummer"), html.index("Rechnungsdatum"))
		header = html.split('class="print-heading"', 1)[1].split('class="row section-break"', 1)[0]
		self.assertNotIn("INVOICE-001", header)
		self.assertIsNone(self.doc.sub_heading)
		self.assertEqual(self.args["layout"], [])

	def test_all_formats_accept_system_name_after_builder_save_without_fieldtype(self):
		layout = [
			{"fieldtype": "Section Break"},
			{"fieldname": "name", "label": "Belegnummer", "print_hide": 0},
		]
		for name, doctype in PRINT_FORMAT_DOCTYPES.items():
			with self.subTest(name=name):
				self.doc.doctype = doctype
				print_format = frappe._dict(self.print_format, name=name, format_data=json.dumps(layout))
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, self.args, print_format=print_format)
				printed = render.call_args.args[1]
				self.assertIsNot(printed["doc"], self.doc)
				self.assertEqual(printed["doc"].sub_heading, "")
				self.assertEqual(printed["doc"].name, "INVOICE-001")
				self.assertEqual(printed["layout"][0][0]["columns"][0]["fields"][0].fieldtype, "Data")
				self.assertIs(printed["doc"].taxes, self.doc.taxes)
				self.assertIn("taxes", printed["doc"].print_templates)
				self.assertEqual(json.loads(print_format.format_data), layout)
				self.assertIsNone(self.doc.sub_heading)

	def test_renderer_failure_cannot_replace_voucher_rows_flags_or_templates(self):
		source_taxes, source_flags, source_templates = (
			self.doc.taxes,
			self.doc.flags,
			self.doc.print_templates,
		)

		def fail(template, args, **kwargs):
			self.assertIsNot(args["doc"], self.doc)
			self.assertIsNot(args["doc"].flags, source_flags)
			self.assertNotIn("taxes", args["doc"].print_templates)
			self.assertIs(args["doc"].taxes[0].parent_doc, args["doc"])
			args["doc"].flags.original_flag = "modified copy"
			raise RuntimeError("render failure")

		with (
			patch("frappe.utils.pdf.pdf_body_html", side_effect=fail),
			self.assertRaisesRegex(RuntimeError, "render failure"),
		):
			pdf_body_html(None, self.args, print_format=self.print_format)
		self.assertIs(self.doc.taxes, source_taxes)
		self.assertIs(self.doc.flags, source_flags)
		self.assertIs(self.doc.print_templates, source_templates)
		self.assertEqual(self.doc.flags.original_flag, "retained")
		self.assertEqual(len(self.doc.taxes), 1)

	def test_other_formats_custom_formats_and_wrong_doctypes_use_native_renderer_unchanged(self):
		for name, custom, doctype in (
			("Standard", 0, "Sales Invoice"),
			("Ausgangsrechnung - KMU ERP Austria", 1, "Sales Invoice"),
			("Angebot - KMU ERP Austria", 0, "Sales Invoice"),
		):
			with self.subTest(name=name, custom=custom, doctype=doctype):
				self.doc.doctype = doctype
				print_format = frappe._dict(self.print_format, name=name, custom_format=custom)
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					self.assertEqual(pdf_body_html(None, self.args, print_format=print_format), "native")
				self.assertIs(render.call_args.args[1], self.args)

	def test_zero_tax_category_rebuilds_layout_for_previously_empty_table(self):
		self.doc.set("taxes", [])
		self.doc.tax_category = "EU Dienstleistung Verkauf"
		with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
			pdf_body_html(None, self.args, print_format=self.print_format)
		printed = render.call_args.args[1]
		self.assertEqual(len(printed["doc"].taxes), 1)
		self.assertTrue(printed["layout"][0][0]["has_data"])
		self.assertEqual(self.doc.taxes, [])

	def test_actual_shipping_plus_regime_notice_are_created_only_on_the_render_copy(self):
		self.doc.set(
			"taxes", [dict(tax_row("SHIPPING", "Shipping - TEST", "Versandkosten", 12, charge_type="Actual"))]
		)
		original = self.doc.taxes
		for category in ("EU Dienstleistung Verkauf", "EU Waren Verkauf"):
			with self.subTest(category=category):
				self.doc.tax_category = category
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, self.args, print_format=self.print_format)
				printed = render.call_args.args[1]["doc"]
				self.assertEqual([row.tax_amount_after_discount_amount for row in printed.taxes], [12, 0])
				self.assertIs(self.doc.taxes, original)
				self.assertEqual(len(original), 1)
				self.assertEqual(original[0].tax_amount_after_discount_amount, 12)

	def test_preserved_legacy_html_beta_or_additional_tax_columns_bypass_preparation(self):
		for changes in (
			{"print_format_builder": 0},
			{"print_format_builder_beta": 1},
			{"format_data": json.dumps([{"fieldtype": "HTML", "options": "Legacy tax presentation"}])},
			{"format_data": json.dumps([{"fieldname": "description", "label": "{{ doc.name }}"}])},
			{
				"format_data": json.dumps(
					[
						{
							"fieldname": "taxes",
							"visible_columns": [
								{"fieldname": "description"},
								{"fieldname": "rate"},
								{"fieldname": "tax_amount_after_discount_amount"},
							],
						}
					]
				)
			},
		):
			with self.subTest(changes=changes):
				print_format = frappe._dict(self.print_format, **changes)
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, self.args, print_format=print_format)
				self.assertIs(render.call_args.args[1], self.args)

	def test_dropshipping_heading_uses_render_copy_and_keeps_an_explicit_selected_heading(self):
		self.doc.doctype = "Purchase Order"
		print_format = frappe._dict(self.print_format, name="Dropshipping - KMU ERP Austria")
		for selected in (None, "Besondere Bestellung"):
			with self.subTest(selected=selected):
				self.doc.select_print_heading = selected
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, self.args, print_format=print_format)
				printed = render.call_args.args[1]["doc"]
				self.assertEqual(printed.print_heading, None if selected else "Dropshipping")
				self.assertIsNone(self.doc.print_heading)

	def test_normal_purchase_order_keeps_its_heading_and_order_heading_uses_new_format_name(self):
		for name, doctype, heading in (
			("Bestellung - KMU ERP Austria", "Purchase Order", "Bestellung"),
			("Auftrag - KMU ERP Austria", "Sales Order", "Auftrag"),
		):
			with self.subTest(name=name):
				self.doc.doctype = doctype
				print_format = frappe._dict(self.print_format, name=name)
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, self.args, print_format=print_format)
				self.assertEqual(render.call_args.args[1]["doc"].print_heading, heading)
				self.assertIsNone(self.doc.print_heading)

	def test_supplier_numbers_use_selected_supplier_only_and_preserve_saved_order_values(self):
		doc = RenderDocument(
			{
				"doctype": "Purchase Order",
				"name": "ORDER-001",
				"supplier": "Selected Supplier",
				"items": [
					{"item_code": "ITEM-A", "supplier_part_no": "SAVED-101"},
					{"item_code": "ITEM-A", "supplier_part_no": ""},
					{"item_code": "ITEM-B", "supplier_part_no": None},
					{"item_code": "ITEM-C", "supplier_part_no": ""},
				],
			}
		)
		doc.meta = self.metadata["Purchase Order"]
		source_items = doc.items
		source_values = [dict(row.__dict__) for row in doc.items]
		layout = [
			{"fieldtype": "Section Break"},
			{"fieldname": "name", "fieldtype": "Data", "label": "Bestellnummer"},
			{"fieldname": "items", "visible_columns": [{"fieldname": "supplier_part_no"}]},
		]
		for name in ("Bestellung - KMU ERP Austria", "Dropshipping - KMU ERP Austria"):
			with self.subTest(name=name):
				print_format = frappe._dict(self.print_format, name=name, format_data=json.dumps(layout))
				with (
					patch(
						"frappe.get_all",
						return_value=[
							frappe._dict(parent="ITEM-A", supplier_part_no="VENDOR-201"),
							frappe._dict(parent="ITEM-A", supplier_part_no="LATER-202"),
							frappe._dict(parent="ITEM-B", supplier_part_no="VENDOR-203"),
						],
					) as get_all,
					patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render,
				):
					pdf_body_html(None, dict(self.args, doc=doc), print_format=print_format)
				self.assertEqual(get_all.call_args.args, ("Item Supplier",))
				self.assertEqual(
					get_all.call_args.kwargs["filters"],
					{
						"parenttype": "Item",
						"parentfield": "supplier_items",
						"supplier": "Selected Supplier",
						"parent": ["in", ["ITEM-A", "ITEM-B", "ITEM-C"]],
					},
				)
				printed = render.call_args.args[1]["doc"]
				self.assertEqual(
					[row.supplier_part_no for row in printed.items],
					["SAVED-101", "VENDOR-201", "VENDOR-203", None],
				)
				self.assertIs(doc.items, source_items)
				self.assertEqual([row.__dict__ for row in doc.items], source_values)
				for source, row in zip(doc.items, printed.items, strict=True):
					self.assertIsNot(row, source)
					self.assertIs(row.parent_doc, printed)
					self.assertIs(source.parent_doc, doc)
					self.assertIsNot(row.flags, source.flags)

	def test_missing_supplier_numbers_remain_blank_without_internal_code_fallback(self):
		doc = RenderDocument(
			{
				"doctype": "Purchase Order",
				"name": "ORDER-002",
				"supplier": "Selected Supplier",
				"items": [{"item_code": "INTERNAL-ONLY", "supplier_part_no": ""}],
			}
		)
		doc.meta = self.metadata["Purchase Order"]
		print_format = frappe._dict(
			self.print_format,
			name="Bestellung - KMU ERP Austria",
			format_data=json.dumps(
				[
					{"fieldtype": "Section Break"},
					{"fieldname": "name", "fieldtype": "Data", "label": "Bestellnummer"},
					{"fieldname": "items", "visible_columns": [{"fieldname": "supplier_part_no"}]},
				]
			),
		)
		with (
			patch("frappe.get_all", return_value=[]),
			patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render,
		):
			pdf_body_html(None, dict(self.args, doc=doc), print_format=print_format)
		self.assertIs(render.call_args.args[1]["doc"].items, doc.items)
		self.assertEqual(doc.items[0].supplier_part_no, "")
