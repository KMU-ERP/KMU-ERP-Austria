"""Prepare inactive BMD mapping proposals for manager review, never automatic postings."""

from __future__ import annotations

import frappe
from frappe import _

from kmu_erp_austria.bmd_export.security import require_company, require_manager_role
from kmu_erp_austria.setup.country_tax_rules import setup_enabled
from kmu_erp_austria.setup.party_group_tax_rules import safe_group_template
from kmu_erp_austria.setup.tax_templates import (
	EXPORT_GOODS,
	EXPORT_GOODS_TAX_ACCOUNT,
	EXPORT_SERVICES,
	EXPORT_SERVICES_TAX_ACCOUNT,
	IMPORT_GOODS,
	IMPORT_SERVICES,
	IMPORT_VAT_ACCOUNT,
	_get_account,
)

# Suggestions from the bundled BMD catalogue must be confirmed against the
# company's NTCS setup. The supplier invoice never posts customs import VAT.
ZERO_CASES = (
	("Sales", EXPORT_GOODS, EXPORT_GOODS_TAX_ACCOUNT, "5"),
	("Sales", EXPORT_SERVICES, EXPORT_SERVICES_TAX_ACCOUNT, "82"),
	("Purchase", IMPORT_GOODS, IMPORT_VAT_ACCOUNT, "80"),
)


def _proposals(company: str):
	for direction, title, number, code in ZERO_CASES:
		if safe_group_template(company, direction, title):
			yield direction, number, 0, code, "Zero"
	if safe_group_template(company, "Purchase", IMPORT_SERVICES):
		for rate in (20, 10, 13):
			yield "Purchase", "2502", rate, "", "Standard Input Tax"
			yield "Purchase", "3502", rate, "19", "Output-side Tax"


@frappe.whitelist(methods=["POST"])
def prepare_third_country_mappings(company: str) -> int:
	"""Create only missing, inactive account-level suggestions in the selected company."""
	require_manager_role()
	require_company(company)
	frappe.get_doc("BMD Export Settings", company).check_permission("write")
	frappe.has_permission("BMD Tax Mapping", ptype="create", throw=True)
	if not setup_enabled(company):
		frappe.throw(_("Enable the Austrian tax setup for this company first."))
	created = 0
	for direction, number, rate, code, sign in _proposals(company):
		account = _get_account(company, number)
		if not account:
			continue
		context = {
			"company": company,
			"erp_tax_account": account,
			"tax_rate": rate,
			"country_group": "Third Country",
		}
		if frappe.db.exists(
			"BMD Tax Mapping",
			{
				**context,
				"transaction_type": ["in", [direction, "Both"]],
				"country": ["is", "not set"],
				"tax_category": ["is", "not set"],
			},
		):
			continue
		frappe.get_doc(
			{
				"doctype": "BMD Tax Mapping",
				**context,
				"active": 0,
				"transaction_type": direction,
				"bmd_tax_code": code,
				"amount_source": "ERP Item Tax Detail" if rate else "Zero",
				"sign_rule": sign,
				"tax_included_in_gross": 0,
				"input_tax_deductible": int(bool(rate)),
				"export_tax": int(bool(code)),
			}
		).insert()
		created += 1
	return created
