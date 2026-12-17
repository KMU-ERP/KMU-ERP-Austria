"""Prepare native document metadata on a disposable print copy.

The shared HTML field template renders the saved ERPNext tax details.
This hook only prepares metadata, document numbers and supplier part numbers.
"""

import json
import re
from copy import copy

import frappe

from kmu_erp_austria.setup.print_formats import TAX_SUMMARY_LINK

PRINT_FORMAT_DOCTYPES = {
	"Angebot - KMU ERP Austria": "Quotation",
	"Ausgangsrechnung - KMU ERP Austria": "Sales Invoice",
	"Auftrag - KMU ERP Austria": "Sales Order",
	"Lieferschein - KMU ERP Austria": "Delivery Note",
	"Pickliste - KMU ERP Austria": "Pick List",
	"Dropshipping - KMU ERP Austria": "Purchase Order",
	"Bestellung - KMU ERP Austria": "Purchase Order",
}
NATIVE_BUILDER_HEADING = re.compile(
	r'<div class="print-heading">\s*<h2><div>[^<>{}]+</div><br>'
	r'<small class="sub-heading">\{\{\s*_\(doc\.name\)\s*\}\}</small>\s*</h2></div>'
)


def _builder_layout(print_format):
	"""Leave preserved legacy/custom layouts outside the preparation boundary."""
	if (
		print_format.get("custom_format")
		or not print_format.get("print_format_builder")
		or print_format.get("print_format_builder_beta")
	):
		return None
	format_data = print_format.get("format_data") or ""
	try:
		layout = json.loads(format_data)
	except TypeError, ValueError:
		return None
	if not isinstance(layout, list) or any(not isinstance(field, dict) for field in layout):
		return None
	if (
		layout
		and layout[0].get("fieldname") == "print_heading_template"
		and layout[0].get("fieldtype") == "Custom HTML"
		and isinstance(heading := layout[0].get("options"), str)
		and NATIVE_BUILDER_HEADING.fullmatch(heading)
	):
		# The native Builder adds this heading whenever it saves. Frappe has
		# already removed it from the body layout and passed it separately in
		# args["print_heading_template"]. Keep that header and its Jinja intact.
		layout = layout[1:]
	body_fields = [
		field
		for field in layout
		if not (
			field.get("fieldname") == "_custom_html"
			and field.get("fieldtype") in {"HTML", "Custom HTML"}
			and field.get("options") == TAX_SUMMARY_LINK
		)
	]
	body_data = json.dumps(body_fields)
	if (
		"{{" in body_data
		or "{%" in body_data
		or any(field.get("fieldtype") in {"HTML", "Custom HTML"} for field in body_fields)
	):
		return None
	return layout


def _has_document_number(layout):
	"""Recognize the editable native system field used above the document dates.

	The classic Builder omits fieldtype when saving an ordinary field. System
	fields have no DocField metadata, so restore their standard Data component
	on this parsed print layout only.
	"""
	number_fields = [field for field in layout if field.get("fieldname") == "name"]
	if len(number_fields) != 1 or number_fields[0].get("fieldtype") not in (None, "Data", "Link"):
		return False
	number_fields[0]["fieldtype"] = "Data"
	return True


def _supplier_part_numbers(doc, layout):
	"""Use stored order numbers first, then the selected supplier's Item records."""
	if doc.doctype != "Purchase Order" or not doc.get("supplier"):
		return {}
	if not any(
		field.get("fieldname") == "items"
		and any(
			isinstance(column, dict) and column.get("fieldname") == "supplier_part_no"
			for column in field.get("visible_columns") or []
		)
		for field in layout
	):
		return {}
	item_codes = sorted(
		{
			row.get("item_code")
			for row in doc.get("items") or []
			if row.get("item_code") and not row.get("supplier_part_no")
		}
	)
	if not item_codes:
		return {}
	part_numbers = {}
	for row in frappe.get_all(
		"Item Supplier",
		filters={
			"parenttype": "Item",
			"parentfield": "supplier_items",
			"supplier": doc.supplier,
			"parent": ["in", item_codes],
		},
		fields=["parent", "supplier_part_no"],
		order_by="idx asc, name asc",
	):
		if row.get("supplier_part_no"):
			part_numbers.setdefault(row.parent, row.supplier_part_no)
	return part_numbers


def _copy_items_with_supplier_numbers(print_doc, doc, part_numbers):
	"""Keep native child rows and their parent references entirely on the copy."""
	items = []
	for source in doc.get("items") or []:
		row = copy(source)
		row.meta = source.__dict__.get("meta") or frappe.get_meta(source.doctype)
		row.flags = copy(source.flags)
		if not row.get("supplier_part_no"):
			row.supplier_part_no = part_numbers.get(row.get("item_code"))
		items.append(row)
	print_doc.set("items", items)


def pdf_body_html(template, args, print_format=None, **kwargs):
	"""Scope preparation to our Builder formats, then use Frappe's renderer."""
	from frappe.utils.pdf import pdf_body_html as render_native
	from frappe.www.printview import make_layout

	doc = args["doc"]
	if (
		not print_format
		or PRINT_FORMAT_DOCTYPES.get(print_format.name) != doc.doctype
		or (layout := _builder_layout(print_format)) is None
	):
		return render_native(template, args, print_format=print_format, **kwargs)

	has_document_number = _has_document_number(layout)
	supplier_part_numbers = _supplier_part_numbers(doc, layout)
	if not has_document_number and not supplier_part_numbers:
		return render_native(template, args, print_format=print_format, **kwargs)

	print_doc = copy(doc)
	# BaseDocument.__getstate__ drops cached metadata when copy() runs. Reuse
	# the original metadata, while keeping mutable render state independent.
	print_doc.meta = doc.meta
	print_doc.flags = copy(doc.flags)
	print_doc.print_templates = dict(doc.get("print_templates") or {})
	if has_document_number:
		# The native heading checks for None explicitly: an empty subheading
		# removes the ID from the header, retaining it only in the labeled field.
		print_doc.sub_heading = ""
	if supplier_part_numbers:
		_copy_items_with_supplier_numbers(print_doc, doc, supplier_part_numbers)
	if not doc.get("select_print_heading"):
		if print_format.name == "Dropshipping - KMU ERP Austria":
			print_doc.print_heading = "Dropshipping"
		elif print_format.name == "Auftrag - KMU ERP Austria":
			print_doc.print_heading = "Auftrag"
		elif print_format.name == "Bestellung - KMU ERP Austria":
			print_doc.print_heading = "Bestellung"
	print_args = dict(args, doc=print_doc)
	print_args["layout"] = make_layout(print_doc, print_doc.meta, layout)
	return render_native(template, print_args, print_format=print_format, **kwargs)
