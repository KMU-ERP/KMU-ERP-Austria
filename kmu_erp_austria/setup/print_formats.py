"""Maintain native print formats without fixture reloads or overwriting edits."""

import json
from decimal import Decimal, InvalidOperation

import click
import frappe

DOCUMENT_FIELDS = {"doctype", "name", "docstatus", "modified", "creation", "owner", "modified_by", "idx"}
NUMBER_FIELDS = {"Check", "Int", "Float", "Currency", "Percent"}
LEGACY_BOOLEAN_FIELDS = {"align_labels_right", "line_breaks", "show_section_headings"}
JSON_RESOURCES = {"print_formats.json", "print_format_legacy_defaults.json"}


def _read_formats(filename):
	if filename not in JSON_RESOURCES:
		raise ValueError("Unknown Print Format setup resource")
	# Only allowlisted bundled resources can reach Frappe's app-path resolver.
	with open(  # nosemgrep: frappe-security-file-traversal
		frappe.get_app_path("kmu_erp_austria", "data", filename), encoding="utf-8"
	) as source:
		return json.load(source)


def _normalized(value, field):
	# Older Print Format metadata represents these checkboxes as Select fields,
	# storing "0"/"1" strings even though exported definitions use numbers.
	if field.fieldtype in NUMBER_FIELDS or field.fieldname in LEGACY_BOOLEAN_FIELDS:
		try:
			return Decimal(str(value or 0))
		except (InvalidOperation, ValueError):
			return value
	if field.fieldname == "format_data" and value:
		try:
			return json.loads(value)
		except (TypeError, ValueError):
			return value
	return value or None


def _matches_format(doc, definition):
	if any(doc.get(field.fieldname) for field in doc.meta.get_custom_fields()):
		return False
	return all(
		_normalized(doc.get(key), field) == _normalized(value, field)
		for key, value in definition.items()
		if key not in DOCUMENT_FIELDS and (field := doc.meta.get_field(key))
	)


def ensure_print_formats():
	"""Insert missing formats; update only recognizable unchanged app defaults.

	Native fixture import force-deletes and reloads documents. Keeping these seeds
	in data/ lets updates retain edited layouts and their document identities.
	"""
	previous = {row["name"]: row for row in _read_formats("print_format_legacy_defaults.json")}
	for definition in _read_formats("print_formats.json"):
		name = definition["name"]
		if not frappe.db.exists("Print Format", name):
			values = {key: value for key, value in definition.items() if key not in DOCUMENT_FIELDS}
			frappe.get_doc({"doctype": "Print Format", "name": name, **values}).insert(
				ignore_permissions=True
			)
			continue
		doc = frappe.get_doc("Print Format", name)
		if _matches_format(doc, definition):
			continue
		legacy = previous.get(name)
		# An earlier app version may already have imported the current layout
		# with the old standard/module flags. That exact shape is also ours.
		current_with_legacy_flags = (
			{**definition, **{key: legacy[key] for key in ("standard", "module")}} if legacy else None
		)
		if not legacy or not (
			_matches_format(doc, legacy) or _matches_format(doc, current_with_legacy_flags)
		):
			click.echo(f"  Preserving print format '{name}': its layout or settings have been customized.")
			continue
		for key, value in definition.items():
			if key not in DOCUMENT_FIELDS and doc.meta.get_field(key):
				doc.set(key, value)
		doc.save(ignore_permissions=True)
