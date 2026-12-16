from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import add_months, getdate, nowdate

from kmu_erp_austria.bmd_export.security import require_company, require_export_role
from kmu_erp_austria.bmd_export.services.exporter import export_invoice
from kmu_erp_austria.bmd_export.services.mapping_checks import InvoiceValidationErrors
from kmu_erp_austria.bmd_export.services.selection import select_invoices


def execute(filters=None):
	filters = frappe._dict(filters or {})
	require_export_role()
	require_company(filters.company)
	from_date = getdate(filters.from_date or add_months(nowdate(), -1))
	to_date = getdate(filters.to_date or nowdate())
	settings = frappe.get_doc("BMD Export Settings", filters.company)
	profile = frappe.get_doc("BMD Export Profile", settings.export_profile)
	include_sales = filters.voucher_type in {None, "", "Sales Invoice"}
	include_purchase = filters.voucher_type in {None, "", "Purchase Invoice"}
	rows = []
	used_names = {settings.csv_filename.casefold()}
	for doctype, name in select_invoices(
		filters.company,
		from_date,
		to_date,
		include_sales,
		include_purchase,
		allow_reexport=True,
	):
		try:
			export_invoice(doctype, name, settings, profile, used_names)
		except ValueError as exc:
			issues = (
				exc.errors
				if isinstance(exc, InvoiceValidationErrors)
				else [
					{
						"code": getattr(exc, "code", exc.__class__.__name__),
						"message": str(exc),
						"context": getattr(exc, "context", {}),
					}
				]
			)
			posting_date = frappe.db.get_value(doctype, name, "posting_date")
			for issue in issues:
				rows.append(
					{
						"voucher_type": doctype,
						"voucher_name": name,
						"posting_date": posting_date,
						"error_code": issue["code"],
						"message": issue["message"],
						"context": json.dumps(issue.get("context", {}), ensure_ascii=False, default=str),
					}
				)
	return (
		_columns(),
		rows,
		_(
			"This report checks mappings, attachments and invoice accounting, including previously exported invoices. After correcting the issues, refresh the export preview. Further amount checks require valid mappings; CSV field checks run during file generation."
		),
	)


def _columns():
	return [
		{
			"fieldname": "voucher_type",
			"label": _("Voucher Type"),
			"fieldtype": "Select",
			"options": "Sales Invoice\nPurchase Invoice",
			"width": 140,
		},
		{
			"fieldname": "voucher_name",
			"label": _("Voucher"),
			"fieldtype": "Dynamic Link",
			"options": "voucher_type",
			"width": 180,
		},
		{"fieldname": "posting_date", "label": _("Posting Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "error_code", "label": _("Error Code"), "fieldtype": "Data", "width": 180},
		{"fieldname": "message", "label": _("Message"), "fieldtype": "Data", "width": 320},
		{"fieldname": "context", "label": _("Context"), "fieldtype": "Data", "width": 320},
	]
