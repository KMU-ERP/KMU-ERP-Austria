from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace

import frappe
from frappe.utils.jinja_globals import resolve_class
from frappe.www.printview import get_visible_columns
from jinja2 import Environment, FileSystemLoader

from kmu_erp_austria.setup.print_rendering import get_print_tax_rows


class SourceField(frappe._dict):
	def as_dict(self):
		return frappe._dict(self)


class PrintTaxRow(frappe._dict):
	def is_print_hide(self, *args):
		return False

	def get_formatted(self, fieldname, *args, **kwargs):
		value = self.get(fieldname)
		if self.meta.get_field(fieldname).fieldtype == "Currency":
			return f"{value:.2f} EUR"
		return "" if value is None else str(value)


class TestTaxPrintFormat(unittest.TestCase):
	def setUp(self):
		path = Path(frappe.get_app_path("kmu_erp_austria", "data", "print_formats.json"))
		formats = json.loads(path.read_text())
		invoice = next(row for row in formats if row["name"] == "Ausgangsrechnung - KMU ERP Austria")
		self.layout = json.loads(invoice["format_data"])
		tax_path = Path(
			frappe.get_app_path(
				"erpnext", "accounts", "doctype", "sales_taxes_and_charges", "sales_taxes_and_charges.json"
			)
		)
		fields = {
			row["fieldname"]: SourceField(row, parent="Sales Taxes and Charges")
			for row in json.loads(tax_path.read_text())["fields"]
		}
		self.tax_meta = SimpleNamespace(get_field=fields.get, fields=list(fields.values()))
		self.field = SourceField(
			next(row for row in self.layout if row.get("fieldname") == "taxes"),
			fieldtype="Table",
			options="Sales Taxes and Charges",
		)
		# Match native Frappe rendering of HTML fields using only bundled
		# templates and trusted test fixtures, never request input.
		self.environment = Environment(  # nosemgrep: bandit.B701
			loader=FileSystemLoader(frappe.get_app_path("frappe")), autoescape=False
		)
		self.environment.globals.update(
			{
				"_": lambda value, **kwargs: value,
				"resolve_class": resolve_class,
				"get_visible_columns": get_visible_columns,
				"frappe": SimpleNamespace(get_meta=lambda doctype: self.tax_meta),
			}
		)

	def make_document(self, rates, description="Umsatzsteuer Österreich", discounted_amount=None):
		tax = frappe._dict(
			name="TEST-TAX-ROW",
			description=description,
			account_head="3500 - TEST",
			charge_type="On Net Total",
			rate=0,
			tax_amount=sum(rates),
			tax_amount_after_discount_amount=sum(rates) if discounted_amount is None else discounted_amount,
		)
		doc = frappe._dict(
			doctype="Sales Invoice",
			company="Test Company",
			currency="EUR",
			conversion_rate=1,
			taxes=[tax],
			precision=lambda *args: 2,
			item_wise_tax_details=[
				frappe._dict(
					item_code=f"Item {index}",
					tax_row=tax.name,
					rate=rate,
					amount=rate,
					taxable_amount=100,
				)
				for index, rate in enumerate(rates, start=1)
			],
		)
		# Persisted item details drive the summary; only native value formatting
		# is replaced to keep these rendering tests independent of a live site.
		doc.taxes = [PrintTaxRow(row, meta=self.tax_meta) for row in get_print_tax_rows(doc)]
		return doc

	def render_native_tax_table(self, doc):
		return self.environment.from_string(
			'{% from "templates/print_formats/standard_macros.html" import render_field with context %}'
			"{{ render_field(field, doc, 1) }}"
		).render(field=self.field, doc=doc)

	def test_native_invoice_print_shows_actual_mixed_rates_on_shared_account(self):
		for rates, description in (
			((20, 10), "Umsatzsteuer Österreich"),
			((19, 7), "OSS Deutschland"),
			((4.9, 10), "Umsatzsteuer Ausland"),
		):
			with self.subTest(rates=rates):
				doc = self.make_document(rates, description)
				html = self.render_native_tax_table(doc)
				self.assertIn('data-fieldname="taxes" data-fieldtype="Table"', html)
				self.assertIn('class="table table-bordered table-condensed"', html)
				self.assertEqual(len(doc.taxes), 2)
				for rate in rates:
					self.assertIn(f"{description} ({str(rate).replace('.', ',')}%)", html)
					self.assertIn(f"{rate:.2f} EUR", html)
				self.assertNotIn("(0%)", html)
				self.assertNotIn("3500 - TEST", html)
				self.assertNotIn("100.00 EUR", html)
				self.assertNotIn('class="tax-break-up"', html)
				self.assertNotIn("other_charges_calculation", html)
		self.assertNotIn("other_charges_calculation", [row.get("fieldname") for row in self.layout])

	def test_aggregate_tax_table_prints_discounted_amount_without_internal_columns(self):
		doc = self.make_document((30,), discounted_amount=27)
		columns = get_visible_columns(doc.taxes, self.tax_meta, self.field)
		self.assertEqual(
			[column.fieldname for column in columns], ["description", "tax_amount_after_discount_amount"]
		)
		self.assertEqual(columns[1].label, "Steuerbetrag")
		self.assertEqual(doc.taxes[0].get(columns[1].fieldname), 27)
		html = self.render_native_tax_table(doc)
		self.assertIn("27.00 EUR", html)
		self.assertNotIn("30.00 EUR", html)
		self.assertNotIn("3500 - TEST", html)
