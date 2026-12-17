"""Regression coverage for the native Company tax-template extension."""

import unittest
from pkgutil import resolve_name
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe
from erpnext.setup.doctype.company.company import Company

from kmu_erp_austria import hooks
from kmu_erp_austria.setup import company, tax_setup

try:
	from frappe.model.document import _get_extended_class
except ImportError:
	# Earlier Frappe v16 releases kept the controller factory in base_document.
	from frappe.model.base_document import _get_extended_class


class TestCompanyTaxSetup(unittest.TestCase):
	def setUp(self):
		self.provision = self.enterContext(patch.object(company, "ensure_tax_configuration"))
		self.native_setup = self.enterContext(
			patch("erpnext.setup.doctype.company.company.setup_taxes_and_charges")
		)
		self.database = Mock()
		self.enterContext(patch("frappe.db", self.database))
		self.enterContext(patch("frappe.get_attr", side_effect=resolve_name))
		with patch("frappe.get_hooks", return_value=hooks.extend_doctype_class):
			self.extended_company = _get_extended_class(Company, "Company")

	def doc(
		self,
		*,
		country="Austria",
		chart=company.KMU_CHART_OF_ACCOUNTS,
		based_on="Standard Template",
		existing_company=None,
	):
		# Avoid loading DocType metadata: this method uses only persisted fields.
		doc = object.__new__(self.extended_company)
		doc.name = "Example Company"
		doc.country = country
		doc.chart_of_accounts = chart
		doc.create_chart_of_accounts_based_on = based_on
		doc.existing_company = existing_company
		return doc

	def test_app_chart_uses_numbered_tax_configuration_without_native_vat_creation(self):
		doc = self.doc()
		doc.create_default_tax_template()
		self.provision.assert_called_once_with(company=doc.name)
		self.native_setup.assert_not_called()
		self.database.get_value.assert_not_called()

	def test_inherited_app_chart_uses_its_numbered_tax_configuration(self):
		self.database.get_value.return_value = company.KMU_CHART_OF_ACCOUNTS
		doc = self.doc(chart="", based_on="Existing Company", existing_company="Parent Company")
		doc.create_default_tax_template()
		self.database.get_value.assert_called_once_with("Company", "Parent Company", "chart_of_accounts")
		self.provision.assert_called_once_with(company=doc.name)
		self.native_setup.assert_not_called()

	def test_other_inherited_chart_keeps_native_setup_even_with_local_app_chart_name(self):
		self.database.get_value.return_value = "Other Austrian Chart"
		doc = self.doc(based_on="Existing Company", existing_company="Parent Company")
		doc.create_default_tax_template()
		self.native_setup.assert_called_once_with(doc.name, "Austria")
		self.provision.assert_not_called()

	def test_austrian_country_alias_is_consistent_with_app_tax_provisioning(self):
		doc = self.doc(country="Österreich")
		doc.create_default_tax_template()
		self.provision.assert_called_once_with(company=doc.name)
		self.native_setup.assert_not_called()

	def test_other_austrian_charts_keep_native_country_tax_setup(self):
		for chart in ("Standard", "Custom Austrian Chart", "", None):
			with self.subTest(chart=chart):
				self.native_setup.reset_mock()
				doc = self.doc(chart=chart)
				doc.create_default_tax_template()
				self.native_setup.assert_called_once_with(doc.name, "Austria")
		self.provision.assert_not_called()

	def test_other_countries_keep_native_setup_even_with_app_chart_name(self):
		for country in ("Germany", "Switzerland", "", None):
			with self.subTest(country=country):
				self.native_setup.reset_mock()
				doc = self.doc(country=country)
				doc.create_default_tax_template()
				self.native_setup.assert_called_once_with(doc.name, country)
		self.provision.assert_not_called()

	def test_provisioning_failure_propagates_instead_of_creating_native_vat(self):
		self.provision.side_effect = frappe.ValidationError("Conflicting numbered account")
		with self.assertRaises(frappe.ValidationError):
			self.doc().create_default_tax_template()
		self.native_setup.assert_not_called()

	def test_extension_keeps_native_company_in_method_resolution_order(self):
		self.assertTrue(issubclass(self.extended_company, Company))
		self.assertLess(
			self.extended_company.__mro__.index(company.CompanyTaxSetupMixin),
			self.extended_company.__mro__.index(Company),
		)
		self.assertIs(self.extended_company.on_update, Company.on_update)

	def test_native_company_creates_chart_and_cost_center_before_app_tax_setup(self):
		doc = self.doc()
		doc.doctype = "Company"
		doc.currency_changed = False
		doc.default_cash_account = None
		doc.default_currency = None
		self.database._disable_transaction_control = 0
		operations = Mock()
		for method in (
			"create_default_accounts",
			"create_default_warehouses",
			"create_default_cost_center",
			"set_default_accounts",
		):
			setattr(doc, method, Mock())
			operations.attach_mock(getattr(doc, method), method)
		# ERPNext v16 can call its native tax setup directly. Exercise the
		# registered Company hook that provisions the app's numbered accounts.
		with (
			patch("frappe.get_doc_hooks", return_value=hooks.doc_events),
			patch.object(tax_setup, "ensure_tax_configuration", operations.ensure_tax_configuration),
			patch("erpnext.setup.doctype.company.company.frappe") as native_frappe,
			patch("erpnext.setup.doctype.company.company.NestedSet.on_update"),
			patch("erpnext.setup.doctype.company.company.sync_financial_report_templates"),
			patch("erpnext.setup.doctype.company.company.install_country_fixtures"),
		):
			native_frappe.local = SimpleNamespace(flags=frappe._dict(ignore_chart_of_accounts=False))
			native_frappe.flags = frappe._dict(country_change=False, parent_company_changed=False)
			native_frappe.db.exists.return_value = False
			native_frappe.db.sql.return_value = []
			native_frappe.db.get_value.side_effect = (
				lambda doctype, *args: None if doctype == "Cost Center" else "Existing Department"
			)
			doc.hook(self.extended_company.on_update)(doc)
		self.assertEqual(
			operations.mock_calls,
			[
				call.create_default_accounts(),
				call.create_default_warehouses(),
				call.create_default_cost_center(),
				call.set_default_accounts(),
				call.ensure_tax_configuration(company=doc.name),
			],
		)

	def test_extended_method_remains_whitelisted_for_native_company_form_requests(self):
		method = self.doc().create_default_tax_template.__func__
		self.assertIn(method, frappe.whitelisted)
		self.assertNotIn(method, frappe.guest_methods)
		self.assertEqual(
			frappe.allowed_http_methods_for_whitelisted_func[method],
			frappe.allowed_http_methods_for_whitelisted_func[Company.create_default_tax_template],
		)
