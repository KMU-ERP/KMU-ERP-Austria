import sys

import click
import frappe
from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

from kmu_erp_austria.setup.account_plan import (
	import_account_plan_for_companies,
	register_account_plan_in_wizard,
)
from kmu_erp_austria.setup.address_templates import ensure_address_templates
from kmu_erp_austria.setup.company_address import create_company_address
from kmu_erp_austria.setup.default_accounts import set_default_accounts_to_company
from kmu_erp_austria.setup.default_settings import import_default_settings
from kmu_erp_austria.setup.letter_head import import_letter_head
from kmu_erp_austria.setup.payment_terms import import_payment_terms
from kmu_erp_austria.setup.print_formats import ensure_print_formats
from kmu_erp_austria.setup.tax_setup import ensure_tax_configuration

APP_SETUP_COMPLETED_KEY = "kmu_erp_austria_app_setup_completed"


# Preserve the public args keyword used by existing Bench execute --kwargs calls.
# Frappe's native setup_complete also accepts this wizard option mapping.
def auto_erpnext_setup(args: dict):  # nosemgrep: overusing-args
	"""
	Handles auto setup of kmu_erp_austria app.
	The Wizard will be filled out programmatically.
	Tax Templates, Tax rules, Letter Head, Item Group Accounts Assignment will be imported.
	:param args: Company and site values passed to the native setup wizard.
	"""
	wizard_options = args
	if is_app_setup_completed():
		click.echo("  KMU ERP Austria setup already completed - skipping setup.")
		return

	if "erpnext" not in frappe.get_installed_apps():
		click.echo(
			click.style("ERROR: ERPNext must be installed before kmu_erp_austria.", fg="red", bold=True)
		)
		click.echo(click.style("Please run 'bench get-app erpnext --branch <VERSION>' first.", fg="red"))
		click.echo(click.style("Then run 'bench --site <SITE-NAME> install-app erpnext'.", fg="red"))
		sys.exit(1)

	register_account_plan_in_wizard()
	click.echo("  Filling out the wizard ...")
	setup_complete(wizard_options)
	click.echo(click.style("  Wizard completed successfully.", fg="green"))

	company_name = wizard_options.get("company_name")

	click.echo(f"  Setting tax id for company '{company_name}' ...")
	if wizard_options.get("tax_id") and company_name:
		company = frappe.get_doc("Company", company_name)
		company.tax_id = wizard_options.get("tax_id")
		company.save(ignore_permissions=True)
		click.echo(click.style(f"  Tax id for company '{company_name}' set successfully.", fg="green"))

	create_company_address(wizard_options, company_name)

	_import_configurations(initial_setup=True)
	set_default_accounts_to_company(company_name)
	mark_app_setup_completed()


def app_setup():
	"""
	Handles app setup after completion of the wizard. For the use case that the app is installed after some time using ERPNext.
	"""
	if is_app_setup_completed():
		click.echo("  KMU ERP Austria setup already completed - skipping setup.")
		return

	_import_account_plan()
	_import_configurations()

	companies = frappe.get_all("Company", pluck="name")
	for company in companies:
		set_default_accounts_to_company(company)

	mark_app_setup_completed()


def _import_configurations(*, initial_setup=False):
	ensure_address_templates()
	ensure_print_formats()
	ensure_tax_configuration()
	import_payment_terms()
	import_letter_head()
	# Only the explicitly invoked setup wizard establishes site-wide settings.
	# Installing into an existing ERPNext site or updating an older installation
	# must preserve its number formats, rounding and chosen print defaults.
	if initial_setup:
		import_default_settings()


def _import_account_plan():
	register_account_plan_in_wizard()
	import_account_plan_for_companies()


def is_app_setup_completed():
	return frappe.db.get_global(APP_SETUP_COMPLETED_KEY) == "1"


def mark_app_setup_completed():
	frappe.db.set_global(APP_SETUP_COMPLETED_KEY, "1")
	click.echo(click.style("  KMU ERP Austria setup marked as completed.", fg="green"))


def unmark_app_setup_completed():
	frappe.db.set_global(APP_SETUP_COMPLETED_KEY, "0")
	click.echo(click.style("  KMU ERP Austria setup marked as not completed.", fg="yellow"))


def after_migrate():
	"""Ensure native tax defaults after fixtures without resetting company or item master data."""
	from kmu_erp_austria.bmd_export.setup import ensure_bmd_export_defaults

	register_account_plan_in_wizard()
	ensure_address_templates()
	ensure_print_formats()
	ensure_bmd_export_defaults()

	if frappe.is_setup_complete():
		app_setup()
	import_letter_head()
	ensure_tax_configuration()
