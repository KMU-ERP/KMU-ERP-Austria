from __future__ import annotations

import json
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export import desktop
from kmu_erp_austria.bmd_export.doctype.bmd_module_settings import bmd_module_settings


class BMDDesktopTestCase(unittest.TestCase):
	def setUp(self):
		self.db = Mock()
		self.cache = Mock()
		self.available_doctypes = {"Desktop Icon", "Desktop Layout", "Workspace"}
		self.active_export_settings = ["Company A"]
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "1"}
		self.db.exists.side_effect = self.record_exists
		self.db.get_value.side_effect = self.workspace_value
		self.db_patch = patch.object(frappe, "db", self.db)
		self.cache_patch = patch.object(frappe, "cache", self.cache)
		self.get_all_patch = patch.object(frappe, "get_all", return_value=[])
		self.clear_cache_patch = patch.object(frappe, "clear_cache")
		self.db_patch.start()
		self.cache_patch.start()
		self.get_all = self.get_all_patch.start()
		self.clear_cache = self.clear_cache_patch.start()
		self.addCleanup(self.db_patch.stop)
		self.addCleanup(self.cache_patch.stop)
		self.addCleanup(self.get_all_patch.stop)
		self.addCleanup(self.clear_cache_patch.stop)

	def record_exists(self, doctype, name):
		if doctype == "DocType":
			return name in self.available_doctypes
		if doctype == "BMD Export Settings":
			return self.active_export_settings[0] if self.active_export_settings else None
		return None

	@staticmethod
	def workspace_value(doctype, name, fieldname, **kwargs):
		if doctype == "Workspace" and name == "BMD Export":
			return frappe._dict(is_hidden=0, sequence_id=0)
		if doctype == "Workspace" and isinstance(name, dict):
			return 7
		return None


class TestBMDDesktopVisibility(BMDDesktopTestCase):
	def test_unsaved_settings_default_to_visible(self):
		for values in ({}, {desktop.VISIBILITY_FIELD: None}, {desktop.VISIBILITY_FIELD: ""}):
			with self.subTest(values=values):
				self.db.get_singles_dict.return_value = values
				self.assertTrue(desktop.show_bmd_export_on_desk())

	def test_visibility_requires_an_enabled_export_setting(self):
		self.active_export_settings = []
		for values in ({}, {desktop.VISIBILITY_FIELD: "1"}, {desktop.VISIBILITY_FIELD: None}):
			with self.subTest(values=values):
				self.db.get_singles_dict.return_value = values
				self.assertFalse(desktop.show_bmd_export_on_desk())

	def test_visibility_can_be_disabled_even_with_an_active_export_setting(self):
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "0"}
		self.assertFalse(desktop.show_bmd_export_on_desk())

	def test_any_company_with_enabled_export_settings_makes_bmd_available(self):
		self.active_export_settings = ["Company B", "Company C"]
		self.assertTrue(desktop.show_bmd_export_on_desk())
		self.db.exists.assert_called_once_with("BMD Export Settings", {"enabled": 1})

	def test_install_initializes_visibility_only_when_missing(self):
		self.db.get_singles_dict.return_value = {}
		with patch.object(desktop, "apply_bmd_desktop_visibility") as apply:
			desktop.ensure_bmd_desktop_settings()
		self.db.set_single_value.assert_called_once_with("BMD Module Settings", desktop.VISIBILITY_FIELD, 1)
		apply.assert_called_once_with(True)

	def test_migration_restores_hidden_from_saved_preference_after_standard_icon_sync(self):
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "0"}
		self.get_all.side_effect = [["BMD Export"], []]
		desktop.ensure_bmd_desktop_settings()
		self.db.set_single_value.assert_not_called()
		self.db.set_value.assert_any_call("Desktop Icon", "BMD Export", "hidden", 1, update_modified=False)
		self.db.set_value.assert_any_call(
			"Workspace", "BMD Export", {"is_hidden": 1, "sequence_id": 7.1}, update_modified=False
		)

	def test_legacy_desk_without_desktop_icon_or_layout_still_updates_workspace(self):
		self.available_doctypes = {"Workspace"}
		desktop.apply_bmd_desktop_visibility(False)
		self.get_all.assert_not_called()
		self.db.set_value.assert_called_once_with(
			"Workspace", "BMD Export", {"is_hidden": 1, "sequence_id": 7.1}, update_modified=False
		)

	def test_desk_without_workspace_skips_workspace_queries(self):
		self.available_doctypes.remove("Workspace")
		desktop.apply_bmd_desktop_visibility(True)
		self.db.get_value.assert_not_called()

	def test_saved_layouts_still_update_when_desktop_icon_doctype_is_missing(self):
		self.available_doctypes = {"Desktop Layout"}
		self.get_all.return_value = [
			frappe._dict(name="user@example.com", layout=json.dumps([self.bmd_icon(hidden=0)]))
		]
		desktop.apply_bmd_desktop_visibility(False)
		self.get_all.assert_called_once_with("Desktop Layout", fields=["name", "layout"])
		layout = self.db.set_value.call_args.args[3]
		self.assertEqual(json.loads(layout), [self.bmd_icon(hidden=1)])

	def test_desktop_icon_still_updates_when_saved_layout_doctype_is_missing(self):
		self.available_doctypes = {"Desktop Icon"}
		self.get_all.return_value = ["BMD Export"]
		desktop.apply_bmd_desktop_visibility(False)
		self.db.set_value.assert_called_once_with(
			"Desktop Icon", "BMD Export", "hidden", 1, update_modified=False
		)

	def test_fresh_site_with_no_optional_desk_doctypes_only_registers_cache_invalidation(self):
		self.available_doctypes.clear()
		desktop.apply_bmd_desktop_visibility(False)
		self.db.get_value.assert_not_called()
		self.get_all.assert_not_called()
		self.db.set_value.assert_not_called()
		self.db.after_commit.add.assert_called_once_with(desktop.clear_bmd_desktop_cache)

	def test_already_positioned_visible_workspace_is_not_written_again(self):
		self.db.get_value.side_effect = lambda doctype, name, fieldname, **kwargs: (
			frappe._dict(is_hidden=0, sequence_id=7.1) if name == "BMD Export" else 7
		)
		desktop.apply_bmd_desktop_visibility(True)
		self.db.set_value.assert_not_called()

	def test_workspace_unhides_without_reordering_when_quality_is_missing(self):
		self.db.get_value.side_effect = lambda doctype, name, fieldname, **kwargs: (
			frappe._dict(is_hidden=1, sequence_id=12) if name == "BMD Export" else None
		)
		desktop.apply_bmd_desktop_visibility(True)
		self.db.set_value.assert_called_once_with(
			"Workspace", "BMD Export", {"is_hidden": 0}, update_modified=False
		)

	def test_settings_save_changes_visibility_and_defers_global_cache_clear_until_commit(self):
		bmd_module_settings.BMDModuleSettings.on_update(frappe._dict(show_bmd_export_on_desk=0))
		self.cache.delete_key.assert_not_called()
		self.clear_cache.assert_not_called()
		self.db.after_commit.add.assert_called_once_with(desktop.clear_bmd_desktop_cache)
		self.db.after_commit.add.call_args.args[0]()
		self.clear_cache.assert_called_once_with()

	def test_company_settings_refresh_uses_remaining_enabled_settings(self):
		for active_settings in ([], ["Company B"]):
			with self.subTest(active_settings=active_settings):
				self.active_export_settings = active_settings
				with patch.object(desktop, "apply_bmd_desktop_visibility") as apply:
					desktop.sync_bmd_desktop_visibility(frappe._dict(name="Company A"), "on_update")
				apply.assert_called_once_with(bool(active_settings))

	def test_existing_user_layouts_change_only_bmd_hidden_property(self):
		bmd_icon = self.bmd_icon(hidden=0, idx=7, parent_icon="Finance", roles=["BMD Export User"])
		other_icon = {"label": "Sales", "hidden": 1, "idx": 3}
		layout = [other_icon, bmd_icon]
		self.get_all.side_effect = [
			["BMD Export", "BMD Export-User"],
			[frappe._dict(name="user@example.com", layout=json.dumps(layout))],
		]
		desktop.apply_bmd_desktop_visibility(False)
		self.get_all.assert_any_call(
			"Desktop Icon", filters={"link_type": "Workspace Sidebar", "link_to": "BMD Export"}, pluck="name"
		)
		layout_calls = [call for call in self.db.set_value.call_args_list if call.args[0] == "Desktop Layout"]
		self.assertEqual(len(layout_calls), 1)
		layout_call = layout_calls[0]
		self.assertEqual(layout_call.args[:3], ("Desktop Layout", "user@example.com", "layout"))
		updated = json.loads(layout_call.args[3])
		self.assertEqual(updated, [other_icon, {**bmd_icon, "hidden": 1}])
		self.assertEqual(layout_call.kwargs, {"update_modified": False})

	def test_stale_open_desk_cannot_save_visible_copy_when_globally_hidden(self):
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "0"}
		doc = frappe._dict(layout=json.dumps([self.bmd_icon(hidden=0, idx=11)]))
		desktop.enforce_bmd_desktop_layout_visibility(doc, "before_save")
		self.assertEqual(json.loads(doc.layout), [self.bmd_icon(hidden=1, idx=11)])

	def test_reenable_restores_icon_in_saved_layout(self):
		doc = frappe._dict(layout=json.dumps([self.bmd_icon(hidden=1)]))
		desktop.enforce_bmd_desktop_layout_visibility(doc)
		self.assertEqual(json.loads(doc.layout), [self.bmd_icon(hidden=0)])

	def test_saved_layout_hides_bmd_when_the_last_export_setting_is_disabled(self):
		self.active_export_settings = []
		doc = frappe._dict(layout=json.dumps([self.bmd_icon(hidden=0)]))
		desktop.enforce_bmd_desktop_layout_visibility(doc)
		self.assertEqual(json.loads(doc.layout), [self.bmd_icon(hidden=1)])

	def test_invalid_empty_and_unchanged_layouts_are_left_intact(self):
		for value in (
			None,
			"",
			"{invalid",
			"{}",
			"[]",
			"null",
			"[42]",
			json.dumps([self.bmd_icon(hidden=1)]),
		):
			with self.subTest(value=value):
				self.assertIsNone(desktop._updated_layout(value, False))
		# The label alone does not identify an unrelated custom or external icon.
		self.assertIsNone(desktop._updated_layout(json.dumps([{"label": "BMD Export", "hidden": 0}]), False))

	def test_singleton_defaults_and_write_permissions_are_global(self):
		path = Path(bmd_module_settings.__file__).with_suffix(".json")
		definition = json.loads(path.read_text())
		self.assertEqual(definition["issingle"], 1)
		self.assertEqual(
			next(field for field in definition["fields"] if field["fieldname"] == desktop.VISIBILITY_FIELD)[
				"default"
			],
			"1",
		)
		self.assertEqual(
			[permission["role"] for permission in definition["permissions"] if permission.get("write")],
			["System Manager"],
		)

	@staticmethod
	def bmd_icon(**values):
		return {"label": "BMD Export", "link_type": "Workspace Sidebar", "link_to": "BMD Export", **values}


class TestBMDNavigation(BMDDesktopTestCase):
	def test_new_desk_adds_bmd_immediately_after_quality_in_entries_and_arrangement(self):
		boot = self.boot()
		sidebars = deepcopy(boot.module_sidebars)
		desktop.configure_bmd_navigation(boot)
		self.assert_bmd_under_quality(boot.app_data[0]["dock"])
		self.assert_bmd_under_quality(boot.dock["erpnext"])
		self.assertEqual(boot.module_sidebars, sidebars)
		self.assertEqual(boot.app_data[0]["app_route"], "/app")

	def test_saved_arrangement_missing_bmd_gets_an_entry_after_quality(self):
		boot = self.boot()
		boot.dock["erpnext"] = [self.row("Quality"), self.row("Accounts")]
		desktop.configure_bmd_navigation(boot)
		self.assert_bmd_under_quality(boot.dock["erpnext"])
		self.assertEqual(boot.dock["erpnext"][-1]["link_to"], "Accounts")

	def test_duplicate_and_companion_entries_move_to_host_once(self):
		boot = self.boot()
		for rows in (boot.app_data[0]["dock"], boot.dock["erpnext"]):
			rows.insert(0, self.row("BMD Export", title="Old Label"))
			rows.append(self.row("BMD Export"))
		boot.app_data.append({"app_name": "kmu_erp_austria", "dock": [self.row("BMD Export")]})
		boot.dock["kmu_erp_austria"] = [self.row("BMD Export")]
		desktop.configure_bmd_navigation(boot)
		desktop.configure_bmd_navigation(boot)
		self.assert_bmd_under_quality(boot.app_data[0]["dock"])
		self.assert_bmd_under_quality(boot.dock["erpnext"])
		self.assertEqual(boot.app_data[1]["dock"], [])
		self.assertEqual(boot.dock["kmu_erp_austria"], [])

	def test_new_desk_keeps_the_users_hidden_bmd_entry_after_boot_and_repeat(self):
		boot = self.boot()
		boot.dock["erpnext"].append(self.row("BMD Export", hidden=1))
		desktop.configure_bmd_navigation(boot)
		desktop.configure_bmd_navigation(boot)
		self.assert_bmd_under_quality(boot.dock["erpnext"])
		self.assertEqual(
			next(row for row in boot.dock["erpnext"] if row["link_to"] == "BMD Export")["hidden"], 1
		)

	def test_inactive_export_removes_bmd_from_all_docks_and_keeps_shell_payload(self):
		self.active_export_settings = []
		self.assert_bmd_removed_from_all_docks()

	def test_hidden_preference_removes_bmd_from_all_docks_and_keeps_shell_payload(self):
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "0"}
		self.assert_bmd_removed_from_all_docks()

	def test_user_without_permitted_bmd_shell_has_no_bmd_dock_entry(self):
		self.assert_bmd_removed_from_all_docks(permitted=False)

	def test_boot_without_new_desk_sidebar_payload_keeps_legacy_data(self):
		boot = frappe._dict(
			app_data=[{"app_name": "erpnext", "workspaces": ["Quality", "BMD Export"]}],
			allowed_workspaces=[{"name": "BMD Export", "label": "BMD Export"}],
		)
		before = deepcopy(boot)
		desktop.configure_bmd_navigation(boot)
		self.assertTrue(boot.pop("bmd_export_on_desk"))
		self.assertEqual(boot, before)

	def test_early_v16_desktop_icons_show_bmd_in_erpnext_after_quality(self):
		quality = {"label": "Quality", "link_type": "Workspace Sidebar", "link_to": "Quality", "idx": 6}
		support = {"label": "Support", "link_type": "Workspace Sidebar", "link_to": "Support", "idx": 7}
		bmd = TestBMDDesktopVisibility.bmd_icon(hidden=1, idx=14, app="kmu_erp_austria")
		boot = frappe._dict(desktop_icons=[bmd, support, quality])
		desktop.configure_bmd_navigation(boot)
		self.assertEqual(boot.desktop_icons, [quality, bmd, support])
		self.assertEqual(bmd["app"], "erpnext")
		self.assertEqual(bmd["hidden"], 0)
		self.assertGreater(bmd["idx"], quality["idx"])
		self.assertLess(bmd["idx"], support["idx"])

	def test_early_v16_desktop_icons_hide_bmd_after_last_export_setting_is_disabled(self):
		self.active_export_settings = []
		bmd = TestBMDDesktopVisibility.bmd_icon(hidden=0, idx=14, app="kmu_erp_austria")
		boot = frappe._dict(desktop_icons=[bmd])
		desktop.configure_bmd_navigation(boot)
		self.assertEqual(bmd["hidden"], 1)

	def test_quality_management_sidebar_name_also_places_bmd_under_quality(self):
		boot = self.boot()
		for rows in (boot.app_data[0]["dock"], boot.dock["erpnext"]):
			rows[1]["link_to"] = "Quality Management"
		desktop.configure_bmd_navigation(boot)
		for rows in (boot.app_data[0]["dock"], boot.dock["erpnext"]):
			self.assertEqual(
				[row["link_to"] for row in rows], ["Accounts", "Quality Management", "BMD Export", "Support"]
			)

	def test_new_desk_without_quality_appends_bmd_and_preserves_other_rows(self):
		boot = self.boot()
		accounts = self.row("Accounts", title="Accounting", icon="book", hidden=1)
		boot.app_data[0]["dock"] = [deepcopy(accounts)]
		boot.dock["erpnext"] = [deepcopy(accounts)]
		desktop.configure_bmd_navigation(boot)
		for rows in (boot.app_data[0]["dock"], boot.dock["erpnext"]):
			self.assertEqual(rows[0], accounts)
			self.assertEqual(rows[1]["link_to"], "BMD Export")

	def assert_bmd_removed_from_all_docks(self, permitted=True):
		boot = self.boot()
		if not permitted:
			del boot.module_sidebars["BMD Export"]
		for rows in (boot.app_data[0]["dock"], boot.dock["erpnext"]):
			rows.append(self.row("BMD Export"))
		boot.app_data.append({"app_name": "kmu_erp_austria", "dock": [self.row("BMD Export")]})
		boot.dock["kmu_erp_austria"] = [self.row("BMD Export")]
		sidebars = deepcopy(boot.module_sidebars)
		desktop.configure_bmd_navigation(boot)
		for rows in [*(app["dock"] for app in boot.app_data), *boot.dock.values()]:
			self.assertFalse(any(row.get("link_to") == "BMD Export" for row in rows))
		self.assertEqual(boot.module_sidebars, sidebars)
		self.assertEqual(
			boot.app_data[0]["dock"], [self.row("Accounts"), self.row("Quality"), self.row("Support")]
		)

	def assert_bmd_under_quality(self, rows):
		self.assertEqual([row["link_to"] for row in rows].count("BMD Export"), 1)
		quality_index = next(index for index, row in enumerate(rows) if row["link_to"] == "Quality")
		bmd = rows[quality_index + 1]
		self.assertEqual(
			{field: bmd.get(field) for field in ("link_type", "link_to", "title", "icon")},
			{"link_type": "Sidebar", "link_to": "BMD Export", "title": "BMD", "icon": "bmd-export-duotone"},
		)

	def boot(self):
		rows = [self.row("Accounts"), self.row("Quality"), self.row("Support")]
		return frappe._dict(
			module_sidebars={
				"Quality": {"items": [{"link_type": "Workspace", "link_to": "Quality"}]},
				"BMD Export": {"items": [{"link_type": "Workspace", "link_to": "BMD Export"}]},
			},
			app_data=[{"app_name": "erpnext", "app_route": "/app", "dock": deepcopy(rows)}],
			dock={"erpnext": deepcopy(rows)},
		)

	@staticmethod
	def row(link_to, **values):
		return {"link_type": "Sidebar", "link_to": link_to, "title": link_to, "icon": "folder", **values}


class TestBMDNavigationExports(unittest.TestCase):
	def test_current_v16_sync_discovers_the_module_sidebar_and_mounted_app_dock(self):
		from frappe.model.sync import APP_ROOTED_DOCTYPES, get_doc_files

		app_path = Path(desktop.__file__).resolve().parents[1]
		with patch("frappe.get_hooks", return_value=[]):
			module_files = get_doc_files([], str(app_path / "bmd_export"))
			app_files = get_doc_files([], str(app_path), doctypes=APP_ROOTED_DOCTYPES)
		sidebar_path = app_path / "bmd_export" / "sidebar" / "bmd_export" / "bmd_export.json"
		dock_path = app_path / "dock" / "kmu_erp_austria" / "kmu_erp_austria.json"
		self.assertIn(str(sidebar_path), module_files)
		self.assertIn(str(dock_path), app_files)
		sidebar = json.loads(sidebar_path.read_text())
		dock = json.loads(dock_path.read_text())
		self.assertEqual(
			(sidebar["doctype"], sidebar["module"], sidebar["name"]), ("Sidebar", "BMD Export", "BMD Export")
		)
		self.assertEqual(
			(dock["doctype"], dock["mount_on"], dock["app"]), ("Dock", "erpnext", "kmu_erp_austria")
		)
		self.assertTrue(
			any(row["link_type"] == "Sidebar" and row["link_to"] == sidebar["name"] for row in dock["items"])
		)

	def test_legacy_navigation_exports_remain_available_alongside_v16_shell(self):
		app_path = Path(desktop.__file__).resolve().parents[1]
		sidebar = json.loads((app_path / "workspace_sidebar" / "bmd_export.json").read_text())
		icon = json.loads((app_path / "desktop_icon" / "bmd_export.json").read_text())
		workspace = json.loads(
			(app_path / "bmd_export" / "workspace" / "bmd_export" / "bmd_export.json").read_text()
		)
		self.assertEqual((sidebar["doctype"], sidebar["name"]), ("Workspace Sidebar", "BMD Export"))
		self.assertEqual((icon["link_type"], icon["link_to"]), ("Workspace Sidebar", "BMD Export"))
		self.assertEqual(workspace["module"], "BMD Export")
		self.assertEqual({row["role"] for row in icon["roles"]}, {row["role"] for row in workspace["roles"]})
