"""Exercise logistics layouts with ERPNext metadata and Frappe's native renderer."""

import json
import unittest
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import frappe
from bs4 import BeautifulSoup
from erpnext.controllers.print_settings import set_print_templates_for_item_table
from frappe.model.base_document import BaseDocument
from frappe.utils.jinja_globals import resolve_class
from frappe.www.printview import get_visible_columns, make_layout
from jinja2 import Environment, FileSystemLoader

FORMAT_DOCTYPES = {
	"Lieferschein - KMU ERP Austria": "Delivery Note",
	"Pickliste - KMU ERP Austria": "Pick List",
	"Dropshipping - KMU ERP Austria": "Purchase Order",
	"Bestellung - KMU ERP Austria": "Purchase Order",
}


class SourceField(frappe._dict):
	def as_dict(self):
		return frappe._dict(self)


class RenderDocument(frappe._dict):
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


class TestLogisticsPrintFormats(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		data_path = Path(__file__).resolve().parents[1] / "data" / "print_formats.json"
		cls.formats = {
			row["name"]: row for row in json.loads(data_path.read_text()) if row["name"] in FORMAT_DOCTYPES
		}
		cls.erpnext_path = Path(frappe.get_app_path("erpnext"))
		cls.metadata = {}
		# Match native Frappe rendering of HTML fields using only bundled
		# templates and trusted test fixtures, never request input.
		cls.environment = Environment(  # nosemgrep: bandit.B701
			loader=FileSystemLoader([frappe.get_app_path("frappe"), frappe.get_app_path("erpnext")]),
			autoescape=False,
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
			cls.metadata[doctype] = SimpleNamespace(
				get_field=fields.get,
				fields=list(fields.values()),
				istable=definition.get("istable", 0),
				is_submittable=definition.get("is_submittable", 0),
			)
		return cls.metadata[doctype]

	def spec(self, doctype):
		name = next(name for name, value in FORMAT_DOCTYPES.items() if value == doctype)
		return self.formats[name]

	def make_document(self, doctype):
		meta = self.get_meta(doctype)
		doc = RenderDocument(
			doctype=doctype,
			name="LOGISTIK-2026-001",
			meta=meta,
			currency="EUR",
			conversion_rate=1,
			docstatus=1,
			print_heading=None,
			sub_heading="",
			select_print_heading=None,
			company="Beispielfirma GmbH",
			customer_name="Endkunde Wien GmbH",
			address_display="Kundenadresse 10<br>1010 Wien",
			shipping_address="Lieferadresse 20<br>1020 Wien",
			contact_display="Lieferkontakt Maria",
			posting_date="2026-10-09",
			transaction_date="2026-10-09",
			po_no="KUNDENBESTELLUNG-001",
			po_date="2026-10-02",
			terms="<p>Allgemeine Lieferbedingungen aus dem Beleg.</p>",
			incoterm="DAP",
			named_place="Wien",
		)
		if doctype == "Pick List":
			doc.update(
				parent_warehouse="Hauptlager",
				purpose="Delivery",
				work_order="FERTIGUNG-001",
				material_request="MATERIAL-001",
			)
			doc.locations = [
				RenderDocument(
					idx=1,
					meta=self.get_meta("Pick List Item"),
					item_code="ART-001",
					item_name="Artikel für die Kommissionierung",
					warehouse="Hauptlager - Regal A",
					qty=2,
					uom="Karton",
					stock_qty=24,
					stock_uom="Stück",
					picked_qty=12,
					sales_order="AUFTRAG-001",
					batch_no="CHARGE-001",
					serial_no="SERIE-001",
				)
			]
			return doc

		doc.items = [
			RenderDocument(
				idx=1,
				meta=self.get_meta(meta.get_field("items").options),
				item_code="ART-001",
				supplier_part_no="LIEF-4711",
				item_name="Artikel für die Lieferung",
				description="Beschreibung der gelieferten Ware",
				qty=2,
				uom="Stück",
				against_sales_order="AUFTRAG-001",
				sales_order="AUFTRAG-001",
				batch_no="CHARGE-001",
				serial_no="SERIE-001",
				schedule_date="2026-10-16",
				net_rate=99.50,
				net_amount=199.00,
				rate=1234.56,
				amount=2469.12,
			)
		]
		doc.update(
			net_total=199.00,
			total_taxes_and_charges=39.80,
			taxes=[
				RenderDocument(
					idx=1,
					meta=self.get_meta(meta.get_field("taxes").options),
					name="PURCHASE-TAX-ROW",
					description="Umsatzsteuer Österreich (20%)",
					account_head="2500 - INTERNAL",
					charge_type="On Net Total",
					rate=20,
					tax_amount=39.80,
					tax_amount_after_discount_amount=39.80,
				)
			],
			grand_total=238.80,
			rounded_total=239.00,
			other_charges_calculation='<div class="tax-break-up">Native Steueraufteilung</div>',
		)
		if doctype == "Delivery Note":
			doc.update(
				instructions="Ware trocken lagern.",
				transporter_name="Beispielspedition",
				lr_no="SENDUNG-001",
			)
		else:
			doc.update(
				supplier_name="Lieferant Salzburg GmbH",
				address_display="Lieferantenstraße 30<br>5020 Salzburg",
				shipping_address_display="Endkundenstraße 40<br>1030 Wien",
				billing_address_display="Firmenrechnungsadresse 50<br>1040 Wien",
				schedule_date="2026-10-16",
				order_confirmation_no="BESTAETIGUNG-001",
				order_confirmation_date="2026-10-10",
				customer_contact_display="Endkundenkontakt Petra",
				customer_contact_mobile="+43 660 1234567",
				payment_schedule=[
					RenderDocument(
						idx=1,
						meta=self.get_meta("Payment Schedule"),
						description="Zahlbar innerhalb von 14 Tagen",
						due_date="2026-10-23",
						payment_amount=238.80,
					)
				],
			)
		return doc

	def render(self, spec, doc):
		doc.print_section_headings = spec.get("show_section_headings")
		doc.print_line_breaks = spec.get("line_breaks")
		doc.align_labels_right = spec.get("align_labels_right")
		doc.absolute_value = spec.get("absolute_value")
		settings = frappe._dict(compact_item_print=0, print_uom_after_quantity=1)
		if doc.doctype in {"Delivery Note", "Purchase Order"}:
			doc.flags = frappe._dict()
			# AccountsController uses this native helper before printing. Its qty
			# template supplies the unit inside the quantity cell.
			set_print_templates_for_item_table(doc, settings)
		layout = make_layout(doc, doc.meta, json.loads(spec["format_data"]))
		return self.environment.get_template("templates/print_formats/standard.html").render(
			doc=doc,
			layout=layout,
			meta=doc.meta,
			print_settings=settings,
			no_letterhead=True,
		)

	def test_only_priced_logistics_formats_link_the_central_tax_summary(self):
		self.assertEqual(set(self.formats), set(FORMAT_DOCTYPES))
		for name, spec in self.formats.items():
			with self.subTest(name=name):
				self.assertEqual(spec["doc_type"], FORMAT_DOCTYPES[name])
				self.assertEqual(spec["custom_format"], 0)
				self.assertEqual(spec["print_format_builder"], 1)
				self.assertEqual(spec["standard"], "No")
				self.assertFalse(spec.get("html"))
				self.assertFalse(spec.get("raw_printing"))
				self.assertFalse(spec.get("print_format_builder_beta"))
				layout = json.loads(spec["format_data"])
				html_fields = [row for row in layout if row.get("fieldtype") in {"HTML", "Custom HTML"}]
				self.assertEqual(len(html_fields), int(spec["doc_type"] == "Purchase Order"))
				for row in html_fields:
					self.assertIn("KMU_TAX_SUMMARY_LINK_V1", row["options"])
					self.assertIn("Print Format Field Template", row["options"])
					self.assertIn("KMU Steuerübersicht", row["options"])
					self.assertLess(len(row["options"]), 350)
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
					if row.get("fieldname") == "name":
						self.assertEqual(row.get("fieldtype"), "Data")
						continue
					field = meta.get_field(row.get("fieldname"))
					self.assertIsNotNone(field, row)
					self.assertNotIn(field.fieldtype, {"HTML", "Custom HTML", "Button"})
					if "fieldtype" in row:
						self.assertEqual(row["fieldtype"], field.fieldtype)
					for column in row.get("visible_columns", []):
						self.assertNotEqual(column["fieldname"], "item_tax_rate")
						child_field = self.get_meta(field.options).get_field(column.get("fieldname"))
						self.assertIsNotNone(child_field, column)
						self.assertNotIn(child_field.fieldtype, {"HTML", "Custom HTML", "Button"})
						if "fieldtype" in column:
							self.assertEqual(column["fieldtype"], child_field.fieldtype)

	def test_delivery_note_prints_shipping_references_and_traceability_without_prices(self):
		spec = self.spec("Delivery Note")
		html = self.render(spec, self.make_document("Delivery Note"))
		self.assertIn("2 Stück", " ".join(frappe.utils.strip_html(html).split()))
		item_field = next(row for row in json.loads(spec["format_data"]) if row.get("fieldname") == "items")
		self.assertNotIn("uom", [column["fieldname"] for column in item_field["visible_columns"]])
		for value in (
			"LOGISTIK-2026-001",
			"Endkunde Wien GmbH",
			"Lieferadresse 20<br>1020 Wien",
			"2026-10-09",
			"KUNDENBESTELLUNG-001",
			"SENDUNG-001",
			"Beschreibung der gelieferten Ware",
			"AUFTRAG-001",
			"CHARGE-001",
			"SERIE-001",
			"Ware trocken lagern.",
		):
			self.assertIn(value, html)
		for value in ("1234.56", "2469.12", "199.00", "238.80", "239.00", "Native Steueraufteilung"):
			self.assertNotIn(value, html)
		for fieldname in ("net_total", "grand_total", "taxes", "rounded_total", "other_charges_calculation"):
			self.assertNotIn(f'data-fieldname="{fieldname}"', html)

	def test_pick_list_uses_consistent_stock_units_for_required_and_picked_quantities(self):
		spec = self.spec("Pick List")
		doc = self.make_document("Pick List")
		layout = {row.get("fieldname"): row for row in json.loads(spec["format_data"])}
		field = SourceField(doc.meta.get_field("locations"), **layout["locations"])
		columns = get_visible_columns(doc.locations, self.get_meta(field.options), field)
		column_names = {column.fieldname for column in columns}
		self.assertTrue({"stock_qty", "stock_uom", "picked_qty", "warehouse", "sales_order"} <= column_names)
		self.assertNotIn("qty", column_names)
		self.assertNotIn("uom", column_names)
		html = self.render(spec, doc)
		for value in ("Hauptlager - Regal A", "Stück", "24", "12", "AUFTRAG-001", "CHARGE-001", "SERIE-001"):
			self.assertIn(value, html)
		self.assertNotIn("Karton", html)
		doc.locations[0].picked_qty = 0
		columns = get_visible_columns(doc.locations, self.get_meta(field.options), field)
		self.assertIn("picked_qty", [column.fieldname for column in columns])
		self.assertIn("Gepickt", self.render(spec, doc))

	def test_dropshipping_distinguishes_supplier_customer_shipping_and_company_billing_addresses(self):
		spec = self.spec("Purchase Order")
		doc = self.make_document("Purchase Order")
		html = self.render(spec, doc)
		self.assertIn("2 Stück", " ".join(frappe.utils.strip_html(html).split()))
		item_field = next(row for row in json.loads(spec["format_data"]) if row.get("fieldname") == "items")
		self.assertEqual(
			[column["fieldname"] for column in item_field["visible_columns"]],
			["supplier_part_no", "item_name", "description", "qty", "net_rate", "net_amount", "sales_order"],
		)
		for value in (
			"Lieferant Salzburg GmbH",
			"Lieferantenstraße 30<br>5020 Salzburg",
			"Endkunde Wien GmbH",
			"Endkundenstraße 40<br>1030 Wien",
			"Firmenrechnungsadresse 50<br>1040 Wien",
			"Endkundenkontakt Petra",
			"2026-10-16",
			"BESTAETIGUNG-001",
			"AUFTRAG-001",
			"99.50",
			"199.00",
			"39.80",
			"238.80",
			"Zahlbar innerhalb von 14 Tagen",
		):
			self.assertIn(value, html)
		for fieldname in (
			"address_display",
			"shipping_address_display",
			"billing_address_display",
			"grand_total",
		):
			self.assertIn(f'data-fieldname="{fieldname}"', html)
		self.assertNotIn("Lieferadresse 20", html)
		self.assertNotIn("1234.56", html)
		self.assertNotIn("2469.12", html)
		self.assertNotIn("239.00", html)
		self.assertNotIn("Native Steueraufteilung", html)
		self.assertIn("kmu-tax-summary", html)
		self.assertIn("LIEF-4711", html)
		self.assertNotIn("ART-001", html)
		soup = BeautifulSoup(html, "html.parser")
		shipping = soup.select_one('[data-fieldname="shipping_address_display"]')
		billing = soup.select_one('[data-fieldname="billing_address_display"]')
		self.assertIs(
			shipping.find_parent(class_="section-break"), billing.find_parent(class_="section-break")
		)
		self.assertIsNot(shipping.parent, billing.parent)

	def test_normal_purchase_order_prints_supplier_article_numbers_and_company_addresses(self):
		spec = self.formats["Bestellung - KMU ERP Austria"]
		doc = self.make_document("Purchase Order")
		doc.shipping_address_display = "Firmenlieferadresse 60<br>1050 Wien"
		html = self.render(spec, doc)
		for value in (
			"LIEF-4711",
			"Firmenlieferadresse 60",
			"Firmenrechnungsadresse 50",
			"99.50",
			"199.00",
			"238.80",
		):
			self.assertIn(value, html)
		for value in ("ART-001", "Endkunde Wien GmbH", "Direktlieferung an den Kunden", "AUFTRAG-001"):
			self.assertNotIn(value, html)
		self.assertEqual(html.count("LOGISTIK-2026-001"), 1)
		self.assertIn("Bestellnummer", html)

	def test_purchase_order_linked_tax_summary_keeps_saved_amount_without_mutating_taxes(self):
		for name, spec in self.formats.items():
			if spec["doc_type"] != "Purchase Order":
				continue
			with self.subTest(name=name):
				doc = self.make_document("Purchase Order")
				doc.taxes[0].tax_amount = 50
				doc.taxes[0].tax_amount_after_discount_amount = 39.8
				original_taxes = [dict(row) for row in doc.taxes]
				html = self.render(spec, doc)
				summary = BeautifulSoup(html, "html.parser").select_one(".kmu-tax-summary")
				self.assertIsNotNone(summary)
				self.assertNotIn("Native Steueraufteilung", html)
				self.assertIn("39.80", summary.get_text())
				self.assertNotIn("50.00", summary.get_text())
				self.assertNotIn("2500 - INTERNAL", summary.get_text())
				self.assertEqual([dict(row) for row in doc.taxes], original_taxes)

	def test_all_logistics_numbers_are_labeled_in_the_first_metadata_column_and_absent_from_heading(self):
		for spec in self.formats.values():
			with self.subTest(name=spec["name"]):
				html = self.render(spec, self.make_document(spec["doc_type"]))
				soup = BeautifulSoup(html, "html.parser")
				self.assertNotIn("LOGISTIK-2026-001", soup.select_one(".print-heading").get_text())
				field = soup.select_one('[data-fieldname="name"]')
				self.assertIn("nummer", field.get_text())
				self.assertIn("LOGISTIK-2026-001", field.get_text())
				self.assertIs(field, field.parent.select_one(".data-field"))

	def test_empty_optional_logistics_data_leaves_no_visible_headings_or_traceability_columns(self):
		for spec in self.formats.values():
			with self.subTest(doctype=spec["doc_type"]):
				doc = self.make_document(spec["doc_type"])
				for fieldname in (
					"shipping_address",
					"shipping_address_display",
					"billing_address_display",
					"customer_contact_display",
					"customer_contact_mobile",
					"instructions",
					"terms",
					"incoterm",
					"named_place",
				):
					doc[fieldname] = ""
				doc.payment_schedule = []
				for item in doc.get("locations") or doc.get("items"):
					item.batch_no = ""
					item.serial_no = ""
				html = self.render(spec, doc)
				for value in (
					"CHARGE-001",
					"SERIE-001",
					"Charge</th>",
					"Seriennr.</th>",
					">Lieferbedingungen und Hinweise</h4>",
					">Lieferadresse</h4>",
				):
					self.assertNotIn(value, html)
				self.assertNotIn('data-fieldname="payment_schedule"', html)
