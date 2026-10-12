"""Maintain native print formats without fixture reloads or overwriting edits."""

import json
from decimal import Decimal, InvalidOperation

import click
import frappe

DOCUMENT_FIELDS = {"doctype", "name", "docstatus", "modified", "creation", "owner", "modified_by", "idx"}
NUMBER_FIELDS = {"Check", "Int", "Float", "Currency", "Percent"}
LEGACY_BOOLEAN_FIELDS = {"align_labels_right", "line_breaks", "show_section_headings"}
PREVIOUS_DEFAULT_RESOURCES = (
	"print_format_legacy_defaults.json",
	"print_format_previous_defaults.json",
	"print_format_builder_defaults.json",
	"print_format_neutral_defaults.json",
	"print_format_numbered_defaults.json",
)
JSON_RESOURCES = {"print_formats.json", *PREVIOUS_DEFAULT_RESOURCES}
PRINT_FORMAT_RENAMES = {"Auftragsbestätigung - KMU ERP Austria": "Auftrag - KMU ERP Austria"}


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


def _is_known_default(doc, definition, baselines):
	# Historical imports sometimes retained the original ownership flags.
	legacy_flags = {key: baselines[0][key] for key in ("standard", "module")} if baselines else {}
	known_defaults = [definition, *baselines]
	known_defaults += [{**row, **legacy_flags} for row in known_defaults]
	return any(_matches_format(doc, row) for row in known_defaults)


def _rename_default_references(old_name, new_name):
	# Native Print Format.after_rename updates its own Property Setter; also
	# repair direct DocType Data values and other exact default references.
	frappe.db.set_value(
		"DocType",
		{"default_print_format": old_name},
		"default_print_format",
		new_name,
		update_modified=False,
	)
	frappe.db.set_value(
		"Property Setter",
		{"doctype_or_field": "DocType", "property": "default_print_format", "value": old_name},
		"value",
		new_name,
		update_modified=False,
	)
	frappe.clear_cache()


def _rename_known_default(definition, baselines):
	new_name = definition["name"]
	old_names = [old for old, new in PRINT_FORMAT_RENAMES.items() if new == new_name]
	for old_name in old_names:
		if not frappe.db.exists("Print Format", old_name):
			continue
		doc = frappe.get_doc("Print Format", old_name)
		if not _is_known_default(doc, definition, baselines):
			click.echo(
				f"  Preserving print format '{old_name}': its layout or settings have been customized."
			)
			continue
		# Preserve document identity, versions, links and defaults. Never merge
		# with a target that may be owned or customized by the customer.
		frappe.rename_doc(
			"Print Format",
			old_name,
			new_name,
			force=True,
			show_alert=False,
			rebuild_search=False,
		)
		_rename_default_references(old_name, new_name)
		return


def ensure_print_formats():
	"""Insert missing formats; update only recognizable unchanged app defaults.

	Native fixture import force-deletes and reloads documents. Keeping these seeds
	in data/ lets updates retain edited layouts and their document identities.
	"""
	previous = {}
	for filename in PREVIOUS_DEFAULT_RESOURCES:
		for row in _read_formats(filename):
			name = PRINT_FORMAT_RENAMES.get(row["name"], row["name"])
			previous.setdefault(name, []).append(row)
	for definition in _read_formats("print_formats.json"):
		name = definition["name"]
		baselines = previous.get(name, [])
		if not frappe.db.exists("Print Format", name):
			_rename_known_default(definition, baselines)
		if not frappe.db.exists("Print Format", name):
			values = {key: value for key, value in definition.items() if key not in DOCUMENT_FIELDS}
			frappe.get_doc({"doctype": "Print Format", "name": name, **values}).insert(
				ignore_permissions=True
			)
			continue
		doc = frappe.get_doc("Print Format", name)
		if _matches_format(doc, definition):
			continue
		if not baselines or not _is_known_default(doc, definition, baselines):
			click.echo(f"  Preserving print format '{name}': its layout or settings have been customized.")
			continue
		for key, value in definition.items():
			if key not in DOCUMENT_FIELDS and doc.meta.get_field(key):
				doc.set(key, value)
		doc.save(ignore_permissions=True)
