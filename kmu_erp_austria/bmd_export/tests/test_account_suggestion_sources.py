from __future__ import annotations

import json
import unittest
from copy import deepcopy
from datetime import date
from unittest.mock import Mock, patch
from urllib.parse import urlunsplit

import frappe

from kmu_erp_austria.bmd_export.doctype.account_suggestion_source.account_suggestion_source import (
	AccountSuggestionSource,
)
from kmu_erp_austria.bmd_export.services import account_suggestion_sources as sources


def source(name="usp_gwg", **values):
	return frappe._dict(
		{
			"name": name,
			"source_key": name,
			"title": "GWG",
			"publisher": "BMF / USP",
			"url": "https://www.usp.gv.at/gwg.html",
			"document_reference": "GWG threshold",
			"source_version": "Content date 1 January 2026",
			"source_date": date(2026, 1, 1),
			"reviewed_on": date(2026, 10, 7),
			"review_due_on": date(2027, 10, 7),
			"summary": "Explains acquisition costs without prescribing account numbers.",
			**values,
		}
	)


class TestAccountSuggestionSourceValidation(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(sources, "_", side_effect=lambda value: value))
		self.enterContext(patch.object(sources, "nowdate", return_value="2026-10-07"))
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))

	def test_http_source_links_are_trimmed_and_keep_document_fragments(self):
		self.assertEqual(
			sources.validate_source_url(" https://ksw.or.at/ekr.pdf#page=2 "),
			"https://ksw.or.at/ekr.pdf#page=2",
		)
		self.assertEqual(
			sources.validate_source_url("http://example.org/document"), "http://example.org/document"
		)

	def test_unsafe_links_and_malformed_ports_are_rejected(self):
		for value in (
			"javascript:alert(1)",
			"data:text/html,test",
			"//example.org/",
			"file:///tmp/doc.pdf",
			"https://reader@example.org/",
			urlunsplit(("https", ":placeholder@example.org", "/", "", "")),
			"https:///missing-host",
			"https://example.org\n/path",
			"https://example.org/path with spaces",
			"https://example.org\\path",
			"https://example.org:invalid/",
			"https://[bad-ipv6",
			"https://example.org/" + "a" * 2050,
		):
			with self.subTest(value=value[:80]), self.assertRaises(frappe.ValidationError):
				sources.validate_source_url(value)

	def test_source_key_cannot_be_a_path_or_html(self):
		self.assertEqual(sources.validate_source_key(" usp_gwg-2026 "), "usp_gwg-2026")
		for key in ("", "../gwg", "GWG", "<script>", "a" * 141):
			with self.subTest(key=key), self.assertRaises(frappe.ValidationError):
				sources.validate_source_key(key)

	def test_review_dates_allow_unknown_publication_day_and_overdue_reviews(self):
		sources.validate_source_dates(
			frappe._dict(source_date=None, reviewed_on="2025-10-07", review_due_on="2026-10-06")
		)
		sources.validate_source_dates(
			frappe._dict(source_date="2026-01-01", reviewed_on="2026-10-07", review_due_on="2027-10-07")
		)

	def test_review_dates_reject_false_future_or_inconsistent_verification(self):
		for values in (
			{"source_date": "2026-10-08"},
			{"reviewed_on": "2026-10-08"},
			{"source_date": "2026-10-07", "reviewed_on": "2026-10-06"},
			{"review_due_on": "2027-10-07"},
			{"reviewed_on": "2026-10-07", "review_due_on": "2026-10-06"},
		):
			with self.subTest(values=values), self.assertRaises(frappe.ValidationError):
				sources.validate_source_dates(frappe._dict(values))

	def test_document_controller_enforces_link_and_review_validation(self):
		doc = frappe._dict(source_key=" usp_gwg ", url="https://www.usp.gv.at/gwg", reviewed_on="2026-10-08")
		with self.assertRaises(frappe.ValidationError):
			AccountSuggestionSource.validate(doc)
		self.assertEqual(doc.source_key, "usp_gwg")


class TestAccountSuggestionSourceEvidence(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(sources, "nowdate", return_value="2026-10-07"))
		self.permissions = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
		self.doc = Mock()
		self.doc.has_permission.return_value = True
		self.links = [
			frappe._dict(source="usp_gwg", reference="Acquisition cost including non-deductible VAT")
		]
		self.doc.get.side_effect = lambda field: self.links if field == "sources" else None
		self.get_doc = self.enterContext(patch.object(frappe, "get_doc", return_value=self.doc))
		self.get_list = self.enterContext(patch.object(frappe, "get_list", return_value=[source()]))

	def test_evidence_has_only_persisted_readable_links_and_iso_dates(self):
		result = sources.get_rule_evidence(
			{"name": "RULE-1", "sources": [{"source": "untrusted-client-source"}]}
		)
		self.get_doc.assert_called_once_with("Account Suggestion Rule", "RULE-1")
		query = self.get_list.call_args.kwargs
		self.assertEqual(query["filters"], {"name": ["in", ["usp_gwg"]], "enabled": 1})
		self.assertEqual(query["fields"], sources.SOURCE_FIELDS)
		self.assertEqual(result[0]["reference"], self.links[0].reference)
		self.assertEqual(result[0]["source_date"], "2026-01-01")
		self.assertEqual(result[0]["review_status"], "verified")

	def test_unreadable_rule_or_source_never_exposes_reference_details(self):
		for denied in ("Account Suggestion Rule", "Account Suggestion Source"):
			with self.subTest(denied=denied):
				self.permissions.side_effect = lambda doctype, **kwargs: doctype != denied
				self.assertEqual(sources.get_rule_evidence("RULE-1"), [])
		self.get_doc.assert_not_called()
		self.get_list.assert_not_called()

	def test_document_level_rule_denial_never_queries_sources(self):
		self.doc.has_permission.return_value = False
		self.assertEqual(sources.get_rule_evidence("RULE-1"), [])
		self.get_list.assert_not_called()

	def test_disabled_or_permission_filtered_sources_are_omitted_and_duplicates_collapsed(self):
		self.links += [self.links[0], frappe._dict(source="hidden_source", reference="Hidden reference")]
		result = sources.get_rule_evidence("RULE-1")
		self.assertEqual(len(result), 1)
		self.assertEqual(result[0]["name"], "usp_gwg")

	def test_overdue_and_unreviewed_sources_are_visible_with_accurate_status(self):
		for values, expected in (
			({"review_due_on": date(2026, 10, 6)}, "review_due"),
			({"review_due_on": date(2026, 10, 7)}, "verified"),
			({"reviewed_on": None}, "unreviewed"),
			({"reviewed_on": date(2026, 10, 8)}, "unreviewed"),
		):
			with self.subTest(expected=expected):
				self.get_list.return_value = [source(**values)]
				self.assertEqual(sources.get_rule_evidence("RULE-1")[0]["review_status"], expected)

	def test_ai_evidence_excludes_stale_unreviewed_empty_or_future_verified_sources(self):
		self.get_list.return_value = [
			source(),
			source("stale", review_due_on=date(2026, 10, 6)),
			source("unreviewed", reviewed_on=None),
			source("future", reviewed_on=date(2026, 10, 8)),
			source("empty", summary="  "),
		]
		result = sources.get_ai_source_evidence()
		self.assertEqual([entry["name"] for entry in result], ["usp_gwg"])
		self.assertIsNone(result[0]["reference"])
		query = self.get_list.call_args.kwargs
		self.assertEqual(query["limit_page_length"], 8)
		self.assertEqual(query["filters"]["enabled"], 1)
		self.assertEqual(query["filters"]["reviewed_on"], ["<=", "2026-10-07"])

	def test_ai_evidence_is_bounded_and_does_not_expose_non_public_columns(self):
		self.get_list.return_value = [source(str(index)) for index in range(12)]
		self.get_list.return_value[0]["api_key"] = "secret"
		result = sources.get_ai_source_evidence()
		self.assertEqual(len(result), 8)
		self.assertNotIn("api_key", result[0])
		self.assertEqual(set(result[0]), set(sources.SOURCE_FIELDS) | {"reference", "review_status"})

	def test_ai_source_permission_denial_does_not_load_summaries(self):
		self.permissions.return_value = False
		self.assertEqual(sources.get_ai_source_evidence(), [])
		self.get_list.assert_not_called()


class TestAccountSuggestionSourceSeeding(unittest.TestCase):
	def test_install_is_idempotent_and_preserves_disabled_edited_reviewed_sources(self):
		catalog = [{"source_key": "ksw_ekr", "title": "KSW", "enabled": 1, "reviewed_on": "2026-10-07"}]
		stored = {}

		def exists(doctype, name):
			return True if doctype == "DocType" else name in stored

		def create(values):
			doc = Mock(name="Source document")
			doc.name = values["source_key"]

			def insert(**kwargs):
				self.assertEqual(kwargs, {"ignore_permissions": True})
				stored[doc.name] = deepcopy(values)
				return doc

			doc.insert.side_effect = insert
			return doc

		with (
			patch.object(frappe.db, "exists", side_effect=exists),
			patch.object(frappe, "get_app_path", return_value="/not-read-from-disk/catalog.json"),
			patch.object(sources.Path, "read_text", return_value=json.dumps(catalog)),
			patch.object(frappe, "get_doc", side_effect=create) as get_doc,
		):
			self.assertEqual(sources.ensure_account_suggestion_sources(), ["ksw_ekr"])
			stored["ksw_ekr"].update(title="Manually reviewed title", enabled=0, reviewed_on="2026-10-01")
			self.assertEqual(sources.ensure_account_suggestion_sources(), [])
			get_doc.assert_called_once()
		self.assertEqual(stored["ksw_ekr"]["title"], "Manually reviewed title")
		self.assertEqual(stored["ksw_ekr"]["enabled"], 0)
		self.assertEqual(stored["ksw_ekr"]["reviewed_on"], "2026-10-01")

	def test_missing_schema_does_not_seed_before_doctype_sync(self):
		with (
			patch.object(frappe.db, "exists", return_value=False),
			patch.object(frappe, "get_doc") as get_doc,
		):
			self.assertEqual(sources.ensure_account_suggestion_sources(), [])
		get_doc.assert_not_called()
