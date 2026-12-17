from __future__ import annotations

from collections import Counter, defaultdict

import frappe
from frappe import _


def _number(value: str | None) -> str:
	return (value or "").strip()


def _normalized_number(value: str) -> str:
	return value.lstrip("0") or "0"


def auto_map_accounts(company: str) -> dict:
	"""Map unique account numbers while preserving all existing mapping rules."""
	accounts = frappe.get_list(
		"Account",
		filters={"company": company, "is_group": 0, "disabled": 0},
		fields=["name", "account_number", "account_name"],
		order_by="account_number asc, name asc",
		limit_page_length=0,
	)
	bmd_accounts = frappe.get_list(
		"BMD Account",
		filters={"company": company},
		fields=["name", "account_number", "active"],
		limit_page_length=0,
	)
	mappings = (
		frappe.get_list(
			"BMD Account Mapping",
			filters={"company": company},
			fields=[
				"name",
				"erpnext_account",
				"bmd_account",
				"active",
				"valid_from",
				"valid_to",
				"country",
				"tax_category",
				"item_group",
			],
			limit_page_length=0,
			run=False,
		)
		.for_update()
		.run(as_dict=True)
	)
	# Count all identities internally so hidden accounts cannot make a match seem unique.
	all_source_numbers = [
		_number(row.account_number)
		for row in frappe.get_all(
			"Account",
			filters={"company": company, "is_group": 0, "disabled": 0},
			fields=["account_number"],
			limit_page_length=0,
		)
		if _number(row.account_number)
	]
	all_target_numbers = [
		_number(row.account_number)
		for row in frappe.get_all(
			"BMD Account",
			filters={"company": company, "active": 1},
			fields=["account_number"],
			limit_page_length=0,
		)
		if _number(row.account_number)
	]
	source_counts = Counter(all_source_numbers)
	source_normalized_counts = Counter(_normalized_number(number) for number in all_source_numbers)
	target_counts = Counter(all_target_numbers)
	target_normalized_counts = Counter(_normalized_number(number) for number in all_target_numbers)
	all_mapped_accounts = {
		row.erpnext_account
		for row in frappe.get_all(
			"BMD Account Mapping",
			filters={"company": company},
			fields=["erpnext_account"],
			limit_page_length=0,
		)
	}
	targets_by_name = {row.name: row for row in bmd_accounts}
	targets_by_number = defaultdict(list)
	targets_by_normalized_number = defaultdict(list)
	mappings_by_account = defaultdict(list)
	for target in bmd_accounts:
		if number := _number(target.account_number):
			targets_by_number[number].append(target)
			targets_by_normalized_number[_normalized_number(number)].append(target)
	for mapping in mappings:
		mappings_by_account[mapping.erpnext_account].append(mapping)

	result = {"company": company, "total": len(accounts), "created": 0, "already_mapped": 0, "unmapped": []}

	def unresolved(account, code: str, reason: str) -> None:
		result["unmapped"].append(
			{
				"erpnext_account": account.name,
				"account_number": _number(account.account_number),
				"account_name": account.account_name,
				"reason_code": code,
				"reason": reason,
			}
		)

	for account in accounts:
		existing = mappings_by_account.get(account.name, [])
		if existing or account.name in all_mapped_accounts:
			unrestricted = [
				row
				for row in existing
				if row.active
				and not any(
					row.get(field)
					for field in ("valid_from", "valid_to", "country", "tax_category", "item_group")
				)
				and row.bmd_account in targets_by_name
				and targets_by_name[row.bmd_account].active
			]
			if len(unrestricted) == 1:
				result["already_mapped"] += 1
			else:
				unresolved(
					account, "EXISTING_MAPPING", _("Existing mapping needs manual review; it was preserved.")
				)
			continue

		number = _number(account.account_number)
		if not number or not number.isascii() or not number.isdigit():
			unresolved(account, "MISSING_ACCOUNT_NUMBER", _("ERPNext account has no numeric account number."))
			continue
		candidates = targets_by_number.get(number, [])
		ambiguous = source_counts[number] > 1 or target_counts[number] > 1
		if not candidates:
			normalized = _normalized_number(number)
			candidates = targets_by_normalized_number.get(normalized, [])
			ambiguous = source_normalized_counts[normalized] > 1 or target_normalized_counts[normalized] > 1
		active_candidates = [row for row in candidates if row.active]
		if not candidates:
			unresolved(account, "NO_MATCH", _("No BMD account with a matching account number."))
			continue
		if not active_candidates:
			unresolved(account, "INACTIVE_BMD_ACCOUNT", _("Matching BMD account is inactive."))
			continue
		if ambiguous or len(active_candidates) != 1:
			unresolved(
				account,
				"AMBIGUOUS_ACCOUNT_NUMBER",
				_("Account number is ambiguous; select the BMD account manually."),
			)
			continue

		frappe.get_doc(
			{
				"doctype": "BMD Account Mapping",
				"company": company,
				"erpnext_account": account.name,
				"bmd_account": active_candidates[0].name,
				"active": 1,
				"priority": 0,
				# Suppress ERPNext user defaults, such as country=Austria, on generic rules.
				"country": "",
				"tax_category": "",
				"item_group": "",
				"valid_from": "",
				"valid_to": "",
			}
		).insert()
		result["created"] += 1

	return result
