from __future__ import annotations

import json

import frappe
from frappe.utils import cint, flt

SETTINGS_DOCTYPE = "BMD Module Settings"
VISIBILITY_FIELD = "show_bmd_export_on_desk"
BMD_SIDEBAR = "BMD Export"
QUALITY_SIDEBARS = ("Quality", "Quality Management")


def show_bmd_export_on_desk() -> bool:
	# Read the raw singleton value: an unsaved Check field is otherwise cast to 0.
	value = frappe.db.get_singles_dict(SETTINGS_DOCTYPE).get(VISIBILITY_FIELD)
	preference = True if value is None or value == "" else bool(cint(value))
	return preference and bool(frappe.db.exists("BMD Export Settings", {"enabled": 1}))


def ensure_bmd_desktop_settings() -> None:
	"""Initialize once and restore visibility after standard Desk JSON is imported."""
	values = frappe.db.get_singles_dict(SETTINGS_DOCTYPE)
	if values.get(VISIBILITY_FIELD) in (None, ""):
		frappe.db.set_single_value(SETTINGS_DOCTYPE, VISIBILITY_FIELD, 1)
	apply_bmd_desktop_visibility(show_bmd_export_on_desk())


def apply_bmd_desktop_visibility(visible: bool) -> None:
	hidden = int(not visible)
	# Older Desk versions list Workspaces directly; newer ones use Sidebar/Dock.
	if frappe.db.exists("DocType", "Workspace"):
		workspace = frappe.db.get_value("Workspace", BMD_SIDEBAR, ["is_hidden", "sequence_id"], as_dict=True)
		if workspace:
			changes = {}
			if cint(workspace.is_hidden) != hidden:
				changes["is_hidden"] = hidden
			quality_sequence = frappe.db.get_value(
				"Workspace", {"name": ["in", list(QUALITY_SIDEBARS)]}, "sequence_id"
			)
			if quality_sequence is not None:
				sequence = flt(quality_sequence) + 0.1
				if flt(workspace.sequence_id) != sequence:
					changes["sequence_id"] = sequence
			if changes:
				# Saving standard navigation would export site preferences into the app's JSON.
				frappe.db.set_value("Workspace", BMD_SIDEBAR, changes, update_modified=False)

	if frappe.db.exists("DocType", "Desktop Icon"):
		for icon_name in frappe.get_all(
			"Desktop Icon",
			filters={"link_type": "Workspace Sidebar", "link_to": BMD_SIDEBAR},
			pluck="name",
		):
			frappe.db.set_value("Desktop Icon", icon_name, "hidden", hidden, update_modified=False)

	# Frappe's desktop uses saved copies of icons rather than the current icon record.
	if frappe.db.exists("DocType", "Desktop Layout"):
		for row in frappe.get_all("Desktop Layout", fields=["name", "layout"]):
			layout = _updated_layout(row.layout, visible)
			if layout is not None:
				frappe.db.set_value("Desktop Layout", row.name, "layout", layout, update_modified=False)

	# Invalidate for every user after commit, when rebuilt boot data can see the change.
	frappe.db.after_commit.add(clear_bmd_desktop_cache)


def sync_bmd_desktop_visibility(doc=None, method=None) -> None:
	"""Refresh navigation when a company's settings are enabled, disabled or deleted."""
	apply_bmd_desktop_visibility(show_bmd_export_on_desk())


def configure_bmd_navigation(bootinfo) -> None:
	"""Place BMD below Quality, using the navigation payload of the installed Desk."""
	visible = show_bmd_export_on_desk()
	bootinfo.bmd_export_on_desk = visible

	# Early v16 builds the Desk selector from Desktop Icons grouped by app.
	icons = bootinfo.get("desktop_icons")
	if isinstance(icons, list):
		quality = next((icon for icon in icons if icon.get("link_to") in QUALITY_SIDEBARS), None)
		for icon in icons:
			if icon.get("link_type") == "Workspace Sidebar" and icon.get("link_to") == BMD_SIDEBAR:
				icon["hidden"] = int(not visible)
				if "module_sidebars" not in bootinfo:
					icon["app"] = "erpnext"
				if quality:
					icon["idx"] = flt(quality.get("idx")) + 0.1
		icons.sort(key=lambda icon: flt(icon.get("idx")))

	# Sidebar resolution already applies module and entity permissions. Keep that payload,
	# its customizations and canonical routes intact; only arrange the ERPNext rail.
	sidebars = bootinfo.get("module_sidebars")
	if not isinstance(sidebars, dict):
		return
	visible = visible and BMD_SIDEBAR in sidebars
	bmd_entry = {
		"link_type": "Sidebar",
		"link_to": BMD_SIDEBAR,
		"title": "BMD",
		"icon": "bmd-export-duotone",
		"hidden": 0,
	}
	for app in bootinfo.get("app_data") or []:
		entries = app.get("dock")
		if not isinstance(entries, list):
			continue
		app["dock"] = _arrange_bmd_entry(
			entries, bmd_entry if visible and app.get("app_name") == "erpnext" else None
		)
	for app, entries in (bootinfo.get("dock") or {}).items():
		if isinstance(entries, list):
			bootinfo.dock[app] = _arrange_bmd_entry(
				entries, bmd_entry if visible and app == "erpnext" else None
			)


def _arrange_bmd_entry(entries: list, bmd_entry: dict | None) -> list:
	existing = next(
		(
			entry
			for entry in entries
			if entry.get("link_type") in ("Sidebar", "Workspace") and entry.get("link_to") == BMD_SIDEBAR
		),
		None,
	)
	entries = [
		entry
		for entry in entries
		if not (entry.get("link_type") in ("Sidebar", "Workspace") and entry.get("link_to") == BMD_SIDEBAR)
	]
	if bmd_entry is not None:
		position = next(
			(index + 1 for index, entry in enumerate(entries) if entry.get("link_to") in QUALITY_SIDEBARS),
			len(entries),
		)
		entry = dict(bmd_entry)
		if existing is not None and "hidden" in existing:
			entry["hidden"] = cint(existing["hidden"])
		entries.insert(position, entry)
	return entries


def enforce_bmd_desktop_layout_visibility(doc, method=None) -> None:
	"""Keep a layout saved from an already-open Desk consistent with the global setting."""
	layout = _updated_layout(doc.get("layout"), show_bmd_export_on_desk())
	if layout is not None:
		doc.layout = layout


def _updated_layout(value, visible: bool) -> str | None:
	try:
		layout = json.loads(value) if isinstance(value, str) else value
	except TypeError, ValueError:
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
	# Also clears the older Desk's separately cached Workspace API and Dock/Sidebar caches.
	frappe.clear_cache()
