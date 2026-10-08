from __future__ import annotations

import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils.jinja_globals import resolve_class
from jinja2 import Environment, FileSystemLoader


class TestTaxPrintFormat(unittest.TestCase):
	def setUp(self):
		if not hasattr(frappe.local, "flags"):
			frappe.local.flags = frappe._dict()
			self.addCleanup(delattr, frappe.local, "flags")
		path = Path(frappe.get_app_path("kmu_erp_austria", "data", "print_formats.json"))
		formats = json.loads(path.read_text())
		invoice = next(row for row in formats if row["name"] == "Ausgangsrechnung - KMU ERP Austria")
		self.layout = json.loads(invoice["format_data"])
		self.environment = Environment(loader=FileSystemLoader([
			frappe.get_app_path("erpnext"), frappe.get_app_path("frappe"),
		]))
		self.environment.globals.update({
			"_": lambda value, **kwargs: value,
			"resolve_class": resolve_class,
			"frappe": SimpleNamespace(utils=SimpleNamespace(fmt_money=lambda amount, *args: f"{amount:.2f} EUR")),
		})

	def render_native_breakup(self, rates):
		from erpnext.controllers import taxes_and_totals

		tax = frappe._dict(description="Umsatzsteuer Österreich", account_head="3500 - TEST", rate=0)
		doc = frappe._dict(
			doctype="Sales Invoice", company="Test Company", currency="EUR", conversion_rate=1,
			taxes=[tax], precision=lambda *args: 2,
			_item_wise_tax_details=[
				frappe._dict(
					item=frappe._dict(item_code=f"Item {index}"), tax=tax,
					rate=rate, amount=rate, taxable_amount=100,
				)
				for index, rate in enumerate(rates, start=1)
			],
		)
		# Use ERPNext's calculation-to-print helpers and template. Replace only
		# regional dispatch and framework rendering, keeping the test independent
		# of company records and live database writes.
		with (
			patch.object(taxes_and_totals, "_", side_effect=lambda value, **kwargs: value),
			patch.object(taxes_and_totals, "get_itemised_tax_breakup_header", taxes_and_totals.get_itemised_tax_breakup_header.__wrapped__),
			patch.object(taxes_and_totals, "get_itemised_tax_breakup_data", taxes_and_totals.get_itemised_tax_breakup_data.__wrapped__),
			patch.object(taxes_and_totals, "update_itemised_tax_data", taxes_and_totals.update_itemised_tax_data.__wrapped__),
			patch.object(frappe, "render_template", side_effect=lambda path, context: self.environment.get_template(path).render(context)),
		):
			doc.other_charges_calculation = taxes_and_totals.get_itemised_tax_breakup_html(doc)

		field = next(row for row in self.layout if row.get("fieldname") == "other_charges_calculation")
		doc.get_formatted = lambda fieldname, *args, **kwargs: doc.get(fieldname)
		return self.environment.from_string(
			'{% from "templates/print_formats/standard_macros.html" import render_field with context %}'
			"{{ render_field(field, doc, 1) }}"
		).render(field=frappe._dict(field, fieldtype="Text Editor"), doc=doc)

	def test_native_invoice_print_shows_actual_mixed_rates_on_shared_account(self):
		for rates in ((20, 10), (19, 7), (4.9, 10)):
			with self.subTest(rates=rates):
				html = self.render_native_breakup(rates)
				self.assertIn('class="tax-break-up"', html)
				self.assertEqual(html.count("100.00 EUR"), 2)
				for rate in rates:
					self.assertIn(f"({rate}%)", html)
					self.assertIn(f"{rate:.2f} EUR", html)
				self.assertNotIn("(0%)", html)

	def test_aggregate_tax_table_prints_discounted_amount_without_internal_columns(self):
		from frappe.www.printview import get_visible_columns

		field = frappe._dict(next(row for row in self.layout if row.get("fieldname") == "taxes"))
		row = frappe._dict(description="Umsatzsteuer Österreich", tax_amount=30, tax_amount_after_discount_amount=27)
		row.is_print_hide = lambda *args: False
		meta = SimpleNamespace(get_field=lambda fieldname: SimpleNamespace(as_dict=lambda: frappe._dict(
			fieldname=fieldname, fieldtype="Data" if fieldname == "description" else "Currency",
			label=fieldname, print_hide=0,
		)))
		columns = get_visible_columns([row], meta, field)
		self.assertEqual([column.fieldname for column in columns], ["description", "tax_amount_after_discount_amount"])
		self.assertEqual(columns[1].label, "Steuerbetrag")
		self.assertEqual(row.get(columns[1].fieldname), 27)
