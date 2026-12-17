from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

import frappe
from frappe import _
from frappe.utils import getdate, nowdate

from kmu_erp_austria.bmd_export.services.account_suggestion_sources import (
	ensure_account_suggestion_sources,
	get_rule_evidence,
)

USAGES = {
	"own_use": "Own use",
	"consumption": "Consumables and materials",
	"resale": "Resale",
	"service": "Purchased service",
	"unknown": "I am not sure",
}
CATEGORIES = {
	"office": "Office supplies",
	"packaging": "Packaging",
	"raw_material": "Raw materials",
	"auxiliary": "Auxiliary materials",
	"operating": "Operating materials",
	"tools": "Tools and production aids",
	"license": "Licences",
	"software_maintenance": "Software maintenance",
	"repair": "Repairs and maintenance",
	"external": "External services",
	"transport": "Transport",
	"other": "Other / I am not sure",
}
CONFIRMED_SOURCES = {"invoice", "item", "item_group", "brand", "item_draft"}
GWG_STANDARD_KEY = "gwg_7021"
EARLIEST_GWG_DATE = date(2023, 1, 1)
INELIGIBLE_ACCOUNT_TYPES = {
	"Tax",
	"Stock",
	"Stock Adjustment",
	"Stock Received But Not Billed",
	"Expenses Included In Valuation",
	"Expenses Included In Asset Valuation",
}


def money_value(value) -> Decimal | None:
	"""Missing acquisition costs must remain unknown, including for Item forms."""
	if value is None or value == "":
		return None
	try:
		amount = Decimal(str(value))
	except (InvalidOperation, ValueError, TypeError):
		frappe.throw(_("Purchase cost must be a valid number."))
	if not amount.is_finite() or amount < 0:
		frappe.throw(_("Purchase cost must be a finite, non-negative number."))
	return amount


def _settings(company: str) -> dict:
	if not frappe.db.exists("BMD Export Settings", company):
		return {}
	doc = frappe.get_cached_doc("BMD Export Settings", company)
	return {
		"account_suggestion_gwg_limit": doc.get("account_suggestion_gwg_limit"),
		"account_suggestion_gwg_valid_from": doc.get("account_suggestion_gwg_valid_from"),
		"account_suggestion_ai_enabled": doc.get("account_suggestion_ai_enabled"),
	}


def _expense_accounts(company: str) -> list[dict]:
	# get_list applies the user's Account permissions and company restrictions.
	return frappe.get_list(
		"Account",
		filters={
			"company": company,
			"is_group": 0,
			"disabled": 0,
			"root_type": "Expense",
			"report_type": "Profit and Loss",
			"account_type": ["not in", list(INELIGIBLE_ACCOUNT_TYPES)],
		},
		fields=[
			"name",
			"account_number",
			"account_name",
			"account_type",
			"company",
			"root_type",
			"report_type",
			"disabled",
			"is_group",
		],
		order_by="account_number, name",
		limit_page_length=0,
	)


def _rules(company: str) -> list[dict]:
	if not frappe.db.exists("DocType", "Account Suggestion Rule"):
		return []
	if not frappe.has_permission("Account Suggestion Rule", ptype="read"):
		return []
	return frappe.get_list(
		"Account Suggestion Rule",
		filters={"company": company, "enabled": 1},
		fields="*",
		limit_page_length=0,
	)


def _options(values: dict) -> list[dict]:
	return [{"value": value, "label": _(label)} for value, label in values.items()]


def _select(fieldname: str, label: str, values: dict, description: str | None = None) -> dict:
	question = {"fieldname": fieldname, "label": _(label), "fieldtype": "Select", "options": _options(values)}
	if description:
		question["description"] = _(description)
	return question


def _gwg_policy(settings: dict) -> tuple[Decimal, date]:
	configured_limit = settings.get("account_suggestion_gwg_limit")
	limit = money_value(configured_limit) if configured_limit not in (None, "") else Decimal("1000")
	configured_date = settings.get("account_suggestion_gwg_valid_from")
	valid_from = max(EARLIEST_GWG_DATE, getdate(configured_date)) if configured_date else EARLIEST_GWG_DATE
	return limit, valid_from


def _existing_choice(context: dict, accounts: dict) -> tuple[str, dict | None]:
	defaults = context.get("_defaults") or {}
	current = context.get("current_account")
	if current and current in accounts:
		for source in ("item", "item_group", "brand", "company"):
			if current == defaults.get(source):
				return source, accounts[current]
		return ("invoice" if context["doctype"] == "Purchase Invoice" else "item_draft"), accounts[current]
	for source in ("item", "item_group", "brand", "company"):
		if defaults.get(source) in accounts:
			return source, accounts[defaults[source]]
	return "", None


def _suggestion(account: dict, source: str, reason: str, rule: str | None = None) -> dict:
	result = {
		"account": account["name"],
		"account_number": account.get("account_number"),
		"account_name": account.get("account_name"),
		"source": source,
		"reason": reason,
	}
	if rule:
		result["rule"] = rule
	return result


def _is_gwg_account(account: dict) -> bool:
	name = (account.get("account_name") or "").casefold()
	return account.get("account_number") == "7021" or "gwg" in name or "geringwert" in name


def _bmd_mapping(context: dict, account: str) -> dict:
	if not all(
		frappe.has_permission(doctype, ptype="read") for doctype in ("BMD Account Mapping", "BMD Account")
	):
		return {"status": "unavailable"}
	from kmu_erp_austria.bmd_export.services.mapping import MappingResolutionError, MappingResolver

	try:
		resolver = MappingResolver(context["company"], getdate(context.get("posting_date") or nowdate()))
		number = resolver.account(
			account,
			country=context.get("country"),
			tax_category=context.get("tax_category"),
			item_group=context.get("item_group"),
		)
		# Apply permissions to the displayed target, even though the resolver is
		# also used internally by background exports without browser permissions.
		targets = frappe.get_list(
			"BMD Account",
			filters={"company": context["company"], "account_number": number, "active": 1},
			fields=["account_number", "account_name"],
			limit_page_length=1,
		)
		if targets:
			return {"status": "mapped", **targets[0]}
		return {"status": "unavailable"}
	except MappingResolutionError as error:
		return {
			"status": "ambiguous" if error.code == "AMBIGUOUS_MAPPING" else "missing",
			"message": _("Review the BMD account mapping separately before exporting."),
		}


def _finish(result: dict, context: dict) -> dict:
	for suggestion in result["suggestions"]:
		suggestion["bmd_mapping"] = _bmd_mapping(context, suggestion["account"])
	if result["suggestions"]:
		result["bmd_mapping"] = result["suggestions"][0]["bmd_mapping"]
	return result


def _rule_rank(rule: dict) -> tuple[int, int]:
	specificity = sum(
		bool(rule.get(field)) for field in ("category", "keywords", "use_min_value", "use_max_value")
	)
	if rule.get("long_term") in {"Yes", "No"}:
		specificity += 1
	return int(rule.get("priority") or 0), specificity


def _rule_matches(rule: dict, context: dict, answers: dict, value: Decimal | None, settings: dict) -> bool:
	if rule.get("enabled") == 0 or (rule.get("company") and rule["company"] != context["company"]):
		return False
	usages = {answers.get("usage")}
	if answers.get("usage") == "own_use" and answers.get("long_term") == "no":
		usages.add("consumption")
	if rule.get("usage") not in usages:
		return False
	if rule.get("category") and rule["category"] != answers.get("category"):
		return False
	long_term = {"Yes": "yes", "No": "no"}.get(rule.get("long_term"))
	if long_term and long_term != answers.get("long_term"):
		return False
	posting_date = getdate(context.get("posting_date") or nowdate())
	if rule.get("valid_to") and posting_date > getdate(rule["valid_to"]):
		return False
	if rule.get("standard_key") == GWG_STANDARD_KEY:
		limit, valid_from = _gwg_policy(settings)
		if context.get("company_currency") != "EUR" or context.get("company_country") != "Austria":
			return False
		if value is None or value > limit or posting_date < valid_from:
			return False
	# The configured policy is a global gate. Explicit constraints on a rule,
	# including a standard GWG rule edited by an accounting manager, still apply.
	if rule.get("valid_from") and posting_date < getdate(rule["valid_from"]):
		return False
	for field, check, compare in (
		("min_value", "use_min_value", lambda actual, bound: actual < bound),
		("max_value", "use_max_value", lambda actual, bound: actual > bound),
	):
		if rule.get(check):
			if value is None or compare(value, money_value(rule.get(field)) or Decimal("0")):
				return False
	keywords = [word.strip().casefold() for word in (rule.get("keywords") or "").split(",") if word.strip()]
	text = " ".join(
		str(context.get(field) or "") for field in ("item_code", "item_name", "description", "item_group")
	).casefold()
	if keywords and not any(word in text for word in keywords):
		return False
	return True


def suggest_accounts(context: dict, answers: dict | None = None) -> dict:
	"""Classify stock consumption separately from the purchase invoice account."""
	context = dict(context)
	stock = bool(context.get("is_stock_item")) and not context.get("is_fixed_asset")
	invoice_account = None
	if stock and context["doctype"] == "Purchase Invoice":
		invoice_account = context.get("current_account")
		# A warehouse/clearing account (or a manual invoice selection) describes
		# receipt accounting, not the stock item's later consumption default.
		context["current_account"] = (context.get("_defaults") or {}).get("item")
	result = _suggest_accounts(context, answers)
	if stock:
		result["application_target"] = "item_default"
		result["invoice_account"] = invoice_account
		if result["workflow"] != "asset":
			result["workflow"] = "stock"
			guidance = _(
				"For this stock item, the assistant suggests a consumption expense default. Saving it does not change the purchase invoice. When its invoice account is a stock or goods-received clearing account, the BMD export uses the saved company-specific Item Default as the mapping source. Create a BMD account mapping for that expense account. Stock receipts keep their inventory or clearing accounts. Production can capitalize materials into the finished product; the expense default is used for a material issue when applicable. VAT and BMD tax mappings are maintained separately."
			)
			result["workflow_message"] = " ".join(
				message for message in (guidance, result["workflow_message"]) if message
			)
		if context["doctype"] == "Purchase Invoice" and not context.get("_can_remember"):
			result["can_apply"] = False
			result["workflow_message"] += " " + _(
				"You need write permission for this item to save its consumption expense default. Open the item with an authorized user."
			)
	return result


def _suggest_accounts(context: dict, answers: dict | None = None) -> dict:
	"""Return suggestions only; this function never changes invoices or defaults.

	The API supplies authoritative item/company facts and permission checks.
	Rules select actual readable company accounts, not JSON account numbers.
	"""
	answers = dict(answers or {})
	settings = _settings(context["company"])
	accounts = [] if context.get("is_fixed_asset") else _expense_accounts(context["company"])
	account_by_name = {account["name"]: account for account in accounts}
	source, existing = _existing_choice(context, account_by_name)
	result = {
		"company": context["company"],
		"item_code": context.get("item_code"),
		"item_name": context.get("item_name"),
		"currency": context.get("company_currency"),
		"current_account": context.get("current_account") or (existing or {}).get("name"),
		"existing_source": source,
		"workflow": "expense",
		"workflow_message": "",
		"application_target": "item_default" if context["doctype"] == "Item" else "invoice",
		"can_apply": False,
		"can_remember": bool(context.get("_can_remember")),
		"questions": [],
		"suggestions": [],
		"ai_status": "not_used" if settings.get("account_suggestion_ai_enabled") else "disabled",
		"bmd_mapping": None,
	}
	if context.get("is_fixed_asset"):
		result.update(
			workflow="asset",
			can_remember=False,
			workflow_message=_(
				"This is a fixed-asset item. Use its asset category and asset purchase workflow; an expense-account change does not replace asset accounting."
			),
		)
		return result
	if existing and source in CONFIRMED_SOURCES and not answers.get("review"):
		result["suggestions"] = [
			_suggestion(
				existing,
				source,
				_(
					"The existing account selection is preserved. Choose Review to answer the guided questions."
				),
			)
		]
		result["can_apply"] = True
		return _finish(result, context)
	usage = answers.get("usage")
	if usage == "unknown":
		result.update(
			can_apply=True,
			workflow_message=_(
				"The intended use is unclear. No automatic suggestion was made; choose the expense account manually or clarify the use."
			),
		)
		return result
	if usage not in USAGES:
		result["questions"] = [
			_select(
				"usage",
				"How will this item be used?",
				USAGES,
				"Examples: pliers for your own business, paper as a consumable, goods for resale, or a licence as a purchased service. The item name and price alone do not determine the account.",
			)
		]
		return result
	value = None
	if usage == "own_use":
		long_term = answers.get("long_term")
		if long_term == "unknown":
			if context.get("is_stock_item"):
				result.update(
					can_remember=False,
					workflow_message=_(
						"The useful life of this stock item is unclear. Review the stock issue or asset treatment before setting a consumption expense default."
					),
				)
				return result
			result.update(
				can_apply=True,
				workflow_message=_(
					"The useful life is unclear. No automatic suggestion was made; review the treatment or choose the expense account manually."
				),
			)
			return result
		if long_term not in {"yes", "no"}:
			result["questions"] = [
				_select(
					"long_term",
					"Will it be used for more than one year?",
					{"yes": "Yes", "no": "No", "unknown": "I am not sure"},
				)
			]
			return result
		if long_term == "yes":
			if context.get("is_stock_item"):
				result.update(
					can_remember=False,
					workflow_message=_(
						"This stock item will be used for more than one year. Review the stock issue or asset treatment; the assistant does not suggest a direct low-value asset write-off for stocked items."
					),
				)
				return result
			limit, valid_from = _gwg_policy(settings)
			if (
				context.get("company_currency") != "EUR"
				or context.get("company_country") != "Austria"
				or getdate(context.get("posting_date") or nowdate()) < valid_from
			):
				result.update(
					workflow="asset",
					can_remember=False,
					workflow_message=_(
						"The configured low-value asset policy does not apply to this currency, country or posting date. Review the asset treatment instead of assuming an expense account."
					),
				)
				return result
			vat = answers.get("vat_deductible")
			if vat == "unknown":
				result.update(
					can_apply=True,
					workflow_message=_(
						"VAT deductibility is unclear or partial. No low-value asset account was suggested; review the acquisition cost and choose the account manually."
					),
				)
				return result
			if vat not in {"yes", "no"}:
				result["questions"] = [
					_select(
						"vat_deductible",
						"Is the purchase VAT fully deductible?",
						{"yes": "Yes", "no": "No", "unknown": "I am not sure"},
						"Choose Yes when fully deductible, No when not deductible. For partial deductibility, choose I am not sure and select the account manually.",
					)
				]
				return result
			value = money_value(answers.get("purchase_cost"))
			if value is None:
				value = money_value(context.get("unit_net_amount" if vat == "yes" else "unit_gross_amount"))
			if value is None:
				result["questions"] = [
					{
						"fieldname": "purchase_cost",
						"label": _("Acquisition cost per item"),
						"fieldtype": "Currency",
						"description": _(
							"Enter the acquisition cost in company currency, excluding fully deductible VAT and including non-deductible VAT."
						),
					}
				]
				return result
			if value > limit or limit <= 0:
				result.update(
					workflow="asset",
					can_remember=False,
					workflow_message=_(
						"The acquisition cost exceeds the configured low-value asset limit. Use the asset purchase workflow or review the treatment manually."
					),
				)
				return result
		else:
			value = money_value(answers.get("purchase_cost"))
			if value is None:
				value = money_value(context.get("unit_net_amount"))
	else:
		value = money_value(answers.get("purchase_cost"))
		if value is None:
			value = money_value(context.get("unit_net_amount"))
	if (
		not (usage == "own_use" and answers.get("long_term") == "yes")
		and usage != "resale"
		and not answers.get("category")
	):
		description = (
			"For production: raw materials form the main product; auxiliary materials such as ring clamps are incorporated into it; operating materials are used during production; tools and production aids support the work. VAT is handled separately and does not select the consumption account."
			if context.get("is_stock_item")
			else None
		)
		result["questions"] = [_select("category", "What kind of purchase is it?", CATEGORIES, description)]
		return result
	matching = [
		rule
		for rule in _rules(context["company"])
		if rule.get("account") in account_by_name and _rule_matches(rule, context, answers, value, settings)
	]
	if matching:
		rank = max(_rule_rank(rule) for rule in matching)
		best = sorted((rule for rule in matching if _rule_rank(rule) == rank), key=lambda rule: rule["name"])
		seen = set()
		for rule in best:
			if rule["account"] in seen:
				continue
			seen.add(rule["account"])
			proposal = _suggestion(
				account_by_name[rule["account"]],
				"rule",
				_(rule["explanation"])
				if rule.get("explanation")
				else _("This account matches the configured purchase-use rule."),
				rule["name"],
			)
			proposal.update(
				evidence=get_rule_evidence(rule),
				rule_valid_from=str(rule["valid_from"]) if rule.get("valid_from") else None,
				rule_valid_to=str(rule["valid_to"]) if rule.get("valid_to") else None,
			)
			result["suggestions"].append(proposal)
		result["suggestions"] = result["suggestions"][:3]
		result["can_apply"] = True
		result["ambiguous"] = len(seen) > 1
		return _finish(result, context)
	long_lived = usage == "own_use" and answers.get("long_term") == "yes"
	ai_candidates = [
		account
		for account in accounts
		if (
			_is_gwg_account(account)
			if long_lived
			else not _is_gwg_account(account) and account.get("account_type") != "Depreciation"
		)
	]
	if ai_candidates and settings.get("account_suggestion_ai_enabled"):
		from kmu_erp_austria.bmd_export.services.account_suggestion_ai import suggest_account_with_ai

		public_context = {key: value for key, value in context.items() if not key.startswith("_")}
		ai_result = suggest_account_with_ai(context["company"], public_context, answers, ai_candidates)
		result["ai_status"] = ai_result["status"]
		result["ai_message"] = ai_result.get("message")
		proposed = ai_result.get("suggestion") or {}
		allowed = {account["name"] for account in ai_candidates}
		if ai_result["status"] == "ok" and proposed.get("account") in allowed:
			proposal = _suggestion(
				account_by_name[proposed["account"]],
				"ai",
				proposed.get("reason") or _("Review this AI-assisted suggestion before applying it."),
			)
			proposal["evidence"] = proposed.get("evidence") or []
			result["suggestions"] = [proposal]
			result["can_apply"] = True
			return _finish(result, context)
	result["workflow_message"] = _(
		"No matching account rule was found. Choose an appropriate account manually or ask an accounting manager to maintain the rules."
	)
	result["can_apply"] = True
	return result


def ensure_account_suggestion_rules(company: str) -> list[str]:
	"""Seed known company accounts without replacing custom or disabled rules."""
	ensure_account_suggestion_sources()
	company_doc = frappe.get_cached_doc("Company", company)
	settings = _settings(company)
	limit, _valid_from = _gwg_policy(settings)
	specs = [
		(
			GWG_STANDARD_KEY,
			"Low-value assets for own use",
			"7021",
			"own_use",
			"",
			"Yes",
			"Low-value tangible assets for own use within the configured policy.",
		),
		(
			"office_7600",
			"Office supplies",
			"7600",
			"consumption",
			"office",
			"Any",
			"Office supplies and printed materials used by the business.",
		),
		(
			"packaging_5450",
			"Packaging materials",
			"5450",
			"consumption",
			"packaging",
			"Any",
			"Packaging materials used by the business.",
		),
		(
			"raw_material_5100",
			"Raw material consumption",
			"5100",
			"consumption",
			"raw_material",
			"Any",
			"Raw materials consumed in production.",
		),
		(
			"auxiliary_5300",
			"Auxiliary material consumption",
			"5300",
			"consumption",
			"auxiliary",
			"Any",
			"Auxiliary materials consumed in production.",
		),
		(
			"operating_5400",
			"Operating material consumption",
			"5400",
			"consumption",
			"operating",
			"Any",
			"Operating materials consumed by the business.",
		),
		(
			"tools_5500",
			"Tools and production aids",
			"5500",
			"consumption",
			"tools",
			"Any",
			"Tools and production aids treated as consumables.",
		),
		(
			"license_7480",
			"Licence fees",
			"7480",
			"service",
			"license",
			"Any",
			"Fees for licences rather than the purchase of a capitalized asset.",
		),
		(
			"software_maintenance_7206",
			"Software maintenance",
			"7206",
			"service",
			"software_maintenance",
			"Any",
			"Software maintenance services.",
		),
		(
			"external_5700",
			"External services",
			"5700",
			"service",
			"external",
			"Any",
			"Purchased external services.",
		),
		(
			"transport_7300",
			"Third-party transport",
			"7300",
			"service",
			"transport",
			"Any",
			"Transport services purchased from third parties.",
		),
		(
			"resale_5000",
			"Goods purchased for resale",
			"5000",
			"resale",
			"",
			"Any",
			"Standard goods purchasing account; check the applicable tax treatment. Stock items still follow inventory accounting.",
		),
	]
	created = []
	for key, label, number, usage, category, long_term, explanation in specs:
		existing = frappe.db.exists("Account Suggestion Rule", {"company": company, "standard_key": key})
		if existing:
			rule = frappe.get_doc("Account Suggestion Rule", existing)
			# Initialize references once. Later edits or removed references are
			# deliberate company configuration and must survive setup/migration.
			if not rule.get("source_setup_version"):
				if rule.enabled and not rule.get("sources"):
					for source in _standard_rule_sources(key):
						rule.append("sources", source)
					rule.source_setup_version = 1
					# This migration changes reference metadata only. A legacy
					# account that was disabled later must not block app setup.
					rule.flags.ignore_validate = True
					rule.save(ignore_permissions=True)
				else:
					frappe.db.set_value(
						"Account Suggestion Rule", rule.name, "source_setup_version", 1, update_modified=False
					)
			continue
		if key == GWG_STANDARD_KEY and (
			company_doc.default_currency != "EUR" or company_doc.get("country") != "Austria" or limit <= 0
		):
			continue
		accounts = frappe.get_all(
			"Account",
			filters={
				"company": company,
				"account_number": number,
				"disabled": 0,
				"is_group": 0,
				"root_type": "Expense",
				"report_type": "Profit and Loss",
				"account_type": ["not in", list(INELIGIBLE_ACCOUNT_TYPES)],
			},
			pluck="name",
			limit_page_length=2,
		)
		if len(accounts) != 1:
			continue
		data = {
			"doctype": "Account Suggestion Rule",
			"company": company,
			"rule_name": label,
			"standard_key": key,
			"enabled": 1,
			"usage": usage,
			"category": category,
			"long_term": long_term,
			"account": accounts[0],
			"explanation": explanation,
			"priority": 0,
			"sources": _standard_rule_sources(key),
			"source_setup_version": 1,
		}
		created.append(frappe.get_doc(data).insert(ignore_permissions=True).name)
	return created


def _standard_rule_sources(key: str) -> list[dict]:
	keys = ["ksw_ekr", "wko_accounting", "usp_gwg" if key == GWG_STANDARD_KEY else "usp_expenses"]
	return [{"source": name} for name in keys if frappe.db.exists("Account Suggestion Source", name)]
