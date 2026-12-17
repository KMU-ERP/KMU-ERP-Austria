"""Rename unchanged app tax templates without replacing edited master data."""

import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import frappe

from kmu_erp_austria.setup import tax_templates


class TestReadableDocumentTaxTemplates(unittest.TestCase):
	def setUp(self):
		self.company = "Austrian Company"
		self.records = {}
		self.framework = self.enterContext(patch.object(tax_templates, "frappe"))
		self.framework.db.get_value.side_effect = self.get_value
		self.framework.db.exists.side_effect = self.exists
		self.framework.get_doc.side_effect = lambda doctype, name: self.records[(doctype, name)]
		self.framework.get_cached_value.side_effect = lambda doctype, name, field: {
			"abbr": "AT",
			"cost_center": "Main - AT",
			"default_currency": "EUR",
		}.get(field)
		self.enterContext(
			patch.object(tax_templates, "_get_account", side_effect=lambda company, number: f"{number} - AT")
		)
		self.rename = self.enterContext(
			patch.object(tax_templates, "rename_doc", side_effect=self.rename_record)
		)

	def get_value(self, doctype, filters, field):
		for (kind, _), doc in self.records.items():
			if kind != doctype:
				continue
			if all(
				not doc.get(key) if value == ["is", "not set"] else doc.get(key) == value
				for key, value in filters.items()
			):
				return doc.get(field)
		return None

	def exists(self, doctype, filters):
		if isinstance(filters, str):
			return filters if (doctype, filters) in self.records else None
		return self.get_value(doctype, filters, "name")

	def rename_record(self, doctype, old, new, **kwargs):
		doc = self.records.pop((doctype, old))
		doc.name = new
		self.records[(doctype, new)] = doc
		return new

	def previous(self, tax_type="Sales", old_title="Österreich"):
		new_title = tax_templates.document_template_title(tax_type, old_title)
		definitions = (
			tax_templates.AT_SALES_TEMPLATES if tax_type == "Sales" else tax_templates.AT_PURCHASE_TEMPLATES
		)
		spec = next(row for row in definitions if row["title"] == new_title)
		doctype = f"{tax_type} Taxes and Charges Template"
		doc = frappe._dict(
			doctype=doctype,
			name=f"{old_title} - AT",
			company=self.company,
			title=old_title,
			tax_category="",
			is_default=0,
			disabled=0,
			taxes=[
				frappe._dict(
					account_head=f"{row['account_number']} - AT",
					rate=row["rate"],
					charge_type="On Net Total",
					description=row["description"],
					included_in_print_rate=0,
					category="Total" if tax_type == "Purchase" else None,
					add_deduct_tax=row.get("add_deduct_tax"),
				)
				for row in spec["rates"]
			],
		)
		self.records[(doctype, doc.name)] = doc
		return doc, spec

	def test_all_titles_describe_the_treatment_and_keep_old_callers_resolvable(self):
		self.assertEqual(
			sum(len(aliases) for aliases in tax_templates.DOCUMENT_TEMPLATE_TITLE_ALIASES.values()), 9
		)
		for tax_type, aliases in tax_templates.DOCUMENT_TEMPLATE_TITLE_ALIASES.items():
			definitions = (
				tax_templates.AT_SALES_TEMPLATES
				if tax_type == "Sales"
				else tax_templates.AT_PURCHASE_TEMPLATES
			)
			self.assertEqual(
				{row["title"] for row in definitions}
				- tax_templates.THIRD_COUNTRY_TEMPLATE_COUNTRY_FIELDS.keys(),
				set(aliases.values()),
			)
			for old, new in aliases.items():
				self.assertEqual(tax_templates.document_template_title(tax_type, old), new)
				self.assertEqual(tax_templates.document_template_title(tax_type, new), new)
		self.assertEqual(
			tax_templates.document_template_title("Sales", "My special template"), "My special template"
		)

	def test_each_unchanged_seed_uses_native_rename_and_changes_only_the_master_title(self):
		for tax_type, aliases in tax_templates.DOCUMENT_TEMPLATE_TITLE_ALIASES.items():
			for old_title, new_title in aliases.items():
				with self.subTest(tax_type=tax_type, title=old_title):
					self.records.clear()
					doc, spec = self.previous(tax_type, old_title)
					before = deepcopy(doc)
					result = tax_templates._rename_previous_document_template(self.company, tax_type, spec)
					self.assertEqual(result, f"{new_title} - AT")
					self.rename.assert_called_with(
						doc.doctype,
						before.name,
						result,
						ignore_permissions=True,
						show_alert=False,
						rebuild_search=False,
					)
					self.framework.db.set_value.assert_called_with(
						doc.doctype,
						result,
						"title",
						new_title,
						update_modified=False,
					)
					self.assertEqual(doc.taxes, before.taxes)
					self.assertEqual(
						{k: v for k, v in doc.items() if k != "name"},
						{k: v for k, v in before.items() if k != "name"},
					)
		self.framework.db.commit.assert_not_called()
		self.framework.db.sql.assert_not_called()

	def test_setup_reuses_renamed_record_without_inserting_a_replacement(self):
		_doc, spec = self.previous()
		self.assertEqual(
			tax_templates._ensure_document_template(self.company, "Sales", spec),
			(f"{spec['title']} - AT", False),
		)
		# A second lookup cannot find the old seed and must never rename twice.
		self.assertIsNone(tax_templates._rename_previous_document_template(self.company, "Sales", spec))
		self.rename.assert_called_once()

	def test_destination_collision_is_preserved_without_merging(self):
		doc, spec = self.previous()
		new_name = f"{spec['title']} - AT"
		self.records[(doc.doctype, new_name)] = frappe._dict(
			name=new_name, title="Private title", company=self.company
		)
		self.assertIsNone(tax_templates._rename_previous_document_template(self.company, "Sales", spec))
		self.rename.assert_not_called()
		self.framework.db.set_value.assert_not_called()

	def test_renamed_or_disabled_or_categorized_old_master_is_preserved(self):
		for key, value in (
			("name", "Private name"),
			("disabled", 1),
			("is_default", 1),
			("tax_category", "My category"),
			("company", "Other Company"),
		):
			with self.subTest(key=key):
				self.records.clear()
				doc, spec = self.previous()
				doc[key] = value
				if key == "name":
					self.records = {(doc.doctype, doc.name): doc}
				self.assertIsNone(
					tax_templates._rename_previous_document_template(self.company, "Sales", spec)
				)
		self.rename.assert_not_called()

	def test_customer_edits_to_rows_or_custom_fields_prevent_automatic_rename(self):
		for key, value in (
			("description", "My own VAT label"),
			("rate", 18),
			("charge_type", "Actual"),
			("cost_center", "Other - AT"),
			("project", "My Project"),
			("tax_amount", 20),
			("net_amount", 100),
			("included_in_print_rate", 1),
			("item_wise_tax_detail", '{"A":[20,20]}'),
		):
			with self.subTest(key=key):
				self.records.clear()
				doc, spec = self.previous()
				doc.taxes[0][key] = value
				self.assertIsNone(
					tax_templates._rename_previous_document_template(self.company, "Sales", spec)
				)
		for on_row in (False, True):
			self.records.clear()
			doc, spec = self.previous()
			target = doc.taxes[0] if on_row else doc
			target.meta = SimpleNamespace(
				get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_reference")]
			)
			target.custom_reference = "Owned by customer"
			self.assertIsNone(tax_templates._rename_previous_document_template(self.company, "Sales", spec))
		self.rename.assert_not_called()

	def test_native_default_cost_center_and_currency_do_not_prevent_rename(self):
		doc, spec = self.previous()
		doc.taxes[0].cost_center = "Main - AT"
		doc.taxes[0].account_currency = "EUR"
		self.assertEqual(
			tax_templates._rename_previous_document_template(self.company, "Sales", spec),
			f"{spec['title']} - AT",
		)
