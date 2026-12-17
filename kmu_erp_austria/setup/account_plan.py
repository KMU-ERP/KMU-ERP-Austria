import json
import os
import shutil

import click
import frappe
from erpnext.accounts.doctype.account.chart_of_accounts.chart_of_accounts import create_charts


def register_account_plan_in_wizard():
	chart_path = frappe.get_app_path("kmu_erp_austria", "data", "at_standard_kontenplan.json")
	dest_dir = frappe.get_app_path(
		"erpnext", "accounts", "doctype", "account", "chart_of_accounts", "verified"
	)
	shutil.copy(chart_path, os.path.join(dest_dir, "at_kmu_standard_kontenplan.json"))
	click.echo(click.style("  Charts of Accounts registered in wizard selection.", fg="green"))


def import_account_plan_for_companies():
	chart_path = frappe.get_app_path("kmu_erp_austria", "data", "at_standard_kontenplan.json")

	# The path is resolved by Frappe from a fixed app/filename, never from a request.
	with open(chart_path, encoding="utf-8") as f:  # nosemgrep: frappe-security-file-traversal
		chart = json.load(f)

	companies = frappe.get_all("Company", pluck="name")

	if not companies:
		click.echo(
			click.style(
				"NOTE: No company found. "
				"Please run 'bench execute kmu_erp_austria.setup.account_plan.import_account_plan_for_companies' after creating a company.",
				fg="yellow",
			)
		)
		return

	# Native chart creation temporarily defers NestedSet updates. Restore its
	# flag even on failure, while keeping normal Account validation enabled.
	previous_nsm = frappe.local.flags.get("ignore_update_nsm")
	try:
		for company in companies:
			if frappe.get_cached_value("Company", company, "country") not in ("Austria", "Österreich"):
				continue
			if frappe.db.exists("Account", {"company": company}):
				click.echo(f"  Accounts already exist for '{company}' - preserving the existing chart.")
				continue

			click.echo(f"  Importing Chart of Accounts for '{company}' ...")
			create_charts(company, custom_chart=chart["tree"])
			click.echo(click.style(f"  Chart of Account for '{company}' successfully imported.", fg="green"))
	finally:
		frappe.local.flags.ignore_update_nsm = previous_nsm
