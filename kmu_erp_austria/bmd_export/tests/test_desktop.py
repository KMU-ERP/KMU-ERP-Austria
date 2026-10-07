from __future__ import annotations

import json
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export import desktop
from kmu_erp_austria.bmd_export.doctype.bmd_module_settings import bmd_module_settings


class TestBMDDesktopVisibility(unittest.TestCase):
	def setUp(self):
		self.db = Mock()
		self.cache = Mock()
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "1"}
		self.db_patch = patch.object(frappe, "db", self.db)
		self.cache_patch = patch.object(frappe, "cache", self.cache)
		self.db_patch.start()
		self.cache_patch.start()
		self.addCleanup(self.db_patch.stop)
		self.addCleanup(self.cache_patch.stop)

	def test_unsaved_settings_default_to_visible(self):
		for values in ({}, {desktop.VISIBILITY_FIELD: None}, {desktop.VISIBILITY_FIELD: ""}):
			with self.subTest(values=values):
				self.db.get_singles_dict.return_value = values
				self.assertTrue(desktop.show_bmd_export_on_desk())

	def test_install_initializes_visibility_only_when_missing(self):
		self.db.get_singles_dict.return_value = {}
		with patch.object(desktop, "apply_bmd_desktop_visibility") as apply:
			desktop.ensure_bmd_desktop_settings()
		self.db.set_single_value.assert_called_once_with("BMD Module Settings", desktop.VISIBILITY_FIELD, 1)
		apply.assert_called_once_with(True)

	def test_migration_restores_hidden_from_saved_preference_after_standard_icon_sync(self):
		self.db.get_singles_dict.return_value = {desktop.VISIBILITY_FIELD: "0"}
		with patch.object(frappe, "get_all", side_effect=[["BMD Export"], []]):
			desktop.ensure_bmd_desktop_settings()
		self.db.set_single_value.assert_not_called()
		self.db.set_value.assert_called_once_with(
			"Desktop Icon", "BMD Export", "hidden", 1, update_modified=False
		)

	def test_settings_save_changes_visibility_and_defers_global_cache_clear_until_commit(self):
		with patch.object(frappe, "get_all", return_value=[]):
			bmd_module_settings.BMDModuleSettings.on_update(frappe._dict(show_bmd_export_on_desk=0))
		self.cache.delete_key.assert_not_called()
		self.db.after_commit.add.assert_called_once_with(desktop.clear_bmd_desktop_cache)
		self.db.after_commit.add.call_args.args[0]()
		self.assertEqual(self.cache.delete_key.call_args_list, [
			unittest.mock.call("desktop_icons"), unittest.mock.call("bootinfo")
		])

	def test_existing_user_layouts_change_only_bmd_hidden_property(self):
		bmd_icon = self.bmd_icon(hidden=0, idx=7, parent_icon="Finance", roles=["BMD Export User"])
		other_icon = {"label": "Sales", "hidden": 1, "idx": 3}
		layout = [other_icon, bmd_icon]
		with patch.object(frappe, "get_all", side_effect=[
			["BMD Export", "BMD Export-User"],
			[frappe._dict(name="user@example.com", layout=json.dumps(layout))],
		]) as get_all:
			desktop.apply_bmd_desktop_visibility(False)
		get_all.assert_any_call(
			"Desktop Icon", filters={"link_type": "Workspace Sidebar", "link_to": "BMD Export"}, pluck="name"
		)
		self.assertEqual(self.db.set_value.call_count, 3)
		layout_call = self.db.set_value.call_args_list[-1]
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

	def test_invalid_empty_and_unchanged_layouts_are_left_intact(self):
		for value in (None, "", "{invalid", "{}", "[]", "null", "[42]", json.dumps([self.bmd_icon(hidden=1)])):
			with self.subTest(value=value):
				self.assertIsNone(desktop._updated_layout(value, False))
		# The label alone does not identify an unrelated custom or external icon.
		self.assertIsNone(desktop._updated_layout(json.dumps([{"label": "BMD Export", "hidden": 0}]), False))

	def test_singleton_defaults_and_write_permissions_are_global(self):
		path = Path(bmd_module_settings.__file__).with_suffix(".json")
		definition = json.loads(path.read_text())
		self.assertEqual(definition["issingle"], 1)
		self.assertEqual(next(field for field in definition["fields"] if field["fieldname"] == desktop.VISIBILITY_FIELD)["default"], "1")
		self.assertEqual([permission["role"] for permission in definition["permissions"] if permission.get("write")], ["System Manager"])

	@staticmethod
	def bmd_icon(**values):
		return {"label": "BMD Export", "link_type": "Workspace Sidebar", "link_to": "BMD Export", **values}
