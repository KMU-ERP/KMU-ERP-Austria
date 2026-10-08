"""Use the app's numbered tax accounts for its Austrian chart of accounts."""

import frappe

from kmu_erp_austria.setup.tax_setup import ensure_tax_configuration


KMU_CHART_OF_ACCOUNTS = "KMU Österreich - Standard Kontenplan"


class CompanyTaxSetupMixin:
	@frappe.whitelist()
	def create_default_tax_template(self):
		# Company.on_update has already created the chart and cost center here.
		if self.country in ("Austria", "Österreich"):
			chart = self.chart_of_accounts
			if self.create_chart_of_accounts_based_on == "Existing Company":
				# Match the native country-tax setup's choice of inherited chart.
				chart = frappe.db.get_value("Company", self.existing_company, "chart_of_accounts")
			if chart == KMU_CHART_OF_ACCOUNTS:
				return ensure_tax_configuration(company=self.name)
		return super().create_default_tax_template()
