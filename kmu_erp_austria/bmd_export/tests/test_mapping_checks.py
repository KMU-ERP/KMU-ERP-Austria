from __future__ import annotations

import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.bmd_export.services.mapping import MappingResolutionError, MappingResolver
from kmu_erp_austria.bmd_export.services.mapping_checks import InvoiceValidationErrors, collect_mapping_errors
from kmu_erp_austria.bmd_export.services.models import NormalizedInvoice, NormalizedItem, NormalizedTax


def tax(account="VAT - C", rate="20"):
	return NormalizedTax(
		tax_row="TAX-1",
		account=account,
		rate=Decimal(rate),
		amount=Decimal("20"),
		taxable_amount=Decimal("100"),
	)


def invoice():
	item = NormalizedItem(
		row_name="ITEM-1",
		item_code="ITEM",
		item_group="Services",
		account="Expense - C",
		net_amount=Decimal("100"),
		base_net_amount=Decimal("100"),
		cost_center="Main - C",
		project="PROJECT-1",
		description="Rechnung",
		taxes=(tax(),),
		accounting_dimensions=(("department", "DEPT-1"), ("location", "SITE-1")),
	)
	return NormalizedInvoice(
		doctype="Purchase Invoice",
		name="INV-1",
		company="Company",
		posting_date=date(2026, 1, 1),
		belegdatum=date(2026, 1, 1),
		party_type="Supplier",
		party="PARTY-1",
		party_name="Musterlieferant",
		control_account="Payable - C",
		country="Austria",
		tax_category=None,
		currency="EUR",
		company_currency="EUR",
		conversion_rate=Decimal("1"),
		base_net_total=Decimal("100"),
		base_grand_total=Decimal("120"),
		grand_total=Decimal("120"),
		is_return=False,
		return_against=None,
		return_against_posting_date=None,
		bill_no="SUP-1",
		modified="2026-01-01 00:00:00",
		remarks="Rechnung",
		items=(item,),
	)


def mapping(**values):
	return SimpleNamespace(
		**{
			"name": "TAX-MAP-1",
			"amount_source": "ERP Item Tax Detail",
			"sign_rule": "Standard Input Tax",
			"export_tax": 1,
			**values,
		}
	)


class TestBMDMappingChecks(unittest.TestCase):
	def setUp(self):
		self.invoice = invoice()
		self.resolver = Mock(spec=MappingResolver)
		self.resolver.tax.return_value = mapping()
		self.resolver.dimensions.return_value = {}
		self.factory = self.enterContext(
			patch(
				"kmu_erp_austria.bmd_export.services.mapping_checks.MappingResolver",
				return_value=self.resolver,
			)
		)
		for module in ("mapping_checks", "transform"):
			self.enterContext(
				patch(f"kmu_erp_austria.bmd_export.services.{module}._", side_effect=lambda text: text)
			)

	def test_preview_rejects_generic_mapping_for_confirmed_third_country(self):
		self.resolver.tax.return_value = mapping(erp_tax_account=None, country=None, country_group=None)
		checked = replace(self.invoice, country="Spain", third_country=True)
		errors = collect_mapping_errors(checked)
		self.assertEqual([e["code"] for e in errors], ["MISSING_MAPPING"])
		self.assertEqual(self.resolver.tax.call_args.kwargs["country_group"], "Third Country")

	def test_reports_all_independent_mapping_failures(self):
		self.resolver.party.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing party mapping.")
		self.resolver.account.side_effect = MappingResolutionError("INVALID_MAPPING", "Inactive account.")
		self.resolver.tax.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing tax mapping.")
		self.resolver.dimensions.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing dimension.")
		item = replace(self.invoice.items[0], taxes=(tax(), tax("VAT Reduced - C", "10")))
		checked = replace(self.invoice, items=(item,))

		errors = collect_mapping_errors(checked)

		self.assertEqual(len(errors), 8)
		self.assertEqual(errors[0]["context"], {"party_type": "Supplier", "party": "PARTY-1"})
		self.assertEqual(errors[1]["context"]["erpnext_account"], "Expense - C")
		self.assertEqual(
			{error["context"].get("source_value") for error in errors[2:6]},
			{"Main - C", "PROJECT-1", "DEPT-1", "SITE-1"},
		)
		self.assertEqual({error["context"]["rate"] for error in errors[6:]}, {"10", "20"})
		self.assertNotIn("AMBIGUOUS_TAX_COMPONENT", {error["code"] for error in errors})
		self.resolver.dimensions.assert_has_calls(
			[
				call("Main - C", None, ()),
				call(None, "PROJECT-1", ()),
				call(None, None, (("department", "DEPT-1"),)),
				call(None, None, (("location", "SITE-1"),)),
			]
		)
		self.assertEqual(self.resolver.dimensions.call_count, 4)

	def test_repeated_mapping_requirements_are_deduplicated(self):
		self.resolver.account.side_effect = [
			MappingResolutionError(
				"MISSING_MAPPING", "Missing account.", {"item_group": "Services", "country": "Austria"}
			),
			MappingResolutionError(
				"MISSING_MAPPING", "Missing account.", {"country": "Austria", "item_group": "Services"}
			),
		]
		self.resolver.tax.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing tax.")
		self.resolver.dimensions.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing dimension.")
		checked = replace(
			self.invoice,
			items=(self.invoice.items[0], replace(self.invoice.items[0], row_name="ITEM-2")),
		)

		errors = collect_mapping_errors(checked)

		self.assertEqual(len(errors), 6)
		self.assertTrue(all("item_row" not in error["context"] for error in errors))

	def test_distinct_account_requirements_remain_distinct(self):
		self.resolver.account.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing account.")
		checked = replace(
			self.invoice,
			items=(
				self.invoice.items[0],
				replace(self.invoice.items[0], row_name="ITEM-2", item_group="Products"),
			),
		)

		errors = collect_mapping_errors(checked)

		self.assertEqual(len(errors), 2)
		self.assertEqual({error["context"]["item_group"] for error in errors}, {"Services", "Products"})

	def test_stock_item_uses_saved_expense_account_mapping(self):
		stock = replace(
			self.invoice.items[0],
			account="3310 - C",
			bmd_source_account="5000 - C",
			bmd_source_account_origin="Item Default",
		)
		self.assertEqual(collect_mapping_errors(replace(self.invoice, items=(stock,))), [])
		self.resolver.account.assert_called_once_with(
			"5000 - C",
			country="Austria",
			tax_category=None,
			item_group="Services",
		)
		self.assertEqual(stock.account, "3310 - C")

	def test_missing_stock_expense_mapping_names_effective_and_posted_accounts(self):
		stock = replace(
			self.invoice.items[0],
			account="3310 - C",
			bmd_source_account="5000 - C",
			bmd_source_account_origin="Item Default",
		)
		self.resolver.account.side_effect = MappingResolutionError(
			"MISSING_MAPPING", "Missing account mapping."
		)
		errors = collect_mapping_errors(replace(self.invoice, items=(stock,)))
		self.assertEqual(errors[0]["code"], "MISSING_MAPPING")
		self.assertEqual(errors[0]["context"]["erpnext_account"], "5000 - C")
		self.assertEqual(errors[0]["context"]["invoice_account"], "3310 - C")
		self.assertEqual(errors[0]["context"]["item_code"], "ITEM")
		self.assertEqual(errors[0]["context"]["account_source"], "Item Default")

	def test_missing_stock_default_does_not_silently_map_clearing_account(self):
		stock = replace(
			self.invoice.items[0],
			account="3310 - C",
			bmd_source_account_origin="Item Default",
			bmd_source_account_error="Set and save the company expense account.",
			bmd_source_account_error_code="STOCK_ITEM_ACCOUNT_REQUIRED",
		)
		self.resolver.tax.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing tax mapping.")
		errors = collect_mapping_errors(replace(self.invoice, items=(stock,)))
		self.assertEqual(
			[error["code"] for error in errors], ["STOCK_ITEM_ACCOUNT_REQUIRED", "MISSING_MAPPING"]
		)
		self.resolver.account.assert_not_called()
		self.resolver.tax.assert_called_once()

	def test_zero_tax_fallback_requires_real_zero_tax_mapping(self):
		item = replace(self.invoice.items[0], taxes=())
		self.resolver.tax.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing zero-tax mapping.")

		errors = collect_mapping_errors(replace(self.invoice, items=(item,)))

		self.resolver.tax.assert_called_once_with(
			transaction_type="Purchase",
			rate=Decimal("0"),
			tax_category=None,
			country="Austria",
			erp_tax_account=None,
			country_group="Domestic",
		)
		self.assertEqual(len(errors), 1)
		self.assertEqual(errors[0]["context"]["rate"], "0")
		self.assertIsNone(errors[0]["context"]["erp_tax_account"])

	def test_export_component_count_is_checked_after_all_tax_resolutions(self):
		item = replace(self.invoice.items[0], taxes=(tax(), tax("VAT Reduced - C", "10")))
		for flags in ((0, 0), (1, 1), (1, 0)):
			with self.subTest(export_tax=flags):
				self.resolver.tax.side_effect = [mapping(export_tax=flag) for flag in flags]

				errors = collect_mapping_errors(replace(self.invoice, items=(item,)))

				if sum(flags) == 1:
					self.assertEqual(errors, [])
				else:
					self.assertEqual(len(errors), 1)
					self.assertEqual(errors[0]["code"], "AMBIGUOUS_TAX_COMPONENT")
					self.assertEqual(errors[0]["context"]["exported_components"], sum(flags))

	def test_identical_tax_components_report_invoice_issue_and_missing_mapping(self):
		self.resolver.tax.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing tax mapping.")
		item = replace(self.invoice.items[0], taxes=(tax(), replace(tax(), tax_row="TAX-2")))
		checked = replace(self.invoice, items=(item, replace(item, row_name="ITEM-2")))

		errors = collect_mapping_errors(checked)

		self.assertEqual([error["code"] for error in errors], ["AMBIGUOUS_TAX_COMPONENT", "MISSING_MAPPING"])
		self.assertEqual(
			errors[0]["message"],
			"Multiple invoice tax components use identical mapping criteria. "
			"Review the invoice taxes; exactly one component must be exported.",
		)
		self.assertEqual(
			errors[0]["context"],
			{"erp_tax_account": "VAT - C", "rate": "20", "component_count": 2},
		)
		self.assertEqual(self.resolver.tax.call_count, 4)

	def test_identical_mapped_tax_components_report_only_one_component_issue(self):
		item = replace(self.invoice.items[0], taxes=(tax(rate="20"), tax(rate="-20.0004")))
		for export_tax in (0, 1):
			with self.subTest(export_tax=export_tax):
				self.resolver.tax.return_value = mapping(export_tax=export_tax)

				errors = collect_mapping_errors(replace(self.invoice, items=(item,)))

				self.assertEqual(len(errors), 1)
				self.assertEqual(errors[0]["code"], "AMBIGUOUS_TAX_COMPONENT")
				self.assertEqual(errors[0]["context"]["component_count"], 2)
				self.assertNotIn("exported_components", errors[0]["context"])

	def test_different_unmapped_tax_criteria_do_not_imply_a_component_conflict(self):
		self.resolver.tax.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing tax mapping.")
		for taxes in ((tax(), tax("Other VAT - C")), (tax(), tax(rate="10"))):
			with self.subTest(taxes=taxes):
				item = replace(self.invoice.items[0], taxes=taxes)

				errors = collect_mapping_errors(replace(self.invoice, items=(item,)))

				self.assertEqual([error["code"] for error in errors], ["MISSING_MAPPING", "MISSING_MAPPING"])

	def test_distinct_tax_accounts_with_one_exported_component_are_valid(self):
		item = replace(self.invoice.items[0], taxes=(tax(), tax("Other VAT - C")))
		self.resolver.tax.side_effect = [mapping(export_tax=1), mapping(export_tax=0)]

		self.assertEqual(collect_mapping_errors(replace(self.invoice, items=(item,))), [])

	def test_one_unresolved_tax_does_not_hide_other_tax_failure(self):
		item = replace(self.invoice.items[0], taxes=(tax(), tax("VAT Reduced - C", "10")))
		self.resolver.tax.side_effect = [
			MappingResolutionError("MISSING_MAPPING", "Missing tax."),
			mapping(amount_source="Unsupported", sign_rule="Unsupported"),
		]

		errors = collect_mapping_errors(replace(self.invoice, items=(item,)))

		self.assertEqual(
			[error["code"] for error in errors],
			["MISSING_MAPPING", "INVALID_TAX_MAPPING", "INVALID_TAX_MAPPING"],
		)
		self.assertEqual(errors[1]["context"]["erp_tax_account"], "VAT Reduced - C")

	def test_invalid_tax_amount_and_sign_rules_are_both_reported(self):
		self.resolver.tax.return_value = mapping(amount_source="Unsupported", sign_rule="Unsupported")

		errors = collect_mapping_errors(self.invoice)

		self.assertEqual(len(errors), 2)
		self.assertTrue(all(error["code"] == "INVALID_TAX_MAPPING" for error in errors))
		self.assertTrue(all(error["context"]["mapping"] == "TAX-MAP-1" for error in errors))

	def test_dimension_conflicts_are_checked_after_individual_success(self):
		def dimensions(cost_center, project, accounting_dimensions=()):
			if cost_center and project:
				raise MappingResolutionError("AMBIGUOUS_DIMENSION", "Conflicting cost center and project.")
			return {}

		self.resolver.dimensions.side_effect = dimensions

		errors = collect_mapping_errors(self.invoice)

		self.assertEqual(len(errors), 1)
		self.assertEqual(errors[0]["code"], "AMBIGUOUS_DIMENSION")
		self.assertEqual(errors[0]["context"]["project"], "PROJECT-1")
		self.assertEqual(self.resolver.dimensions.call_count, 5)

	def test_valid_invoice_has_no_mapping_errors(self):
		self.assertEqual(collect_mapping_errors(self.invoice), [])
		self.factory.assert_called_once_with(self.invoice.company, self.invoice.posting_date)
		self.resolver.party.assert_called_once_with("Supplier", "PARTY-1")
		self.resolver.account.assert_called_once_with(
			"Expense - C", country="Austria", tax_category=None, item_group="Services"
		)
		self.assertEqual(self.resolver.dimensions.call_count, 5)

	def test_wrong_item_tax_template_reports_setup_issue_instead_of_zero_tax_mappings(self):
		item = replace(
			self.invoice.items[0],
			taxes=(replace(tax("Input VAT - C", "0"), amount=Decimal("0")),),
			item_tax_template="AT USt 20%",
			unmatched_tax_accounts=("Output VAT - C",),
		)
		self.resolver.account.side_effect = MappingResolutionError("MISSING_MAPPING", "Missing account.")
		errors = collect_mapping_errors(replace(self.invoice, items=(item,)))
		self.assertEqual(
			[error["code"] for error in errors], ["MISSING_MAPPING", "ITEM_TAX_TEMPLATE_MISMATCH"]
		)
		self.assertEqual(errors[1]["context"]["item_tax_template"], "AT USt 20%")
		self.assertEqual(errors[1]["context"]["unmatched_tax_accounts"], ["Output VAT - C"])
		self.assertEqual(errors[1]["context"]["transaction_type"], "Purchase")
		self.resolver.tax.assert_not_called()

	def test_invoice_validation_errors_preserves_each_issue_and_combines_messages(self):
		issues = [
			{"code": "MISSING_MAPPING", "message": "Missing party.", "context": {"party": "PARTY-1"}},
			{
				"code": "INVALID_MAPPING",
				"message": "Invalid account.",
				"context": {"erpnext_account": "Expense - C"},
			},
		]

		error = InvoiceValidationErrors(issues)

		self.assertEqual(error.errors, issues)
		self.assertEqual(error.code, "VALIDATION_ERRORS")
		self.assertEqual(str(error), "Missing party.\nInvalid account.")

	def test_permissions_and_unexpected_errors_propagate(self):
		for method in ("party", "account", "dimensions", "tax"):
			for exception in (frappe.PermissionError, PermissionError, RuntimeError):
				with self.subTest(method=method, exception=exception):
					getattr(self.resolver, method).side_effect = exception("Cannot access mapping")
					with self.assertRaises(exception):
						collect_mapping_errors(self.invoice)
					getattr(self.resolver, method).side_effect = None


if __name__ == "__main__":
	unittest.main()
