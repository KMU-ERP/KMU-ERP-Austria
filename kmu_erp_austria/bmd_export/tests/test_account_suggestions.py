from __future__ import annotations

import json
import unittest
from copy import deepcopy
from decimal import Decimal
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.bmd_export import suggestion_api
from kmu_erp_austria.bmd_export.doctype.account_suggestion_rule import (
	account_suggestion_rule as rule_controller,
)
from kmu_erp_austria.bmd_export.services import account_suggestions as suggestions


def account(number="7600", label="Office supplies"):
	return frappe._dict(
		name=f"{number} - {label} - C",
		account_number=number,
		account_name=label,
		company="Company",
		account_type="Depreciation" if number == "7021" else "Expense Account",
		root_type="Expense",
		report_type="Profit and Loss",
		disabled=0,
		is_group=0,
	)


def rule(target, **values):
	return frappe._dict(
		{
			"name": "RULE-1",
			"company": "Company",
			"enabled": 1,
			"usage": "consumption",
			"category": "office",
			"long_term": "Any",
			"account": target.name,
			"priority": 0,
			"explanation": "Office supplies expense",
			**values,
		}
	)


class FakeDocument:
	def __init__(self, **values):
		self.flags = frappe._dict()
		self.__dict__.update(values)
		self.denied = set()
		self.save = Mock()
		self.reload = Mock()

	def get(self, name):
		return getattr(self, name, None)

	def check_permission(self, permission):
		if permission in self.denied:
			raise frappe.PermissionError(permission)

	def has_permission(self, permission):
		return permission not in self.denied

	def append(self, fieldname, values):
		getattr(self, fieldname).append(frappe._dict(values))


class TestAccountSuggestionDecisions(unittest.TestCase):
	def setUp(self):
		self.office = account()
		self.gwg = account("7021", "Low-value assets")
		self.tools = account("5500", "Tools")
		self.context = {
			"doctype": "Purchase Invoice",
			"company": "Company",
			"company_currency": "EUR",
			"company_country": "Austria",
			"item_code": "PLIERS",
			"item_name": "Pliers",
			"posting_date": "2026-10-07",
			"_can_remember": True,
			"_defaults": {},
		}
		self.settings = self.enterContext(patch.object(suggestions, "_settings", return_value={}))
		self.accounts = self.enterContext(
			patch.object(suggestions, "_expense_accounts", return_value=[self.office, self.gwg, self.tools])
		)
		self.rules = self.enterContext(patch.object(suggestions, "_rules", return_value=[rule(self.office)]))
		self.bmd = self.enterContext(
			patch.object(suggestions, "_bmd_mapping", return_value={"status": "missing"})
		)
		self.evidence = self.enterContext(patch.object(suggestions, "get_rule_evidence", return_value=[]))
		self.enterContext(patch.object(suggestions, "_", side_effect=lambda value: value))
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))

	def own_use(self, **values):
		return {"usage": "own_use", "long_term": "yes", "vat_deductible": "yes", **values}

	def enable_gwg(self):
		self.rules.return_value = [
			rule(
				self.gwg,
				usage="own_use",
				category="",
				long_term="Yes",
				standard_key=suggestions.GWG_STANDARD_KEY,
			)
		]

	def test_questions_only_request_missing_conditional_answers(self):
		cases = [
			({}, "usage"),
			({"usage": "own_use"}, "long_term"),
			({"usage": "own_use", "long_term": "yes"}, "vat_deductible"),
			(self.own_use(), "purchase_cost"),
			({"usage": "consumption"}, "category"),
		]
		for answers, expected in cases:
			with self.subTest(expected=expected):
				result = suggestions.suggest_accounts(self.context, answers)
				self.assertEqual([row["fieldname"] for row in result["questions"]], [expected])
				self.assertFalse(result["can_apply"])

	def test_unknown_use_keeps_manual_review_and_never_classifies_with_ai(self):
		result = suggestions.suggest_accounts(self.context, {"usage": "unknown"})
		self.assertTrue(result["can_apply"])
		self.assertEqual(result["suggestions"], [])
		self.assertEqual(result["questions"], [])
		self.assertIn("intended use", result["workflow_message"])
		self.rules.assert_not_called()

	def test_unknown_useful_life_or_vat_allows_manual_choice_without_looping(self):
		for answers in (self.own_use(long_term="unknown"), self.own_use(vat_deductible="unknown")):
			with self.subTest(answers=answers):
				result = suggestions.suggest_accounts(self.context, answers)
				self.assertTrue(result["can_apply"])
				self.assertEqual(result["questions"], [])
				self.assertEqual(result["suggestions"], [])
		self.rules.assert_not_called()

	def test_short_term_own_use_matches_consumable_rules(self):
		result = suggestions.suggest_accounts(
			self.context, {"usage": "own_use", "long_term": "no", "category": "office"}
		)
		self.assertEqual(result["suggestions"][0]["account"], self.office.name)

	def test_matching_rule_includes_its_readable_sources_and_validity(self):
		matched = rule(self.office, valid_from="2025-01-01", valid_to="2027-12-31")
		self.rules.return_value = [matched]
		self.evidence.return_value = [
			{"name": "usp_expenses", "url": "https://www.usp.gv.at/expenses", "review_status": "review_due"}
		]
		result = suggestions.suggest_accounts(self.context, {"usage": "consumption", "category": "office"})
		proposal = result["suggestions"][0]
		self.assertEqual(proposal["rule"], "RULE-1")
		self.assertEqual(proposal["evidence"], self.evidence.return_value)
		self.assertEqual(proposal["rule_valid_from"], "2025-01-01")
		self.assertEqual(proposal["rule_valid_to"], "2027-12-31")
		self.evidence.assert_called_once_with(matched)
		self.assertTrue(
			result["can_apply"],
			"An overdue source is visible for review and does not silently rewrite the company rule",
		)

	def test_existing_item_default_has_no_invented_rule_source(self):
		self.context["_defaults"] = {"item": self.office.name}
		result = suggestions.suggest_accounts(self.context)
		self.assertEqual(result["suggestions"][0]["source"], "item")
		self.assertNotIn("evidence", result["suggestions"][0])
		self.evidence.assert_not_called()

	def test_short_term_own_use_passes_unit_value_to_consumable_rules(self):
		self.rules.return_value = [rule(self.office, use_max_value=1, max_value=100)]
		answers = {"usage": "own_use", "long_term": "no", "category": "office"}
		self.context["unit_net_amount"] = 80
		self.assertEqual(
			suggestions.suggest_accounts(self.context, answers)["suggestions"][0]["account"], self.office.name
		)
		self.context["unit_net_amount"] = 120
		self.assertEqual(suggestions.suggest_accounts(self.context, answers)["suggestions"], [])

	def test_manual_invoice_selection_is_preserved_until_review_requested(self):
		self.context["current_account"] = self.tools.name
		result = suggestions.suggest_accounts(self.context)
		self.assertEqual(result["existing_source"], "invoice")
		self.assertEqual(result["suggestions"][0]["account"], self.tools.name)
		self.assertEqual(result["questions"], [])
		review = suggestions.suggest_accounts(self.context, {"review": True})
		self.assertEqual(review["questions"][0]["fieldname"], "usage")

	def test_item_and_group_defaults_have_explicit_origin(self):
		for source in ("item", "item_group", "brand"):
			with self.subTest(source=source):
				self.context["_defaults"] = {source: self.office.name}
				result = suggestions.suggest_accounts(self.context)
				self.assertEqual(result["existing_source"], source)
				self.assertTrue(result["can_apply"])
				self.assertEqual(result["suggestions"][0]["source"], source)

	def test_company_fallback_requires_guided_review(self):
		self.context["current_account"] = self.office.name
		self.context["_defaults"] = {"company": self.office.name}
		result = suggestions.suggest_accounts(self.context)
		self.assertEqual(result["existing_source"], "company")
		self.assertFalse(result["can_apply"])
		self.assertEqual(result["questions"][0]["fieldname"], "usage")

	def test_fixed_assets_stop_before_account_rules_or_ai(self):
		result = suggestions.suggest_accounts(
			{**self.context, "is_fixed_asset": True}, self.own_use(purchase_cost=500)
		)
		self.assertEqual(result["workflow"], "asset")
		self.assertFalse(result["can_apply"])
		self.assertFalse(result["can_remember"])
		self.accounts.assert_not_called()
		self.rules.assert_not_called()

	def test_stock_item_can_follow_questions_and_get_a_production_rule(self):
		context = {**self.context, "doctype": "Item", "is_stock_item": True}
		self.assertEqual(suggestions.suggest_accounts(context)["questions"][0]["fieldname"], "usage")
		category = suggestions.suggest_accounts(context, {"usage": "consumption"})
		self.assertEqual(category["questions"][0]["fieldname"], "category")
		self.assertIn("ring clamps", category["questions"][0]["description"])
		self.rules.return_value = [rule(self.tools, category="auxiliary")]
		result = suggestions.suggest_accounts(context, {"usage": "consumption", "category": "auxiliary"})
		self.assertEqual(result["workflow"], "stock")
		self.assertEqual(result["application_target"], "item_default")
		self.assertTrue(result["can_apply"])
		self.assertEqual(result["suggestions"][0]["account"], self.tools.name)

	def test_stock_invoice_suggests_item_default_without_using_invoice_account(self):
		context = {
			**self.context,
			"is_stock_item": True,
			"current_account": self.tools.name,
			"_defaults": {"item": self.office.name},
		}
		result = suggestions.suggest_accounts(context)
		self.assertEqual(result["invoice_account"], self.tools.name)
		self.assertEqual(result["current_account"], self.office.name)
		self.assertEqual(result["existing_source"], "item")
		self.assertEqual(result["suggestions"][0]["account"], self.office.name)
		self.assertEqual(result["application_target"], "item_default")
		self.assertIn("does not change the purchase invoice", result["workflow_message"])
		self.assertEqual(
			context["current_account"], self.tools.name, "The caller's invoice context remains unchanged"
		)
		self.assertTrue(result["can_apply"])

	def test_stock_invoice_without_consumption_default_asks_questions(self):
		context = {**self.context, "is_stock_item": True, "current_account": self.office.name}
		result = suggestions.suggest_accounts(context)
		self.assertIsNone(result["current_account"])
		self.assertEqual(result["existing_source"], "")
		self.assertEqual(result["questions"][0]["fieldname"], "usage")

	def test_stock_invoice_readonly_item_can_show_but_cannot_apply_suggestion(self):
		context = {**self.context, "is_stock_item": True, "_can_remember": False}
		result = suggestions.suggest_accounts(context, {"usage": "consumption", "category": "office"})
		self.assertEqual(result["suggestions"][0]["account"], self.office.name)
		self.assertFalse(result["can_apply"])
		self.assertFalse(result["can_remember"])
		self.assertIn("write permission", result["workflow_message"])

	def test_stock_item_can_choose_a_consumption_account_manually_when_no_rule_matches(self):
		self.rules.return_value = []
		result = suggestions.suggest_accounts(
			{**self.context, "is_stock_item": True}, {"usage": "consumption", "category": "other"}
		)
		self.assertEqual(result["suggestions"], [])
		self.assertTrue(result["can_apply"])
		self.assertEqual(result["workflow"], "stock")

	def test_durable_own_use_stock_never_gets_a_gwg_suggestion_or_ai(self):
		self.enable_gwg()
		self.settings.return_value = {"account_suggestion_ai_enabled": 1}
		with patch("kmu_erp_austria.bmd_export.services.account_suggestion_ai.suggest_account_with_ai") as ai:
			for useful_life in ("yes", "unknown"):
				with self.subTest(useful_life=useful_life):
					result = suggestions.suggest_accounts(
						{**self.context, "is_stock_item": True},
						self.own_use(long_term=useful_life, purchase_cost=500),
					)
					self.assertFalse(result["can_apply"])
					self.assertFalse(result["can_remember"])
					self.assertEqual(result["suggestions"], [])
					self.assertNotIn("write permission", result["workflow_message"])
			ai.assert_not_called()
		self.rules.assert_not_called()

	def test_stock_rules_can_use_configured_5000_account_without_tax_inference(self):
		goods = account("5000", "Goods purchased")
		self.accounts.return_value.append(goods)
		self.rules.return_value = [rule(goods, category="auxiliary")]
		result = suggestions.suggest_accounts(
			{**self.context, "is_stock_item": True}, {"usage": "consumption", "category": "auxiliary"}
		)
		self.assertEqual(result["suggestions"][0]["account"], goods.name)
		self.assertIn("VAT and BMD tax mappings are maintained separately", result["workflow_message"])

	def test_missing_price_stays_unknown_while_explicit_zero_is_valid(self):
		self.enable_gwg()
		missing = suggestions.suggest_accounts(self.context, self.own_use())
		self.assertEqual(missing["questions"][0]["fieldname"], "purchase_cost")
		zero = suggestions.suggest_accounts(self.context, self.own_use(purchase_cost=0))
		self.assertEqual(zero["suggestions"][0]["account"], self.gwg.name)
		self.assertEqual(zero["currency"], "EUR")

	def test_gwg_limit_is_inclusive_and_current_settings_override_seed_snapshot(self):
		self.enable_gwg()
		self.context["unit_net_amount"] = 1000
		self.assertTrue(suggestions.suggest_accounts(self.context, self.own_use())["can_apply"])
		self.context["unit_net_amount"] = Decimal("1000.01")
		self.assertEqual(suggestions.suggest_accounts(self.context, self.own_use())["workflow"], "asset")
		self.settings.return_value = {"account_suggestion_gwg_limit": 1200}
		self.assertEqual(
			suggestions.suggest_accounts(self.context, self.own_use())["suggestions"][0]["account"],
			self.gwg.name,
		)

	def test_explicit_standard_gwg_rule_value_and_date_constraints_apply_in_addition_to_settings(self):
		self.enable_gwg()
		self.settings.return_value = {"account_suggestion_gwg_limit": 1200}
		gwg_rule = self.rules.return_value[0]
		gwg_rule.update(
			use_min_value=1,
			min_value=200,
			use_max_value=1,
			max_value=800,
			valid_from="2025-01-01",
			valid_to="2026-12-31",
		)
		for value, expected in ((199, False), (200, True), (800, True), (801, False), (1201, False)):
			with self.subTest(value=value):
				self.assertEqual(
					suggestions._rule_matches(
						gwg_rule, self.context, self.own_use(), Decimal(value), self.settings.return_value
					),
					expected,
				)
		for date in ("2024-12-31", "2027-01-01"):
			with self.subTest(date=date):
				self.assertFalse(
					suggestions._rule_matches(
						gwg_rule,
						{**self.context, "posting_date": date},
						self.own_use(),
						Decimal(500),
						self.settings.return_value,
					)
				)

	def test_non_deductible_vat_uses_gross_acquisition_cost(self):
		self.enable_gwg()
		self.context.update(unit_net_amount=950, unit_gross_amount=1140)
		self.assertTrue(suggestions.suggest_accounts(self.context, self.own_use())["can_apply"])
		self.assertEqual(
			suggestions.suggest_accounts(self.context, self.own_use(vat_deductible="no"))["workflow"], "asset"
		)
		self.context["unit_gross_amount"] = None
		self.assertEqual(
			suggestions.suggest_accounts(self.context, self.own_use(vat_deductible="no"))["questions"][0][
				"fieldname"
			],
			"purchase_cost",
		)

	def test_gwg_country_currency_and_date_require_asset_review(self):
		self.enable_gwg()
		for values in (
			{"posting_date": "2022-12-31"},
			{"company_currency": "USD"},
			{"company_country": "Germany"},
		):
			with self.subTest(values=values):
				result = suggestions.suggest_accounts(
					{**self.context, **values}, self.own_use(purchase_cost=500)
				)
				self.assertEqual(result["workflow"], "asset")
				self.assertFalse(result["can_apply"])
		self.settings.return_value = {"account_suggestion_gwg_valid_from": "2027-01-01"}
		self.assertEqual(
			suggestions.suggest_accounts(self.context, self.own_use(purchase_cost=500))["workflow"], "asset"
		)

	def test_rule_priority_and_ties_preserve_user_choice(self):
		self.rules.return_value = [rule(self.office), rule(self.tools, name="RULE-2")]
		result = suggestions.suggest_accounts(self.context, {"usage": "consumption", "category": "office"})
		self.assertTrue(result["ambiguous"])
		self.assertEqual(
			{row["account"] for row in result["suggestions"]}, {self.office.name, self.tools.name}
		)
		self.rules.return_value[1].priority = 1
		result = suggestions.suggest_accounts(self.context, {"usage": "consumption", "category": "office"})
		self.assertEqual([row["account"] for row in result["suggestions"]], [self.tools.name])

	def test_disabled_cross_company_and_inaccessible_target_rules_do_not_suggest(self):
		self.rules.return_value = [
			rule(self.office, enabled=0),
			rule(self.office, company="Other"),
			rule(account("9999"), name="OTHER"),
		]
		result = suggestions.suggest_accounts(self.context, {"usage": "consumption", "category": "office"})
		self.assertEqual(result["suggestions"], [])
		self.assertTrue(
			result["can_apply"], "Completed expense questions still allow a deliberate manual choice"
		)
		self.assertEqual(result["ai_status"], "disabled")

	def test_optional_zero_bound_and_missing_value_are_distinct(self):
		r = rule(self.office, use_max_value=1, max_value=0)
		answers = {"usage": "consumption", "category": "office"}
		self.assertFalse(suggestions._rule_matches(r, self.context, answers, None, {}))
		self.assertTrue(suggestions._rule_matches(r, self.context, answers, Decimal(0), {}))
		self.assertFalse(suggestions._rule_matches(r, self.context, answers, Decimal(1), {}))
		r.use_max_value = 0
		self.assertTrue(suggestions._rule_matches(r, self.context, answers, None, {}))

	def test_invalid_cost_is_rejected(self):
		for value in (-1, "NaN", "Infinity", "not a number"):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				suggestions.money_value(value)

	def test_ai_is_opt_in_and_cannot_escape_the_filtered_candidate_pool(self):
		self.rules.return_value = []
		answers = {"usage": "consumption", "category": "other"}
		with patch("kmu_erp_austria.bmd_export.services.account_suggestion_ai.suggest_account_with_ai") as ai:
			suggestions.suggest_accounts(self.context, answers)
			ai.assert_not_called()
			self.settings.return_value = {"account_suggestion_ai_enabled": 1}
			ai.return_value = {
				"status": "ok",
				"suggestion": {"account": self.gwg.name, "reason": "Incorrect use"},
			}
			result = suggestions.suggest_accounts(self.context, answers)
			self.assertNotIn(self.gwg.name, {row["name"] for row in ai.call_args.args[3]})
			self.assertEqual(result["suggestions"], [])
			ai.return_value = {
				"status": "ok",
				"suggestion": {"account": self.office.name, "reason": "Office use"},
			}
			result = suggestions.suggest_accounts(self.context, answers)
			self.assertEqual(result["suggestions"][0]["source"], "ai")

	def test_ai_outage_preserves_manual_choice_and_reason(self):
		self.rules.return_value = []
		self.settings.return_value = {"account_suggestion_ai_enabled": 1}
		with patch(
			"kmu_erp_austria.bmd_export.services.account_suggestion_ai.suggest_account_with_ai",
			return_value={"status": "unavailable", "suggestion": None, "message": "No connection"},
		):
			result = suggestions.suggest_accounts(self.context, {"usage": "service", "category": "other"})
		self.assertTrue(result["can_apply"])
		self.assertEqual(result["ai_status"], "unavailable")
		self.assertEqual(result["ai_message"], "No connection")
		self.assertEqual(result["suggestions"], [])

	def test_ai_cannot_bypass_asset_or_unknown_workflow(self):
		self.rules.return_value = []
		self.settings.return_value = {"account_suggestion_ai_enabled": 1}
		with patch("kmu_erp_austria.bmd_export.services.account_suggestion_ai.suggest_account_with_ai") as ai:
			suggestions.suggest_accounts(self.context, {"usage": "unknown"})
			suggestions.suggest_accounts(self.context, self.own_use(purchase_cost=1500))
			ai.assert_not_called()


class TestStandardAccountSuggestionRules(unittest.TestCase):
	def setUp(self):
		self.db = self.enterContext(patch.object(frappe, "db", new=Mock()))
		self.existing = {}
		self.source_keys = {"ksw_ekr", "wko_accounting", "usp_gwg", "usp_expenses"}
		self.db.exists.side_effect = self.exists
		self.db.set_value.side_effect = self.set_value
		self.seed_sources = self.enterContext(
			patch.object(suggestions, "ensure_account_suggestion_sources", return_value=[])
		)
		self.company = frappe._dict(name="Company", default_currency="EUR", country="Austria")
		self.enterContext(patch.object(frappe, "get_cached_doc", return_value=self.company))
		self.settings = self.enterContext(patch.object(suggestions, "_settings", return_value={}))
		self.account_lookup = self.enterContext(patch.object(frappe, "get_all"))
		self.account_lookup.side_effect = (
			lambda doctype, filters, **kwargs: ["Office - C"] if filters["account_number"] == "7600" else []
		)
		self.payloads = []
		self.enterContext(patch.object(frappe, "get_doc", side_effect=self.get_doc))

	def exists(self, doctype, filters):
		if doctype == "Account Suggestion Source":
			return filters in self.source_keys
		if doctype == "Account Suggestion Rule":
			doc = self.existing.get(filters["standard_key"])
			return doc.name if doc else None
		return False

	def set_value(self, doctype, name, fieldname, value, **kwargs):
		for doc in self.existing.values():
			if doc.name == name:
				setattr(doc, fieldname, value)

	def get_doc(self, *args):
		if len(args) == 2:
			return next(doc for doc in self.existing.values() if doc.name == args[1])
		return self.new_rule(args[0])

	def existing_rule(self, key="office_7600", **values):
		doc = FakeDocument(
			**{
				"name": "Rule-" + key,
				"standard_key": key,
				"company": "Company",
				"enabled": 1,
				"account": "Manually selected expense - C",
				"explanation": "Company-specific reasoning",
				"sources": [],
				"source_setup_version": 0,
				**values,
			}
		)
		self.existing[key] = doc
		return doc

	def new_rule(self, data):
		self.payloads.append(dict(data))
		doc = FakeDocument(name="Rule-" + data["standard_key"], **data)

		def insert(**kwargs):
			self.existing[data["standard_key"]] = doc
			return doc

		doc.insert = Mock(side_effect=insert)
		return doc

	def test_seeding_uses_only_existing_unique_company_accounts_and_is_idempotent(self):
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), ["Rule-office_7600"])
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(len(self.payloads), 1)
		self.assertEqual(self.payloads[0]["account"], "Office - C")
		self.assertEqual(self.payloads[0]["doctype"], "Account Suggestion Rule")
		self.assertEqual(
			{entry["source"] for entry in self.payloads[0]["sources"]},
			{"ksw_ekr", "wko_accounting", "usp_expenses"},
		)
		self.assertEqual(self.payloads[0]["source_setup_version"], 1)
		self.db.commit.assert_not_called()

	def test_existing_disabled_standard_rule_is_preserved(self):
		doc = self.existing_rule(enabled=0)
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(self.payloads, [])
		self.assertEqual(doc.enabled, 0)
		self.assertEqual(doc.sources, [])
		self.assertEqual(doc.account, "Manually selected expense - C")
		self.assertEqual(doc.explanation, "Company-specific reasoning")
		self.assertEqual(doc.source_setup_version, 1)
		doc.save.assert_not_called()

	def test_legacy_enabled_rule_sources_are_backfilled_once_preserving_company_choices(self):
		doc = self.existing_rule()
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(
			{entry.source for entry in doc.sources}, {"ksw_ekr", "wko_accounting", "usp_expenses"}
		)
		self.assertEqual(doc.account, "Manually selected expense - C")
		self.assertEqual(doc.explanation, "Company-specific reasoning")
		self.assertEqual(doc.source_setup_version, 1)
		doc.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		doc.save.assert_called_once()
		self.db.set_value.assert_not_called()

	def test_legacy_reference_backfill_does_not_revalidate_a_now_disabled_expense_account(self):
		doc = self.existing_rule(account="Previously valid, now disabled expense account")

		def save(**kwargs):
			if not doc.flags.ignore_validate:
				raise frappe.ValidationError("Expense Account must be an active individual account.")
			return doc

		doc.save.side_effect = save
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(doc.account, "Previously valid, now disabled expense account")
		self.assertEqual(doc.explanation, "Company-specific reasoning")
		self.assertEqual(
			{entry.source for entry in doc.sources}, {"ksw_ekr", "wko_accounting", "usp_expenses"}
		)
		self.assertEqual(doc.source_setup_version, 1)

	def test_existing_custom_references_are_preserved_without_appending_standard_sources(self):
		custom = frappe._dict(source="company_manual", reference="Internal purchase policy, section 3")
		doc = self.existing_rule(sources=[custom])
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(doc.sources, [custom])
		self.assertEqual(doc.account, "Manually selected expense - C")
		self.assertEqual(doc.explanation, "Company-specific reasoning")
		self.assertEqual(doc.source_setup_version, 1)
		doc.save.assert_not_called()
		self.db.set_value.assert_called_once_with(
			"Account Suggestion Rule", doc.name, "source_setup_version", 1, update_modified=False
		)

	def test_user_cleared_references_with_setup_marker_are_not_refilled(self):
		doc = self.existing_rule(sources=[], source_setup_version=1)
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(doc.sources, [])
		doc.save.assert_not_called()
		self.db.set_value.assert_not_called()

	def test_missing_reference_sources_do_not_create_broken_links(self):
		self.source_keys = {"usp_expenses"}
		suggestions.ensure_account_suggestion_rules("Company")
		self.assertEqual(self.payloads[0]["sources"], [{"source": "usp_expenses"}])

	def test_ambiguous_account_numbers_are_not_seeded(self):
		self.account_lookup.side_effect = (
			lambda doctype, filters, **kwargs: ["Office A", "Office B"]
			if filters["account_number"] == "7600"
			else []
		)
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(self.payloads, [])

	def test_gwg_seed_follows_configured_policy_without_freezing_limits_or_creating_accounts(self):
		self.settings.return_value = {
			"account_suggestion_gwg_limit": 1300,
			"account_suggestion_gwg_valid_from": "2024-01-01",
		}
		self.account_lookup.side_effect = (
			lambda doctype, filters, **kwargs: ["GWG - C"] if filters["account_number"] == "7021" else []
		)
		suggestions.ensure_account_suggestion_rules("Company")
		self.assertEqual(self.payloads[0]["standard_key"], suggestions.GWG_STANDARD_KEY)
		self.assertEqual(
			{entry["source"] for entry in self.payloads[0]["sources"]},
			{"ksw_ekr", "wko_accounting", "usp_gwg"},
		)
		self.assertNotIn("max_value", self.payloads[0])
		self.assertNotIn("valid_from", self.payloads[0])
		self.assertNotIn("use_max_value", self.payloads[0])
		self.company.default_currency = "USD"
		self.existing.clear()
		self.payloads.clear()
		self.assertEqual(suggestions.ensure_account_suggestion_rules("Company"), [])
		self.assertEqual(self.payloads, [])


class TestSuggestionPermissionsAndRemembering(unittest.TestCase):
	def setUp(self):
		self.company = FakeDocument(
			name="Company", default_currency="EUR", country="Austria", default_expense_account="Fallback"
		)
		self.item = FakeDocument(
			name="ITEM",
			item_name="Office item",
			item_group="Materials",
			description="",
			disabled=0,
			is_stock_item=0,
			is_fixed_asset=0,
			brand=None,
			item_defaults=[
				frappe._dict(
					company="Company",
					expense_account="Old",
					default_warehouse="Warehouse",
					income_account="Sales",
				),
				frappe._dict(
					company="Other", expense_account="Other Expense", buying_cost_center="Other Center"
				),
			],
		)
		self.group = FakeDocument(name="Materials", item_group_defaults=[])
		self.target = FakeDocument(**dict(account()))
		self.row = frappe._dict(
			name="ROW", item_code="ITEM", expense_account=self.target.name, is_fixed_asset=0
		)
		self.invoice = FakeDocument(
			name="PINV",
			company="Company",
			docstatus=0,
			posting_date="2026-10-07",
			tax_category=None,
			supplier_address=None,
			items=[self.row],
		)
		self.documents = {
			("Company", "Company"): self.company,
			("Item", "ITEM"): self.item,
			("Item Group", "Materials"): self.group,
			("Account", self.target.name): self.target,
			("Purchase Invoice", "PINV"): self.invoice,
		}
		self.get_doc = self.enterContext(
			patch.object(frappe, "get_doc", side_effect=lambda doctype, name: self.documents[(doctype, name)])
		)
		self.db = self.enterContext(patch.object(frappe, "db", new=Mock()))
		self.db.exists.side_effect = lambda doctype, name: doctype == "Item" and name == "ITEM"
		self.permission = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
		self.enterContext(patch.object(suggestion_api, "_", side_effect=lambda value: value))
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))

	def context(self, **values):
		return {
			"doctype": "Purchase Invoice",
			"company": "Company",
			"docname": "PINV",
			"item_code": "ITEM",
			"row_name": "ROW",
			"posting_date": "2026-10-07",
			**values,
		}

	def remember(self):
		return suggestion_api.remember_account_suggestion("Company", "ITEM", self.target.name, "PINV", "ROW")

	def test_whitelisted_suggestion_accepts_both_json_strings_and_objects(self):
		context, answers = self.context(), {"usage": "consumption"}
		for encode in (lambda value: value, json.dumps):
			with (
				self.subTest(encode=encode),
				patch.object(suggestion_api, "suggest_accounts", return_value={}) as suggest,
			):
				suggestion_api.get_account_suggestion(encode(context), encode(answers))
				self.assertEqual(suggest.call_args.args[0]["company"], self.company.name)
				self.assertEqual(suggest.call_args.args[1]["usage"], "consumption")

	def test_whitelisted_suggestion_rejects_non_object_payloads(self):
		for value in (
			[],
			1,
			True,
			"[]",
			"false",
			"malformed JSON",
			'{"amount": NaN}',
			'{"company":"A","company":"B"}',
		):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				suggestion_api.get_account_suggestion(value)
			with self.subTest(answers=value), self.assertRaises(frappe.ValidationError):
				suggestion_api.get_account_suggestion(self.context(), value)

	def test_context_uses_actual_company_and_item_flags(self):
		self.item.is_stock_item = 1
		prepared = suggestion_api._prepare_context(
			self.context(is_stock_item=0, company_currency="USD", _defaults={"item": "Bogus"})
		)
		self.assertTrue(prepared["is_stock_item"])
		self.assertEqual(prepared["company_currency"], "EUR")
		self.assertEqual(prepared["_defaults"]["item"], "Old")
		self.row.is_fixed_asset = 1
		self.assertTrue(suggestion_api._prepare_context(self.context(is_fixed_asset=0))["is_fixed_asset"])

	def test_stock_context_uses_material_issue_defaults_not_company_purchase_or_brand_default(self):
		self.item.is_stock_item = 1
		self.item.brand = "Brand"
		self.company.stock_adjustment_account = "Stock expense"
		prepared = suggestion_api._prepare_context(self.context())
		self.assertEqual(
			prepared["_defaults"], {"company": "Stock expense", "item": "Old", "item_group": None}
		)
		self.assertNotIn(("Brand", "Brand"), [call.args for call in self.get_doc.call_args_list])

	def test_new_and_changed_item_group_defaults_use_readable_selected_group(self):
		new_group = FakeDocument(
			name="New Group",
			item_group_defaults=[frappe._dict(company="Company", expense_account=self.target.name)],
		)
		self.documents[("Item Group", "New Group")] = new_group
		for values in ({"docname": None, "item_code": None}, {"docname": "ITEM", "item_code": "ITEM"}):
			with self.subTest(values=values):
				prepared = suggestion_api._prepare_context(
					self.context(doctype="Item", item_group="New Group", **values)
				)
				self.assertEqual(prepared["item_group"], "New Group")
				self.assertEqual(prepared["_defaults"]["item_group"], self.target.name)
		new_group.denied.add("read")
		with self.assertRaises(frappe.PermissionError):
			suggestion_api._prepare_context(
				self.context(doctype="Item", docname="ITEM", item_group="New Group")
			)

	def test_company_item_and_invoice_permissions_are_required(self):
		for document, permission in (
			(self.company, "read"),
			(self.item, "read"),
			(self.invoice, "write"),
			(self.invoice, "read"),
		):
			with self.subTest(document=document.name, permission=permission):
				document.denied.add(permission)
				with self.assertRaises(frappe.PermissionError):
					suggestion_api._prepare_context(self.context())
				document.denied.clear()

	def test_submitted_invoice_and_disabled_item_are_rejected(self):
		self.invoice.docstatus = 1
		with self.assertRaises(frappe.ValidationError):
			suggestion_api._prepare_context(self.context())
		self.invoice.docstatus = 0
		self.item.disabled = 1
		with self.assertRaises(frappe.ValidationError):
			suggestion_api._prepare_context(self.context())

	def test_new_invoice_requires_create_permission(self):
		self.permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			suggestion_api._prepare_context(self.context(docname=None))

	def test_malformed_select_answers_raise_validation_errors(self):
		for value in ([], {}, 12):
			with self.subTest(value=value), self.assertRaises(frappe.ValidationError):
				suggestion_api._validate_answers({"usage": value})

	def test_cross_company_invoice_and_account_are_rejected(self):
		self.invoice.company = "Other"
		with self.assertRaises(frappe.ValidationError):
			suggestion_api._prepare_context(self.context())
		self.invoice.company = "Company"
		self.target.company = "Other"
		with self.assertRaises(frappe.ValidationError):
			self.remember()

	def test_remember_changes_only_one_company_expense_default(self):
		other_before = deepcopy(dict(self.item.item_defaults[1]))
		result = self.remember()
		self.assertTrue(result["remembered"])
		self.assertEqual(self.item.item_defaults[0].expense_account, self.target.name)
		self.assertEqual(self.item.item_defaults[0].default_warehouse, "Warehouse")
		self.assertEqual(self.item.item_defaults[0].income_account, "Sales")
		self.assertEqual(dict(self.item.item_defaults[1]), other_before)
		self.item.save.assert_called_once_with()
		self.db.commit.assert_not_called()

	def test_remember_can_append_company_without_removing_other_defaults(self):
		self.item.item_defaults = [self.item.item_defaults[1]]
		self.remember()
		self.assertEqual(len(self.item.item_defaults), 2)
		self.assertEqual(self.item.item_defaults[0].company, "Other")
		self.assertEqual(self.item.item_defaults[1].company, "Company")

	def test_unsaved_row_change_or_different_item_cannot_be_remembered(self):
		for values in ({"expense_account": "Another"}, {"item_code": "Other"}, {"name": "OtherRow"}):
			with self.subTest(values=values):
				old = deepcopy(dict(self.row))
				self.row.update(values)
				with self.assertRaises(frappe.ValidationError):
					self.remember()
				self.row.clear()
				self.row.update(old)
		self.item.save.assert_not_called()

	def test_stock_asset_disabled_or_readonly_item_cannot_be_remembered(self):
		for field in ("is_stock_item", "is_fixed_asset", "disabled"):
			with self.subTest(field=field):
				setattr(self.item, field, 1)
				with self.assertRaises(frappe.ValidationError):
					self.remember()
				setattr(self.item, field, 0)
		self.item.denied.add("write")
		with self.assertRaises(frappe.PermissionError):
			self.remember()
		self.item.save.assert_not_called()

	def test_group_disabled_tax_and_wrong_root_accounts_cannot_be_remembered(self):
		for field, value in (
			("disabled", 1),
			("is_group", 1),
			("account_type", "Tax"),
			("root_type", "Income"),
		):
			with self.subTest(field=field):
				old = getattr(self.target, field)
				setattr(self.target, field, value)
				with self.assertRaises(frappe.ValidationError):
					self.remember()
				setattr(self.target, field, old)
		self.item.save.assert_not_called()

	def stock_remember(self):
		return suggestion_api.remember_stock_consumption_account("Company", "ITEM", self.target.name)

	def test_stock_consumption_save_updates_only_item_company_default_not_invoice(self):
		self.item.is_stock_item = 1
		other_before = deepcopy(dict(self.item.item_defaults[1]))
		invoice_before = deepcopy(dict(self.row))
		self.invoice.docstatus = 1
		result = self.stock_remember()
		self.assertTrue(result["remembered"])
		self.assertFalse(result["applied"])
		self.assertEqual(self.item.item_defaults[0].expense_account, self.target.name)
		self.assertEqual(self.item.item_defaults[0].default_warehouse, "Warehouse")
		self.assertEqual(self.item.item_defaults[0].income_account, "Sales")
		self.assertEqual(dict(self.item.item_defaults[1]), other_before)
		self.assertEqual(dict(self.row), invoice_before)
		self.item.save.assert_called_once_with()
		self.invoice.save.assert_not_called()
		self.assertNotIn(("Purchase Invoice", "PINV"), [call.args for call in self.get_doc.call_args_list])
		self.db.commit.assert_not_called()

	def test_stock_consumption_save_appends_only_selected_company_default(self):
		self.item.is_stock_item = 1
		self.item.item_defaults = [self.item.item_defaults[1]]
		self.stock_remember()
		self.assertEqual(len(self.item.item_defaults), 2)
		self.assertEqual(self.item.item_defaults[0].company, "Other")
		self.assertEqual(self.item.item_defaults[1].company, "Company")
		self.assertEqual(self.item.item_defaults[1].expense_account, self.target.name)

	def test_stock_consumption_save_requires_actual_active_stock_flag_after_reload(self):
		for field, value in (("is_stock_item", 0), ("is_fixed_asset", 1), ("disabled", 1)):
			with self.subTest(field=field):
				self.item.is_stock_item = 1
				self.item.is_fixed_asset = 0
				self.item.disabled = 0
				self.item.reload.side_effect = lambda field=field, value=value: setattr(
					self.item, field, value
				)
				with self.assertRaises(frappe.ValidationError):
					self.stock_remember()
		self.item.save.assert_not_called()

	def test_stock_consumption_save_requires_company_item_and_account_permissions(self):
		self.item.is_stock_item = 1
		for document, permission in (
			(self.company, "read"),
			(self.item, "read"),
			(self.item, "write"),
			(self.target, "read"),
		):
			with self.subTest(document=document.name, permission=permission):
				document.denied.add(permission)
				with self.assertRaises(frappe.PermissionError):
					self.stock_remember()
				document.denied.clear()
		self.item.save.assert_not_called()

	def test_stock_consumption_save_rejects_foreign_tax_disabled_and_inventory_accounts(self):
		self.item.is_stock_item = 1
		for field, value in (
			("company", "Other"),
			("disabled", 1),
			("is_group", 1),
			("root_type", "Income"),
			*(("account_type", value) for value in suggestions.INELIGIBLE_ACCOUNT_TYPES),
		):
			with self.subTest(field=field, value=value):
				old = getattr(self.target, field)
				setattr(self.target, field, value)
				with self.assertRaises(frappe.ValidationError):
					self.stock_remember()
				setattr(self.target, field, old)
		self.item.save.assert_not_called()


class TestAccountSuggestionRuleValidation(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))
		self.enterContext(patch.object(rule_controller, "_", side_effect=lambda value: value))
		self.doc = FakeDocument(
			company="Company",
			account="Expense",
			use_min_value=1,
			min_value=0,
			use_max_value=1,
			max_value=100,
			standard_key=" seed ",
			doctype="Account Suggestion Rule",
			name="RULE",
		)

	def test_enabled_value_limits_validate_zero_finite_nonnegative_and_order(self):
		validate = rule_controller.AccountSuggestionRule._validate_value_range
		validate(self.doc)
		for field, value in (
			("min_value", -1),
			("max_value", "NaN"),
			("max_value", "Infinity"),
			("min_value", 101),
		):
			with self.subTest(field=field, value=value), self.assertRaises(frappe.ValidationError):
				old = getattr(self.doc, field)
				setattr(self.doc, field, value)
				try:
					validate(self.doc)
				finally:
					setattr(self.doc, field, old)

	def test_disabled_value_limits_do_not_restrict_rules(self):
		self.doc.use_min_value = 0
		self.doc.use_max_value = 0
		self.doc.min_value = 200
		self.doc.max_value = 1
		rule_controller.AccountSuggestionRule._validate_value_range(self.doc)

	def test_expense_accounts_reject_cross_company_disabled_group_and_inventory_types(self):
		self.enterContext(patch.object(rule_controller, "validate_link_company"))
		lookup = self.enterContext(patch.object(frappe, "get_cached_value"))
		lookup.return_value = account()
		validate = rule_controller.AccountSuggestionRule._validate_expense_account
		validate(self.doc)
		for field, value in (
			("company", "Other"),
			("disabled", 1),
			("is_group", 1),
			("root_type", "Income"),
			*(("account_type", value) for value in suggestions.INELIGIBLE_ACCOUNT_TYPES),
		):
			with self.subTest(field=field, value=value), self.assertRaises(frappe.ValidationError):
				lookup.return_value = account()
				lookup.return_value[field] = value
				validate(self.doc)

	def test_standard_keys_are_normalized_and_duplicate_company_keys_rejected(self):
		db = self.enterContext(patch.object(frappe, "db", new=Mock()))
		db.exists.return_value = False
		validate = rule_controller.AccountSuggestionRule._validate_standard_key
		validate(self.doc)
		self.assertEqual(self.doc.standard_key, "seed")
		db.get_value.assert_called_once_with("Company", "Company", "name", for_update=True)
		db.exists.return_value = True
		with self.assertRaises(frappe.ValidationError):
			validate(self.doc)
