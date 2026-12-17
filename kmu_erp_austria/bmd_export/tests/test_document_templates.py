from __future__ import annotations

import unittest
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe
from bs4 import BeautifulSoup

from kmu_erp_austria.bmd_export.doctype.bmd_export_settings.bmd_export_settings import BMDExportSettings
from kmu_erp_austria.bmd_export.services import documents, naming
from kmu_erp_austria.bmd_export.services.documents import DocumentValidationError, collect_attachments
from kmu_erp_austria.bmd_export.services.models import NormalizedInvoice


class TestBMDDocumentTemplates(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(naming, "_", side_effect=lambda text: text))

	def invoice(self, doctype="Purchase Invoice", **overrides):
		values = {
			"doctype": doctype,
			"name": "ACC-PINV-2026-00001" if doctype == "Purchase Invoice" else "ACC-SINV-2026-00001",
			"company": "Test Company",
			"posting_date": date(2026, 10, 6),
			"belegdatum": date(2026, 10, 6),
			"party_type": "Supplier" if doctype == "Purchase Invoice" else "Customer",
			"party": "SUP-001" if doctype == "Purchase Invoice" else "CUS-001",
			"party_name": "Supplier AG" if doctype == "Purchase Invoice" else "Customer AG",
			"control_account": "Payable - TC",
			"country": "Austria",
			"tax_category": None,
			"currency": "EUR",
			"company_currency": "EUR",
			"conversion_rate": Decimal("1"),
			"base_net_total": Decimal("100"),
			"base_grand_total": Decimal("120"),
			"grand_total": Decimal("120"),
			"is_return": False,
			"return_against": None,
			"return_against_posting_date": None,
			"bill_no": "RE-2026-0042" if doctype == "Purchase Invoice" else None,
			"modified": "2026-10-06 10:00:00",
			"remarks": "",
			"items": (),
			"custom_kmu_voucher": "/private/files/scan.pdf" if doctype == "Purchase Invoice" else None,
		}
		return NormalizedInvoice(**(values | overrides))

	def settings(self, **overrides):
		values = {
			"document_filename_template": "AR-{{ voucher_name }}",
			"purchase_document_filename_template": "ER-{{ bill_no or voucher_name }}-{{ party_name }}",
			"purchase_belegnr_source": "Supplier Invoice Number",
			"generate_sales_invoice_pdf": 0,
			"sales_invoice_print_format": "Sales Print",
			"require_sales_attachment": 1,
			"require_purchase_attachment": 1,
			"normalized_extensions": {"pdf"},
			"normalized_mime_types": {"application/pdf"},
			"max_file_size_mb": 20,
		}
		return SimpleNamespace(**(values | overrides))

	def file(self, name="FILE-1", filename="scan.pdf", content=b"%PDF-original"):
		return SimpleNamespace(
			name=name,
			file_name=filename,
			file_url=f"/private/files/{filename}",
			has_permission=Mock(return_value=True),
			get_content=Mock(return_value=content),
		)

	def collect(self, invoice, settings, files=None, used_names=None):
		files = files if files is not None else [self.file()]
		with (
			patch.object(
				frappe,
				"get_list",
				side_effect=lambda doctype, filters, **kwargs: [
					SimpleNamespace(name=file.name)
					for file in files
					if "file_url" not in filters or file.file_url == filters["file_url"]
				],
			),
			patch.object(
				frappe,
				"get_doc",
				side_effect=lambda doctype, name: next(file for file in files if file.name == name),
			),
		):
			return collect_attachments(
				invoice, settings, "utf-8-sig", ";", used_names if used_names is not None else set()
			)

	def test_sales_and_purchase_attachments_use_separate_templates(self):
		settings = self.settings()
		purchase = self.collect(self.invoice(), settings)
		sales = self.collect(self.invoice("Sales Invoice"), settings)
		self.assertEqual(purchase[0].export_name, "ER-RE-2026-0042-Supplier AG.pdf")
		self.assertEqual(sales[0].export_name, "AR-ACC-SINV-2026-00001.pdf")

	def test_missing_supplier_invoice_number_can_use_internal_voucher_name(self):
		purchase = self.collect(self.invoice(bill_no=None), self.settings())
		self.assertEqual(purchase[0].export_name, "ER-ACC-PINV-2026-00001-Supplier AG.pdf")

	def test_blank_purchase_template_falls_back_to_existing_template(self):
		for template in (None, "", "   "):
			with self.subTest(template=template):
				settings = self.settings(
					document_filename_template="{{ voucher_type_code }}-{{ invoice_number }}",
					purchase_document_filename_template=template,
				)
				purchase = self.collect(self.invoice(), settings)
				self.assertEqual(purchase[0].export_name, "ER-RE-2026-0042.pdf")

	def test_settings_without_new_field_keep_existing_filenames(self):
		settings = self.settings(document_filename_template="{{ voucher_type_code }}-{{ voucher_name }}")
		del settings.purchase_document_filename_template
		purchase = self.collect(self.invoice(), settings)
		self.assertEqual(purchase[0].export_name, "ER-ACC-PINV-2026-00001.pdf")

	def test_only_selected_purchase_voucher_is_exported_and_collisions_keep_content(self):
		files = [self.file(), self.file("FILE-2", "other.pdf", b"%PDF-second")]
		used_names = {"er-re-2026-0042-supplier ag.pdf"}
		purchase = self.collect(self.invoice(), self.settings(), files, used_names)
		self.assertEqual(
			[item.export_name for item in purchase],
			["ER-RE-2026-0042-Supplier AG_02.pdf"],
		)
		self.assertEqual([item.content for item in purchase], [b"%PDF-original"])
		self.assertEqual([item.source_file for item in purchase], ["FILE-1"])
		files[1].get_content.assert_not_called()
		self.assertEqual([file.file_name for file in files], ["scan.pdf", "other.pdf"])

	def test_purchase_voucher_lookup_is_scoped_to_selected_url_and_invoice(self):
		invoice = self.invoice()
		with (
			patch.object(frappe, "get_list", return_value=[SimpleNamespace(name="FILE-1")]) as get_list,
			patch.object(frappe, "get_doc", return_value=self.file()),
		):
			documents._source_attachments(invoice)
		self.assertEqual(
			get_list.call_args.kwargs["filters"],
			{
				"attached_to_doctype": "Purchase Invoice",
				"attached_to_name": invoice.name,
				"is_folder": 0,
				"file_url": invoice.custom_kmu_voucher,
			},
		)

	def test_blank_purchase_voucher_never_falls_back_to_other_attachments(self):
		invoice = self.invoice(custom_kmu_voucher=None)
		with self.assertRaises(DocumentValidationError) as raised:
			self.collect(invoice, self.settings())
		self.assertEqual(raised.exception.code, "ATTACHMENT_REQUIRED")
		self.assertEqual(self.collect(invoice, self.settings(require_purchase_attachment=0)), [])

	def test_missing_selected_voucher_is_rejected_even_when_optional(self):
		for required in (0, 1):
			with self.subTest(required=required), self.assertRaises(DocumentValidationError) as raised:
				self.collect(self.invoice(), self.settings(require_purchase_attachment=required), files=[])
			self.assertEqual(raised.exception.code, "VOUCHER_UNAVAILABLE")

	def test_duplicate_file_records_export_selected_voucher_once(self):
		result = self.collect(self.invoice(), self.settings(), [self.file(), self.file("FILE-2")])
		self.assertEqual(len(result), 1)

	def test_selected_voucher_requires_read_permission(self):
		file = self.file()
		file.has_permission.return_value = False
		with self.assertRaises(frappe.PermissionError):
			self.collect(self.invoice(), self.settings(), [file])

	def test_sales_still_exports_all_attachments(self):
		files = [self.file(), self.file("FILE-2", "other.pdf", b"%PDF-second")]
		result = self.collect(self.invoice("Sales Invoice"), self.settings(), files)
		self.assertEqual([item.source_file for item in result], ["FILE-1", "FILE-2"])

	def test_generated_sales_pdf_uses_existing_sales_template(self):
		settings = self.settings(generate_sales_invoice_pdf=1)
		with (
			patch.object(frappe, "get_print", return_value="<html><body>Invoice</body></html>") as get_print,
			patch.object(documents, "get_url", return_value="https://erp.example"),
			patch.object(documents, "get_pdf", return_value=b"%PDF-generated"),
			patch.object(frappe, "get_hooks", return_value=[]),
		):
			sales = self.collect(self.invoice("Sales Invoice"), settings, files=[])
		get_print.assert_called_once_with("Sales Invoice", "ACC-SINV-2026-00001", print_format="Sales Print")
		self.assertEqual(sales[0].export_name, "AR-ACC-SINV-2026-00001.pdf")
		self.assertEqual(sales[0].content, b"%PDF-generated")

	def test_private_letterhead_and_footer_images_are_embedded_before_pdf_rendering(self):
		html = '<html><body><div id="header-html"><img src="/private/files/logo%20one.png"></div><div id="footer-html"><img src="https://erp.example/private/files/logo%20one.png?fid=FILE-1"></div></body></html>'
		file = self.file(content=b"\x89PNG\r\n\x1a\nlogo")
		with (
			patch.object(frappe, "get_print", return_value=html),
			patch.object(documents, "get_url", return_value="https://erp.example"),
			patch.object(documents, "find_file_by_url", return_value=file) as find_file,
			patch.object(documents, "get_pdf", return_value=b"%PDF-generated") as get_pdf,
			patch.object(frappe, "get_hooks", return_value=[]),
		):
			self.collect(self.invoice("Sales Invoice"), self.settings(generate_sales_invoice_pdf=1), files=[])
		images = BeautifulSoup(get_pdf.call_args.args[0], "html.parser").find_all("img")
		self.assertTrue(all(image["src"].startswith("data:image/png;base64,") for image in images))
		self.assertEqual(find_file.call_args_list[0].args, ("/private/files/logo one.png",))
		self.assertEqual(find_file.call_args_list[1].kwargs, {"name": "FILE-1"})
		file.get_content.assert_called_with(encodings=[])

	def test_missing_or_inaccessible_private_image_reports_file_and_print_format(self):
		with (
			patch.object(frappe, "get_print", return_value='<img src="/private/files/logo.png">'),
			patch.object(documents, "get_url", return_value="https://erp.example"),
			patch.object(documents, "find_file_by_url", return_value=None),
			patch.object(documents, "get_pdf") as get_pdf,
			self.assertRaises(DocumentValidationError) as raised,
		):
			self.collect(self.invoice("Sales Invoice"), self.settings(generate_sales_invoice_pdf=1), files=[])
		self.assertEqual(raised.exception.code, "PDF_IMAGE_UNAVAILABLE")
		self.assertEqual(
			raised.exception.context, {"image": "/private/files/logo.png", "print_format": "Sales Print"}
		)
		get_pdf.assert_not_called()

	def test_print_html_cannot_provide_pdfkit_options(self):
		html = '<html><head><meta charset="utf-8"><meta name="Pdfkit-page-size" content="A5"></head><body>Rechnung</body></html>'
		with patch.object(documents, "get_url", return_value="https://erp.example"):
			result = documents._inline_private_print_images(html)
		self.assertNotIn("pdfkit-", result.lower())
		self.assertIn('charset="utf-8"', result)
		self.assertIn("Rechnung", result)

	def test_external_private_image_is_not_replaced_by_a_local_file(self):
		html = '<img src="https://other.example/private/files/logo.png"><img src="data:image/png;base64,AA=="><img>'
		with (
			patch.object(documents, "get_url", return_value="https://erp.example"),
			patch.object(documents, "find_file_by_url") as find_file,
		):
			result = documents._inline_private_print_images(html)
		self.assertIn("https://other.example/private/files/logo.png", result)
		find_file.assert_not_called()

	def test_pdf_engine_failure_preserves_print_format_context(self):
		with (
			patch.object(documents, "_print_pdf", side_effect=OSError("broken image links")),
			self.assertRaises(DocumentValidationError) as raised,
		):
			self.collect(self.invoice("Sales Invoice"), self.settings(generate_sales_invoice_pdf=1), files=[])
		self.assertEqual(raised.exception.code, "PDF_GENERATION_FAILED")
		self.assertEqual(raised.exception.context, {"print_format": "Sales Print"})

	def test_custom_pdf_generator_receives_embedded_print_images(self):
		with (
			patch.dict(frappe.local.form_dict, {"pdf_generator": "chrome"}),
			patch.object(frappe, "get_print", return_value='<img src="/private/files/logo.png">'),
			patch.object(documents, "get_url", return_value="https://erp.example"),
			patch.object(documents, "find_file_by_url", return_value=self.file(content=b"logo")),
			patch.object(frappe, "get_hooks", return_value=["test.pdf_generator"]) as get_hooks,
			patch.object(frappe, "call", return_value=b"%PDF-custom") as call,
			patch.object(documents, "get_pdf") as get_pdf,
		):
			result = documents._print_pdf(self.invoice("Sales Invoice"), "Sales Print")
		self.assertEqual(result, b"%PDF-custom")
		self.assertIn("data:image/png;base64,", call.call_args.kwargs["html"])
		self.assertEqual(call.call_args.kwargs["pdf_generator"], "chrome")
		get_hooks.assert_called_once_with("pdf_generator")
		get_pdf.assert_not_called()

	def test_standard_pdf_generator_runs_on_print_pdf_hooks(self):
		with (
			patch.dict(frappe.local.form_dict, {"pdf_generator": "wkhtmltopdf"}),
			patch.object(frappe, "get_print", return_value="<html><body>Invoice</body></html>"),
			patch.object(documents, "get_url", return_value="https://erp.example"),
			patch.object(frappe, "get_hooks", return_value=["test.on_print_pdf"]),
			patch.object(frappe, "call") as call,
			patch.object(documents, "get_pdf", return_value=b"%PDF-standard"),
		):
			result = documents._print_pdf(self.invoice("Sales Invoice"), "Sales Print")
		self.assertEqual(result, b"%PDF-standard")
		call.assert_called_once_with(
			"test.on_print_pdf",
			doctype="Sales Invoice",
			name="ACC-SINV-2026-00001",
			print_format="Sales Print",
		)

	def test_purchase_template_uses_same_strict_sandbox(self):
		for template in ("{{ unknown_value }}", "{{ party_name.__class__ }}"):
			with self.subTest(template=template), self.assertRaises(ValueError):
				self.collect(self.invoice(), self.settings(purchase_document_filename_template=template))


class TestBMDSettingsDocumentTemplates(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(naming, "_", side_effect=lambda text: text))

	def settings(self, purchase_template):
		settings = object.__new__(BMDExportSettings)
		settings.__dict__.update(
			company="Test Company",
			name="Test Company",
			document_filename_template="{{ voucher_name }}",
			purchase_document_filename_template=purchase_template,
			csv_filename="buchungen.csv",
			max_booking_rows=20000,
			max_file_size_mb=20,
			retention_days=30,
			export_profile="Test Profile",
		)
		return settings

	def test_invalid_purchase_template_blocks_settings_validation(self):
		for template in ("{{ bill_no", "x" * 1001):
			with (
				self.subTest(template=template[:20]),
				patch.object(frappe, "db", new=Mock(exists=Mock(return_value=False))),
				patch.object(frappe, "get_doc") as get_profile,
				self.assertRaises(ValueError),
			):
				self.settings(template).validate()
			get_profile.assert_not_called()

	def test_optional_and_valid_purchase_templates_pass_settings_validation(self):
		for template in (None, "", "   ", "{{ bill_no or voucher_name }}-{{ party_name }}"):
			with (
				self.subTest(template=template),
				patch.object(frappe, "db", new=Mock(exists=Mock(return_value=False))),
				patch.object(
					frappe, "get_doc", return_value=SimpleNamespace(is_active=1, encoding="utf-8-sig")
				),
				patch(
					"kmu_erp_austria.bmd_export.doctype.bmd_export_settings.bmd_export_settings.validate_party_numbering_settings"
				),
			):
				self.settings(template).validate()


if __name__ == "__main__":
	unittest.main()
