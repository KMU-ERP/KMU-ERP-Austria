"""Validate the bundled sales layouts with Frappe's standard print renderer.

DocType fields are read from the installed ERPNext sources, so these tests also
run without a site. Only value formatting is replaced to avoid database-backed
currency and date defaults; layout, visibility and editable HTML use the native
Builder renderer.
"""

import json
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import frappe
from bs4 import BeautifulSoup
from frappe.model.base_document import BaseDocument
from frappe.utils.jinja_globals import resolve_class
from frappe.www.printview import get_visible_columns, make_layout
from jinja2 import Environment, FileSystemLoader

TARGET_DOCTYPES = {"Quotation", "Sales Invoice", "Sales Order"}


class SourceField(frappe._dict):
	def as_dict(self):
		return frappe._dict(self)


class RenderDocument(frappe._dict):
	# Retain Frappe's visibility rules, including print_hide_if_no_value.
	is_print_hide = BaseDocument.is_print_hide

	def set(self, fieldname, value):
		self[fieldname] = value

	def precision(self, *args):
		return 2

	def get_formatted(self, fieldname, *args, **kwargs):
		value = self.get(fieldname)
		if isinstance(value, float):
			return f"{value:.2f}"
		return "" if value is None else str(value)


class TestStandardPrintFormatBuilder(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		data_path = Path(__file__).resolve().parents[1] / "data" / "print_formats.json"
		cls.formats = [row for row in json.loads(data_path.read_text()) if row["doc_type"] in TARGET_DOCTYPES]
		cls.erpnext_path = Path(frappe.get_app_path("erpnext"))
		cls.metadata = {}
		# Match native Frappe rendering of HTML fields using only bundled
		# templates and trusted test fixtures, never request input.
		cls.environment = Environment(  # nosemgrep: bandit.B701
			loader=FileSystemLoader(frappe.get_app_path("frappe")), autoescape=False
		)
		cls.environment.filters["len"] = len
		cls.environment.globals.update(
			{
				"_": lambda value, **kwargs: value or "",
				"resolve_class": resolve_class,
				"get_visible_columns": get_visible_columns,
				"json": SimpleNamespace(loads=json.loads, dumps=json.dumps),
				"frappe": SimpleNamespace(
					get_meta=cls.get_meta,
					db=SimpleNamespace(get_value=cls.get_tax_template),
					format_value=lambda value, field, doc: (
						f"{float(value):.{field.get('precision', 2)}f} {doc.currency}"
					),
					render_template=lambda template, context: cls.environment.from_string(template).render(
						context
					),
					utils=SimpleNamespace(
						flt=partial(frappe.utils.flt, rounding_method="Commercial Rounding"),
						cstr=frappe.utils.cstr,
						cint=frappe.utils.cint,
						fmt_money=lambda value, **kwargs: f"{value:.2f} {kwargs['currency']}",
					),
				),
			}
		)

	@classmethod
	def get_tax_template(cls, doctype, name, fieldname):
		if (doctype, name, fieldname) != ("Print Format Field Template", "KMU Steuerübersicht", "template"):
			raise AssertionError((doctype, name, fieldname))
		return Path(
			frappe.get_app_path("kmu_erp_austria", "templates", "print_formats", "kmu_tax_summary.html")
		).read_text()

	@classmethod
	def get_meta(cls, doctype):
		if doctype not in cls.metadata:
			name = frappe.scrub(doctype)
			paths = list(cls.erpnext_path.glob(f"*/doctype/{name}/{name}.json"))
			if len(paths) != 1:
				raise AssertionError(f"Expected one ERPNext source definition for {doctype}: {paths}")
			definition = json.loads(paths[0].read_text())
			fields = {row["fieldname"]: SourceField(row, parent=doctype) for row in definition["fields"]}
			fields["name"] = SourceField(fieldname="name", fieldtype="Data", label="ID", parent=doctype)
			cls.metadata[doctype] = SimpleNamespace(
				get_field=fields.get,
				fields=list(fields.values()),
				istable=definition.get("istable", 0),
				is_submittable=definition.get("is_submittable", 0),
			)
		return cls.metadata[doctype]

	def make_document(self, doctype):
		meta = self.get_meta(doctype)
		doc = RenderDocument(
			doctype=doctype,
			name="TEST-2026-001",
			meta=meta,
			currency="EUR",
			conversion_rate=1,
			flags=frappe._dict(),
			docstatus=1,
			print_heading=None,
			sub_heading="",
			select_print_heading=None,
			customer_name="Beispielkunde GmbH",
			address_display="Musterstraße 12<br>1010 Wien",
			tax_id="ATU12345678",
			transaction_date="2026-10-09",
			posting_date="2026-10-09",
			valid_till="2026-10-31",
			due_date="2026-10-23",
			delivery_date="2026-10-16",
			total=150.25,
			net_total=150.25,
			total_taxes_and_charges=27.55,
			grand_total=177.80,
			rounding_adjustment=0.20,
			rounded_total=178.00,
			other_charges_calculation='<table class="tax-break-up"><tr><td>Native Steueraufteilung</td></tr></table>',
			terms="<p>Lieferbedingungen und Zahlungsbedingungen aus dem Beleg.</p>",
		)
		for fieldname, values in {
			"items": {
				"item_code": "ART-001",
				"item_name": "Beratungsleistung",
				"description": "Projektberatung mit klarer Leistungsbeschreibung",
				"qty": 2,
				"uom": "Stunde",
				"rate": 75.125,
				"amount": 150.25,
			},
			"taxes": {
				"name": "SALES-TAX-ROW",
				"description": "Umsatzsteuer Österreich",
				"account_head": "3500 - INTERNAL",
				"charge_type": "On Net Total",
				"rate": 20,
				"tax_amount": 30.42,
				"tax_amount_after_discount_amount": 27.55,
			},
			"payment_schedule": {
				"description": "Zahlbar innerhalb von 14 Tagen",
				"due_date": "2026-10-23",
				"payment_amount": 177.80,
			},
		}.items():
			doc[fieldname] = [
				RenderDocument(values, idx=1, meta=self.get_meta(meta.get_field(fieldname).options))
			]
		return doc

	def render(self, spec, doc):
		doc.print_section_headings = spec.get("show_section_headings")
		doc.print_line_breaks = spec.get("line_breaks")
		doc.align_labels_right = spec.get("align_labels_right")
		doc.absolute_value = spec.get("absolute_value")
		layout = make_layout(doc, doc.meta, json.loads(spec["format_data"]))
		return self.environment.get_template("templates/print_formats/standard.html").render(
			doc=doc,
			layout=layout,
			meta=doc.meta,
			print_settings=frappe._dict(),
			no_letterhead=True,
		)

	def test_all_requested_formats_link_one_central_tax_template_from_native_builder(self):
		self.assertEqual({spec["doc_type"] for spec in self.formats}, TARGET_DOCTYPES)
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				self.assertEqual(spec["custom_format"], 0)
				self.assertEqual(spec["print_format_builder"], 1)
				self.assertEqual(spec["standard"], "No")
				self.assertFalse(spec.get("html"))
				self.assertFalse(spec.get("raw_printing"))
				self.assertFalse(spec.get("print_format_builder_beta"))
				layout = json.loads(spec["format_data"])
				html_fields = [row for row in layout if row.get("fieldtype") in {"HTML", "Custom HTML"}]
				self.assertEqual(len(html_fields), 1)
				self.assertIn("KMU_TAX_SUMMARY_LINK_V1", html_fields[0]["options"])
				self.assertIn("Print Format Field Template", html_fields[0]["options"])
				self.assertIn("KMU Steuerübersicht", html_fields[0]["options"])
				self.assertLess(len(html_fields[0]["options"]), 350)
				self.assertFalse(any(row.get("fieldname") == "taxes" for row in layout))
				for fieldname in ("total_taxes_and_charges", "other_charges_calculation"):
					self.assertFalse(any(row.get("fieldname") == fieldname for row in layout))
				meta = self.get_meta(spec["doc_type"])
				for row in layout:
					if row in html_fields:
						continue
					if row.get("fieldtype") in {"Section Break", "Column Break"}:
						self.assertFalse(row.get("options"))
						continue
					field = meta.get_field(row.get("fieldname"))
					self.assertIsNotNone(field, row)
					self.assertNotIn(field.fieldtype, {"HTML", "Custom HTML"})
					if "fieldtype" in row:
						self.assertEqual(row["fieldtype"], field.fieldtype)
					if "options" in row:
						self.assertEqual(row["options"], field.options)
					for column in row.get("visible_columns", []):
						child_field = self.get_meta(field.options).get_field(column.get("fieldname"))
						self.assertIsNotNone(child_field, column)
						if "fieldtype" in column:
							self.assertEqual(column["fieldtype"], child_field.fieldtype)
						if "options" in column:
							self.assertEqual(column["options"], child_field.options)
				items = next(row for row in layout if row.get("fieldname") == "items")
				self.assertFalse(any(col["fieldname"] == "item_tax_rate" for col in items["visible_columns"]))

	def test_native_document_number_is_labeled_above_date_in_right_metadata_column(self):
		labels = {
			"Quotation": "Angebotsnummer",
			"Sales Invoice": "Rechnungsnummer",
			"Sales Order": "Auftragsnummer",
		}
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				layout = json.loads(spec["format_data"])
				index = next(i for i, row in enumerate(layout) if row.get("fieldname") == "name")
				self.assertEqual(layout[index]["fieldtype"], "Data")
				self.assertEqual(layout[index]["label"], labels[spec["doc_type"]])
				self.assertEqual(layout[index - 1]["fieldtype"], "Column Break")
				date_field = "posting_date" if spec["doc_type"] == "Sales Invoice" else "transaction_date"
				self.assertEqual(layout[index + 1]["fieldname"], date_field)
				html = self.render(spec, self.make_document(spec["doc_type"]))
				self.assertIn('data-fieldname="name" data-fieldtype="Data"', html)
				self.assertIn(f"<label>{labels[spec['doc_type']]}: </label>", html)
				self.assertEqual(html.count("TEST-2026-001"), 1)

	def test_standard_renderer_prints_addresses_items_totals_and_native_payment_terms(self):
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				html = self.render(spec, self.make_document(spec["doc_type"]))
				for text in (
					'class="print-heading"',
					"TEST-2026-001",
					"Beispielkunde GmbH",
					"Musterstraße 12<br>1010 Wien",
					"Projektberatung mit klarer Leistungsbeschreibung",
					"150.25",
					"177.80",
					"Zahlbar innerhalb von 14 Tagen",
					"2026-10-23",
					"Lieferbedingungen und Zahlungsbedingungen aus dem Beleg.",
				):
					self.assertIn(text, html)
				for fieldname in (
					"customer_name",
					"address_display",
					"items",
					"taxes",
					"grand_total",
					"payment_schedule",
					"terms",
				):
					self.assertIn(f'data-fieldname="{fieldname}"', html)
				self.assertNotIn("3500 - INTERNAL", BeautifulSoup(html, "html.parser").get_text())
				self.assertNotIn("30.42", html)
				self.assertEqual(html.count("TEST-2026-001"), 1)

	def test_populated_rounding_fields_are_omitted_and_compact_tax_summary_is_visible(self):
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				html = self.render(spec, self.make_document(spec["doc_type"]))
				for fieldname in ("rounded_total", "rounding_adjustment"):
					self.assertNotIn(f'data-fieldname="{fieldname}"', html)
				for text in ("178.00", "0.20"):
					self.assertNotIn(text, html)
				self.assertIn("kmu-tax-summary", html)
				self.assertIn("Umsatzsteuer Österreich", html)
				self.assertNotIn("Native Steueraufteilung", html)
				self.assertNotIn('class="tax-break-up"', html)

	def test_document_discount_remains_visible_with_the_linked_tax_summary(self):
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				doc = self.make_document(spec["doc_type"])
				doc.discount_amount = 15.25
				html = self.render(spec, doc)
				self.assertIn("Belegrabatt", html)
				self.assertIn('data-fieldname="discount_amount"', html)
				self.assertIn("15.25", html)
				doc.discount_amount = 0
				self.assertNotIn('data-fieldname="discount_amount"', self.render(spec, doc))

	def test_linked_summary_keeps_discounted_taxes_and_native_payment_schedule(self):
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				doc = self.make_document(spec["doc_type"])
				layout = {row.get("fieldname"): row for row in json.loads(spec["format_data"])}
				field = SourceField(doc.meta.get_field("payment_schedule"), **layout["payment_schedule"])
				columns = get_visible_columns(doc.payment_schedule, self.get_meta(field.options), field)
				self.assertEqual(
					[column.fieldname for column in columns], ["description", "due_date", "payment_amount"]
				)
				original_taxes = [dict(row) for row in doc.taxes]
				html = self.render(spec, doc)
				soup = BeautifulSoup(html, "html.parser")
				summary = soup.select_one(".kmu-tax-summary")
				self.assertIsNotNone(summary)
				self.assertIn("27.55", summary.get_text())
				self.assertNotIn("30.42", html)
				self.assertEqual([dict(row) for row in doc.taxes], original_taxes)
				self.assertNotIn("Native Steueraufteilung", html)

	def test_empty_native_optional_fields_do_not_leave_payment_tax_or_terms_content(self):
		for spec in self.formats:
			with self.subTest(doctype=spec["doc_type"]):
				doc = self.make_document(spec["doc_type"])
				doc.update(
					payment_schedule=[],
					taxes=[],
					total_taxes_and_charges=0,
					other_charges_calculation="",
					terms="",
					rounded_total=0,
					rounding_adjustment=0,
				)
				html = self.render(spec, doc)
				for fieldname in (
					"payment_schedule",
					"taxes",
					"other_charges_calculation",
					"terms",
					"rounded_total",
					"rounding_adjustment",
				):
					self.assertNotIn(f'data-fieldname="{fieldname}"', html)
				self.assertIn('data-fieldname="items"', html)
				self.assertIn('data-fieldname="grand_total"', html)
