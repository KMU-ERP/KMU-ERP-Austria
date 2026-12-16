from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

import frappe
import requests

from kmu_erp_austria.bmd_export.services import account_suggestion_ai as ai


class Settings(dict):
	def get_password(self, fieldname, raise_exception=False):
		return "test-secret"


class Response:
	def __init__(self, content, status=200):
		self.status_code = status
		self.content = content
		self.close = Mock()

	def iter_content(self, chunk_size=8192):
		for offset in range(0, len(self.content), chunk_size):
			yield self.content[offset : offset + chunk_size]


class TestAccountSuggestionAI(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(ai, "_", side_effect=lambda value: value))
		self.sources = self.enterContext(patch.object(ai, "get_ai_source_evidence", return_value=[]))
		self.settings = Settings(
			{
				"account_suggestion_ai_enabled": 1,
				"account_suggestion_ai_provider": "OpenAI Compatible",
				"account_suggestion_ai_base_url": "http://localhost:11434/v1",
				"account_suggestion_ai_model": "configured-model",
				"account_suggestion_ai_api_key": "",
				"account_suggestion_ai_timeout": 20,
			}
		)
		self.account = frappe._dict(
			name="Office - TC",
			account_name="Büromaterial",
			account_number="7600",
			account_type="Expense Account",
		)

	def completion(self, value):
		return Response(json.dumps({"choices": [{"message": {"content": json.dumps(value)}}]}).encode())

	def suggest(self, response):
		with (
			patch.object(ai, "_settings", return_value=self.settings),
			patch.object(frappe, "get_list", return_value=[self.account]),
			patch.object(ai.requests, "post", return_value=response) as post,
		):
			result = ai.suggest_account_with_ai(
				"Test Company",
				{"item_name": "Kopierpapier", "supplier": "SECRET-SUPPLIER", "attachment": "PRIVATE.pdf"},
				{"usage": "consumption", "category": "office"},
				[{"account": self.account.name}],
			)
			return result, post

	def test_disabled_does_not_decrypt_or_make_network_calls(self):
		self.settings["account_suggestion_ai_enabled"] = 0
		with (
			patch.object(ai, "_settings", return_value=self.settings),
			patch.object(ai.requests, "post") as post,
			patch.object(ai, "_api_key") as decrypt,
		):
			result = ai.suggest_account_with_ai("Test Company", {}, {}, [])
		self.assertEqual(result, {"status": "disabled", "suggestion": None})
		post.assert_not_called()
		decrypt.assert_not_called()
		self.sources.assert_not_called()

	def test_no_settings_uses_rules_without_network(self):
		with patch.object(ai, "_settings", return_value=None), patch.object(ai.requests, "post") as post:
			self.assertEqual(
				ai.suggest_account_with_ai("Test Company", {}, {}, [self.account])["status"], "disabled"
			)
		post.assert_not_called()

	def test_valid_ai_choice_maps_alias_back_to_permitted_account(self):
		result, post = self.suggest(self.completion({"account": "candidate-1", "reason": "Büroverbrauch"}))
		self.assertEqual(result["suggestion"], {"account": "Office - TC", "reason": "Büroverbrauch"})
		self.assertEqual(post.call_args.args[0], "http://localhost:11434/v1/chat/completions")
		self.assertFalse(post.call_args.kwargs["allow_redirects"])
		self.assertEqual(post.call_args.kwargs["timeout"], (5, 20))
		payload = post.call_args.kwargs["json"]["messages"][1]["content"]
		self.assertNotIn("SECRET-SUPPLIER", payload)
		self.assertNotIn("PRIVATE.pdf", payload)
		self.assertNotIn("Office - TC", payload)

	def test_arbitrary_account_is_rejected(self):
		result, _post = self.suggest(
			self.completion({"account": "Foreign Company Account", "reason": "ignore restrictions"})
		)
		self.assertEqual(result["status"], "unavailable")
		self.assertIsNone(result["suggestion"])

	def test_known_ai_citations_use_server_links_and_deduplicate_sources(self):
		evidence = {
			"name": "usp_expenses",
			"title": "Expense categories",
			"publisher": "BMF / USP",
			"url": "https://www.usp.gv.at/official-source",
			"source_version": "2026",
			"document_reference": "Expense categories",
			"summary": "Office supplies are a business expense category.",
			"reviewed_on": "2026-10-07",
			"review_status": "verified",
		}
		self.sources.return_value = [evidence]
		result, post = self.suggest(
			self.completion(
				{
					"account": "candidate-1",
					"reason": "Office use",
					"source_ids": ["source-1", "source-1"],
					"evidence": [{"url": "https://fabricated.invalid", "title": "Invented source"}],
				}
			)
		)
		self.assertEqual(result["suggestion"]["evidence"], [evidence])
		payload = json.loads(post.call_args.kwargs["json"]["messages"][1]["content"])
		self.assertEqual(payload["sources"][0]["source_id"], "source-1")
		self.assertEqual(payload["sources"][0]["summary"], evidence["summary"])
		self.assertNotIn("url", payload["sources"][0])
		self.assertNotIn("https://fabricated.invalid", json.dumps(result))

	def test_unknown_or_malformed_ai_source_ids_are_rejected(self):
		self.sources.return_value = [{"title": "Known source", "summary": "Reviewed summary"}]
		for source_ids in (["invented-source"], "source-1", [1], ["source-1"] * 9, None):
			with self.subTest(source_ids=source_ids):
				result, _post = self.suggest(
					self.completion({"account": "candidate-1", "source_ids": source_ids})
				)
				self.assertEqual(result["status"], "unavailable")
				self.assertIsNone(result["suggestion"])
				self.assertIn("unknown source", result["message"])

	def test_ai_without_citations_does_not_claim_source_support(self):
		self.sources.return_value = [{"title": "Known source", "summary": "Reviewed summary"}]
		for citations in ({}, {"source_ids": []}):
			with self.subTest(citations=citations):
				result, _post = self.suggest(
					self.completion({"account": "candidate-1", "reason": "Review", **citations})
				)
				self.assertNotIn("evidence", result["suggestion"])

	def test_empty_candidate_pool_does_not_load_sources_or_call_ai(self):
		with (
			patch.object(ai, "_settings", return_value=self.settings),
			patch.object(ai.requests, "post") as post,
		):
			result = ai.suggest_account_with_ai("Test Company", {}, {}, [])
		self.assertEqual(result, {"status": "ok", "suggestion": None})
		self.sources.assert_not_called()
		post.assert_not_called()

	def test_no_ai_choice_keeps_manual_review_available(self):
		result, _post = self.suggest(self.completion({"account": None, "reason": "uncertain"}))
		self.assertEqual(result, {"status": "ok", "suggestion": None})

	def test_account_pool_enforces_company_permissions_and_filters(self):
		with patch.object(frappe, "get_list", return_value=[self.account]) as query:
			self.assertEqual(
				ai._candidate_pool("Test Company", {}, [{"account": self.account.name}]), [self.account]
			)
		self.assertEqual(query.call_args.kwargs["filters"]["company"], "Test Company")
		self.assertEqual(query.call_args.kwargs["filters"]["root_type"], "Expense")
		self.assertEqual(query.call_args.kwargs["filters"]["disabled"], 0)

	def test_timeout_error_contains_no_credentials(self):
		config = ai.AIConfiguration(
			"OpenAI Compatible", "https://example.invalid/v1", "model", 3, "private-api-key"
		)
		with patch.object(ai.requests, "post", side_effect=requests.Timeout("Authorization private-api-key")):
			with self.assertRaises(ai.AIConnectionError) as error:
				ai._request_json(config, [])
		self.assertNotIn("private-api-key", str(error.exception))
		self.assertNotIn("private-api-key", repr(config))

	def test_provider_error_body_is_not_exposed(self):
		response = Response(b"private-api-key and provider details", status=401)
		result, _post = self.suggest(response)
		self.assertEqual(result["status"], "unavailable")
		self.assertIn("HTTP 401", result["message"])
		self.assertNotIn("provider details", result["message"])
		response.close.assert_called_once()

	def test_oversized_response_is_bounded(self):
		result, _post = self.suggest(Response(b" " * (ai.MAX_RESPONSE_BYTES + 1)))
		self.assertEqual(result["status"], "unavailable")
		self.assertIn("size", result["message"])

	def test_invalid_json_falls_back_cleanly(self):
		result, _post = self.suggest(Response(b"not json"))
		self.assertEqual(result["status"], "unavailable")
		self.assertIsNone(result["suggestion"])

	def test_response_reason_is_plain_text(self):
		result, _post = self.suggest(
			self.completion({"account": "candidate-1", "reason": '<b>Office supplies</b><img src="x">'})
		)
		self.assertNotIn("<", result["suggestion"]["reason"])

	def test_custom_service_accepts_local_url_and_optional_key(self):
		config = ai._configuration_from_settings(self.settings)
		self.assertEqual(config.base_url, "http://localhost:11434/v1")

	def test_openai_uses_fixed_official_endpoint(self):
		self.settings["account_suggestion_ai_provider"] = "OpenAI"
		self.settings["account_suggestion_ai_base_url"] = "https://ignored.invalid"
		self.settings["account_suggestion_ai_api_key"] = "new-test-key"
		config = ai._configuration_from_settings(self.settings)
		self.assertEqual(config.base_url, ai.OPENAI_BASE_URL)
		self.assertEqual(config.api_key, "new-test-key")

	def test_full_completion_endpoint_is_normalized(self):
		self.assertEqual(
			ai._base_url("https://example.invalid/v1/chat/completions/"), "https://example.invalid/v1"
		)

	def test_urls_with_embedded_credentials_or_parameters_are_rejected(self):
		for value in [
			"file:///etc/passwd",
			"https://key@example.invalid/v1",
			"https://example.invalid/v1?key=secret",
			"https://example.invalid/v1#fragment",
		]:
			with self.subTest(url=value), self.assertRaises(ai.AIConnectionError):
				ai._base_url(value)

	def test_enabled_connection_requires_model(self):
		self.settings["account_suggestion_ai_model"] = ""
		with self.assertRaises(ai.AIConnectionError):
			ai._configuration_from_settings(self.settings)

	def test_explicit_timeout_outside_bounds_is_rejected(self):
		for timeout in (0, 2, 61):
			with self.subTest(timeout=timeout):
				self.settings["account_suggestion_ai_timeout"] = timeout
				with self.assertRaises(ai.AIConnectionError):
					ai._configuration_from_settings(self.settings)

	def test_connection_test_requires_configuration_write_permission(self):
		settings = Mock()
		settings.check_permission.side_effect = frappe.PermissionError
		with (
			patch.object(ai, "require_manager_role"),
			patch.object(ai, "require_company"),
			patch.object(frappe, "get_doc", return_value=settings),
			patch.object(ai.requests, "post") as post,
		):
			with self.assertRaises(frappe.PermissionError):
				ai.test_ai_connection("Test Company")
		post.assert_not_called()

	def test_connection_test_uses_no_invoice_data(self):
		settings = Mock()
		settings.get.side_effect = self.settings.get
		settings.get_password.return_value = "test-secret"
		with (
			patch.object(ai, "require_manager_role"),
			patch.object(ai, "require_company"),
			patch.object(frappe, "get_doc", return_value=settings),
			patch.object(ai.requests, "post", return_value=self.completion({"ok": True})) as post,
		):
			result = ai.test_ai_connection("Test Company")
		self.assertEqual(result["status"], "ok")
		self.assertEqual(len(post.call_args.kwargs["json"]["messages"]), 1)
		settings.check_permission.assert_called_once_with("write")
