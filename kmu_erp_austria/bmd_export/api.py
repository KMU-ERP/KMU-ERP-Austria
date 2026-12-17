from __future__ import annotations

from pathlib import PurePath

import frappe
from frappe import _
from frappe.utils import getdate

from kmu_erp_austria.bmd_export.security import (
	require_batch,
	require_company,
	require_export_role,
	require_manager_role,
)
from kmu_erp_austria.bmd_export.services.account_import import (
	import_accounts as import_account_rows,
)
from kmu_erp_austria.bmd_export.services.account_import import (
	preview_accounts,
)
from kmu_erp_austria.bmd_export.services.account_mapping import auto_map_accounts as auto_map_account_rows
from kmu_erp_austria.bmd_export.services.jobs import enqueue_batch, validate_batch
from kmu_erp_austria.bmd_export.services.naming import (
	render_filename_stem,
	safe_extension,
	unique_export_filename,
)
from kmu_erp_austria.bmd_export.services.party_import import (
	import_party_accounts as import_party_account_rows,
)
from kmu_erp_austria.bmd_export.services.party_import import (
	preview_party_accounts,
)
from kmu_erp_austria.bmd_export.services.validation import json_object


@frappe.whitelist()
def create_preview(
	company: str,
	from_date: str,
	to_date: str,
	include_sales_invoices: int | str = 1,
	include_purchase_invoices: int | str = 1,
) -> dict:
	require_export_role()
	require_company(company)
	batch = frappe.get_doc(
		{
			"doctype": "BMD Export Batch",
			"company": company,
			"from_date": getdate(from_date),
			"to_date": getdate(to_date),
			"include_sales_invoices": int(include_sales_invoices),
			"include_purchase_invoices": int(include_purchase_invoices),
		}
	).insert()
	return validate_batch(batch.name)


@frappe.whitelist()
def refresh_preview(batch_name: str) -> dict:
	batch = frappe.get_doc("BMD Export Batch", batch_name)
	require_batch(batch)
	return validate_batch(batch.name, allow_reexport=bool(batch.supersedes))


@frappe.whitelist()
def start_export(batch_name: str) -> dict:
	batch = frappe.get_doc("BMD Export Batch", batch_name)
	require_batch(batch)
	enqueue_batch(batch.name)
	return {"batch": batch.name, "status": "Generating"}


@frappe.whitelist()
def create_reexport(batch_name: str) -> dict:
	require_manager_role()
	old = frappe.get_doc("BMD Export Batch", batch_name)
	require_batch(old)
	if old.status not in {"Completed", "Superseded"}:
		frappe.throw(_("Only completed BMD batches can be re-exported."))
	batch = frappe.get_doc(
		{
			"doctype": "BMD Export Batch",
			"company": old.company,
			"from_date": old.from_date,
			"to_date": old.to_date,
			"include_sales_invoices": old.include_sales_invoices,
			"include_purchase_invoices": old.include_purchase_invoices,
			"revision": int(old.revision or 1) + 1,
			"supersedes": old.name,
		}
	)
	batch.flags.bmd_internal_reexport = True
	batch.insert()
	return validate_batch(batch.name, allow_reexport=True)


@frappe.whitelist()
def preview_document_filename(
	template: str,
	original_filename: str = "test.pdf",
	context_json: str | None = None,
	encoding: str = "utf-8-sig",
	voucher_type: str = "Sales Invoice",
	purchase_belegnr_source: str = "ERPNext Name",
	export_profile: str | None = None,
	delimiter: str = ";",
) -> str:
	require_manager_role()
	if voucher_type not in {"Sales Invoice", "Purchase Invoice"}:
		frappe.throw(_("Unsupported voucher type {0}.").format(repr(voucher_type)))
	if export_profile:
		profile = frappe.get_doc("BMD Export Profile", export_profile)
		profile.check_permission("read")
		encoding = profile.encoding
		delimiter = profile.delimiter
	is_purchase = voucher_type == "Purchase Invoice"
	voucher_name = "ACC-PINV-2026-0042" if is_purchase else "AR-2026-0042"
	bill_no = "2026-0042" if is_purchase else ""
	extension = safe_extension(original_filename)
	context = json_object(context_json or None, _("Context"))
	context = {
		"company": "Muster GmbH",
		"voucher_type": voucher_type,
		"voucher_type_code": "ER" if is_purchase else "AR",
		"voucher_name": voucher_name,
		"invoice_number": (
			bill_no if is_purchase and purchase_belegnr_source == "Supplier Invoice Number" else voucher_name
		),
		"external_invoice_number": bill_no,
		"bill_no": bill_no,
		"posting_date_yyyymmdd": "20260821",
		"party": "SUPP-0001" if is_purchase else "CUST-0001",
		"party_name": "Musterlieferant" if is_purchase else "Musterkunde",
		"return_against": "",
		"attachment_no": 1,
		"original_stem": PurePath(original_filename).stem,
		"extension": extension.lstrip(".").lower(),
		**context,
	}
	stem = render_filename_stem(template, context)
	active_delimiter = "\t" if delimiter == "\\t" else delimiter
	stem = stem.replace(active_delimiter, "-")
	return unique_export_filename(stem, extension, set(), encoding)


@frappe.whitelist()
def preview_account_import(company: str, file_url: str) -> list[dict]:
	require_manager_role()
	require_company(company)
	return preview_accounts(company, file_url)


@frappe.whitelist()
def import_accounts(company: str, file_url: str, source: str = "") -> dict:
	require_manager_role()
	require_company(company)
	return import_account_rows(company, file_url, source)


@frappe.whitelist(methods=["POST"])
def auto_map_accounts(company: str) -> dict:
	require_manager_role()
	require_company(company)
	for doctype in ("Account", "BMD Account", "BMD Account Mapping"):
		frappe.has_permission(doctype, ptype="read", throw=True)
	frappe.has_permission("BMD Account Mapping", ptype="create", throw=True)
	# Keep simultaneous requests for this company serialized until the HTTP transaction commits.
	frappe.db.get_value("Company", company, "name", for_update=True)
	return auto_map_account_rows(company)


def _require_party_import(company: str, party_type: str, *, write: bool = False, create_missing=0):
	from frappe.utils import cint

	require_manager_role()
	require_company(company)
	if party_type not in {"Customer", "Supplier"}:
		frappe.throw(_("Party Type must be Customer or Supplier."))
	for doctype in (party_type, "BMD Party Mapping"):
		frappe.has_permission(doctype, ptype="read", throw=True)
	settings = frappe.get_doc("BMD Export Settings", company)
	settings.check_permission("write" if write else "read")
	if write:
		frappe.has_permission("BMD Party Mapping", ptype="create", throw=True)
	if cint(create_missing):
		frappe.has_permission(party_type, ptype="create", throw=True)


@frappe.whitelist(methods=["POST"])
def create_party_mapping(company: str, party_type: str, party: str) -> dict:
	_require_party_import(company, party_type, write=True)
	partner = frappe.get_doc(party_type, party)
	partner.check_permission("read")
	if partner.get("disabled"):
		frappe.throw(_("The ERPNext party is disabled."))
	# The same lock is used by the import and automatic number allocation.
	frappe.db.get_value("BMD Export Settings", company, "name", for_update=True)
	existing = frappe.get_list(
		"BMD Party Mapping",
		filters={"company": company, "party_type": party_type, "party": party},
		fields=["name", "bmd_person_account"],
		order_by="creation desc",
		limit_page_length=2,
	)
	if len(existing) > 1:
		return {"existing": True, "multiple": True}
	if existing:
		return {"name": existing[0].name, "account_number": existing[0].bmd_person_account, "existing": True}
	mapping = frappe.get_doc(
		{
			"doctype": "BMD Party Mapping",
			"company": company,
			"party_type": party_type,
			"party": party,
			"active": 1,
		}
	).insert()
	return {"name": mapping.name, "account_number": mapping.bmd_person_account, "existing": False}


@frappe.whitelist(methods=["POST"])
def preview_party_import(
	company: str,
	party_type: str,
	file_url: str | None = None,
	source: str = "BMD File",
	create_missing: int | str = 0,
) -> dict:
	_require_party_import(company, party_type, create_missing=create_missing)
	try:
		return preview_party_accounts(company, party_type, file_url, source, create_missing)
	except ValueError as error:
		frappe.throw(str(error))


@frappe.whitelist(methods=["POST"])
def import_party_accounts(
	company: str,
	party_type: str,
	file_url: str | None = None,
	source: str = "BMD File",
	create_missing: int | str = 0,
	party_group: str | None = None,
	territory: str | None = None,
	skip_invalid: int | str = 0,
) -> dict:
	_require_party_import(company, party_type, write=True, create_missing=create_missing)
	try:
		return import_party_account_rows(
			company, party_type, file_url, source, create_missing, party_group, territory, skip_invalid
		)
	except ValueError as error:
		frappe.throw(str(error))
