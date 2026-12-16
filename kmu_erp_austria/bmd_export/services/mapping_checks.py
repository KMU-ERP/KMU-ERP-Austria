from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from frappe import _

from kmu_erp_austria.bmd_export.services.mapping import MappingResolutionError, MappingResolver
from kmu_erp_austria.bmd_export.services.models import ZERO, NormalizedInvoice, NormalizedTax
from kmu_erp_austria.bmd_export.services.transform import (
	TransformError,
	_tax_amount,
	_tax_sign,
	country_group,
	item_account_context,
	validate_item_account,
)


class InvoiceValidationErrors(ValueError):
	def __init__(self, errors: list[dict[str, Any]]):
		self.errors = errors
		self.code = "VALIDATION_ERRORS"
		self.context: dict[str, Any] = {}
		super().__init__("\n".join(dict.fromkeys(issue["message"] for issue in errors)))


def collect_mapping_errors(invoice: NormalizedInvoice) -> list[dict[str, Any]]:
	"""Collect independently checkable mapping issues without building export rows.

	This checks the real resolver and tax mapping rules. An empty result does not
	guarantee that subsequent invoice, ledger or CSV validation will succeed.
	"""
	resolver = MappingResolver(invoice.company, invoice.posting_date)
	errors: list[dict[str, Any]] = []
	seen: set[str] = set()

	def record(error: MappingResolutionError | TransformError, context: dict[str, Any]) -> None:
		issue = {
			"code": error.code,
			"message": str(error),
			"context": {**context, **error.context},
		}
		key = json.dumps(issue, sort_keys=True, default=str)
		if key not in seen:
			seen.add(key)
			errors.append(issue)

	try:
		resolver.party(invoice.party_type, invoice.party)
	except MappingResolutionError as error:
		record(error, {"party_type": invoice.party_type, "party": invoice.party})

	for item in invoice.items:
		account_context = item_account_context(invoice, item)
		try:
			validate_item_account(invoice, item)
			resolver.account(
				item.mapping_account,
				country=invoice.country,
				tax_category=invoice.tax_category,
				item_group=item.item_group,
			)
		except (MappingResolutionError, TransformError) as error:
			record(error, account_context)

		# The resolver stops at its first failing source. Check sources separately
		# so a missing cost center cannot conceal a missing project or dimension.
		dimension_sources = [
			("Cost Center", "", item.cost_center, (item.cost_center, None, ())),
			("Project", "", item.project, (None, item.project, ())),
			*(
				("Accounting Dimension", fieldname, value, (None, None, ((fieldname, value),)))
				for fieldname, value in item.accounting_dimensions
			),
		]
		dimensions_resolved = True
		for source_type, source_field, source_value, arguments in dimension_sources:
			if not source_value:
				continue
			try:
				resolver.dimensions(*arguments)
			except MappingResolutionError as error:
				dimensions_resolved = False
				record(
					error,
					{
						"source_type": source_type,
						"source_field": source_field,
						"source_value": source_value,
					},
				)
		if dimensions_resolved:
			try:
				resolver.dimensions(item.cost_center, item.project, item.accounting_dimensions)
			except MappingResolutionError as error:
				record(
					error,
					{
						"cost_center": item.cost_center,
						"project": item.project,
						"accounting_dimensions": item.accounting_dimensions,
					},
				)

		if item.unmatched_tax_accounts:
			record(
				TransformError(
					"ITEM_TAX_TEMPLATE_MISMATCH",
					_(
						"Item tax template {0} has nonzero rates only for accounts missing from this invoice. "
						"The invoice was posted with zero tax. Check the item tax template and invoice taxes; "
						"a BMD mapping cannot correct the posted tax amount."
					).format(item.item_tax_template),
				),
				{
					"item_tax_template": item.item_tax_template,
					"unmatched_tax_accounts": list(item.unmatched_tax_accounts),
					"transaction_type": invoice.transaction_type,
				},
			)
			continue

		taxes = item.taxes or (
			NormalizedTax(
				tax_row="",
				account=None,
				rate=ZERO,
				amount=ZERO,
				taxable_amount=abs(item.base_net_amount),
			),
		)
		# Identical effective resolver inputs can only return the same mapping.
		# With multiple such components its export flag selects either all or none.
		tax_criteria = {
			(
				invoice.country,
				invoice.transaction_type,
				invoice.tax_category,
				abs(tax.rate).quantize(Decimal("0.001")),
				tax.account,
				country_group(invoice.country),
			)
			for tax in taxes
		}
		identical_tax_components = len(taxes) > 1 and len(tax_criteria) == 1
		if identical_tax_components:
			record(
				TransformError(
					"AMBIGUOUS_TAX_COMPONENT",
					_(
						"Multiple invoice tax components use identical mapping criteria. "
						"Review the invoice taxes; exactly one component must be exported."
					),
				),
				{
					"erp_tax_account": taxes[0].account,
					"rate": format(abs(taxes[0].rate).quantize(Decimal("0.001")).normalize(), "f"),
					"component_count": len(taxes),
				},
			)
		exported = []
		taxes_resolved = True
		for tax in taxes:
			tax_context = {
				"transaction_type": invoice.transaction_type,
				"rate": str(abs(tax.rate)),
				"tax_category": invoice.tax_category,
				"country": invoice.country,
				"erp_tax_account": tax.account,
			}
			try:
				mapping = resolver.tax(
					transaction_type=invoice.transaction_type,
					rate=abs(tax.rate),
					tax_category=invoice.tax_category,
					country=invoice.country,
					erp_tax_account=tax.account,
					country_group=country_group(invoice.country),
				)
			except MappingResolutionError as error:
				taxes_resolved = False
				record(error, tax_context)
				continue
			if getattr(mapping, "name", None):
				tax_context["mapping"] = mapping.name
			try:
				_tax_amount(mapping, tax, item.base_net_amount)
			except TransformError as error:
				record(error, tax_context)
			if mapping.export_tax:
				exported.append((mapping, tax_context))
				try:
					_tax_sign(mapping, invoice.amount_sign)
				except TransformError as error:
					record(error, tax_context)

		if not taxes_resolved:
			continue
		if len(exported) != 1 and not identical_tax_components:
			record(
				TransformError(
					"AMBIGUOUS_TAX_COMPONENT",
					_("Every invoice item must resolve to exactly one BMD tax component."),
				),
				{"item_row": item.row_name, "exported_components": len(exported)},
			)
	return errors
