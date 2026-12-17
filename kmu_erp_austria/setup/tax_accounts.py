"""Shared tax ledgers for item-driven Austrian VAT calculation."""

import click
import frappe
from frappe.utils import flt

from kmu_erp_austria.setup.tax_templates import THIRD_COUNTRY_ACCOUNT_NAMES

TAX_ACCOUNTS = (
	("2500", "Vorsteuer", "Asset"),
	("2501", "Vorsteuer aus ig. Erwerb", "Asset"),
	("2502", "Vorsteuer § 19/Art 19 (Reverse Charge)", "Asset"),
	("2508", "Vorsteuer sonstige Leistungen EU", "Asset"),
	("2511", "Vorsteuer Deutschland", "Asset"),
	("3500", "Umsatzsteuer", "Liability"),
	("3501", "Umsatzsteuer aus ig. Erwerb", "Liability"),
	("3502", "Umsatzsteuer § 19/Art 19 (Reverse Charge)", "Liability"),
	("3508", "Umsatzsteuer sonstige Leistungen EU", "Liability"),
	("3511", "Umsatzsteuer in anderem EU-Land", "Liability"),
	("3512", "Steuerfreie EU-Warenlieferungen", "Liability"),
	("3513", "Nicht steuerbare EU-Dienstleistungen", "Liability"),
	*(
		(number, label, "Asset" if number.startswith("25") else "Liability")
		for number, label in THIRD_COUNTRY_ACCOUNT_NAMES.items()
	),
)


def ensure_tax_accounts(company: str) -> bool:
	"""Add missing ledgers with native validation; preserve legacy rate-specific accounts."""
	if not frappe.db.exists("Account", {"company": company}):
		return False
	# Validate existing numbered accounts before making changes to this company's setup.
	for number, label, root_type in TAX_ACCOUNTS:
		existing = frappe.db.get_value(
			"Account",
			{"company": company, "account_number": number},
			["name", "account_name", "account_type", "root_type", "is_group", "disabled", "tax_rate"],
			as_dict=True,
		)
		if not existing:
			continue
		optional = number in THIRD_COUNTRY_ACCOUNT_NAMES
		if (
			existing.is_group
			or existing.disabled
			or existing.root_type != root_type
			or existing.account_type != "Tax"
			or (optional and (existing.account_name != label or flt(existing.tax_rate)))
		):
			if optional:
				click.echo(
					click.style(
						f"  {company}: account {number} conflicts with {label}. Preserved the account and skipped its third-country template.",
						fg="yellow",
					)
				)
				continue
			click.echo(
				click.style(
					f"  Tax setup for '{company}' skipped: account {number} must be an active "
					f"Tax leaf under {root_type}. Existing account '{existing.name}' was preserved.",
					fg="yellow",
				)
			)
			return False
	for number, label, root_type in TAX_ACCOUNTS:
		name = frappe.db.get_value("Account", {"company": company, "account_number": number}, "name")
		if name:
			if number in THIRD_COUNTRY_ACCOUNT_NAMES:
				continue
			doc = frappe.get_doc("Account", name)
			if flt(doc.tax_rate) != 0:
				doc.tax_rate = 0
				doc.save(ignore_permissions=True)
			continue
		parent = _tax_parent(company, root_type)
		if not parent:
			if number in THIRD_COUNTRY_ACCOUNT_NAMES:
				continue
			return False
		frappe.get_doc(
			{
				"doctype": "Account",
				"company": company,
				"account_number": number,
				"account_name": label,
				"account_type": "Tax",
				"tax_rate": 0,
				"is_group": 0,
				"parent_account": parent,
				"account_currency": frappe.get_cached_value("Company", company, "default_currency"),
			}
		).insert(ignore_permissions=True)
	return True


def _tax_parent(company: str, root_type: str) -> str | None:
	anchor = frappe.db.get_value(
		"Account",
		{"company": company, "root_type": root_type, "account_type": "Tax", "is_group": 0},
		"parent_account",
	)
	if anchor and frappe.db.exists(
		"Account",
		{
			"name": anchor,
			"company": company,
			"root_type": root_type,
			"is_group": 1,
			"disabled": 0,
		},
	):
		return anchor
	return frappe.db.get_value(
		"Account",
		{
			"company": company,
			"root_type": root_type,
			"is_group": 1,
			"disabled": 0,
			"parent_account": ["is", "not set"],
		},
		"name",
	)
