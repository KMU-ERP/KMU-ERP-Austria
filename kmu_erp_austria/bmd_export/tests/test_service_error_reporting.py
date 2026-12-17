"""Keep exception objects out of translated export messages and preserve trusted PDF hooks."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe
from jinja2 import TemplateError

from kmu_erp_austria.bmd_export.services import csv_renderer, documents, naming


class UnsafeFormatError(ValueError):
	def __format__(self, specification):
		raise AssertionError("An exception object must not be formatted by a translated message.")


class UnsafeTemplateFormatError(TemplateError):
	def __format__(self, specification):
		raise AssertionError("An exception object must not be formatted by a translated message.")


class TestBMDServiceErrorReporting(unittest.TestCase):
	def setUp(self):
		for module in (csv_renderer, documents, naming):
			self.enterContext(patch.object(module, "_", side_effect=lambda text: text))

	def test_csv_error_preserves_plain_message_row_and_cause(self):
		original = UnsafeFormatError("invalid amount {0}")
		profile = SimpleNamespace(
			columns=[SimpleNamespace(field_name="betrag")], delimiter=";", line_ending="CRLF"
		)
		with (
			patch.object(csv_renderer, "render_value", side_effect=original),
			self.assertRaises(csv_renderer.CSVRenderError) as raised,
		):
			csv_renderer.render_csv([{"betrag": "invalid"}], profile)
		self.assertEqual(str(raised.exception), "Unable to render BMD row 2: invalid amount {0}")
		self.assertEqual(raised.exception.code, "INVALID_VALUE")
		self.assertEqual(raised.exception.context, {"row": 2})
		self.assertIs(raised.exception.__cause__, original)

	def test_pdf_error_preserves_plain_message_print_format_and_cause(self):
		original = UnsafeFormatError("PDF generation failed {0}")
		invoice = SimpleNamespace(doctype="Sales Invoice", name="SINV-1")
		settings = SimpleNamespace(sales_invoice_print_format="Sales Print")
		with (
			patch.object(documents, "_print_pdf", side_effect=original),
			self.assertRaises(documents.DocumentValidationError) as raised,
		):
			documents._generated_pdf(invoice, settings)
		self.assertEqual(
			str(raised.exception), "Unable to generate the Sales Invoice PDF: PDF generation failed {0}"
		)
		self.assertEqual(raised.exception.code, "PDF_GENERATION_FAILED")
		self.assertEqual(raised.exception.context, {"print_format": "Sales Print"})
		self.assertIs(raised.exception.__cause__, original)

	def test_attachment_error_preserves_plain_message_file_and_cause(self):
		original = UnsafeFormatError("attachment read failed {0}")
		file = SimpleNamespace(
			name="FILE-1",
			file_name="invoice.pdf",
			has_permission=Mock(return_value=True),
			get_content=Mock(side_effect=original),
		)
		with (
			patch.object(documents, "_source_attachments", return_value=[file]),
			self.assertRaises(documents.DocumentValidationError) as raised,
		):
			documents.collect_attachments(SimpleNamespace(), SimpleNamespace(), "utf-8", ";", set())
		self.assertEqual(
			str(raised.exception), "Unable to read attachment invoice.pdf: attachment read failed {0}"
		)
		self.assertEqual(raised.exception.code, "ATTACHMENT_UNREADABLE")
		self.assertEqual(raised.exception.context, {"file": "FILE-1"})
		self.assertIs(raised.exception.__cause__, original)

	def test_template_parse_error_preserves_plain_message_and_cause(self):
		original = UnsafeTemplateFormatError("invalid template {0}")
		with (
			patch.object(naming, "_environment", return_value=Mock(parse=Mock(side_effect=original))),
			self.assertRaises(ValueError) as raised,
		):
			naming.validate_filename_template("{{ invoice_number }}")
		self.assertEqual(str(raised.exception), "Invalid document filename template: invalid template {0}")
		self.assertIs(raised.exception.__cause__, original)

	def test_template_render_error_preserves_plain_message_and_cause(self):
		original = UnsafeTemplateFormatError("template render failed {0}")
		environment = Mock()
		environment.from_string.return_value.render.side_effect = original
		with (
			patch.object(naming, "_environment", return_value=environment),
			self.assertRaises(ValueError) as raised,
		):
			naming.render_filename_stem("{{ invoice_number }}", {"invoice_number": "SINV-1"})
		self.assertEqual(
			str(raised.exception), "Unable to render document filename template: template render failed {0}"
		)
		self.assertIs(raised.exception.__cause__, original)


class TestBMDTrustedPDFHooks(unittest.TestCase):
	def test_request_pdf_selector_is_only_an_argument_to_installed_app_hooks(self):
		selector = "untrusted.request.method"
		html = "<html>Invoice</html>"
		invoice = SimpleNamespace(doctype="Sales Invoice", name="SINV-1")
		generator = Mock(return_value=None)
		observer = Mock()
		hooks = {"pdf_generator": ["trusted.generator"], "on_print_pdf": ["trusted.observer"]}
		methods = {"trusted.generator": generator, "trusted.observer": observer}
		with (
			patch.object(frappe, "local", SimpleNamespace(form_dict=frappe._dict(pdf_generator=selector))),
			patch.object(frappe, "get_print", return_value=html),
			patch.object(documents, "_inline_private_print_images", return_value=html),
			patch.object(frappe, "get_hooks", side_effect=lambda name: hooks[name]),
			patch.object(frappe, "get_attr", side_effect=lambda method: methods[method]) as get_attr,
			patch.object(documents, "get_pdf", return_value=b"%PDF-standard") as get_pdf,
		):
			result = documents._print_pdf(invoice, "Sales Print")
		self.assertEqual(result, b"%PDF-standard")
		self.assertEqual(get_attr.call_args_list, [call("trusted.generator"), call("trusted.observer")])
		generator.assert_called_once_with(
			print_format="Sales Print", html=html, options={}, output=None, pdf_generator=selector
		)
		observer.assert_called_once_with(doctype="Sales Invoice", name="SINV-1", print_format="Sales Print")
		get_pdf.assert_called_once_with(
			html, options={"disable-javascript": "", "disable-local-file-access": ""}
		)


if __name__ == "__main__":
	unittest.main()
