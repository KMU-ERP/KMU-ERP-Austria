from __future__ import annotations

import base64
import hashlib
import mimetypes
from pathlib import PurePath
from urllib.parse import parse_qs, unquote, urlsplit

import frappe
from bs4 import BeautifulSoup
from frappe import _
from frappe.core.doctype.file.utils import find_file_by_url
from frappe.utils import get_url
from frappe.utils.pdf import get_pdf

from kmu_erp_austria.bmd_export.services.models import AttachmentPayload, NormalizedInvoice
from kmu_erp_austria.bmd_export.services.naming import (
	render_filename_stem,
	safe_extension,
	unique_export_filename,
)


class DocumentValidationError(ValueError):
	def __init__(self, code: str, message: str, context: dict | None = None):
		super().__init__(message)
		self.code = code
		self.context = context or {}


def _as_bytes(content) -> bytes:
	if isinstance(content, bytes):
		return content
	if isinstance(content, str):
		return content.encode("utf-8")
	return bytes(content)


def _detected_mime(content: bytes, filename: str) -> str:
	if content.startswith(b"%PDF-"):
		return "application/pdf"
	if content.startswith(b"\xff\xd8\xff"):
		return "image/jpeg"
	if content.startswith(b"\x89PNG\r\n\x1a\n"):
		return "image/png"
	return mimetypes.guess_type(filename)[0] or "application/octet-stream"


def _extension_matches_mime(extension: str, mime_type: str) -> bool:
	expected = {
		"pdf": {"application/pdf"},
		"jpg": {"image/jpeg"},
		"jpeg": {"image/jpeg"},
		"png": {"image/png"},
	}.get(extension.lstrip(".").lower())
	return not expected or mime_type.lower() in expected


def _source_attachments(invoice: NormalizedInvoice):
	filters = {
		"attached_to_doctype": invoice.doctype,
		"attached_to_name": invoice.name,
		"is_folder": 0,
	}
	if invoice.doctype == "Purchase Invoice":
		if not invoice.custom_kmu_voucher:
			return []
		filters["file_url"] = invoice.custom_kmu_voucher
	rows = frappe.get_list(
		"File",
		filters=filters,
		fields=["name", "file_name", "file_url", "file_size", "is_private", "creation"],
		order_by="creation asc, name asc",
		limit_page_length=0,
	)
	if invoice.doctype == "Purchase Invoice":
		if not rows:
			raise DocumentValidationError(
				"VOUCHER_UNAVAILABLE",
				_(
					"The BMD Voucher for Purchase Invoice {0} must be an accessible file attached to this invoice."
				).format(invoice.name),
				{"voucher": invoice.custom_kmu_voucher},
			)
		# Multiple File records can reference the same URL. Export the selected file once.
		rows = rows[:1]
	return [frappe.get_doc("File", row.name) for row in rows]


def _inline_private_print_images(html: str) -> str:
	# Embed before Frappe extracts the repeating header/footer. Background jobs
	# have no browser session with which to download a private letterhead logo.
	soup = BeautifulSoup(html, "html.parser")
	# Print content must never supply pdfkit command options. Preserve
	# ordinary metadata, including the print format's character encoding.
	for meta in soup.find_all("meta", attrs={"name": True}):
		if meta["name"].strip().lower().startswith("pdfkit-"):
			meta.decompose()
	site_url = urlsplit(get_url())
	images = {}
	for image in soup.find_all("img", src=True):
		source = image["src"]
		url = urlsplit(source)
		if url.scheme and url.scheme not in {"http", "https"}:
			continue
		if url.netloc and url.netloc != site_url.netloc:
			continue
		path = unquote(url.path)
		mime_type = mimetypes.guess_type(path)[0]
		if not path.startswith("/private/files/") or not mime_type or not mime_type.startswith("image/"):
			continue
		if source not in images:
			file_id = parse_qs(url.query).get("fid", [None])[0]
			file = find_file_by_url(path, name=file_id)
			try:
				if not file:
					raise ValueError("Image is missing or inaccessible")
				content = _as_bytes(file.get_content(encodings=[]))
				if not content:
					raise ValueError("Image is empty")
			except Exception as exc:
				raise DocumentValidationError(
					"PDF_IMAGE_UNAVAILABLE",
					_(
						"The print image {0} is missing, unreadable or not accessible. "
						"Check the image in the letterhead or print format and the export user's file permissions."
					).format(path),
					{"image": path},
				) from exc
			images[source] = f"data:{mime_type};base64,{base64.b64encode(content).decode('ascii')}"
		image["src"] = images[source]
	return str(soup)


def _print_pdf(invoice: NormalizedInvoice, print_format: str | None) -> bytes:
	html = frappe.get_print(invoice.doctype, invoice.name, print_format=print_format)
	html = _inline_private_print_images(html)
	# Preserve the PDF generator and extension hooks used by frappe.get_print.
	generator = frappe.local.form_dict.get("pdf_generator") or "wkhtmltopdf"
	if generator != "wkhtmltopdf":
		for hook in frappe.get_hooks("pdf_generator"):
			# Method paths come only from installed apps' hooks.py, as in frappe.get_print.
			pdf = frappe.call(  # nosemgrep: frappe-codeinjection-eval
				hook, print_format=print_format, html=html, options={}, output=None, pdf_generator=generator
			)
			if pdf:
				return pdf
	for hook in frappe.get_hooks("on_print_pdf"):
		# This installed-app hook is trusted code; request values are only arguments.
		# nosemgrep: frappe-codeinjection-eval
		frappe.call(hook, doctype=invoice.doctype, name=invoice.name, print_format=print_format)
	return get_pdf(html, options={"disable-javascript": "", "disable-local-file-access": ""})


def _generated_pdf(invoice: NormalizedInvoice, settings) -> tuple[str, bytes, str]:
	print_format = (
		settings.sales_invoice_print_format
		or frappe.get_meta(invoice.doctype).default_print_format
		or "Standard"
	)
	try:
		content = _print_pdf(invoice, print_format)
	except DocumentValidationError as exc:
		exc.context["print_format"] = print_format
		raise
	except Exception as exc:
		raise DocumentValidationError(
			"PDF_GENERATION_FAILED",
			_("Unable to generate the Sales Invoice PDF: {0}").format(str(exc)),
			{"print_format": print_format},
		) from exc
	return f"{invoice.name}.pdf", _as_bytes(content), "Generated Sales Invoice PDF"


def _invoice_number(invoice: NormalizedInvoice, settings) -> str:
	if (
		invoice.doctype == "Purchase Invoice"
		and settings.purchase_belegnr_source == "Supplier Invoice Number"
	):
		return invoice.bill_no or invoice.name
	return invoice.name


def _context(
	invoice: NormalizedInvoice,
	settings,
	original_filename: str,
	attachment_no: int,
	extension: str,
) -> dict:
	return {
		"company": invoice.company,
		"voucher_type": invoice.doctype,
		"voucher_type_code": invoice.voucher_type_code,
		"voucher_name": invoice.name,
		"invoice_number": _invoice_number(invoice, settings),
		"external_invoice_number": invoice.bill_no or "",
		"bill_no": invoice.bill_no or "",
		"posting_date_yyyymmdd": invoice.posting_date.strftime("%Y%m%d"),
		"party": invoice.party,
		"party_name": invoice.party_name,
		"return_against": invoice.return_against or "",
		"attachment_no": attachment_no,
		"original_stem": PurePath(original_filename).stem,
		"extension": extension.lstrip(".").lower(),
	}


def collect_attachments(
	invoice: NormalizedInvoice,
	settings,
	encoding: str,
	delimiter: str,
	used_names: set[str],
) -> list[AttachmentPayload]:
	sources: list[tuple[str, bytes, str]] = []
	for file_doc in _source_attachments(invoice):
		if not file_doc.has_permission("read"):
			raise frappe.PermissionError
		try:
			content = _as_bytes(file_doc.get_content(encodings=[]))
		except Exception as exc:
			raise DocumentValidationError(
				"ATTACHMENT_UNREADABLE",
				_("Unable to read attachment {0}: {1}").format(file_doc.file_name, str(exc)),
				{"file": file_doc.name},
			) from exc
		sources.append((file_doc.file_name, content, file_doc.name))

	if not sources and invoice.doctype == "Sales Invoice" and settings.generate_sales_invoice_pdf:
		sources.append(_generated_pdf(invoice, settings))

	required = (
		settings.require_sales_attachment
		if invoice.doctype == "Sales Invoice"
		else settings.require_purchase_attachment
	)
	if required and not sources:
		message = (
			_("Purchase Invoice {0} requires a file in BMD Voucher.").format(invoice.name)
			if invoice.doctype == "Purchase Invoice"
			else _("{0} {1} requires an attachment.").format(_(invoice.doctype), invoice.name)
		)
		raise DocumentValidationError(
			"ATTACHMENT_REQUIRED",
			message,
		)

	allowed_extensions = settings.normalized_extensions
	allowed_mime_types = settings.normalized_mime_types
	max_size = int(settings.max_file_size_mb) * 1024 * 1024
	filename_template = settings.document_filename_template
	if invoice.doctype == "Purchase Invoice":
		purchase_template = getattr(settings, "purchase_document_filename_template", None)
		if purchase_template and purchase_template.strip():
			filename_template = purchase_template
	result: list[AttachmentPayload] = []
	for attachment_no, (original_filename, content, source_file) in enumerate(sources, start=1):
		if not content:
			raise DocumentValidationError(
				"ATTACHMENT_EMPTY", _("Attachment {0} is empty.").format(original_filename)
			)
		if len(content) > max_size:
			raise DocumentValidationError(
				"ATTACHMENT_TOO_LARGE",
				_("Attachment {0} exceeds {1} MB.").format(original_filename, settings.max_file_size_mb),
			)
		extension = safe_extension(original_filename)
		if extension.lstrip(".").lower() not in allowed_extensions:
			raise DocumentValidationError(
				"ATTACHMENT_EXTENSION_NOT_ALLOWED",
				_("Attachment extension {0} is not allowed.").format(extension),
			)
		mime_type = _detected_mime(content, original_filename)
		if mime_type.lower() not in allowed_mime_types:
			raise DocumentValidationError(
				"ATTACHMENT_MIME_NOT_ALLOWED",
				_("Attachment MIME type {0} is not allowed.").format(mime_type),
			)
		if not _extension_matches_mime(extension, mime_type):
			raise DocumentValidationError(
				"ATTACHMENT_MIME_MISMATCH",
				_("Attachment extension {0} does not match MIME type {1}.").format(extension, mime_type),
			)
		stem = render_filename_stem(
			filename_template,
			_context(invoice, settings, original_filename, attachment_no, extension),
		)
		active_delimiter = "\t" if delimiter == "\\t" else delimiter
		stem = stem.replace(active_delimiter, "-")
		export_name = unique_export_filename(stem, extension, used_names, encoding)
		result.append(
			AttachmentPayload(
				export_name=export_name,
				content=content,
				sha256=hashlib.sha256(content).hexdigest(),
				source_file=source_file,
				mime_type=mime_type,
			)
		)
	return result
