"""Prepare native Builder fields on a disposable copy of the print document.

Saved ERPNext tax details contain the effective item rates and company-currency
amounts. The tax account row itself can have a zero placeholder rate. Printing
must therefore aggregate the saved details, never recalculate or save a voucher.
Document numbers and missing supplier part numbers also remain print-only.
"""

import json
import re
from collections import defaultdict
from copy import copy
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

import frappe

PRINT_FORMAT_DOCTYPES = {
	"Angebot - KMU ERP Austria": "Quotation",
	"Ausgangsrechnung - KMU ERP Austria": "Sales Invoice",
	"Auftrag - KMU ERP Austria": "Sales Order",
	"Lieferschein - KMU ERP Austria": "Delivery Note",
	"Pickliste - KMU ERP Austria": "Pick List",
	"Dropshipping - KMU ERP Austria": "Purchase Order",
	"Bestellung - KMU ERP Austria": "Purchase Order",
}
PERCENTAGE_CHARGES = {"On Net Total", "On Previous Row Amount", "On Previous Row Total"}
ZERO_TAX_DESCRIPTIONS = {
	"EU Dienstleistung Verkauf": "Reverse Charge: Steuerschuldnerschaft des Leistungsempfängers",
	"EU Waren Verkauf": "Steuerfreie innergemeinschaftliche Lieferung",
}
TRAILING_RATE = re.compile(r"\s*\(?\d+(?:[.,]\d+)?\s*%\)?\s*$")


def _decimal(value):
	try:
		value = Decimal(str(value))
	except (InvalidOperation, TypeError, ValueError):
		return None
	return value if value.is_finite() else None


def _mapping(value):
	if isinstance(value, dict):
		return value
	try:
		value = json.loads(value or "{}")
	except (ValueError, TypeError):
		return {}
	return value if isinstance(value, dict) else {}


def _precision(doc):
	precision = doc.precision("tax_amount_after_discount_amount", "taxes")
	return precision if precision is not None else 2


def _allocate(buckets, target, precision):
	"""Keep each row's saved discounted total exactly, including currency cents.

	Scaling also handles legacy detail snapshots recorded before a document
	discount. Largest remainders distribute rounding between the effective rates.
	"""
	quantum = Decimal(1).scaleb(-precision)
	target = target.quantize(quantum, rounding=ROUND_HALF_UP)
	# ERPNext can place a rounding adjustment on the last item detail even
	# when that item is exempt. A zero-rate bucket must still carry no tax.
	buckets = {rate: amount if rate else Decimal(0) for rate, amount in buckets.items()}
	total = sum(buckets.values(), Decimal(0))
	if total:
		raw = {rate: amount * target / total for rate, amount in buckets.items()}
	else:
		raw = dict(buckets)
		if target:
			# An inconsistent legacy snapshot must not invent a percentage split.
			return None
	amounts = {rate: amount.quantize(quantum, rounding=ROUND_HALF_UP) for rate, amount in raw.items()}
	remainder = target - sum(amounts.values(), Decimal(0))
	while remainder:
		step = quantum if remainder > 0 else -quantum
		best = max((rate for rate in amounts if rate), key=lambda rate: (raw[rate] - amounts[rate]) * step)
		amounts[best] += step
		remainder -= step
	return amounts


def _detail_buckets(doc, tax, conversion_rate):
	"""Prefer persisted details; transient calculation rows cover unsaved prints."""
	buckets = defaultdict(Decimal)
	for detail in doc.get("item_wise_tax_details") or []:
		if not tax.get("name") or detail.get("tax_row") != tax.get("name"):
			continue
		rate, amount = _decimal(detail.get("rate")), _decimal(detail.get("amount"))
		if rate is not None and amount is not None:
			buckets[rate] += amount / conversion_rate
	if buckets:
		return dict(buckets)
	for detail in doc.get("_item_wise_tax_details") or []:
		referenced_tax = detail.get("tax")
		if referenced_tax is not tax and not (
			referenced_tax and tax.get("name") and referenced_tax.get("name") == tax.get("name")
		):
			continue
		rate, amount = _decimal(detail.get("rate")), _decimal(detail.get("amount"))
		if rate is not None and amount is not None:
			buckets[rate] += amount / conversion_rate
	return dict(buckets)


def _legacy_buckets(doc, tax):
	"""Use saved snapshots only, not mutable Item Tax Templates or Account rates."""
	buckets = defaultdict(Decimal)
	# ERPNext versions before Item Wise Tax Detail stored transaction-currency
	# [effective rate, amount] pairs on each tax row, keyed by item code.
	for detail in _mapping(tax.get("item_wise_tax_detail")).values():
		if not isinstance(detail, (list, tuple)) or len(detail) < 2:
			continue
		rate, amount = _decimal(detail[0]), _decimal(detail[1])
		if rate is not None and amount is not None:
			buckets[rate] += amount
	if buckets or tax.get("charge_type") != "On Net Total":
		return dict(buckets)
	for item in doc.get("items") or []:
		if doc.doctype == "Quotation" and item.get("is_alternative"):
			continue
		mapping = _mapping(item.get("item_tax_rate"))
		rate = _decimal(mapping.get(tax.get("account_head"), tax.get("rate")))
		amount = _decimal(item.get("net_amount"))
		if rate is None or amount is None:
			continue
		# A nominal zero is a placeholder when no saved item override exists.
		# It cannot identify the effective rate of a nonzero tax amount.
		if not rate and tax.get("account_head") not in mapping:
			continue
		buckets[rate] += amount * rate / 100
	return dict(buckets)


def _zero_tax_description(doc):
	category = str(doc.get("tax_category") or "").strip()
	if category in ZERO_TAX_DESCRIPTIONS:
		return ZERO_TAX_DESCRIPTIONS[category]
	if re.search(r"\breverse\s*charge\b|\brc\b", category, flags=re.IGNORECASE):
		return "Reverse Charge: Steuerschuldnerschaft des Leistungsempfängers"
	return None


def _description(tax, rate):
	description = str(tax.get("description") or "Steuern und Abgaben").strip()
	if rate is None:
		return description
	description = TRAILING_RATE.sub("", description).rstrip(" \u2013-:")
	rate_text = format(rate.normalize(), "f").replace(".", ",")
	return f"{description} ({rate_text}%)"


def get_print_tax_rows(doc):
	"""Return native tax-table values, grouped by account, description and rate."""
	precision = _precision(doc)
	conversion_rate = _decimal(doc.get("conversion_rate")) or Decimal(1)
	if conversion_rate <= 0:
		conversion_rate = Decimal(1)
	groups = {}
	zero_description = _zero_tax_description(doc)
	for tax in doc.get("taxes") or []:
		if tax.get("category") == "Valuation":
			continue
		amount = _decimal(tax.get("tax_amount_after_discount_amount"))
		if amount is None:
			amount = _decimal(tax.get("tax_amount")) or Decimal(0)
		if tax.get("add_deduct_tax") == "Deduct":
			amount = -amount
		rate_amounts = None
		if tax.get("charge_type") in PERCENTAGE_CHARGES:
			buckets = _detail_buckets(doc, tax, conversion_rate) or _legacy_buckets(doc, tax)
			if buckets:
				rate_amounts = _allocate(buckets, amount, precision)
			if rate_amounts is None:
				rate = _decimal(tax.get("rate"))
				if rate:
					rate_amounts = {rate: amount}
				elif rate == 0 and amount == 0:
					rate_amounts = {rate: amount}
		if rate_amounts is None:
			rate_amounts = {None: amount}
		for rate, rate_amount in rate_amounts.items():
			description = _description(tax, rate)
			if rate == 0 and rate_amount == 0 and zero_description:
				description = f"{zero_description} (0%)"
			# Preserve regimes/countries and genuine charges, even when their
			# rates coincide. Repeated rows for cost centres can be combined.
			key = (
				tax.get("account_head"),
				description,
				tax.get("charge_type"),
				tax.get("add_deduct_tax"),
				rate,
			)
			if key not in groups:
				groups[key] = {
					"description": description,
					"account_head": tax.get("account_head"),
					"charge_type": tax.get("charge_type"),
					"rate": float(rate or 0),
					"tax_amount_after_discount_amount": Decimal(0),
				}
			groups[key]["tax_amount_after_discount_amount"] += rate_amount
	rows = list(groups.values())
	if zero_description and not any(
		row["description"] == f"{zero_description} (0%)" and not row["tax_amount_after_discount_amount"]
		for row in rows
	):
		# Tax-free regimes have no VAT account row in the bundled templates.
		# Genuine additional charges must not suppress their explicit notice.
		rows.append(
			{
				"description": f"{zero_description} (0%)",
				"rate": 0,
				"tax_amount_after_discount_amount": Decimal(0),
			}
		)
	for index, row in enumerate(rows, 1):
		amount = row["tax_amount_after_discount_amount"]
		row.update(
			idx=index,
			currency=doc.get("currency"),
			tax_amount_after_discount_amount=float(amount),
			tax_amount=float(amount),
			base_tax_amount_after_discount_amount=float(amount * conversion_rate),
			base_tax_amount=float(amount * conversion_rate),
		)
	return rows


def _builder_layout(print_format):
	"""Leave preserved legacy/custom layouts outside the preparation boundary."""
	if (
		print_format.get("custom_format")
		or not print_format.get("print_format_builder")
		or print_format.get("print_format_builder_beta")
	):
		return None
	format_data = print_format.get("format_data") or ""
	if "{{" in format_data or "{%" in format_data:
		return None
	try:
		layout = json.loads(format_data)
	except (TypeError, ValueError):
		return None
	if not isinstance(layout, list) or any(
		not isinstance(field, dict) or field.get("fieldtype") in {"HTML", "Custom HTML"} for field in layout
	):
		return None
	return layout


def _has_tax_summary(layout):
	"""Only replace tax rows for the dedicated two-column native summary."""
	tax_fields = [field for field in layout if field.get("fieldname") == "taxes"]
	if len(tax_fields) != 1:
		return False
	columns = tax_fields[0].get("visible_columns") or []
	return all(isinstance(column, dict) for column in columns) and [
		column.get("fieldname") for column in columns
	] == ["description", "tax_amount_after_discount_amount"]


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
	has_tax_summary = _has_tax_summary(layout)
	supplier_part_numbers = _supplier_part_numbers(doc, layout)
	if not has_document_number and not has_tax_summary and not supplier_part_numbers:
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
	if has_tax_summary:
		print_doc.print_templates.pop("taxes", None)
		print_doc.set("taxes", get_print_tax_rows(doc))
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
