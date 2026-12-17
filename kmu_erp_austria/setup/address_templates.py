"""Create missing address templates while preserving existing layouts/defaults."""

import json

import frappe


def ensure_address_templates():
	# Both the app and filename are fixed; no user-controlled path is accepted.
	with open(  # nosemgrep: frappe-security-file-traversal
		frappe.get_app_path("kmu_erp_austria", "data", "address_templates.json"), encoding="utf-8"
	) as source:
		for definition in json.load(source):
			if frappe.db.exists("Address Template", definition["country"]):
				continue
			frappe.get_doc(
				{
					"doctype": "Address Template",
					"country": definition["country"],
					"template": definition["template"],
					"is_default": int(not frappe.db.exists("Address Template", {"is_default": 1})),
				}
			).insert(ignore_permissions=True)
