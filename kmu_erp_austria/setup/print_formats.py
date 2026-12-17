"""Maintain native print formats without fixture reloads or overwriting edits."""

import json
from copy import deepcopy
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from pathlib import Path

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
	"print_format_tax_table_defaults.json",
	"print_format_native_tax_defaults.json",
)
JSON_RESOURCES = {"print_formats.json", *PREVIOUS_DEFAULT_RESOURCES}
PRINT_FORMAT_RENAMES = {"Auftragsbestätigung - KMU ERP Austria": "Auftrag - KMU ERP Austria"}
# Recognize the retired app HTML without retaining its renderer or source file.
# Any customer edit changes this digest and stays outside the migration boundary.
LEGACY_TAX_SUMMARY_DIGEST = "2a4de9c1427c393bc4f02d69dff95aa54f1d549e17121de23ce1f9b8b1cea8d9"
TAX_SUMMARY_TEMPLATE = "KMU Steuerübersicht"
TAX_SUMMARY_LINK = (
	"<!-- KMU_TAX_SUMMARY_LINK_V1 -->\n"
	"{{ frappe.render_template(frappe.db.get_value('Print Format Field Template', "
	"'KMU Steuerübersicht', 'template'), {'doc': doc}) }}"
)
# Add earlier bundled template digests here when shipping a template revision.
# Existing customer HTML is never overwritten by fixture reloads.
PREVIOUS_TAX_TEMPLATE_DIGESTS = {
	LEGACY_TAX_SUMMARY_DIGEST,
	"e87ad7b69c91dd956c11f69c37881d36a1d7fadab407fda648eaa14bce87a967",
	"6a5796165ca40ccd576b36816e7bd5fbefd79a9ec33290a4337679d3bc6726e3",
}


def _ensure_tax_summary_template():
	"""Seed the editable shared field template before any layout references it."""
	template_path = Path(
		frappe.get_app_path("kmu_erp_austria", "templates", "print_formats", "kmu_tax_summary.html")
	)
	html = template_path.read_text(encoding="utf-8")
	values = {
		"doctype": "Print Format Field Template",
		"name": TAX_SUMMARY_TEMPLATE,
		"document_type": None,
		"field": None,
		"standard": 0,
		"module": "Kmu Erp Austria",
		"template": html,
	}
	if not frappe.db.exists("Print Format Field Template", TAX_SUMMARY_TEMPLATE):
		frappe.get_doc(values).insert(ignore_permissions=True)
		return True
	doc = frappe.get_doc("Print Format Field Template", TAX_SUMMARY_TEMPLATE)
	if doc.get("standard") or doc.get("document_type") or doc.get("field"):
		click.echo(
			f"  Preserving field template '{TAX_SUMMARY_TEMPLATE}': its scope or source is customized."
		)
		return False
	current = doc.get("template") or ""
	if current != html:
		if sha256(current.strip().encode()).hexdigest() in PREVIOUS_TAX_TEMPLATE_DIGESTS:
			doc.set("template", html)
			doc.save(ignore_permissions=True)
		else:
			click.echo(f"  Preserving field template '{TAX_SUMMARY_TEMPLATE}': its HTML has been customized.")
	return True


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
		except InvalidOperation, ValueError:
			return value
	if field.fieldname == "format_data" and value:
		try:
			return json.loads(value)
		except TypeError, ValueError:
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


def _tax_summary_link(definition):
	"""Find the bundled reference, without copying the shared HTML into layouts."""
	try:
		layout = json.loads(definition.get("format_data") or "[]")
	except TypeError, ValueError:
		return None
	if not isinstance(layout, list):
		return None
	fields = [
		field
		for field in layout
		if isinstance(field, dict)
		and field.get("fieldname") == "_custom_html"
		and field.get("fieldtype") == "HTML"
		and field.get("options") == TAX_SUMMARY_LINK
	]
	return fields[0] if len(fields) == 1 else None


def _is_previous_native_tax_field(field):
	"""Recognize our native tax fields after an ordinary Builder save."""
	name = field.get("fieldname")
	if field.get("print_hide") not in (None, "", 0, "0"):
		return False
	if name == "total_taxes_and_charges":
		return (
			set(field) <= {"fieldname", "fieldtype", "print_hide", "label"}
			and field.get("fieldtype") in (None, "Currency")
			and field.get("label") in (None, "", "Steuern gesamt", "Steuern und Abgaben")
		)
	if name == "other_charges_calculation":
		return (
			set(field) <= {"fieldname", "fieldtype", "print_hide", "label", "nolabel"}
			and field.get("fieldtype") in (None, "Text Editor")
			and field.get("label") in (None, "", "Steuerdetails je Artikel")
			and field.get("nolabel") in (None, "", 0, "0", 1, "1")
		)
	return False


def _is_previous_tax_summary(field):
	return (
		field.get("fieldname") == "_custom_html"
		and field.get("fieldtype") in {"HTML", "Custom HTML"}
		and isinstance(source := field.get("options"), str)
		and sha256(source.strip().encode()).hexdigest() == LEGACY_TAX_SUMMARY_DIGEST
	)


def _is_previous_tax_table(field):
	"""Recognize the app's two-column table, including a Builder round trip."""
	if (
		field.get("fieldname") != "taxes"
		or field.get("fieldtype") not in (None, "Table")
		or field.get("print_hide") not in (None, "", 0, "0")
		or field.get("label") not in (None, "", "Steuern und Abgaben")
		or not set(field) <= {"fieldname", "fieldtype", "print_hide", "label", "visible_columns"}
	):
		return False
	columns = field.get("visible_columns")
	return (
		isinstance(columns, list)
		and len(columns) == 2
		and all(isinstance(column, dict) for column in columns)
		and [column.get("fieldname") for column in columns]
		== ["description", "tax_amount_after_discount_amount"]
		and [column.get("print_width") for column in columns] == ["70%", "25%"]
		and all(column.get("print_hide") in (None, "", 0, "0") for column in columns)
		and all(
			set(column) <= {"fieldname", "print_width", "print_hide", "label"}
			and column.get("label") in (None, "", label)
			for column, label in zip(columns, ("Steuer / Abgabe", "Steuerbetrag"), strict=True)
		)
	)


def _upgrade_tax_display(doc, definition):
	"""Link the shared HTML in recognized app tax sections only.

	Builder saves and unrelated customer edits prevent a full seed match. Keep
	those layouts intact except for the native tax pair, old tax table or
	unchanged app HTML. Customer-edited tax components remain outside the boundary.
	"""
	link = _tax_summary_link(definition)
	if (
		doc.get("doc_type") != definition.get("doc_type")
		or doc.get("custom_format")
		or not doc.get("print_format_builder")
		or doc.get("print_format_builder_beta")
		or not link
	):
		return False
	try:
		layout = json.loads(doc.get("format_data") or "[]")
	except TypeError, ValueError:
		return False
	if not isinstance(layout, list) or any(not isinstance(field, dict) for field in layout):
		return False
	if any("KMU_TAX_SUMMARY_LINK_V1" in str(field.get("options") or "") for field in layout):
		return False
	tax_fields = [
		(index, field)
		for index, field in enumerate(layout)
		if field.get("fieldname") == "taxes" or "KMU_TAX_SUMMARY_V1" in str(field.get("options") or "")
	]
	native = [
		(index, field)
		for index, field in enumerate(layout)
		if field.get("fieldname") in {"other_charges_calculation", "total_taxes_and_charges"}
	]
	if any(not _is_previous_native_tax_field(field) for _, field in native):
		return False
	if tax_fields:
		if (
			len(tax_fields) != 1
			or not (_is_previous_tax_table(tax_fields[0][1]) or _is_previous_tax_summary(tax_fields[0][1]))
			or any(field.get("fieldname") == "total_taxes_and_charges" for _, field in native)
		):
			return False
		target = tax_fields[0][0]
	elif len(native) == 2 and {field["fieldname"] for _, field in native} == {
		"other_charges_calculation",
		"total_taxes_and_charges",
	}:
		target = next(index for index, field in native if field["fieldname"] == "total_taxes_and_charges")
	else:
		return False
	layout[target] = deepcopy(link)
	layout = [field for field in layout if field.get("fieldname") != "other_charges_calculation"]
	doc.set("format_data", json.dumps(layout, ensure_ascii=False))
	return True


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
	"""Seed formats and upgrade recognized app layouts or their tax component.

	Native fixture import force-deletes and reloads documents. Keeping these seeds
	in data/ lets updates retain edited layouts and their document identities.
	The shared HTML is seeded once, while tax upgrades preserve unrelated edits.
	"""
	template_ready = _ensure_tax_summary_template()
	previous = {}
	for filename in PREVIOUS_DEFAULT_RESOURCES:
		for row in _read_formats(filename):
			name = PRINT_FORMAT_RENAMES.get(row["name"], row["name"])
			previous.setdefault(name, []).append(row)
	for definition in _read_formats("print_formats.json"):
		name = definition["name"]
		if not template_ready and _tax_summary_link(definition):
			click.echo(f"  Preserving print format '{name}': its shared field template is unavailable.")
			continue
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
			if _upgrade_tax_display(doc, definition):
				doc.save(ignore_permissions=True)
				continue
			click.echo(f"  Preserving print format '{name}': its layout or settings have been customized.")
			continue
		for key, value in definition.items():
			if key not in DOCUMENT_FIELDS and doc.meta.get_field(key):
				doc.set(key, value)
		doc.save(ignore_permissions=True)
