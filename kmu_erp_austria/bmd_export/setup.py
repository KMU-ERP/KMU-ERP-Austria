from __future__ import annotations

import json
from pathlib import Path

import frappe
from frappe import _

from kmu_erp_austria.bmd_export.services.constants import DEFAULT_COLUMNS


ROLES = ("BMD Export User", "BMD Export Manager")
STANDARD_PROFILE = "BMD NTCS Standard"


def ensure_bmd_tax_codes() -> None:
	"""Seed the catalogue and preserve existing mapping IDs and edited descriptions."""
	from kmu_erp_austria.bmd_export.doctype.bmd_tax_code.bmd_tax_code import validate_tax_code

	path = Path(frappe.get_app_path("kmu_erp_austria", "data", "bmd_tax_codes.json"))
	codes = {row["tax_code"]: row["description"] for row in json.loads(path.read_text())}
	# Backfill valid nonstandard codes before the new Link field is used.
	for value in frappe.get_all("BMD Tax Mapping", pluck="bmd_tax_code"):
		if value:
			code = validate_tax_code(value)
			codes.setdefault(code, _("Previously used BMD tax code"))
	for code, description in codes.items():
		if not frappe.db.exists("BMD Tax Code", code):
			frappe.get_doc({"doctype": "BMD Tax Code", "tax_code": code, "description": description}).insert(ignore_permissions=True)


def ensure_standard_profile() -> None:
	"""Maintain the app-owned profile; leave customer profiles untouched."""
	if frappe.db.exists("BMD Export Profile", STANDARD_PROFILE):
		profile = frappe.db.get_value(
			"BMD Export Profile", STANDARD_PROFILE,
			["is_standard", "delimiter", "decimal_separator"], as_dict=True,
		)
		if profile and profile.is_standard and profile.delimiter == ";" and profile.decimal_separator == ".":
			# German Excel interprets positive taxes such as 3.98 as dates. BMD's
			# official semicolon CSV examples use a decimal comma. App setup may
			# maintain the immutable standard; customer copies retain their format.
			frappe.db.set_value("BMD Export Profile", STANDARD_PROFILE, "decimal_separator", ",")
		return
	profile = frappe.get_doc(
		{
			"doctype": "BMD Export Profile",
			"profile_name": STANDARD_PROFILE,
			"is_standard": 1,
			"is_active": 1,
			"delimiter": ";",
			"encoding": "utf-8-sig",
			"decimal_separator": ",",
			"date_format": "%d.%m.%Y",
			"line_ending": "CRLF",
			"columns": [{"field_name": field_name} for field_name in DEFAULT_COLUMNS],
		}
	)
	profile.flags.bmd_setup = True
	profile.insert(ignore_permissions=True)


def ensure_bmd_export_defaults() -> None:
	"""Maintain app-owned defaults without overwriting user configuration."""
	for role_name in ROLES:
		if not frappe.db.exists("Role", role_name):
			frappe.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert()
	ensure_bmd_tax_codes()
	ensure_standard_profile()

	from kmu_erp_austria.bmd_export.services.account_suggestions import ensure_account_suggestion_rules
	from kmu_erp_austria.bmd_export.services.account_suggestion_sources import ensure_account_suggestion_sources

	ensure_account_suggestion_sources()
	for company in frappe.get_all("Company", pluck="name"):
		ensure_account_suggestion_rules(company)
