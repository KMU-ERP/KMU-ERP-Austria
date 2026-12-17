"""Retire recognizable app VAT defaults with native link and transaction protection."""

import re

import click
import frappe
from frappe.utils import flt

LEGACY_RATES = (0, 7, 10, 13, 19, 20)
LEGACY_ACCOUNT_NUMBERS = tuple(f"{prefix}{rate:02d}" for prefix in ("250", "350") for rate in LEGACY_RATES)
LEGACY_HEADER_TITLES = (
	"Österreich - Verkaufssteuern",
	"Österreich - Einkaufssteuern",
	"Deutschland - Verkaufssteuern",
	"Deutschland - Einkaufssteuern",
)
# A submitted invoice/receipt or ledger entry is history. Orders, quotations and
# unknown/custom doctypes remain active references, even after submission.
HISTORICAL_DOCTYPES = frozenset(
	{
		"Sales Invoice",
		"Purchase Invoice",
		"POS Invoice",
		"Journal Entry",
		"Payment Entry",
		"Delivery Note",
		"Purchase Receipt",
		"Stock Entry",
		"GL Entry",
		"Stock Ledger Entry",
		"Payment Ledger Entry",
	}
)
LEDGER_DOCTYPES = frozenset({"GL Entry", "Stock Ledger Entry", "Payment Ledger Entry"})
BMD_ACCOUNT_REFERENCE_DOCTYPES = frozenset({"BMD Account", "BMD Account Mapping", "BMD Tax Mapping"})
CUSTOM_TAX_ROW_FIELDS = (
	"project",
	"row_id",
	"included_in_print_rate",
	"included_in_paid_amount",
	"dont_recompute_tax",
	"set_by_item_tax_template",
	"is_tax_withholding_account",
)
TAX_AMOUNT_FIELDS = (
	"tax_amount",
	"base_tax_amount",
	"tax_amount_after_discount_amount",
	"base_tax_amount_after_discount_amount",
	"total",
	"base_total",
)


def retire_legacy_tax_setup(company: str) -> None:
	"""Delete unused app defaults, retain history, and preserve active configuration.

	Only the original recognizable shapes qualify. Native link checks and account
	validation remain enabled; no historic rates or transaction rows are changed.
	"""
	if not _uses_kmu_chart(company):
		return
	for row in frappe.get_all("Item Tax Template", filters={"company": company}, fields=["name", "title"]):
		match = re.fullmatch(r"(?:AT (?:USt|VSt)|DE MwSt) (0|7|10|13|19|20)%", row.title)
		if not match:
			continue
		doc = frappe.get_doc("Item Tax Template", row.name)
		if _matches_legacy_item_template(doc, int(match[1])):
			_retire_document(doc)
	for doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
		for name in frappe.get_all(
			doctype, filters={"company": company, "title": ["in", LEGACY_HEADER_TITLES]}, pluck="name"
		):
			doc = frappe.get_doc(doctype, name)
			if _matches_legacy_header(doc):
				_retire_document(doc)
	for name in frappe.get_all(
		"Account",
		filters={"company": company, "account_number": ["in", LEGACY_ACCOUNT_NUMBERS]},
		pluck="name",
	):
		doc = frappe.get_doc("Account", name)
		if not _matches_legacy_account(doc):
			continue
		_retire_document(doc)
	retire_native_vat_setup(company)


def retire_native_vat_setup(company: str) -> None:
	"""Retire ERPNext's generic VAT defaults when the numbered KMU chart applies.

	Other charts keep the native country defaults. Customized or actively used
	records remain usable; historical links retain the original positive tax rate.
	"""
	if not _uses_kmu_chart(company):
		return
	for name in frappe.get_all("Account", filters={"company": company, "account_name": "VAT"}, pluck="name"):
		if not frappe.db.exists("Account", name):
			continue
		account = frappe.get_doc("Account", name)
		if not _matches_native_vat_account(account):
			continue
		for doctype in (
			"Item Tax Template",
			"Sales Taxes and Charges Template",
			"Purchase Taxes and Charges Template",
		):
			for template_name in frappe.get_all(
				doctype, filters={"company": company, "title": "Austria Tax"}, pluck="name"
			):
				# Old country fixtures may have left child rows whose parent is gone.
				# They are not master documents and must never be loaded or deleted.
				if not frappe.db.exists(doctype, template_name):
					continue
				template = frappe.get_doc(doctype, template_name)
				if _matches_native_vat_template(template, account):
					_retire_document(template)
		# Preserve any still-enabled custom template, rule or open transaction.
		# The shared numbered tax accounts are never candidates for this cleanup.
		_retire_document(account)


def _uses_kmu_chart(company: str) -> bool:
	# Import at call time: company -> tax_setup -> this module during startup.
	from kmu_erp_austria.setup.company import KMU_CHART_OF_ACCOUNTS

	config = frappe.db.get_value(
		"Company",
		company,
		[
			"country",
			"chart_of_accounts",
			"create_chart_of_accounts_based_on",
			"existing_company",
		],
		as_dict=True,
	)
	if not config or config.country not in ("Austria", "Österreich"):
		return False
	chart = config.chart_of_accounts
	if config.create_chart_of_accounts_based_on == "Existing Company":
		chart = frappe.db.get_value("Company", config.existing_company, "chart_of_accounts")
	return chart == KMU_CHART_OF_ACCOUNTS


def _matches_native_vat_account(doc) -> bool:
	if (
		doc.account_name != "VAT"
		or doc.account_number not in (None, "")
		or doc.account_type != "Tax"
		or doc.is_group
		or doc.root_type != "Liability"
		or doc.report_type != "Balance Sheet"
		or flt(doc.tax_rate) != 20
		or doc.get("balance_must_be")
		or doc.get("freeze_account") == "Yes"
		or _has_custom_values(doc)
	):
		return False
	currency = doc.get("account_currency")
	return not currency or currency == frappe.get_cached_value("Company", doc.company, "default_currency")


def _matches_native_vat_template(doc, account) -> bool:
	if (
		doc.company != account.company
		or doc.title != "Austria Tax"
		or len(doc.taxes) != 1
		or doc.get("tax_category")
		or _has_custom_values(doc)
	):
		return False
	tax = doc.taxes[0]
	if _has_custom_values(tax):
		return False
	if doc.doctype == "Item Tax Template":
		return tax.tax_type == account.name and flt(tax.tax_rate) == 20 and not tax.get("not_applicable")
	if doc.doctype not in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
		return False
	default_cost_center = frappe.get_cached_value("Company", doc.company, "cost_center")
	if (
		tax.account_head != account.name
		or tax.charge_type != "On Net Total"
		or flt(tax.rate) != 20
		or tax.description not in ("VAT @ 20.0", "VAT @ 20")
		or tax.cost_center not in (None, "", default_cost_center)
		or any(tax.get(field) for field in CUSTOM_TAX_ROW_FIELDS)
		or any(flt(tax.get(field)) for field in TAX_AMOUNT_FIELDS)
		or tax.get("item_wise_tax_detail") not in (None, "", "{}")
	):
		return False
	return doc.doctype != "Purchase Taxes and Charges Template" or (
		tax.category == "Total" and tax.add_deduct_tax == "Add"
	)


def _matches_legacy_item_template(doc, rate: int) -> bool:
	if doc.title not in (f"AT USt {rate}%", f"AT VSt {rate}%", f"DE MwSt {rate}%") or _has_custom_values(doc):
		return False
	is_german = doc.title.startswith("DE ")
	rates = (0, 7, 19) if is_german else (0, 10, 13, 20)
	if rate not in rates:
		return False
	selected = {f"250{rate:02d}", f"350{rate:02d}"}
	output_placeholders = {f"350{value:02d}" for value in rates}
	input_placeholders = {f"250{value:02d}" for value in rates}
	seen = set()
	for tax in doc.taxes:
		account = _legacy_template_account(doc.company, tax.tax_type)
		if (
			not account
			or account.company != doc.company
			or account.account_number in seen
			or tax.get("not_applicable")
			or _has_custom_values(tax)
		):
			return False
		number = account.account_number
		if number not in output_placeholders | input_placeholders:
			return False
		if flt(tax.tax_rate) != (rate if number in selected else 0):
			return False
		seen.add(number)
	# Known earlier shapes: the selected account(s), or all placeholders for
	# one direction with an optional matching purchase account added later.
	if not seen <= selected and seen not in (
		output_placeholders,
		output_placeholders | {f"250{rate:02d}"},
		input_placeholders,
	):
		return False
	primary = f"{('250' if doc.title.startswith('AT VSt ') else '350')}{rate:02d}"
	return primary in seen and not (doc.title.startswith("AT VSt ") and seen & output_placeholders)


def _matches_legacy_header(doc) -> bool:
	purchase = doc.doctype == "Purchase Taxes and Charges Template"
	direction = "Einkaufssteuern" if purchase else "Verkaufssteuern"
	if doc.title not in (f"Österreich - {direction}", f"Deutschland - {direction}"):
		return False
	if doc.is_default or doc.tax_category or _has_custom_values(doc):
		return False
	rates = (0, 7, 19) if doc.title.startswith("Deutschland") else (0, 10, 13, 20)
	prefix = "250" if purchase else "350"
	expected = {f"{prefix}{rate:02d}" for rate in rates}
	default_cost_center = frappe.get_cached_value("Company", doc.company, "cost_center")
	seen = set()
	row_rates = {}
	for tax in doc.taxes:
		account = _legacy_template_account(doc.company, tax.account_head)
		if (
			not account
			or account.company != doc.company
			or account.account_number in seen
			or tax.charge_type != "On Net Total"
			or tax.cost_center not in (None, "", default_cost_center)
			or tax.description != doc.title
			or any(tax.get(field) for field in CUSTOM_TAX_ROW_FIELDS)
			or any(flt(tax.get(field)) for field in TAX_AMOUNT_FIELDS)
			or tax.get("item_wise_tax_detail") not in (None, "", "{}")
			or _has_custom_values(tax)
		):
			return False
		if purchase and (tax.category != "Total" or tax.add_deduct_tax != "Add"):
			return False
		seen.add(account.account_number)
		row_rates[account.account_number] = flt(tax.rate)
	return seen == expected and (
		all(rate == 0 for rate in row_rates.values())
		or all(rate == int(number[3:]) for number, rate in row_rates.items())
	)


def _matches_legacy_account(doc) -> bool:
	if doc.account_number not in LEGACY_ACCOUNT_NUMBERS:
		return False
	rate = int(doc.account_number[3:])
	input_tax = doc.account_number.startswith("250")
	label = "Vorsteuer" if input_tax else "Umsatzsteuer"
	if not (
		doc.account_name == f"{label} {rate}%"
		and doc.account_type == "Tax"
		and not doc.is_group
		and doc.root_type == ("Asset" if input_tax else "Liability")
		and flt(doc.tax_rate) == rate
		and doc.report_type == "Balance Sheet"
		and not doc.get("balance_must_be")
		and doc.get("freeze_account") != "Yes"
		and not _has_custom_values(doc)
	):
		return False
	currency = doc.get("account_currency")
	return not currency or currency == frappe.get_cached_value("Company", doc.company, "default_currency")


def _legacy_template_account(company, name):
	account = frappe.db.get_value(
		"Account",
		name,
		[
			"company",
			"account_number",
			"account_name",
			"account_type",
			"is_group",
			"root_type",
			"report_type",
			"tax_rate",
			"freeze_account",
			"balance_must_be",
			"account_currency",
		],
		as_dict=True,
	)
	return account if account and account.company == company and _matches_legacy_account(account) else None


def _has_custom_values(doc) -> bool:
	meta = getattr(doc, "meta", None)
	return bool(meta and any(doc.get(field.fieldname) for field in meta.get_custom_fields()))


def _get_linked_references(doc):
	# Native link discovery resolves child-table links to their parent document,
	# including custom Link fields and installed apps' configuration records.
	from frappe.model.delete_doc import get_dynamic_linked_docs, get_linked_docs

	references = [*get_linked_docs(doc), *get_dynamic_linked_docs(doc), *_get_all_metadata_links(doc)]
	# Native Delete discovery may skip ignored doctypes and cancelled dynamic
	# links. These still represent usage and must never become dangling links.
	return list(
		{(link["reference_doctype"], link["reference_docname"]): link for link in references}.values()
	)


def _get_all_metadata_links(doc):
	"""Read every declared Link/Dynamic Link, including child and singleton rows."""
	from frappe.model.dynamic_links import get_dynamic_link_map
	from frappe.model.rename_doc import get_link_fields

	references = []
	for field in get_link_fields(doc.doctype):
		filters = {field["fieldname"]: doc.name}
		references.extend(_references_from_field(doc, field["parent"], filters))
	for field in get_dynamic_link_map().get(doc.doctype, []):
		filters = {field.options: doc.doctype, field.fieldname: doc.name}
		references.extend(_references_from_field(doc, field.parent, filters))
	return references


def _references_from_field(doc, doctype, filters):
	try:
		meta = frappe.get_meta(doctype)
	except frappe.DoesNotExistError:
		frappe.clear_last_message()
		# Stale custom Link metadata cannot establish that a default is unused.
		return [{"reference_doctype": doctype, "reference_docname": doctype}]
	if meta.issingle:
		if all(frappe.db.get_single_value(doctype, field) == value for field, value in filters.items()):
			return [{"reference_doctype": doctype, "reference_docname": doctype}]
		return []
	fields = ["name", "parent", "parenttype"] if meta.istable else ["name"]
	references = []
	for row in frappe.db.get_values(doctype, filters, fields, as_dict=True, order_by=None):
		parent = row.get("parent")
		parenttype = row.get("parenttype")
		reference_type = parenttype if parent and parenttype else doctype
		reference_name = parent if parent and parenttype else row.name
		if (reference_type, reference_name) != (doc.doctype, doc.name):
			references.append({"reference_doctype": reference_type, "reference_docname": reference_name})
	return references


def _has_active_references(doc, references=None) -> bool:
	for link in references if references is not None else _get_linked_references(doc):
		doctype, name = link["reference_doctype"], link["reference_docname"]
		# Ledger records and existing BMD mappings must still resolve historical
		# accounts after retirement; an enabled ERPNext ledger is not needed.
		if doctype in LEDGER_DOCTYPES or (
			doc.doctype == "Account" and doctype in BMD_ACCOUNT_REFERENCE_DOCTYPES
		):
			continue
		try:
			meta = frappe.get_meta(doctype)
		except frappe.DoesNotExistError:
			frappe.clear_last_message()
			return True
		fields = ["docstatus"]
		if meta.has_field("disabled"):
			fields.append("disabled")
		if meta.issingle:
			reference = frappe.get_doc(doctype)
		else:
			reference = frappe.db.get_value(doctype, name, fields, as_dict=True)
		if not reference or reference.get("docstatus") == 2 or reference.get("disabled"):
			continue
		if doctype in HISTORICAL_DOCTYPES and reference.get("docstatus") == 1:
			continue
		# Tax Rule, Item, Item Group, Company defaults, active templates, draft
		# transactions and orders all retain their usable configuration.
		return True
	return False


def _retire_document(doc) -> None:
	references = _get_linked_references(doc)
	if _has_active_references(doc, references):
		click.echo(f"  Preserving '{doc.name}': active configuration or an open transaction still uses it.")
		return
	# Account.on_trash raises plain ValidationError for any GL Entry before
	# Frappe checks links. Linked ledgers are retained with their original rates.
	if references or (doc.doctype == "Account" and frappe.db.exists("GL Entry", {"account": doc.name})):
		_disable_document(doc)
		return

	savepoint = f"retire_legacy_tax_{frappe.generate_hash(length=10)}"
	frappe.db.savepoint(savepoint)
	try:
		frappe.delete_doc(doc.doctype, doc.name, ignore_permissions=True)
		return
	except frappe.LinkExistsError:
		_rollback_attempt(savepoint, doc)
		doc = frappe.get_doc(doc.doctype, doc.name)
		if _has_active_references(doc):
			click.echo(
				f"  Preserving '{doc.name}': active configuration was found by native deletion checks."
			)
			return
	except frappe.ValidationError:
		_rollback_attempt(savepoint, doc)
		click.echo(f"  Preserving '{doc.name}': native validation prevents deleting this default.")
		return
	except Exception:
		_rollback_attempt(savepoint, doc)
		raise
	finally:
		frappe.db.release_savepoint(savepoint)
	_disable_document(doc)


def _disable_document(doc) -> None:
	if doc.disabled:
		return
	savepoint = f"disable_legacy_tax_{frappe.generate_hash(length=10)}"
	frappe.db.savepoint(savepoint)
	original_disabled = doc.disabled
	original_default = doc.get("is_default")
	try:
		doc.disabled = 1
		if doc.doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
			doc.is_default = 0
		doc.save(ignore_permissions=True)
	except frappe.ValidationError:
		_rollback_attempt(savepoint, doc)
		doc.disabled = original_disabled
		if doc.doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
			doc.is_default = original_default
		click.echo(f"  Preserving '{doc.name}': native validation prevents disabling this default.")
	except Exception:
		_rollback_attempt(savepoint, doc)
		raise
	finally:
		frappe.db.release_savepoint(savepoint)


def _rollback_attempt(savepoint, doc) -> None:
	# Native on_trash may move a NestedSet node before a later link check fails;
	# save hooks can also write before raising. Retain none of those writes.
	frappe.db.rollback(save_point=savepoint)
	frappe.clear_document_cache(doc.doctype, doc.name)
	frappe.clear_last_message()
