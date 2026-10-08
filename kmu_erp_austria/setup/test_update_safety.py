"""Guard customized print formats, letter heads and settings across migrations."""

import copy
import json
import unittest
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
		self.docs = {row["name"]: PrintDocument(row) for row in self.legacy}
		self.framework = self.enterContext(patch.object(print_formats, "frappe"))
		self.framework.db.exists.side_effect = lambda doctype, name: name in self.docs
		self.framework.get_doc.side_effect = self.get_doc
		self.framework.get_app_path.side_effect = lambda app, folder, name: str(path / name)
		self.enterContext(patch.object(print_formats.click, "echo"))
		self.created = []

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
		self.assertEqual(len(self.created), 4)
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
		print_formats.ensure_print_formats()
		print_formats.ensure_print_formats()
		for spec in self.current:
			doc = self.docs[spec["name"]]
			self.assertEqual(doc.get("format_data"), spec["format_data"])
			doc.save.assert_called_once_with(ignore_permissions=True)
		self.framework.delete_doc.assert_not_called()

	def test_current_layout_with_old_ownership_flags_can_migrate_safely(self):
		for current, previous in zip(self.current, self.legacy, strict=True):
			self.docs[current["name"]] = PrintDocument(
				{**current, "standard": previous["standard"], "module": previous["module"]}
			)
		print_formats.ensure_print_formats()
		for doc in self.docs.values():
			doc.save.assert_called_once_with(ignore_permissions=True)

	def test_customized_html_css_layout_disabled_module_and_custom_fields_are_preserved(self):
		original = self.legacy[1]
		for field, value in (
			("format_data", "[]"),
			("css", "/* customer css */"),
			("html", "Customer HTML"),
			("disabled", 1),
			("module", "Custom"),
			("standard", "No"),
			("custom_note", "Keep"),
		):
			with self.subTest(field=field):
				doc = PrintDocument(copy.deepcopy(original))
				doc.set(field, value)
				if field == "custom_note":
					doc.custom_fields = [SimpleNamespace(fieldname=field)]
				self.docs[original["name"]] = doc
				before = copy.deepcopy(doc.values)
				print_formats.ensure_print_formats()
				self.assertEqual(doc.values, before)
				doc.save.assert_not_called()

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
		self.assertEqual(framework.make_property_setter.call_count, 4)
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
		self.framework.get_doc.side_effect = (
			lambda doctype, name: self.company if doctype == "Company" else self.doc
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
				self.framework.db.exists.side_effect = (
					lambda doctype, key: existing_default if isinstance(key, dict) else False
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
