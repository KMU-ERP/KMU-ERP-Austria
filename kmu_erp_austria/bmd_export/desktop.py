from __future__ import annotations

import json

import frappe
from frappe.utils import cint


SETTINGS_DOCTYPE = "BMD Module Settings"
VISIBILITY_FIELD = "show_bmd_export_on_desk"
BMD_SIDEBAR = "BMD Export"


def show_bmd_export_on_desk() -> bool:
	# Read the raw singleton value: an unsaved Check field is otherwise cast to 0.
	value = frappe.db.get_singles_dict(SETTINGS_DOCTYPE).get(VISIBILITY_FIELD)
	return True if value is None or value == "" else bool(cint(value))


def ensure_bmd_desktop_settings() -> None:
	"""Initialize once and restore visibility after standard Desk JSON is imported."""
	values = frappe.db.get_singles_dict(SETTINGS_DOCTYPE)
	if values.get(VISIBILITY_FIELD) in (None, ""):
		frappe.db.set_single_value(SETTINGS_DOCTYPE, VISIBILITY_FIELD, 1)
	apply_bmd_desktop_visibility(show_bmd_export_on_desk())


def apply_bmd_desktop_visibility(visible: bool) -> None:
	hidden = int(not visible)
	for icon_name in frappe.get_all(
		"Desktop Icon",
		filters={"link_type": "Workspace Sidebar", "link_to": BMD_SIDEBAR},
		pluck="name",
	):
		# Saving a standard Desktop Icon exports its JSON in developer mode.
		frappe.db.set_value("Desktop Icon", icon_name, "hidden", hidden, update_modified=False)

	# Frappe's desktop uses saved copies of icons rather than the current icon record.
	for row in frappe.get_all("Desktop Layout", fields=["name", "layout"]):
		layout = _updated_layout(row.layout, visible)
		if layout is not None:
			frappe.db.set_value("Desktop Layout", row.name, "layout", layout, update_modified=False)

	# Invalidate for every user after commit, when rebuilt boot data can see the change.
	frappe.db.after_commit.add(clear_bmd_desktop_cache)


def enforce_bmd_desktop_layout_visibility(doc, method=None) -> None:
	"""Keep a layout saved from an already-open Desk consistent with the global setting."""
	layout = _updated_layout(doc.get("layout"), show_bmd_export_on_desk())
	if layout is not None:
		doc.layout = layout


def _updated_layout(value, visible: bool) -> str | None:
	try:
		layout = json.loads(value) if isinstance(value, str) else value
	except (TypeError, ValueError):
		return None
	if not isinstance(layout, list):
		return None

	hidden = int(not visible)
	changed = False
	for icon in layout:
		if (
			isinstance(icon, dict)
			and icon.get("link_type") == "Workspace Sidebar"
			and icon.get("link_to") == BMD_SIDEBAR
			and icon.get("hidden") != hidden
		):
			icon["hidden"] = hidden
			changed = True
	return json.dumps(layout, ensure_ascii=False) if changed else None


def clear_bmd_desktop_cache() -> None:
	frappe.cache.delete_key("desktop_icons")
	frappe.cache.delete_key("bootinfo")
