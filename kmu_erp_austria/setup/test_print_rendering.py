"""Verify native metadata preparation stays on a disposable print copy."""

import json
import logging
import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.model import child_table_fields, data_fieldtypes, default_fields
from frappe.model.base_document import BaseDocument
from frappe.utils.jinja_globals import resolve_class
from frappe.www.printview import get_visible_columns
from jinja2 import Environment, FileSystemLoader

from kmu_erp_austria.setup.print_formats import TAX_SUMMARY_LINK
from kmu_erp_austria.setup.print_rendering import (
	PRINT_FORMAT_DOCTYPES,
	pdf_body_html,
)


def rendering_globals():
	return {
		"_": lambda value, **kwargs: value or "",
		"frappe": SimpleNamespace(),
	}


NATIVE_QUOTATION_HEADING = (
	'<div class="print-heading">\t\t\t\t<h2><div>Angebot</div><br>'
	'<small class="sub-heading">{{ _(doc.name) }}</small>\t\t\t\t</h2></div>'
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


class SourceField(frappe._dict):
	def as_dict(self):
		return frappe._dict(self)


class RenderMeta(SimpleNamespace):
	def get_valid_columns(self):
		columns = list(default_fields) + [
			field.fieldname for field in self.fields if field.fieldtype in data_fieldtypes
		]
		if self.istable:
			columns.extend(child_table_fields)
		return columns


class RenderDocument(BaseDocument):
	"""Keep Frappe's actual child-table construction and visibility methods."""

	def __init__(self, values):
		self._table_fieldnames = {
			"Quotation": {"taxes": "Sales Taxes and Charges"},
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


class TestNativePrintRendering(unittest.TestCase):
	def setUp(self):
		# Import the genuine native renderer without creating bench log files.
		with patch.object(frappe, "logger", return_value=logging.getLogger("test-native-print")):
			from frappe.utils import pdf

		fields = {
			"Quotation": [
				SourceField(fieldname="taxes", fieldtype="Table", options="Sales Taxes and Charges"),
				SourceField(
					fieldname="total_taxes_and_charges", fieldtype="Currency", label="Steuern und Abgaben"
				),
			],
			"Sales Invoice": [
				SourceField(fieldname="taxes", fieldtype="Table", options="Sales Taxes and Charges"),
				SourceField(
					fieldname="total_taxes_and_charges", fieldtype="Currency", label="Steuern und Abgaben"
				),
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
			doctype: RenderMeta(
				get_field={field.fieldname: field for field in definitions}.get,
				fields=definitions,
				istable=int(doctype not in {"Quotation", "Sales Invoice", "Purchase Order"}),
				is_submittable=0,
				_table_doctypes={
					field.fieldname: field.options for field in definitions if field.fieldtype == "Table"
				},
			)
			for doctype, definitions in fields.items()
		}
		# Keep fixture columns independent of documents loaded by earlier tests.
		# Frappe Local stores attributes in a ContextVar, so patch.object cannot
		# reliably restore them through normal instance-attribute introspection.
		original_columns = getattr(frappe.local, "valid_columns", {})
		self.addCleanup(setattr, frappe.local, "valid_columns", original_columns)
		frappe.local.valid_columns = {}
		self.enterContext(patch.object(frappe, "get_meta", side_effect=self.metadata.__getitem__))
		# BaseDocument may be an alias; patch the implementation's globals.
		self.enterContext(patch(f"{BaseDocument.__module__}.get_controller", return_value=RenderDocument))
		self.doc = RenderDocument(
			{
				"doctype": "Sales Invoice",
				"name": "INVOICE-001",
				"currency": "EUR",
				"conversion_rate": 1,
				"taxes": [dict(tax_row())],
				"total_taxes_and_charges": 30,
				"child_print_templates": {"items": {"qty": "native_qty.html"}},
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
					{"fieldname": "name", "fieldtype": "Data", "label": "Belegnummer"},
					{"fieldname": "total_taxes_and_charges", "label": "Steuern und Abgaben"},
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
		values = rendering_globals()
		values["frappe"].get_meta = self.metadata.__getitem__
		values["frappe"].render_template = lambda source, args: environment.from_string(source).render(args)
		environment.globals.update(values)
		environment.globals.update(
			{
				"_": lambda value, **kwargs: value or "",
				"resolve_class": resolve_class,
				"get_visible_columns": get_visible_columns,
			}
		)
		return environment.get_template("templates/print_formats/standard.html")

	def test_standard_tax_total_uses_saved_native_amount_without_changing_source(self):
		source_taxes = self.doc.taxes
		original_values = deepcopy([row.__dict__ for row in source_taxes])
		html = pdf_body_html(self.native_template(), self.args, print_format=self.print_format)
		self.assertIn("Steuern und Abgaben", html)
		self.assertIn("30.00 EUR", html)
		self.assertIn('data-fieldname="total_taxes_and_charges"', html)
		self.assertNotIn("kmu-tax-summary", html)
		self.assertIs(self.doc.taxes, source_taxes)
		self.assertEqual([row.__dict__ for row in self.doc.taxes], original_values)
		self.assertEqual(self.args["layout"], [])

	def test_linked_tax_template_keeps_metadata_preparation_on_a_disposable_copy(self):
		layout = [
			{"fieldtype": "Section Break"},
			{"fieldname": "name", "fieldtype": "Data", "label": "Rechnungsnummer"},
			{
				"fieldname": "_custom_html",
				"fieldtype": "HTML",
				"label": "Steuerübersicht",
				"options": TAX_SUMMARY_LINK,
			},
		]
		print_format = frappe._dict(self.print_format, format_data=json.dumps(layout))
		with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
			pdf_body_html(None, self.args, print_format=print_format)
		printed = render.call_args.args[1]
		self.assertIsNot(printed["doc"], self.doc)
		self.assertEqual(printed["doc"].sub_heading, "")
		self.assertIs(printed["doc"].taxes, self.doc.taxes)
		fields = printed["layout"][0][0]["columns"][0]["fields"]
		self.assertEqual([field.fieldtype for field in fields], ["Data", "HTML"])
		self.assertEqual(fields[1].options, TAX_SUMMARY_LINK)
		self.assertEqual(json.loads(print_format.format_data), layout)
		self.assertIsNone(self.doc.sub_heading)
		self.assertEqual(self.args["layout"], [])

	def test_edited_link_or_marker_alone_does_not_enable_custom_html_preparation(self):
		for source in (
			"<!-- KMU_TAX_SUMMARY_LINK_V1 --> Custom HTML",
			TAX_SUMMARY_LINK.replace("KMU Steuerübersicht", "Anderes Template"),
			TAX_SUMMARY_LINK + "{{ doc.name }}",
		):
			with self.subTest(source=source):
				layout = [
					{"fieldname": "name", "fieldtype": "Data", "label": "Rechnungsnummer"},
					{"fieldname": "_custom_html", "fieldtype": "HTML", "options": source},
				]
				print_format = frappe._dict(self.print_format, format_data=json.dumps(layout))
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, self.args, print_format=print_format)
				self.assertIs(render.call_args.args[1], self.args)

	def test_saved_builder_heading_preserves_header_and_standard_tax_total(self):
		self.doc.doctype = "Quotation"
		self.doc.name = "QUOTATION-001"
		self.doc.meta = self.metadata["Quotation"]
		self.doc.total_taxes_and_charges = 47.9
		layout = [
			{
				"fieldname": "print_heading_template",
				"fieldtype": "Custom HTML",
				"options": NATIVE_QUOTATION_HEADING,
			},
			*json.loads(self.print_format.format_data),
		]
		print_format = frappe._dict(
			self.print_format, name="Angebot - KMU ERP Austria", format_data=json.dumps(layout)
		)
		args = dict(self.args, meta=self.doc.meta, print_heading_template=NATIVE_QUOTATION_HEADING)
		with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
			pdf_body_html(None, args, print_format=print_format)
		printed = render.call_args.args[1]
		self.assertIs(printed["print_heading_template"], args["print_heading_template"])
		self.assertNotIn("print_heading_template", str(printed["layout"]))
		html = pdf_body_html(self.native_template(), args, print_format=print_format)
		self.assertIn("47.90 EUR", html)
		self.assertIn("<div>Angebot</div>", html)
		self.assertIn("QUOTATION-001", html)
		self.assertEqual(html.count('class="print-heading"'), 1)
		self.assertEqual(json.loads(print_format.format_data), layout)
		self.assertEqual(args["layout"], [])

	def test_builder_heading_does_not_enable_body_html_jinja_or_individually_edited_headers(self):
		heading_field = {
			"fieldname": "print_heading_template",
			"fieldtype": "Custom HTML",
			"options": NATIVE_QUOTATION_HEADING,
		}
		body = json.loads(self.print_format.format_data)
		for layout in (
			[heading_field, *body, {"fieldtype": "HTML", "options": "Custom tax display"}],
			[heading_field, *body, {"fieldtype": "Custom HTML", "options": "Custom tax display"}],
			[heading_field, *body, {"fieldname": "name", "label": "{{ doc.name }}"}],
			[heading_field, *body, {"fieldname": "name", "label": "{% if doc.name %}Name{% endif %}"}],
			[{**heading_field, "options": "<h2>Individuelle Überschrift</h2>"}, *body],
		):
			with self.subTest(layout=layout):
				print_format = frappe._dict(self.print_format, format_data=json.dumps(layout))
				args = dict(self.args, print_heading_template=layout[0]["options"])
				with patch("frappe.utils.pdf.pdf_body_html", return_value="native") as render:
					pdf_body_html(None, args, print_format=print_format)
				self.assertIs(render.call_args.args[1], args)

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
			self.assertIn("taxes", args["doc"].print_templates)
			self.assertIs(args["doc"].taxes, source_taxes)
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

	def test_preserved_legacy_html_beta_or_unrecognized_layout_bypasses_preparation(self):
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
