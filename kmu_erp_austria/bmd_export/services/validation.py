from __future__ import annotations

import json
from datetime import date

import frappe
from frappe import _
from frappe.utils import getdate


def _unique_keys(pairs):
	data = dict(pairs)
	if len(data) != len(pairs):
		raise ValueError
	return data


def _invalid_constant(_value):
	raise ValueError


def json_object(value: str | dict | None, label: str) -> dict:
	"""Decode nested API parameters without passing user strings to orjson."""
	if isinstance(value, str):
		try:
			value = json.loads(value, object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
		except (ValueError, RecursionError):
			frappe.throw(_("{0} must be a JSON object.").format(label))
	if value is None:
		return {}
	if not isinstance(value, dict):
		frappe.throw(_("{0} must be a JSON object.").format(label))
	return dict(value)


def validate_date_range(valid_from: date | None, valid_to: date | None) -> None:
	if valid_from and valid_to and valid_from > valid_to:
		frappe.throw(_("Valid From must not be later than Valid To."))


def validate_account_number(value: str, label: str = "BMD Account") -> str:
	value = (value or "").strip()
	if not value or len(value) > 10 or not value.isdigit():
		frappe.throw(_("{0} must contain 1 to 10 digits.").format(_(label)))
	return value


def validate_link_company(doctype: str, name: str | None, company: str, field_label: str) -> None:
	if not name:
		return
	linked_company = frappe.db.get_value(doctype, name, "company")
	if linked_company and linked_company != company:
		frappe.throw(_("{0} belongs to another company.").format(field_label))


def overlapping_mapping_exists(doc, identifying_filters: dict, *, for_update: bool = False) -> bool:
	filters = {
		"name": ["!=", doc.name or ""],
		"company": doc.company,
		"active": 1,
		"priority": doc.priority or 0,
		**identifying_filters,
	}
	query_args = {"filters": filters, "fields": ["valid_from", "valid_to"]}
	rows = (
		frappe.get_all(doc.doctype, run=False, **query_args).for_update().run(as_dict=True)
		if for_update
		else frappe.get_all(doc.doctype, **query_args)
	)
	for row in rows:
		left_start = getdate(doc.valid_from) if doc.valid_from else date.min
		left_end = getdate(doc.valid_to) if doc.valid_to else date.max
		right_start = getdate(row.valid_from) if row.valid_from else date.min
		right_end = getdate(row.valid_to) if row.valid_to else date.max
		if left_start <= right_end and right_start <= left_end:
			return True
	return False
