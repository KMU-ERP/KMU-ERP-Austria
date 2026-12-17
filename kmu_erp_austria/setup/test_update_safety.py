"""Guard customized print formats, letter heads and settings across migrations."""

import copy
import json
import unittest
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria import hooks, install
from kmu_erp_austria.setup import address_templates, default_settings, letter_head, print_formats


class PrintDocument:
	def __init__(self, values):
		self.values = dict(values)
		self.name = values["name"]
		self.save = Mock()
		self.insert = Mock()
		self.custom_fields = []
		self.meta = SimpleNamespace(get_field=self.field, get_custom_fields=self.get_custom_fields)

	def get_custom_fields(self):
		return self.custom_fields

	def field(self, key):
		if key not in self.values:
			return None
		value = self.values[key]
		return SimpleNamespace(
			fieldname=key, fieldtype="Float" if isinstance(value, (int, float)) else "Code"
		)

	def get(self, key):
		return self.values.get(key)

	def set(self, key, value):
		self.values[key] = value


class TestSafePrintFormatUpdates(unittest.TestCase):
	def setUp(self):
		path = Path(__file__).resolve().parents[1] / "data"
		self.current = json.loads((path / "print_formats.json").read_text())
		self.legacy = json.loads((path / "print_format_legacy_defaults.json").read_text())
		self.previous = json.loads((path / "print_format_previous_defaults.json").read_text())
		self.builder = json.loads((path / "print_format_builder_defaults.json").read_text())
		self.neutral = json.loads((path / "print_format_neutral_defaults.json").read_text())
		self.numbered = json.loads((path / "print_format_numbered_defaults.json").read_text())
		self.tax_table = json.loads((path / "print_format_tax_table_defaults.json").read_text())
		self.native_tax = json.loads((path / "print_format_native_tax_defaults.json").read_text())
		self.templates = {}
		self.created_templates = []
		self.docs = {row["name"]: PrintDocument(row) for row in self.legacy}
		self.framework = self.enterContext(patch.object(print_formats, "frappe"))
		self.framework.db.exists.side_effect = lambda doctype, name: (
			name in (self.templates if doctype == "Print Format Field Template" else self.docs)
		)
		self.framework.get_doc.side_effect = self.get_doc
		self.framework.rename_doc.side_effect = self.rename_doc
		self.framework.db.set_value.side_effect = self.set_value
		self.framework.get_app_path.side_effect = lambda app, *parts: str(path.parent.joinpath(*parts))
		self.enterContext(patch.object(print_formats, "_ensure_tax_summary_template", return_value=True))
		self.enterContext(patch.object(print_formats.click, "echo"))
		self.created = []
		self.references = {"DocType": [], "Property Setter": []}

	def current_name(self, name):
		return print_formats.PRINT_FORMAT_RENAMES.get(name, name)

	def rename_doc(self, doctype, old_name, new_name, **kwargs):
		self.assertNotIn(new_name, self.docs)
		doc = self.docs.pop(old_name)
		doc.name = new_name
		doc.values["name"] = new_name
		self.docs[new_name] = doc
		return new_name

	def set_value(self, doctype, filters, fieldname, value, **kwargs):
		for row in self.references.get(doctype, []):
			if all(row.get(key) == expected for key, expected in filters.items()):
				row[fieldname] = value

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			doc = PrintDocument(doctype)
			self.created.append(doc)
			doc.insert.side_effect = lambda **kwargs: self.docs.setdefault(doc.name, doc)
			return doc
		return self.docs[name]

	def test_setup_reader_rejects_unbundled_or_traversal_filenames_before_resolving_paths(self):
		for filename in ("../site_config.json", "/etc/passwd", "unrelated.json"):
			with self.subTest(filename=filename), self.assertRaises(ValueError):
				print_formats._read_formats(filename)
		self.framework.get_app_path.assert_not_called()

	def test_fresh_install_inserts_only_current_native_formats_without_fixture_reload(self):
		self.docs.clear()
		print_formats.ensure_print_formats()
		self.assertEqual(len(self.created), len(self.current))
		self.assertEqual({doc.name for doc in self.created}, {row["name"] for row in self.current})
		for doc in self.created:
			doc.insert.assert_called_once_with(ignore_permissions=True)
			self.assertEqual(doc.get("standard"), "No")
			self.assertEqual(doc.get("module"), "Kmu Erp Austria")
			self.assertNotIn("modified", doc.values)
		self.assertFalse((Path(__file__).resolve().parents[1] / "fixtures" / "print_format.json").exists())
		self.assertFalse(
			any(isinstance(row, dict) and row.get("dt") == "Print Format" for row in hooks.fixtures)
		)
		self.framework.delete_doc.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_unchanged_legacy_formats_update_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.legacy)

	def test_current_layout_with_old_ownership_flags_can_migrate_safely(self):
		legacy_by_name = {self.current_name(row["name"]): row for row in self.legacy}
		for current in self.current:
			if current["name"] not in legacy_by_name:
				continue
			previous = legacy_by_name[current["name"]]
			self.docs[current["name"]] = PrintDocument(
				{**current, "standard": previous["standard"], "module": previous["module"]}
			)
		print_formats.ensure_print_formats()
		for name in legacy_by_name:
			doc = self.docs[name]
			doc.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(
			{doc.name for doc in self.created}, {row["name"] for row in self.current} - legacy_by_name.keys()
		)

	def test_unchanged_previous_defaults_upgrade_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.previous)

	def test_unchanged_builder_defaults_upgrade_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.builder)

	def test_unchanged_neutral_defaults_upgrade_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.neutral)

	def test_unchanged_numbered_defaults_upgrade_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.numbered)

	def test_unchanged_native_tax_defaults_upgrade_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.native_tax)

	def test_native_tax_fields_upgrade_without_changing_other_customer_fields(self):
		original = copy.deepcopy(next(row for row in self.native_tax if row["doc_type"] == "Quotation"))
		original["css"] += "\n/* Customer CSS */"
		layout = json.loads(original["format_data"])
		for field in layout:
			if field.get("fieldname") == "customer_name":
				field["label"] = "Mein Kunde"
		original["format_data"] = json.dumps(layout)
		doc = PrintDocument(original)
		definition = next(row for row in self.current if row["doc_type"] == "Quotation")
		self.assertTrue(print_formats._upgrade_tax_display(doc, definition))
		updated = json.loads(doc.get("format_data"))
		self.assertEqual(
			[f for f in updated if f.get("options") != print_formats.TAX_SUMMARY_LINK],
			[
				f
				for f in layout
				if f.get("fieldname") not in {"other_charges_calculation", "total_taxes_and_charges"}
			],
		)
		self.assertEqual(doc.get("css"), original["css"])
		self.assertFalse(print_formats._upgrade_tax_display(doc, definition))

	def test_customer_edited_native_tax_pair_is_preserved(self):
		original = next(row for row in self.native_tax if row["doc_type"] == "Quotation")
		definition = next(row for row in self.current if row["doc_type"] == "Quotation")
		for fieldname in ("other_charges_calculation", "total_taxes_and_charges"):
			with self.subTest(fieldname=fieldname):
				layout = json.loads(original["format_data"])
				next(f for f in layout if f.get("fieldname") == fieldname)["label"] = (
					"Eigene Steuerdarstellung"
				)
				doc = PrintDocument({**original, "format_data": json.dumps(layout)})
				before = copy.deepcopy(doc.values)
				self.assertFalse(print_formats._upgrade_tax_display(doc, definition))
				self.assertEqual(doc.values, before)

	def test_unchanged_tax_table_defaults_upgrade_in_place_and_repeat_without_changes(self):
		self.assert_historical_defaults_upgrade_safely(self.tax_table)

	def assert_historical_defaults_upgrade_safely(self, definitions):
		self.docs = {row["name"]: PrintDocument(row) for row in definitions}
		existing_names = {self.current_name(name) for name in self.docs}
		existing_by_current_name = {self.current_name(name): doc for name, doc in self.docs.items()}
		needs_update = {
			row["name"]: not print_formats._matches_format(existing_by_current_name[row["name"]], row)
			for row in self.current
			if row["name"] in existing_by_current_name
		}
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		for row in self.current:
			doc = self.docs[row["name"]]
			self.assertTrue(print_formats._matches_format(doc, row))
			if needs_update.get(doc.name, False):
				doc.save.assert_called_once_with(ignore_permissions=True)
			else:
				doc.save.assert_not_called()
		self.assertEqual(
			{doc.name for doc in self.created}, {row["name"] for row in self.current} - existing_names
		)
		for doc in self.created:
			doc.insert.assert_called_once_with(ignore_permissions=True)
		self.framework.delete_doc.assert_not_called()

	def test_previous_layout_with_old_ownership_flags_can_migrate_safely(self):
		legacy_by_name = {row["name"]: row for row in self.legacy}
		for previous in self.previous:
			legacy = legacy_by_name[previous["name"]]
			self.docs[previous["name"]] = PrintDocument(
				{**previous, "standard": legacy["standard"], "module": legacy["module"]}
			)
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		for row in self.current:
			doc = self.docs[row["name"]]
			self.assertTrue(print_formats._matches_format(doc, row))
			if row["name"] in {self.current_name(name) for name in legacy_by_name}:
				doc.save.assert_called_once_with(ignore_permissions=True)
			else:
				doc.save.assert_not_called()
				doc.insert.assert_called_once_with(ignore_permissions=True)

	def test_current_defaults_are_not_saved_on_repeated_migrations(self):
		self.docs = {row["name"]: PrintDocument(row) for row in self.current}
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		for doc in self.docs.values():
			doc.save.assert_not_called()

	def test_customized_html_css_layout_disabled_module_and_custom_fields_are_preserved(self):
		for original in (
			self.legacy[1],
			self.previous[1],
			self.builder[1],
			self.neutral[1],
			self.numbered[1],
		):
			for field, value in (
				("format_data", "[]"),
				("css", "/* customer css */"),
				("html", "Customer HTML"),
				("disabled", 1),
				("module", "Custom"),
				("standard", {"Yes": "No", "No": "Yes"}[original["standard"]]),
				("custom_note", "Keep"),
			):
				with self.subTest(baseline=original["module"], field=field):
					doc = PrintDocument(copy.deepcopy(original))
					doc.set(field, value)
					if field == "custom_note":
						doc.custom_fields = [SimpleNamespace(fieldname=field)]
					self.docs[original["name"]] = doc
					before = copy.deepcopy(doc.values)
					print_formats.ensure_print_formats()
					print_formats.ensure_print_formats()
					# The requested tax-only upgrade may replace the old Builder
					# table; every other customization must stay exactly as saved.
					self.assertEqual(
						{key: item for key, item in doc.values.items() if key != "format_data"},
						{key: item for key, item in before.items() if key != "format_data"},
					)
					if doc.get("format_data") != before.get("format_data"):
						old_layout = json.loads(before["format_data"])
						new_layout = json.loads(doc.get("format_data"))
						removed_breakdown = sum(
							f.get("fieldname") == "other_charges_calculation" for f in old_layout
						)
						self.assertEqual(len(new_layout), len(old_layout) - removed_breakdown)
						self.assertEqual(
							[
								field
								for field in new_layout
								if not (
									field.get("fieldtype") == "HTML"
									and field.get("options") == print_formats.TAX_SUMMARY_LINK
								)
							],
							[
								field
								for field in old_layout
								if field.get("fieldname") not in {"taxes", "other_charges_calculation"}
							],
						)
						self.assertEqual(
							sum(
								field.get("options") == print_formats.TAX_SUMMARY_LINK for field in new_layout
							),
							1,
						)
						doc.save.assert_called_once_with(ignore_permissions=True)
					else:
						doc.save.assert_not_called()

	def test_builder_saved_quotation_upgrades_only_tax_table_and_retains_edited_html_css_and_heading(self):
		original = next(row for row in self.tax_table if row["doc_type"] == "Quotation")
		definition = next(row for row in self.current if row["doc_type"] == "Quotation")
		self.assertIsNotNone(print_formats._tax_summary_link(definition))
		layout = json.loads(original["format_data"])
		heading = {
			"fieldname": "print_heading_template",
			"fieldtype": "Custom HTML",
			"options": '<div class="print-heading"><h2>Mein Angebot {{ doc.name }}</h2></div>',
		}
		layout.insert(0, heading)
		layout.insert(
			3,
			{
				"fieldname": "_custom_html",
				"fieldtype": "HTML",
				"options": "<p>Individueller Hinweis {{ doc.customer_name }}</p>",
			},
		)
		for field in layout:
			if field.get("fieldname") == "name":
				field.pop("fieldtype", None)
			if field.get("fieldname") == "customer_name":
				field["label"] = "Mein Kunde"
				field.pop("bold", None)
			for column in field.get("visible_columns", []):
				column.pop("label", None)
		values = {
			**original,
			"format_data": json.dumps(layout),
			"css": original["css"] + "\n/* Mein Kundenlayout */",
			"font_size": 12,
			"custom_note": "Behalten",
		}
		doc = PrintDocument(values)
		doc.custom_fields = [SimpleNamespace(fieldname="custom_note")]
		self.docs = {row["name"]: PrintDocument(row) for row in self.current}
		self.docs[doc.name] = doc
		before = copy.deepcopy(doc.values)
		expected_layout = copy.deepcopy(layout)
		index = next(index for index, field in enumerate(layout) if field.get("fieldname") == "taxes")
		expected_layout[index] = print_formats._tax_summary_link(definition)
		expected_layout = [f for f in expected_layout if f.get("fieldname") != "other_charges_calculation"]
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		self.assertEqual(json.loads(doc.get("format_data")), expected_layout)
		self.assertEqual(
			{key: value for key, value in doc.values.items() if key != "format_data"},
			{key: value for key, value in before.items() if key != "format_data"},
		)
		doc.save.assert_called_once_with(ignore_permissions=True)

	def test_unchanged_retired_html_upgrades_but_customer_edited_html_stays_intact(self):
		source = "<!-- KMU_TAX_SUMMARY_V1 -->\n<p>Retired app tax display</p>"
		with patch.object(print_formats, "LEGACY_TAX_SUMMARY_DIGEST", sha256(source.encode()).hexdigest()):
			for edited in (False, True):
				with self.subTest(edited=edited):
					original = copy.deepcopy(
						next(row for row in self.tax_table if row["doc_type"] == "Quotation")
					)
					layout = json.loads(original["format_data"])
					index = next(
						index for index, field in enumerate(layout) if field.get("fieldname") == "taxes"
					)
					layout[index] = {
						"fieldname": "_custom_html",
						"fieldtype": "HTML",
						"label": "Steuerübersicht",
						"options": source + ("<!-- Customer edit -->" if edited else ""),
					}
					original["format_data"] = json.dumps(layout)
					doc = PrintDocument(original)
					self.docs = {row["name"]: PrintDocument(row) for row in self.current}
					self.docs[doc.name] = doc
					before = copy.deepcopy(doc.values)
					print_formats.ensure_print_formats()
					print_formats.ensure_print_formats()
					if edited:
						self.assertEqual(doc.values, before)
						doc.save.assert_not_called()
					else:
						updated = json.loads(doc.get("format_data"))
						self.assertFalse(
							any(
								f.get("fieldname") in {"total_taxes_and_charges", "other_charges_calculation"}
								for f in updated
							)
						)
						self.assertEqual(
							sum(f.get("options") == print_formats.TAX_SUMMARY_LINK for f in updated), 1
						)
						doc.save.assert_called_once_with(ignore_permissions=True)

	def test_tax_upgrade_preserves_unrecognized_tables_and_rendering_modes(self):
		original = next(row for row in self.tax_table if row["doc_type"] == "Quotation")
		definition = next(row for row in self.current if row["doc_type"] == "Quotation")
		layout = json.loads(original["format_data"])
		index = next(index for index, field in enumerate(layout) if field.get("fieldname") == "taxes")
		variants = []
		for mutation in (
			"extra_column",
			"width",
			"hidden",
			"duplicate",
			"html_field",
			"table_label",
			"column_label",
			"table_alignment",
			"column_precision",
		):
			changed = copy.deepcopy(layout)
			if mutation == "extra_column":
				changed[index]["visible_columns"].append({"fieldname": "rate"})
			elif mutation == "width":
				changed[index]["visible_columns"][0]["print_width"] = "60%"
			elif mutation == "hidden":
				changed[index]["print_hide"] = 1
			elif mutation == "duplicate":
				changed.append(copy.deepcopy(changed[index]))
			elif mutation == "html_field":
				changed[index]["fieldtype"] = "HTML"
				changed[index]["options"] = "<p>Meine Steuern</p>"
			elif mutation == "table_label":
				changed[index]["label"] = "Individuelle Steuerübersicht"
			elif mutation == "column_label":
				changed[index]["visible_columns"][0]["label"] = "Meine Abgabe"
			elif mutation == "table_alignment":
				changed[index]["align"] = "right"
			elif mutation == "column_precision":
				changed[index]["visible_columns"][1]["precision"] = 3
			variants.append((mutation, {"format_data": json.dumps(changed)}))
		variants.extend(
			[
				("custom_format", {"custom_format": 1}),
				("no_builder", {"print_format_builder": 0}),
				("beta_builder", {"print_format_builder_beta": 1}),
				("wrong_doctype", {"doc_type": "Purchase Invoice"}),
				("invalid_json", {"format_data": "["}),
				("not_a_list", {"format_data": "{}"}),
				("invalid_field", {"format_data": '["invalid"]'}),
			]
		)
		for name, changes in variants:
			with self.subTest(name=name):
				doc = PrintDocument({**copy.deepcopy(original), **changes})
				before = copy.deepcopy(doc.values)
				self.assertFalse(print_formats._upgrade_tax_display(doc, definition))
				self.assertEqual(doc.values, before)

	def test_customized_current_formats_including_new_logistics_formats_are_preserved(self):
		self.docs = {
			row["name"]: PrintDocument({**row, "css": "/* Customer layout */"}) for row in self.current
		}
		before = {name: copy.deepcopy(doc.values) for name, doc in self.docs.items()}
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		for name, doc in self.docs.items():
			self.assertEqual(doc.values, before[name])
			doc.save.assert_not_called()
		self.assertEqual(self.created, [])

	def test_known_order_default_is_renamed_in_place_with_exact_default_references(self):
		old_name, new_name = next(iter(print_formats.PRINT_FORMAT_RENAMES.items()))
		old = next(row for row in self.neutral if row["name"] == old_name)
		self.docs = {old_name: PrintDocument(old)}
		original = self.docs[old_name]
		self.references = {
			"DocType": [
				{"name": "Sales Order", "default_print_format": old_name},
				{"name": "Sales Invoice", "default_print_format": "Customer choice"},
			],
			"Property Setter": [
				{"doctype_or_field": "DocType", "property": "default_print_format", "value": old_name},
				{
					"doctype_or_field": "DocType",
					"property": "default_print_format",
					"value": "Customer choice",
				},
				{"doctype_or_field": "DocField", "property": "description", "value": old_name},
			],
		}
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		self.assertNotIn(old_name, self.docs)
		self.assertIs(self.docs[new_name], original)
		self.framework.rename_doc.assert_called_once_with(
			"Print Format",
			old_name,
			new_name,
			force=True,
			show_alert=False,
			rebuild_search=False,
		)
		self.assertEqual(self.references["DocType"][0]["default_print_format"], new_name)
		self.assertEqual(self.references["DocType"][1]["default_print_format"], "Customer choice")
		self.assertEqual(
			[row["value"] for row in self.references["Property Setter"]],
			[new_name, "Customer choice", old_name],
		)
		self.assertNotIn(new_name, {doc.name for doc in self.created})
		self.framework.db.commit.assert_not_called()

	def test_customized_old_order_layout_and_its_default_remain_available(self):
		old_name, new_name = next(iter(print_formats.PRINT_FORMAT_RENAMES.items()))
		old = next(row for row in self.neutral if row["name"] == old_name)
		original = PrintDocument({**old, "css": "/* Customer order layout */"})
		self.docs = {old_name: original}
		self.references["DocType"] = [{"default_print_format": old_name}]
		before = copy.deepcopy(original.values)
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		self.assertEqual(original.values, before)
		self.assertEqual(self.references["DocType"][0]["default_print_format"], old_name)
		self.assertIs(self.docs[old_name], original)
		self.assertIn(new_name, self.docs)
		self.framework.rename_doc.assert_not_called()
		original.save.assert_not_called()

	def test_existing_new_order_target_is_never_merged_or_overwritten(self):
		old_name, new_name = next(iter(print_formats.PRINT_FORMAT_RENAMES.items()))
		old = next(row for row in self.neutral if row["name"] == old_name)
		new = next(row for row in self.current if row["name"] == new_name)
		for css in (new["css"], "/* Customer target */"):
			with self.subTest(css=css[:30]):
				self.docs = {old_name: PrintDocument(old), new_name: PrintDocument({**new, "css": css})}
				before = {name: copy.deepcopy(doc.values) for name, doc in self.docs.items()}
				print_formats.ensure_print_formats()
				print_formats.ensure_print_formats()
				for name in (old_name, new_name):
					self.assertEqual(self.docs[name].values, before[name])
					self.docs[name].save.assert_not_called()
				self.framework.rename_doc.assert_not_called()

	def test_json_whitespace_and_numeric_representation_do_not_prevent_safe_recognition(self):
		doc = self.docs[self.legacy[1]["name"]]
		doc.set("format_data", json.dumps(json.loads(doc.get("format_data")), indent=2, ensure_ascii=False))
		doc.set("margin_top", 15)
		for field in ("align_labels_right", "line_breaks", "show_section_headings"):
			doc.set(field, str(doc.get(field)))
		print_formats.ensure_print_formats()
		doc.save.assert_called_once_with(ignore_permissions=True)

	def test_unrecognized_legacy_select_value_is_preserved_without_aborting_update(self):
		doc = self.docs[self.legacy[1]["name"]]
		doc.set("align_labels_right", "Customer setting")
		before = copy.deepcopy(doc.values)
		print_formats.ensure_print_formats()
		self.assertEqual(doc.values, before)
		doc.save.assert_not_called()


class TestSharedTaxFieldTemplate(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(print_formats, "frappe"))
		self.enterContext(patch.object(print_formats.click, "echo"))
		self.framework.get_app_path.side_effect = lambda app, *parts: str(
			Path(__file__).resolve().parents[1].joinpath(*parts)
		)
		self.docs = {}
		self.created = []
		self.framework.db.exists.side_effect = lambda doctype, name: name in self.docs
		self.framework.get_doc.side_effect = self.get_doc

	def get_doc(self, doctype, name=None):
		if isinstance(doctype, dict):
			doc = PrintDocument(doctype)
			self.created.append(doc)
			doc.insert.side_effect = lambda **kwargs: self.docs.setdefault(doc.name, doc)
			return doc
		return self.docs[name]

	def test_fresh_install_seeds_one_shared_editable_template_and_repeat_does_not_save(self):
		self.assertTrue(print_formats._ensure_tax_summary_template())
		self.assertTrue(print_formats._ensure_tax_summary_template())
		self.assertEqual(len(self.created), 1)
		doc = self.docs[print_formats.TAX_SUMMARY_TEMPLATE]
		self.assertEqual(doc.get("standard"), 0)
		self.assertIsNone(doc.get("document_type"))
		self.assertIsNone(doc.get("field"))
		self.assertIn("kmu-tax-summary", doc.get("template"))
		doc.insert.assert_called_once_with(ignore_permissions=True)
		doc.save.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_customer_html_is_preserved_without_breaking_the_shared_reference(self):
		print_formats._ensure_tax_summary_template()
		doc = self.docs[print_formats.TAX_SUMMARY_TEMPLATE]
		doc.set("template", doc.get("template") + "<!-- Customer layout -->")
		before = copy.deepcopy(doc.values)
		self.assertTrue(print_formats._ensure_tax_summary_template())
		self.assertEqual(doc.values, before)
		doc.save.assert_not_called()

	def test_recognized_previous_seed_is_updated_once(self):
		print_formats._ensure_tax_summary_template()
		doc = self.docs[print_formats.TAX_SUMMARY_TEMPLATE]
		previous = "<p>Previous app template</p>"
		doc.set("template", previous)
		with patch.object(
			print_formats, "PREVIOUS_TAX_TEMPLATE_DIGESTS", {sha256(previous.encode()).hexdigest()}
		):
			self.assertTrue(print_formats._ensure_tax_summary_template())
			self.assertTrue(print_formats._ensure_tax_summary_template())
		doc.save.assert_called_once_with(ignore_permissions=True)
		self.assertNotEqual(doc.get("template"), previous)

	def test_existing_scoped_or_file_template_is_not_overwritten_or_referenced(self):
		print_formats._ensure_tax_summary_template()
		doc = self.docs[print_formats.TAX_SUMMARY_TEMPLATE]
		for field, value in (("standard", 1), ("document_type", "Sales Invoice"), ("field", "taxes")):
			with self.subTest(field=field):
				doc.set(field, value)
				self.assertFalse(print_formats._ensure_tax_summary_template())
				doc.save.assert_not_called()
				doc.set(field, 0 if field == "standard" else None)


class TestInstallationSettingsPreservation(unittest.TestCase):
	def test_configuration_on_existing_site_preserves_site_settings(self):
		with (
			patch.object(install, "ensure_address_templates") as addresses,
			patch.object(install, "ensure_print_formats") as formats,
			patch.object(install, "ensure_tax_configuration") as taxes,
			patch.object(install, "import_payment_terms") as terms,
			patch.object(install, "import_letter_head") as letters,
			patch.object(install, "import_default_settings") as settings,
		):
			install._import_configurations()
		settings.assert_not_called()
		for operation in (addresses, formats, taxes, terms, letters):
			operation.assert_called_once_with()

	def test_explicit_new_site_wizard_applies_initial_settings(self):
		with (
			patch.object(install, "ensure_address_templates"),
			patch.object(install, "ensure_print_formats"),
			patch.object(install, "ensure_tax_configuration"),
			patch.object(install, "import_payment_terms"),
			patch.object(install, "import_letter_head"),
			patch.object(install, "import_default_settings") as settings,
		):
			install._import_configurations(initial_setup=True)
		settings.assert_called_once_with()

	def test_setup_markers_are_part_of_the_callers_transaction(self):
		with patch.object(install, "frappe") as framework, patch.object(install.click, "echo"):
			install.mark_app_setup_completed()
			install.unmark_app_setup_completed()
		framework.db.commit.assert_not_called()
		self.assertEqual(framework.db.set_global.call_count, 2)

	def test_existing_print_default_is_not_replaced_even_in_explicit_setup(self):
		with patch.object(default_settings, "frappe") as framework:
			framework.db.exists.return_value = True
			framework.get_meta.return_value.default_print_format = "Customer print format"
			default_settings._set_default_print_formats()
		framework.make_property_setter.assert_not_called()
		framework.db.set_value.assert_not_called()
		framework.db.commit.assert_not_called()

	def test_missing_print_default_uses_native_property_setter(self):
		with patch.object(default_settings, "frappe") as framework:
			framework.db.exists.return_value = True
			framework.get_meta.return_value.default_print_format = None
			default_settings._set_default_print_formats()
		self.assertEqual(
			framework.make_property_setter.call_count, len(default_settings.DEFAULT_PRINT_FORMATS)
		)
		self.assertEqual(
			{
				call.args[0]["doctype"]: call.args[0]["value"]
				for call in framework.make_property_setter.call_args_list
			},
			default_settings.DEFAULT_PRINT_FORMATS,
		)
		framework.db.set_value.assert_not_called()


class TestLetterHeadPreservation(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(letter_head, "frappe"))
		self.enterContext(patch.object(letter_head.click, "echo"))
		self.company = frappe._dict(name="Company", company_name="Company", phone_no="new")
		self.previous = frappe._dict(name="Company", company_name="Company", phone_no="old")
		self.doc = frappe._dict(
			name="Company - ERP Austria",
			content="header-old",
			footer="footer-old",
			source="HTML",
			footer_source="HTML",
			disabled=0,
		)
		self.doc.save = Mock()
		self.doc.meta = SimpleNamespace(get_custom_fields=lambda: [])
		self.framework.get_doc.side_effect = lambda doctype, name: (
			self.company if doctype == "Company" else self.doc
		)
		self.framework.db.exists.return_value = True
		self.enterContext(
			patch.object(
				letter_head, "_build_letter_head", side_effect=lambda company: f"header-{company.phone_no}"
			)
		)
		self.enterContext(
			patch.object(
				letter_head, "_build_footer_html", side_effect=lambda company: f"footer-{company.phone_no}"
			)
		)

	def test_migration_preserves_existing_letter_head_without_known_old_generated_content(self):
		letter_head._create_or_update_letter_head("Company")
		self.assertEqual(self.doc.content, "header-old")
		self.doc.save.assert_not_called()

	def test_company_change_updates_only_known_generated_header_and_footer(self):
		letter_head._create_or_update_letter_head("Company", previous_company=self.previous)
		self.assertEqual((self.doc.content, self.doc.footer), ("header-new", "footer-new"))
		self.doc.save.assert_called_once_with(ignore_permissions=True)

	def test_company_change_preserves_custom_header_footer_sources_and_scripts(self):
		for field, value in (
			("content", "Custom header"),
			("footer", "Custom footer"),
			("source", "Image"),
			("header_script", "Custom script"),
			("disabled", 1),
		):
			with self.subTest(field=field):
				old = self.doc.get(field)
				self.doc[field] = value
				letter_head._create_or_update_letter_head("Company", previous_company=self.previous)
				self.assertEqual(self.doc[field], value)
				self.doc.save.assert_not_called()
				self.doc[field] = old

	def test_unchanged_generated_content_does_not_resave(self):
		self.doc.content, self.doc.footer = "header-new", "footer-new"
		letter_head._create_or_update_letter_head("Company", previous_company=self.previous)
		self.doc.save.assert_not_called()

	def test_newly_generated_content_can_refresh_after_wizard_creates_address(self):
		self.framework.local.kmu_generated_letter_heads = {self.doc.name: (self.doc.content, self.doc.footer)}
		letter_head._create_or_update_letter_head("Company")
		self.assertEqual((self.doc.content, self.doc.footer), ("header-new", "footer-new"))
		self.doc.save.assert_called_once_with(ignore_permissions=True)

	def test_customer_edit_after_creation_blocks_same_request_refresh(self):
		self.framework.local.kmu_generated_letter_heads = {self.doc.name: (self.doc.content, self.doc.footer)}
		self.doc.content = "Customer HTML"
		letter_head._create_or_update_letter_head("Company")
		self.assertEqual(self.doc.content, "Customer HTML")
		self.doc.save.assert_not_called()

	def test_company_save_assigns_its_own_missing_letter_head_preserving_existing_choice(self):
		self.company.get_doc_before_save = Mock(return_value=self.previous)
		self.framework.db.get_value.return_value = 0
		with patch.object(
			letter_head, "_create_or_update_letter_head", return_value="Company - ERP Austria"
		) as create:
			letter_head.before_company_save(self.company)
			self.assertEqual(self.company.default_letter_head, "Company - ERP Austria")
			create.assert_called_once_with("Company", previous_company=self.previous, company=self.company)
			self.company.default_letter_head = "Customer chosen letter head"
			letter_head.before_company_save(self.company)
			self.assertEqual(self.company.default_letter_head, "Customer chosen letter head")
		self.framework.db.set_value.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_disabled_letter_head_is_not_a_new_company_default(self):
		self.company.get_doc_before_save = Mock(return_value=None)
		self.framework.db.get_value.return_value = 1
		with patch.object(letter_head, "_create_or_update_letter_head", return_value="Company - ERP Austria"):
			letter_head.before_company_save(self.company)
		self.assertIsNone(self.company.default_letter_head)


class TestAddressTemplatePreservation(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(address_templates, "frappe"))
		path = Path(__file__).resolve().parents[1] / "data" / "address_templates.json"
		self.framework.get_app_path.return_value = str(path)

	def test_existing_address_layout_is_preserved(self):
		self.framework.db.exists.return_value = True
		address_templates.ensure_address_templates()
		self.framework.get_doc.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_new_layout_preserves_other_existing_default(self):
		for existing_default in (True, False):
			with self.subTest(existing_default=existing_default):
				self.framework.db.exists.side_effect = lambda doctype, key: (
					existing_default if isinstance(key, dict) else False
				)
				self.framework.get_doc.reset_mock()
				address_templates.ensure_address_templates()
				values = self.framework.get_doc.call_args.args[0]
				self.assertEqual(values["is_default"], int(not existing_default))
				self.framework.get_doc.return_value.insert.assert_called_with(ignore_permissions=True)

	def test_no_physical_fixtures_can_force_reload_customer_data(self):
		folder = Path(__file__).resolve().parents[1] / "fixtures"
		self.assertEqual(list(folder.glob("*.json")), [])
		self.assertEqual(hooks.fixtures, [])
