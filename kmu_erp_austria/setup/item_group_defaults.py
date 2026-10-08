"""Seed native Item Groups and company-specific defaults without replacing user data."""

import csv
import json
from collections import Counter
from decimal import Decimal

import click
import frappe
from frappe import _

TAX_CATEGORIES = (
	"AT Verkauf",
	"DE OSS Verkauf",
	"AT Einkauf",
	"EU Waren Einkauf",
	"EU Dienstleistung Einkauf",
	"RC Einkauf",
	"DE Einkauf",
)
STANDARD_ITEM_GROUPS = {
	"All Item Groups",
	"Products",
	"Services",
	"Consumable",
	"Raw Material",
	"Sub Assemblies",
}
LEGACY_AT_CATEGORIES = {"AT Verkauf", "AT Einkauf", "EU Waren Einkauf", "EU Dienstleistung Einkauf"}
JSON_RESOURCES = {"item_groups.json", "item_group_legacy_defaults.json"}


def _read_json(filename):
	if filename not in JSON_RESOURCES:
		raise ValueError("Unknown Item Group setup resource")
	# Only allowlisted bundled resources can reach Frappe's app-path resolver.
	with open(  # nosemgrep: frappe-security-file-traversal
		frappe.get_app_path("kmu_erp_austria", "data", filename), encoding="utf-8"
	) as source:
		return json.load(source)


def _existing_item_group(name):
	if frappe.db.exists("Item Group", name):
		return name
	if name in STANDARD_ITEM_GROUPS and frappe.db.exists("Item Group", _(name)):
		return _(name)
	return None


def ensure_item_groups():
	"""Create missing groups using Document/NestedSet APIs, preserving existing trees.

	The seeds live in data/, rather than fixtures/: Frappe imports every JSON file
	in fixtures/ on migration, replacing existing child-table defaults and taxes.
	"""
	group_names = {}
	root_groups = frappe.get_all("Item Group", fields=["name", "parent_item_group"])
	root = next((group.name for group in root_groups if not group.parent_item_group), None)
	if root:
		group_names["All Item Groups"] = root

	for spec in _read_json("item_groups.json"):
		name = spec["item_group_name"]
		parent = spec.get("parent_item_group") or ""
		parent_name = group_names.get(parent) or _existing_item_group(parent) or parent
		existing = group_names.get(name) or _existing_item_group(name)
		if existing:
			group_names[name] = existing
			doc = frappe.get_doc("Item Group", existing)
			modified = False
			if spec["is_group"] and not doc.is_group:
				doc.is_group = 1
				modified = True
			# The original seed classified restaurant services as Products.
			if name == "Speisen in der Gastronomie" and doc.parent_item_group == group_names.get("Products"):
				doc.parent_item_group = parent_name
				modified = True
			if modified:
				doc.save(ignore_permissions=True)
			continue

		doc = frappe.get_doc(
			{
				"doctype": "Item Group",
				"item_group_name": name,
				"parent_item_group": parent_name,
				"is_group": spec["is_group"],
			}
		)
		doc.insert(ignore_permissions=True)
		group_names[name] = doc.name
	return group_names


def import_item_group_defaults(company=None):
	"""Add defaults to Austrian companies; setup and migration own the transaction."""
	ensure_item_groups()
	companies = [company] if company else frappe.get_all("Company", pluck="name")
	for company_name in companies:
		if frappe.db.get_value("Company", company_name, "country") in {"Austria", "Österreich"}:
			_assign_defaults(company_name)
			migrate_legacy_item_taxes(company_name)


def _assign_defaults(company):
	unresolved = []
	legacy_defaults = {row["item_group"]: row for row in _read_json("item_group_legacy_defaults.json")}
	path = frappe.get_app_path("kmu_erp_austria", "data", "item_group_defaults.csv")
	# The CSV filename/app are constants; no request or document value forms its path.
	with open(path, newline="", encoding="utf-8") as source:  # nosemgrep: frappe-security-file-traversal
		for spec in csv.DictReader(source, delimiter=";"):
			name = _existing_item_group(spec["Item Group"].strip())
			if not name:
				continue
			doc = frappe.get_doc("Item Group", name)
			legacy = legacy_defaults.get(spec["Item Group"], {})
			titles = {
				category: spec.get(category, "").strip()
				for category in TAX_CATEGORIES
				if spec.get(category, "").strip()
			}
			targets = {
				category: _target_template(company, category, title) for category, title in titles.items()
			}
			for category, title in titles.items():
				if not targets[category]:
					click.echo(
						click.style(
							f"  NOTE: '{company}' / '{name}' / '{category}': tax category or item tax template '{title}' is missing or disabled.",
							fg="yellow",
						)
					)
			# Available business categories can be completed independently. Keep a
			# working legacy choice until all of its replacements are available.
			# An intentionally blank matrix for a mixed group is no replacement:
			# existing articles can still inherit that group's legacy tax choice.
			modified, blocked_categories = _remove_legacy_group_taxes(
				doc,
				company,
				legacy,
				remove_pristine=bool(targets)
				and all(targets.values())
				and _can_replace_legacy_tax(doc, company, titles.items()),
			)
			if not targets:
				for row in doc.get("taxes") or []:
					category, template = row.get("tax_category"), row.get("item_tax_template")
					if (
						category in legacy.get("taxes", {})
						and frappe.db.get_value("Item Tax Template", template, "company") == company
					):
						unresolved.append(
							{"item_group": name, "tax_category": category, "item_tax_template": template}
						)
						click.echo(
							click.style(
								f"  NOTE: '{company}' / '{name}': legacy tax choice '{template}' preserved; no equivalent group replacement is configured. Review existing articles before removing it.",
								fg="yellow",
							)
						)
			modified |= _assign_accounts(doc, company, spec, legacy)
			for category, title in titles.items():
				if category in blocked_categories or not targets[category]:
					continue
				modified |= _assign_tax(doc, company, category, title)
			if modified:
				doc.save(ignore_permissions=True)
	return {"unresolved": unresolved}


def _assign_accounts(doc, company, spec, legacy):
	income_number = spec.get("Revenue Account", "").strip()
	expense_number = spec.get("Expense Account", "").strip()
	income_account = _get_account(company, income_number) if income_number else None
	expense_account = _get_account(company, expense_number) if expense_number else None
	if not income_account and not expense_account:
		return False
	rows = [row for row in doc.get("item_group_defaults") or [] if row.get("company") == company]
	if not rows:
		doc.append(
			"item_group_defaults",
			{
				"company": company,
				"income_account": income_account,
				"expense_account": expense_account,
			},
		)
		return True
	# Only correct the former app's unmodified, demonstrably wrong 10% accounts
	# for ordinary plant-based milk drinks. Other existing account choices remain.
	if doc.name != "Milch & Milchmischgetränke (pflanzlich)" or len(rows) != 1:
		return False
	row = rows[0]
	if not _has_only_legacy_accounts(row, company, legacy):
		return False
	modified = False
	for field, account in (("income_account", income_account), ("expense_account", expense_account)):
		if account and row.get(field) != account:
			row.set(field, account)
			modified = True
	return modified


def _has_only_legacy_accounts(row, company, legacy):
	if not legacy or _has_custom_values(row):
		return False
	for field, key in (
		("income_account", "income_account_number"),
		("expense_account", "expense_account_number"),
	):
		if row.get(field) != _get_account(company, legacy[key]):
			return False
	return not any(
		row.get(field)
		for field in (
			"default_warehouse",
			"default_supplier",
			"default_inventory_account",
			"default_cogs_account",
			"buying_cost_center",
			"selling_cost_center",
			"default_price_list",
			"default_discount_account",
			"inventory_account_currency",
			"default_provisional_account",
			"purchase_expense_account",
			"purchase_expense_contra_account",
			"expenses_added_to_stock_account",
			"expenses_added_to_stock_contra_account",
			"deferred_expense_account",
			"deferred_revenue_account",
		)
	)


def _get_account(company, number):
	return frappe.db.get_value(
		"Account", {"company": company, "account_number": number, "is_group": 0, "disabled": 0}, "name"
	)


def _assign_tax(doc, company, category, title):
	# ERPNext selects the first matching row. Never add competing per-company
	# rows, including when an existing row has validity dates or rate limits.
	for row in doc.get("taxes") or []:
		if (
			row.get("tax_category") == category
			and frappe.db.get_value("Item Tax Template", row.get("item_tax_template"), "company") == company
		):
			return False
	template = _target_template(company, category, title)
	if not template:
		return False
	doc.append("taxes", {"item_tax_template": template, "tax_category": category})
	return True


def _target_template(company, category, title):
	if not frappe.db.exists("Tax Category", category) or frappe.db.get_value(
		"Tax Category", category, "disabled"
	):
		return None
	return frappe.db.get_value(
		"Item Tax Template", {"company": company, "title": title, "disabled": 0}, "name"
	)


def _remove_legacy_group_taxes(doc, company, legacy, *, remove_pristine=True):
	"""Replace only recognized app defaults, leaving customized and Item rows alone."""
	modified = False
	blocked = set()
	candidates = []
	for row in list(doc.get("taxes") or []):
		category = row.get("tax_category")
		title = legacy.get("taxes", {}).get(category)
		if not title:
			continue
		template_name = row.get("item_tax_template")
		if frappe.db.get_value("Item Tax Template", template_name, "company") != company:
			continue
		template = frappe.get_doc("Item Tax Template", template_name)
		pristine = template.title == title and _is_pristine_legacy_tax(row, template, category)
		candidates.append((row, category, pristine))
		if not pristine:
			blocked.update(LEGACY_AT_CATEGORIES if category == "Österreich" else {"DE OSS Verkauf"})
	counts = Counter(category for _, category, _ in candidates)
	for category, count in counts.items():
		if count > 1:
			blocked.update(LEGACY_AT_CATEGORIES if category == "Österreich" else {"DE OSS Verkauf"})
	# Inspect the whole category before deleting any row: a later custom row
	# must not become the first selectable legacy row after a partial cleanup.
	for row, category, pristine in candidates:
		category_blocked = bool(
			blocked & (LEGACY_AT_CATEGORIES if category == "Österreich" else {"DE OSS Verkauf"})
		)
		if pristine and remove_pristine and not category_blocked:
			doc.remove(row)
			modified = True
	return modified, blocked


def _is_pristine_legacy_tax(row, template, category, *, require_output=True):
	if (
		_has_custom_values(row)
		or _has_custom_values(template)
		or template.get("disabled")
		or row.get("valid_from")
		or any(Decimal(str(row.get(field) or 0)) != 0 for field in ("minimum_net_rate", "maximum_net_rate"))
	):
		return False
	try:
		rate = Decimal(template.title.rsplit(" ", 1)[-1].removesuffix("%"))
	except (ValueError, ArithmeticError):
		return False
	allowed_rates = (
		{Decimal(0), Decimal(10), Decimal(13), Decimal(20)}
		if category == "Österreich"
		else {Decimal(0), Decimal(7), Decimal(19)}
	)
	if rate not in allowed_rates:
		return False
	suffix = f"{int(rate):02d}"
	selected_accounts = {f"350{suffix}", f"250{suffix}"}
	known_output_placeholders = {f"350{value:02d}" for value in (0, 10, 13, 20)}
	known_input_placeholders = {f"250{value:02d}" for value in (0, 10, 13, 20)}
	allowed = selected_accounts
	if category == "Österreich":
		allowed = selected_accounts | known_output_placeholders | known_input_placeholders
	accounts = set()
	for tax in template.get("taxes") or []:
		if tax.get("not_applicable") or _has_custom_values(tax):
			return False
		account = frappe.db.get_value(
			"Account", tax.get("tax_type"), ["account_number", "company"], as_dict=True
		)
		if not account or account.company != template.company or account.account_number not in allowed:
			return False
		expected_rate = rate if account.account_number in selected_accounts else Decimal(0)
		if Decimal(str(tax.get("tax_rate") or 0)) != expected_rate:
			return False
		if account.account_number in accounts:
			return False
		accounts.add(account.account_number)
	if not accounts <= selected_accounts and accounts not in (
		known_output_placeholders,
		known_output_placeholders | {f"250{suffix}"},
		known_input_placeholders,
	):
		return False
	return f"350{suffix}" in accounts if require_output else bool(accounts)


def _has_custom_values(doc):
	meta = getattr(doc, "meta", None)
	return bool(meta and any(doc.get(field.fieldname) for field in meta.get_custom_fields()))


def migrate_legacy_item_taxes(company):
	"""Move recognizable direct Item choices to their native business categories.

	Input-only AT VSt templates retain their purchase intent; a legacy AT USt
	template with both accounts retains both intents. Unknown/customized choices
	and unclear service OSS cases remain available for manual review. Historical
	invoice children and Item Tax Template documents are never changed here.
	"""
	changed = []
	unresolved = []
	item_names = frappe.get_all(
		"Item Tax",
		filters={"parenttype": "Item", "tax_category": ["in", ["Österreich", "Deutschland"]]},
		pluck="parent",
		distinct=True,
	)
	for name in item_names:
		doc = frappe.get_doc("Item", name)
		modified = False
		legacy_rows = [
			row
			for row in doc.get("taxes") or []
			if row.get("tax_category") in {"Österreich", "Deutschland"}
			and frappe.db.get_value("Item Tax Template", row.get("item_tax_template"), "company") == company
		]
		counts = Counter(row.get("tax_category") for row in legacy_rows)
		for row in legacy_rows:
			category, template_name = row.get("tax_category"), row.get("item_tax_template")
			if counts[category] > 1:
				unresolved.append({"item": name, "item_tax_template": template_name})
				continue
			template = frappe.get_doc("Item Tax Template", template_name)
			targets = _direct_legacy_tax_targets(doc, row, template, category)
			if not targets or not _can_replace_legacy_tax(doc, company, targets):
				unresolved.append({"item": name, "item_tax_template": template_name})
				continue
			for target_category, title in targets:
				_assign_tax(doc, company, target_category, title)
			doc.remove(row)
			modified = True
		if modified:
			doc.save(ignore_permissions=True)
			changed.append(name)
	return {"changed": changed, "unresolved": unresolved}


def _can_replace_legacy_tax(doc, company, targets):
	for category, title in targets:
		template = _target_template(company, category, title)
		if not template:
			return False
		rows = [
			row
			for row in doc.get("taxes") or []
			if row.get("tax_category") == category
			and frappe.db.get_value("Item Tax Template", row.get("item_tax_template"), "company") == company
		]
		# A custom or dated target is not a continuous equivalent of the old
		# unrestricted choice. Preserve both configurations for explicit review.
		if len(rows) > 1 or any(
			row.get("item_tax_template") != template
			or row.get("valid_from")
			or _has_custom_values(row)
			or any(
				Decimal(str(row.get(field) or 0)) != 0 for field in ("minimum_net_rate", "maximum_net_rate")
			)
			for row in rows
		):
			return False
	return True


def _direct_legacy_tax_targets(item, row, template, category):
	if not _is_pristine_legacy_tax(row, template, category, require_output=False):
		return []
	rate = template.title.rsplit(" ", 1)[-1]
	number = int(Decimal(rate.removesuffix("%")))
	account_numbers = {
		frappe.db.get_value("Account", tax.tax_type, "account_number") for tax in template.taxes
	}
	input_account = f"250{number:02d}" in account_numbers
	output_account = f"350{number:02d}" in account_numbers
	goods, publication = _item_tax_business_kind(item)
	if category == "Österreich":
		if template.title.startswith("AT VSt ") and input_account and not output_account and number:
			targets = [("AT Einkauf", f"AT Einkauf {rate}")]
		elif template.title.startswith("AT USt ") and output_account:
			targets = [("AT Verkauf", f"AT Verkauf {rate}" if number else "AT Verkauf befreit")]
			if input_account and number:
				targets.append(("AT Einkauf", f"AT Einkauf {rate}"))
		else:
			return []
		if goods and input_account and number:
			targets.append(("EU Waren Einkauf", f"EU Erwerb {rate}"))
		return targets
	if (
		template.title.startswith("DE MwSt ")
		and output_account
		and number
		and (goods or (publication and number == 7))
	):
		targets = [("DE OSS Verkauf", f"DE OSS {rate}")]
		if input_account:
			targets.append(("DE Einkauf", f"DE Einkauf {rate}"))
		return targets
	return []


def _item_tax_business_kind(item):
	goods = bool(item.get("is_stock_item"))
	publication = False
	group = item.get("item_group")
	seen = set()
	while group and group not in seen:
		seen.add(group)
		goods |= group in {"Products", _("Products")}
		publication |= group == "Elektronische Publikation"
		group = frappe.db.get_value("Item Group", group, "parent_item_group")
	return goods, publication
