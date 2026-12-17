"""Fill the missing goods-received clearing default for the app's Austrian chart."""

import json

import click
import frappe

from kmu_erp_austria.setup.company import KMU_CHART_OF_ACCOUNTS


def execute():
	for company_name in frappe.get_all("Company", pluck="name"):
		company = frappe.get_doc("Company", company_name)
		if company.country not in ("Austria", "Österreich") or company.stock_received_but_not_billed:
			continue
		chart = company.chart_of_accounts
		if company.create_chart_of_accounts_based_on == "Existing Company":
			chart = (
				frappe.db.get_value("Company", company.existing_company, "chart_of_accounts")
				if company.existing_company
				else None
			)
		if chart != KMU_CHART_OF_ACCOUNTS:
			continue

		account = frappe.db.get_value(
			"Account",
			{"account_number": "3310", "company": company.name},
			[
				"name",
				"company",
				"is_group",
				"disabled",
				"account_type",
				"root_type",
				"report_type",
				"account_currency",
			],
			as_dict=True,
		)
		if not account:
			account = _create_missing_account(company)
		if not account:
			continue
		if (
			account.company != company.name
			or account.is_group
			or account.disabled
			or account.account_type != "Stock Received But Not Billed"
			or account.root_type != "Liability"
			or account.report_type != "Balance Sheet"
			or (account.account_currency or company.default_currency) != company.default_currency
		):
			_note(
				company.name, "existing account 3310 is not a suitable active goods-received clearing ledger"
			)
			continue

		company.stock_received_but_not_billed = account.name
		company.save(ignore_permissions=True)


def _create_missing_account(company):
	# The patch reads a fixed bundled chart; company/request data cannot alter its path.
	with open(  # nosemgrep: frappe-security-file-traversal
		frappe.get_app_path("kmu_erp_austria", "data", "at_standard_kontenplan.json"), encoding="utf-8"
	) as source:
		definition = _find_account(json.load(source)["tree"])
	if not definition or not definition[1]:
		_note(company.name, "account 3310 is missing from the app chart")
		return
	parent_label, parent_data, label, data = definition
	parent_filters = {
		"company": company.name,
		"is_group": 1,
		"disabled": 0,
		"root_type": "Liability",
	}
	if parent_data.get("account_number"):
		parent_filters["account_number"] = str(parent_data["account_number"])
	else:
		parent_filters["account_name"] = parent_label
	parent = frappe.db.get_value("Account", parent_filters, "name")
	if not parent or data.get("account_type") != "Stock Received But Not Billed" or data.get("is_group"):
		_note(
			company.name,
			"the app chart's clearing ledger or its active liability parent could not be resolved",
		)
		return
	return frappe.get_doc(
		{
			"doctype": "Account",
			"account_name": label,
			"account_number": "3310",
			"company": company.name,
			"account_currency": company.default_currency,
			"parent_account": parent,
			"account_type": data["account_type"],
			"is_group": 0,
		}
	).insert(ignore_permissions=True)


def _find_account(node, parent_label=None, parent_data=None):
	for label, data in node.items():
		if not isinstance(data, dict):
			continue
		if str(data.get("account_number", "")) == "3310":
			return parent_label, parent_data, label, data
		if result := _find_account(data, label, data):
			return result


def _note(company_name, reason):
	click.echo(
		click.style(f"  Clearing-account default for '{company_name}' preserved: {reason}.", fg="yellow")
	)
