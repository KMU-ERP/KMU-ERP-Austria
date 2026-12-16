"""Move recognizable tax master data to the category-free configuration.

Only masters are changed. Transaction children, ledgers and export snapshots are
never rewritten; linked old masters remain available for those documents.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path

import frappe
from frappe.model import no_value_fields

from kmu_erp_austria.setup import legacy_tax_cleanup as cleanup

NEUTRAL_ITEM_GROUP = "Allgemein"
STANDARD_GROUPS = frozenset(
	{
		"All Item Groups",
		"Products",
		"Services",
		"Consumable",
		"Raw Material",
		"Sub Assemblies",
	}
)
LEGACY_CATEGORIES = frozenset(
	{
		"Österreich",
		"Deutschland",
		"AT Verkauf",
		"DE OSS Verkauf",
		"EU Waren Verkauf",
		"EU Dienstleistung Verkauf",
		"AT Einkauf",
		"EU Waren Einkauf",
		"EU Dienstleistung Einkauf",
		"RC Einkauf",
		"DE Einkauf",
	}
)
CASE_ACCOUNTS = {
	"AT Verkauf": ("3500",),
	"AT Einkauf": ("2500",),
	"DE OSS": ("3511",),
	"DE Einkauf": ("2511",),
	"EU Erwerb": ("2501", "3501"),
	"EU Dienstleistung Einkauf": ("2508", "3508"),
	"RC Einkauf": ("2502", "3502"),
}
CASE_RATES = {
	"AT Verkauf": (0, 20, 10, 13, Decimal("4.9")),
	"AT Einkauf": (20, 10, 13, Decimal("4.9")),
	"EU Erwerb": (20, 10, 13, Decimal("4.9")),
	"EU Dienstleistung Einkauf": (20, 10, 13),
	"RC Einkauf": (20,),
	"DE OSS": (19, 7),
	"DE Einkauf": (19, 7),
}
DOCUMENT_ACCOUNTS = {
	"AT Verkauf": ("3500",),
	"DE OSS Verkauf": ("3511",),
	"EU Waren Verkauf": (),
	"EU Dienstleistung Verkauf": (),
	"AT Einkauf": ("2500",),
	"EU Waren Einkauf": ("2501", "3501"),
	"EU Dienstleistung Einkauf": ("2508", "3508"),
	"RC Einkauf": ("2502", "3502"),
	"DE Einkauf": ("2511",),
}
HEADER_DESCRIPTIONS = {
	"3500": "Umsatzsteuer Österreich",
	"2500": "Vorsteuer Österreich",
	"3511": "Umsatzsteuer Deutschland – OSS",  # noqa: RUF001 - original seeded description
	"2511": "Deutsche Vorsteuer",
	"2501": "Vorsteuer innergemeinschaftlicher Erwerb",
	"3501": "Erwerbsteuer innergemeinschaftlicher Erwerb",
	"2508": "Vorsteuer sonstige Leistungen EU",
	"3508": "Umsatzsteuer sonstige Leistungen EU",
	"2502": "Vorsteuer Reverse Charge",
	"3502": "Umsatzsteuer Reverse Charge",
}
RULE_FILTERS = (
	"customer",
	"customer_group",
	"supplier",
	"supplier_group",
	"item",
	"item_group",
	"billing_city",
	"billing_county",
	"billing_state",
	"billing_zipcode",
	"billing_country",
	"shipping_city",
	"shipping_county",
	"shipping_state",
	"shipping_zipcode",
	"shipping_country",
)
ROW_METADATA = frozenset(
	{
		"doctype",
		"name",
		"owner",
		"creation",
		"modified",
		"modified_by",
		"docstatus",
		"parent",
		"parenttype",
		"parentfield",
		"idx",
		"company",
	}
)
AUDIT_REFERENCE_DOCTYPES = frozenset({"Comment", "Version"})


class UnclearTaxConfiguration(ValueError):
	"""A master cannot be simplified without guessing its previous behavior."""


def migrate_simplified_tax_setup(company: str) -> dict:
	"""Migrate app-owned defaults without committing or changing transactions.

	Run after the new tax templates have been provisioned. Repeated calls are
	idempotent. Reports explain retained custom/open-document configuration.
	"""
	report = {key: [] for key in ("items", "masters", "deleted", "disabled", "preserved")}
	if frappe.get_cached_value("Company", company, "country") not in ("Austria", "Österreich"):
		return report
	groups = _tax_group_names()
	active_categories = _active_legacy_categories()
	item_names = set(frappe.get_all("Item", filters={"item_group": ["in", sorted(groups)]}, pluck="name"))
	item_names.update(
		frappe.get_all(
			"Item Tax",
			filters={"parenttype": "Item", "tax_category": ["in", sorted(LEGACY_CATEGORIES)]},
			pluck="parent",
			distinct=True,
		)
	)
	neutral = _ensure_neutral_group() if item_names else None
	for name in sorted(item_names):
		_migrate_item(name, groups, neutral, active_categories, report)
	_update_stock_group(groups, neutral, report)
	_clear_party_categories(report)
	_retire_old_rules(company, report)
	_clear_unused_group_taxes(groups, report)
	_retire_old_templates(company, report)
	# Children first: native links prevent deleting a branch that still has a child.
	for name in frappe.get_all(
		"Item Group", filters={"name": ["in", sorted(groups)]}, pluck="name", order_by="lft desc"
	):
		_retire(frappe.get_doc("Item Group", name), report)
	for name in sorted(LEGACY_CATEGORIES):
		if frappe.db.exists("Tax Category", name):
			_retire(frappe.get_doc("Tax Category", name), report)
	return report


def _tax_group_names() -> set[str]:
	path = Path(frappe.get_app_path("kmu_erp_austria", "data", "item_groups.json"))
	groups = json.loads(path.read_text(encoding="utf-8"))
	return {row["item_group_name"] for row in groups} - STANDARD_GROUPS


def _ensure_neutral_group() -> str:
	if frappe.db.exists("Item Group", NEUTRAL_ITEM_GROUP):
		if frappe.get_cached_value("Item Group", NEUTRAL_ITEM_GROUP, "is_group"):
			raise UnclearTaxConfiguration(
				"Item Group Allgemein already exists as a branch; a neutral leaf is required."
			)
		return NEUTRAL_ITEM_GROUP
	root = frappe.db.get_value("Item Group", {"parent_item_group": ["is", "not set"]}, "name")
	if not root:
		# ERPNext's wizard normally creates this root. App installation can run
		# before the wizard, so use the same native NestedSet document shape.
		root = (
			frappe.get_doc(
				{
					"doctype": "Item Group",
					"item_group_name": "All Item Groups",
					"parent_item_group": "",
					"is_group": 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
	return (
		frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": NEUTRAL_ITEM_GROUP,
				"parent_item_group": root,
				"is_group": 0,
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


def ensure_neutral_item_group() -> str:
	"""Provision the single neutral leaf used by fresh installs and migrations."""
	return _ensure_neutral_group()


def _migrate_item(name, tax_groups, neutral, active_categories, report):
	doc = frappe.get_doc("Item", name)
	group = frappe.get_doc("Item Group", doc.item_group)
	move_group = doc.item_group in tax_groups
	savepoint = f"simplify_item_tax_{frappe.generate_hash(length=10)}"
	frappe.db.savepoint(savepoint)
	try:
		if move_group and cleanup._has_custom_values(group):
			raise UnclearTaxConfiguration(
				"Item Group has custom values that cannot be transferred to the item."
			)
		defaults = _default_changes(doc, group) if move_group else []
		profiles, consumed, retained = _item_profiles(doc, group, move_group, active_categories)
	except (UnclearTaxConfiguration, ValueError) as error:
		# Profile creation can precede an incompatible choice in another company.
		# A retained item must not leave unused partially created profile masters.
		frappe.db.rollback(save_point=savepoint)
		report["preserved"].append({"doctype": "Item", "name": name, "reason": str(error)})
		return
	finally:
		frappe.db.release_savepoint(savepoint)
	modified = False
	for target, values in defaults:
		if target is None:
			doc.append("item_defaults", values)
		else:
			for field, value in values.items():
				target.set(field, value)
		modified = True
	for row in consumed:
		doc.remove(row)
		modified = True
	for values in retained:
		if not any(
			row.get("tax_category") == values["tax_category"]
			and row.get("item_tax_template") == values["item_tax_template"]
			for row in doc.get("taxes") or []
		):
			doc.append("taxes", values)
			modified = True
	for template in profiles:
		if not any(
			row.get("item_tax_template") == template and not row.get("tax_category")
			for row in doc.get("taxes") or []
		):
			doc.append("taxes", {"item_tax_template": template, "tax_category": ""})
			modified = True
	if move_group:
		doc.item_group = neutral
		modified = True
	if modified:
		# Each variant is migrated with its own defaults; native propagation from
		# a template would otherwise overwrite it before its turn in this loop.
		doc.flags.dont_update_variants = True
		doc.save(ignore_permissions=True)
		report["items"].append(name)


def _default_changes(item, group):
	"""Preserve all companies and populated custom default fields, item first."""
	changes = []
	defaults = {}
	fields = [
		field.fieldname
		for field in frappe.get_meta("Item Default").fields
		if field.fieldname not in ROW_METADATA and field.fieldtype not in no_value_fields
	]
	for ancestor in _ancestors(group):
		seen = set()
		for source in ancestor.get("item_group_defaults") or []:
			company = source.get("company")
			if not company or company in seen:
				raise UnclearTaxConfiguration("Item Group has missing or duplicate company defaults.")
			seen.add(company)
			values = defaults.setdefault(company, {})
			for field in fields:
				if source.get(field) not in (None, "") and field not in values:
					values[field] = source.get(field)
	for company, source in defaults.items():
		matches = [row for row in item.get("item_defaults") or [] if row.get("company") == company]
		if len(matches) > 1:
			raise UnclearTaxConfiguration("Item has duplicate company defaults.")
		target = matches[0] if matches else None
		values = {
			field: value
			for field, value in source.items()
			if target is None or target.get(field) in (None, "")
		}
		if values:
			changes.append((target, {"company": company, **values}))
	return changes


def _ancestors(group):
	seen = set()
	while group:
		if group.name in seen:
			raise UnclearTaxConfiguration("Item Group tree contains a cycle.")
		seen.add(group.name)
		yield group
		parent = group.get("parent_item_group")
		group = frappe.get_doc("Item Group", parent) if parent else None


def _item_profiles(item, group, move_group, active_categories=frozenset()):
	"""Collapse the effective category matrix to one native exception per company."""
	from kmu_erp_austria.setup.tax_templates import ensure_item_tax_profile

	item_rows = list(item.get("taxes") or [])
	if not item_rows and item.get("variant_of"):
		# ERPNext obtains taxes from the variant template when the variant has none.
		item_rows = list(frappe.get_doc("Item", item.variant_of).get("taxes") or [])
	groups = list(_ancestors(group)) if move_group else []
	rows_by_company = {}
	consumed = []
	retained = []
	for level in [item_rows, *[list(parent.get("taxes") or []) for parent in groups]]:
		seen_categories = set()
		for row in level:
			template = frappe.get_doc("Item Tax Template", row.item_tax_template)
			if template.get("disabled"):
				# A disabled assignment has no native effect; it can remain for review.
				if move_group and row not in item_rows:
					continue
				if row in item_rows and row.get("tax_category") in LEGACY_CATEGORIES:
					consumed.append(row)
				continue
			company = template.company
			category = row.get("tax_category") or ""
			key = (company, category)
			if key in seen_categories:
				raise UnclearTaxConfiguration("Multiple Item Tax choices share one company/category.")
			seen_categories.add(key)
			if category not in LEGACY_CATEGORIES:
				if move_group and row not in item_rows:
					raise UnclearTaxConfiguration("Item Group has a custom tax assignment.")
				# Leave unrelated categories and existing simplified profiles alone.
				continue
			if (
				row.get("valid_from")
				or any(
					Decimal(str(row.get(field) or 0)) != 0
					for field in ("minimum_net_rate", "maximum_net_rate")
				)
				or cleanup._has_custom_values(row)
			):
				raise UnclearTaxConfiguration("A dated, rate-limited or custom Item Tax choice needs review.")
			if frappe.get_cached_value("Company", company, "country") not in ("Austria", "Österreich"):
				raise UnclearTaxConfiguration(
					"Item taxes belong to a company outside the Austrian configuration."
				)
			rates = _recognized_item_rates(template)
			if rates is None:
				raise UnclearTaxConfiguration("A customized Item Tax Template needs review.")
			by_category = rows_by_company.setdefault(company, {})
			if category not in by_category:
				by_category[category] = rates
				if category in active_categories and row not in (item.get("taxes") or []):
					retained.append({"item_tax_template": row.item_tax_template, "tax_category": category})
			if row in (item.get("taxes") or []) and category not in active_categories:
				consumed.append(row)
	profiles = []
	for company, categories in rows_by_company.items():
		combined = {}
		for rates in categories.values():
			for account, rate in rates.items():
				if account in combined and combined[account] != rate:
					raise UnclearTaxConfiguration(
						"Different categories specify conflicting rates for the same account."
					)
				combined[account] = rate
		# An existing category-free custom choice must never be hidden by a new profile.
		existing = [
			row.item_tax_template
			for row in item.get("taxes") or []
			if not row.get("tax_category")
			and frappe.get_cached_value("Item Tax Template", row.item_tax_template, "company") == company
		]
		if existing:
			if len(existing) != 1 or not _profile_covers_rates(existing[0], company, combined):
				raise UnclearTaxConfiguration(
					"Item already has a different category-free tax choice for this company."
				)
			profile = existing[0]
		else:
			profile = ensure_item_tax_profile(company, combined)
		if profile:
			profiles.append(profile)
	return profiles, consumed, retained


def _profile_covers_rates(name, company, required):
	"""Recognize a full migrated profile from a remaining active legacy subset."""
	from kmu_erp_austria.setup.tax_templates import TAX_ACCOUNT_DEFAULT_RATES

	template = frappe.get_doc("Item Tax Template", name)
	if template.company != company or template.get("disabled"):
		return False
	rates = {}
	for row in template.taxes:
		account = frappe.get_cached_value(
			"Account", row.tax_type, ["account_number", "company"], as_dict=True
		)
		if (
			not account
			or account.company != company
			or account.account_number in rates
			or row.get("not_applicable")
		):
			return False
		rates[account.account_number] = Decimal(str(row.tax_rate or 0))
	return all(
		rates.get(number, Decimal(str(TAX_ACCOUNT_DEFAULT_RATES.get(number, -1)))) == rate
		for number, rate in required.items()
	)


def _active_legacy_categories():
	"""Keep old item choices reachable while open documents/custom rules need them."""
	active = set()
	masters = {
		"Customer",
		"Supplier",
		"Address",
		"Item",
		"Item Group",
		"Sales Taxes and Charges Template",
		"Purchase Taxes and Charges Template",
		"BMD Tax Mapping",
		"BMD Account Mapping",
	}
	for name in LEGACY_CATEGORIES:
		if not frappe.db.exists("Tax Category", name):
			continue
		doc = frappe.get_doc("Tax Category", name)
		for reference in _configuration_references(doc):
			doctype = reference["reference_doctype"]
			if doctype in masters:
				continue
			if doctype == "Tax Rule":
				rule = frappe.get_doc(doctype, reference["reference_docname"])
				if _is_generated_old_rule(rule):
					continue
			if cleanup._has_active_references(doc, [reference]):
				active.add(name)
				break
	return active


def _update_stock_group(groups, neutral, report):
	if not frappe.get_meta("Stock Settings").has_field("item_group"):
		return
	doc = frappe.get_doc("Stock Settings")
	if not doc.get("item_group") or doc.get("item_group") in groups:
		doc.item_group = neutral or _ensure_neutral_group()
		doc.save(ignore_permissions=True)
		report["masters"].append({"doctype": "Stock Settings", "name": "Stock Settings"})


def _clear_unused_group_taxes(groups, report):
	for name in sorted(groups):
		if not frappe.db.exists("Item Group", name):
			continue
		doc = frappe.get_doc("Item Group", name)
		descendants = frappe.get_all(
			"Item Group", filters={"lft": [">=", doc.lft], "rgt": ["<=", doc.rgt]}, pluck="name"
		)
		if frappe.db.exists("Item", {"item_group": ["in", descendants or [name]]}):
			continue
		changed = False
		for row in list(doc.get("taxes") or []):
			if row.get("tax_category") not in LEGACY_CATEGORIES or cleanup._has_custom_values(row):
				continue
			template = frappe.get_doc("Item Tax Template", row.item_tax_template)
			if _recognized_item_rates(template) is not None:
				doc.remove(row)
				changed = True
		if changed:
			doc.save(ignore_permissions=True)
			report["masters"].append({"doctype": "Item Group", "name": name})


def _recognized_item_rates(template):
	if cleanup._has_custom_values(template):
		return None
	match = re.fullmatch(r"(.+) (20|10|13|4,9|19|7)%", template.title or "")
	if template.title == "AT Verkauf befreit":
		prefix, rate = "AT Verkauf", Decimal(0)
	elif match and match[1] in CASE_ACCOUNTS:
		prefix, rate = match[1], Decimal(match[2].replace(",", "."))
		if rate not in CASE_RATES[prefix]:
			return None
	else:
		legacy = re.fullmatch(r"(?:AT (?:USt|VSt)|DE MwSt) (0|7|10|13|19|20)%", template.title or "")
		if not legacy or not cleanup._matches_legacy_item_template(template, int(legacy[1])):
			return None
		result = {}
		for tax in template.taxes:
			number = frappe.get_cached_value("Account", tax.tax_type, "account_number")
			if Decimal(str(tax.tax_rate or 0)) or (int(legacy[1]) == 0 and number.endswith("00")):
				# Old account-per-rate templates used 35010/25010 and 35019/25019.
				target = (
					("3511" if number.startswith("350") else "2511")
					if template.title.startswith("DE ")
					else ("3500" if number.startswith("350") else "2500")
				)
				result[target] = Decimal(str(tax.tax_rate or 0))
		return result
	rows = {}
	for tax in template.taxes:
		if tax.get("not_applicable") or cleanup._has_custom_values(tax):
			return None
		account = frappe.get_cached_value(
			"Account", tax.tax_type, ["account_number", "company"], as_dict=True
		)
		if not account or account.company != template.company or account.account_number in rows:
			return None
		if Decimal(str(tax.tax_rate or 0)) != rate:
			return None
		rows[account.account_number] = rate
	return rows if set(rows) == set(CASE_ACCOUNTS[prefix]) else None


def _clear_party_categories(report):
	for doctype in ("Customer", "Supplier", "Address"):
		if not frappe.get_meta(doctype).has_field("tax_category"):
			continue
		for name in frappe.get_all(
			doctype, filters={"tax_category": ["in", sorted(LEGACY_CATEGORIES)]}, pluck="name"
		):
			doc = frappe.get_doc(doctype, name)
			doc.tax_category = ""
			doc.save(ignore_permissions=True)
			report["masters"].append({"doctype": doctype, "name": name})


def _retire_old_rules(company, report):
	for name in frappe.get_all(
		"Tax Rule",
		filters={"company": company, "tax_category": ["in", sorted(LEGACY_CATEGORIES)]},
		pluck="name",
	):
		doc = frappe.get_doc("Tax Rule", name)
		if _is_generated_old_rule(doc):
			_retire(doc, report)
		else:
			report["preserved"].append(
				{"doctype": "Tax Rule", "name": name, "reason": "Custom or dated tax rule retained."}
			)


def _is_generated_old_rule(doc):
	if (
		any(doc.get(field) for field in (*RULE_FILTERS, "from_date", "to_date", "use_for_shopping_cart"))
		or cleanup._has_custom_values(doc)
		or int(doc.priority or 0) != 1
		or doc.get("tax_type") not in ("Sales", "Purchase")
		or not doc.get("company")
	):
		return False
	doctype = f"{doc.tax_type} Taxes and Charges Template"
	template = doc.get("sales_tax_template" if doc.tax_type == "Sales" else "purchase_tax_template")
	if not template:
		return False
	header = frappe.get_doc(doctype, template)
	return header.company == doc.company and header.title == doc.tax_category and _is_old_header(header)


def _retire_old_templates(company, report):
	for name in frappe.get_all("Item Tax Template", filters={"company": company}, pluck="name"):
		doc = frappe.get_doc("Item Tax Template", name)
		if _recognized_item_rates(doc) is not None:
			_retire(doc, report)
	for doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
		for name in frappe.get_all(doctype, filters={"company": company}, pluck="name"):
			doc = frappe.get_doc(doctype, name)
			if _is_old_header(doc) or cleanup._matches_legacy_header(doc):
				_retire(doc, report)


def _is_old_header(doc):
	expected = DOCUMENT_ACCOUNTS.get(doc.title)
	if (
		expected is None
		or doc.get("tax_category") != doc.title
		or doc.get("is_default")
		or cleanup._has_custom_values(doc)
	):
		return False
	accounts = []
	for row in doc.taxes:
		if (
			cleanup._has_custom_values(row)
			or row.charge_type != "On Net Total"
			or Decimal(str(row.rate or 0)) != 0
		):
			return False
		if any(row.get(field) for field in cleanup.CUSTOM_TAX_ROW_FIELDS) or any(
			Decimal(str(row.get(field) or 0)) for field in cleanup.TAX_AMOUNT_FIELDS
		):
			return False
		account = frappe.get_cached_value(
			"Account", row.account_head, ["account_number", "company"], as_dict=True
		)
		if not account or account.company != doc.company:
			return False
		if row.get("description") != HEADER_DESCRIPTIONS.get(account.account_number):
			return False
		if row.get("item_wise_tax_detail") not in (None, "", "{}") or row.get("cost_center") not in (
			None,
			"",
			frappe.get_cached_value("Company", doc.company, "cost_center"),
		):
			return False
		accounts.append(account.account_number)
		if doc.doctype.startswith("Purchase") and (
			row.get("category") != "Total"
			or row.get("add_deduct_tax") != ("Deduct" if account.account_number.startswith("35") else "Add")
		):
			return False
	return len(accounts) == len(expected) and set(accounts) == set(expected)


def _retire(doc, report):
	"""Delete only unlinked masters; retain links and all historical contents."""
	references = _configuration_references(doc)
	if references:
		if doc.meta.has_field("disabled") and not cleanup._has_active_references(doc, references):
			cleanup._disable_document(doc)
			report["disabled" if doc.get("disabled") else "preserved"].append(
				{"doctype": doc.doctype, "name": doc.name}
			)
		else:
			report["preserved"].append({"doctype": doc.doctype, "name": doc.name})
		return
	savepoint = f"simplify_tax_{frappe.generate_hash(length=10)}"
	frappe.db.savepoint(savepoint)
	try:
		frappe.delete_doc(doc.doctype, doc.name, ignore_permissions=True)
		report["deleted"].append({"doctype": doc.doctype, "name": doc.name})
	except frappe.LinkExistsError, frappe.ValidationError:
		cleanup._rollback_attempt(savepoint, doc)
		report["preserved"].append({"doctype": doc.doctype, "name": doc.name})
	finally:
		frappe.db.release_savepoint(savepoint)


def _configuration_references(doc):
	# Native delete removes a master's own comments and versions. They record
	# its maintenance, rather than an active setup or a historical transaction.
	return [
		reference
		for reference in cleanup._get_linked_references(doc)
		if reference["reference_doctype"] not in AUDIT_REFERENCE_DOCTYPES
	]
