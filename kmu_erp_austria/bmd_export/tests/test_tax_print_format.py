"""Exercise the shared tax template through the invoice Builder HTML link."""

from __future__ import annotations

import json
import unittest
from copy import deepcopy
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import frappe
from bs4 import BeautifulSoup
from jinja2 import Environment, FileSystemLoader


class PrintableDocument(frappe._dict):
	def precision(self, *args):
		return 2

	def get_formatted(self, fieldname, *args, **kwargs):
		value = self.get(fieldname)
		return f"{value:.2f} EUR" if isinstance(value, int | float) else str(value or "")


class TestTaxPrintFormat(unittest.TestCase):
	def setUp(self):
		path = Path(frappe.get_app_path("kmu_erp_austria", "data", "print_formats.json"))
		formats = json.loads(path.read_text())
		invoice = next(row for row in formats if row["name"] == "Ausgangsrechnung - KMU ERP Austria")
		self.layout = json.loads(invoice["format_data"])
		self.environment = Environment(  # nosemgrep: bandit.B701
			loader=FileSystemLoader(frappe.get_app_path("frappe")), autoescape=False
		)
		self.environment.globals.update(
			{
				"_": lambda value, **kwargs: value,
				"json": SimpleNamespace(dumps=json.dumps),
				"resolve_class": lambda classes: next(key for key, enabled in classes.items() if enabled),
				"frappe": SimpleNamespace(
					db=SimpleNamespace(get_value=self.get_tax_template),
					render_template=lambda source, context: self.environment.from_string(source).render(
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

	def get_tax_template(self, doctype, name, fieldname):
		self.assertEqual(
			(doctype, name, fieldname), ("Print Format Field Template", "KMU Steuerübersicht", "template")
		)
		return Path(
			frappe.get_app_path("kmu_erp_austria", "templates", "print_formats", "kmu_tax_summary.html")
		).read_text()

	def make_document(self, rates):
		return PrintableDocument(
			doctype="Sales Invoice",
			currency="EUR",
			conversion_rate=1,
			total_taxes_and_charges=sum(rates),
			taxes=[
				frappe._dict(
					name="VAT-ROW",
					account_head="3500 - INTERNAL",
					description="Umsatzsteuer Österreich",
					charge_type="On Net Total",
					rate=20,
					tax_amount=sum(rates),
					tax_amount_after_discount_amount=sum(rates),
				)
			],
			item_wise_tax_details=[
				frappe._dict(tax_row="VAT-ROW", item_row=f"ITEM-{index}", rate=rate, amount=rate)
				for index, rate in enumerate(rates, 1)
			],
		)

	def render_tax_fields(self, doc):
		fields = [
			frappe._dict(row)
			for row in self.layout
			if "KMU_TAX_SUMMARY_LINK_V1" in (row.get("options") or "")
		]
		return self.environment.from_string(
			'{% from "templates/print_formats/standard_macros.html" import render_field with context %}'
			"{% for field in fields %}{{ render_field(field, doc, 1) }}{% endfor %}"
		).render(fields=fields, doc=doc)

	def test_shared_component_groups_mixed_item_rates_without_showing_internal_accounts(self):
		for rates in ((20, 13, 10, 4.9, 0), (19, 7, 7)):
			with self.subTest(rates=rates):
				doc = self.make_document(rates)
				original = deepcopy(doc)
				html = self.render_tax_fields(doc)
				soup = BeautifulSoup(html, "html.parser")
				rows = soup.select(".kmu-tax-row")
				self.assertEqual(len(soup.select(".kmu-tax-summary")), 1)
				self.assertEqual(len(rows), len(set(rates)))
				self.assertEqual({float(row["data-tax-rate"]) for row in rows}, set(rates))
				self.assertAlmostEqual(sum(float(row["data-tax-amount"]) for row in rows), sum(rates))
				self.assertNotIn("3500 - INTERNAL", soup.get_text())
				self.assertFalse(soup.select(".tax-break-up"))
				self.assertEqual(doc, original)

	def test_saved_discounted_tax_amount_controls_summary_without_mutating_item_details(self):
		doc = self.make_document((20, 10))
		doc.total_taxes_and_charges = 27
		doc.taxes[0].tax_amount_after_discount_amount = 27
		original = deepcopy(doc)
		html = self.render_tax_fields(doc)
		rows = BeautifulSoup(html, "html.parser").select(".kmu-tax-row")
		self.assertAlmostEqual(sum(float(row["data-tax-amount"]) for row in rows), 27)
		self.assertEqual({float(row["data-tax-rate"]) for row in rows}, {20, 10})
		self.assertEqual(doc, original)

	def test_invoice_has_only_one_short_link_for_tax_presentation(self):
		for fieldname in ("taxes", "total_taxes_and_charges", "other_charges_calculation"):
			self.assertFalse(any(row.get("fieldname") == fieldname for row in self.layout))
		html_fields = [row for row in self.layout if row.get("fieldtype") in {"HTML", "Custom HTML"}]
		self.assertEqual(len(html_fields), 1)
		self.assertIn("KMU_TAX_SUMMARY_LINK_V1", html_fields[0]["options"])
		self.assertLess(len(html_fields[0]["options"]), 350)
		items = next(row for row in self.layout if row.get("fieldname") == "items")
		self.assertFalse(any(col["fieldname"] == "item_tax_rate" for col in items["visible_columns"]))
