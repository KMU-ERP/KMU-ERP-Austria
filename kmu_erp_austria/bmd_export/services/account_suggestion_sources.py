from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.utils import getdate, nowdate

SOURCE_DOCTYPE = "Account Suggestion Source"
SOURCE_FIELDS = [
	"name",
	"source_key",
	"title",
	"publisher",
	"url",
	"document_reference",
	"source_version",
	"source_date",
	"reviewed_on",
	"review_due_on",
	"summary",
]


def validate_source_url(value: str | None) -> str:
	"""Sources are links for review; the server never downloads their contents."""
	value = (value or "").strip()
	try:
		parsed = urlsplit(value)
		valid = (
			parsed.scheme.lower() in {"https", "http"}
			and bool(parsed.hostname)
			and parsed.username is None
			and parsed.password is None
			and not any(ord(character) <= 32 or ord(character) == 127 for character in value)
			and "\\" not in value
			and len(value) <= 2048
		)
		# Accessing port also rejects malformed ports and malformed IPv6 URLs.
		parsed.port
	except ValueError:
		valid = False
	if not valid:
		frappe.throw(_("Source URL must be an HTTP or HTTPS link without credentials or control characters."))
	return value


def validate_source_dates(doc) -> None:
	today = getdate(nowdate())
	source_date = getdate(doc.get("source_date")) if doc.get("source_date") else None
	reviewed_on = getdate(doc.get("reviewed_on")) if doc.get("reviewed_on") else None
	review_due_on = getdate(doc.get("review_due_on")) if doc.get("review_due_on") else None
	if source_date and source_date > today:
		frappe.throw(_("Source Date must not be in the future."))
	if reviewed_on and reviewed_on > today:
		frappe.throw(_("Reviewed On must not be in the future."))
	if source_date and reviewed_on and reviewed_on < source_date:
		frappe.throw(_("Reviewed On must not be before Source Date."))
	if review_due_on and not reviewed_on:
		frappe.throw(_("Set Reviewed On before setting a review due date."))
	if reviewed_on and review_due_on and review_due_on < reviewed_on:
		frappe.throw(_("Review Due On must not be before Reviewed On."))


def validate_source_key(value: str | None) -> str:
	value = (value or "").strip()
	if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,139}", value):
		frappe.throw(_("Source Key must contain only lowercase letters, numbers, underscores or hyphens."))
	return value


def _review_status(source: dict) -> str:
	today = getdate(nowdate())
	reviewed_on = getdate(source["reviewed_on"]) if source.get("reviewed_on") else None
	if not reviewed_on or reviewed_on > today:
		return "unreviewed"
	if source.get("review_due_on") and today > getdate(source["review_due_on"]):
		return "review_due"
	return "verified"


def _evidence(source: dict, reference: str | None = None) -> dict:
	evidence = {field: source.get(field) for field in SOURCE_FIELDS}
	for field in ("source_date", "reviewed_on", "review_due_on"):
		evidence[field] = str(evidence[field]) if evidence[field] else None
	evidence["reference"] = reference or None
	evidence["review_status"] = _review_status(source)
	return evidence


def get_rule_evidence(rule) -> list[dict]:
	"""Only expose linked sources readable by the current user, never fetched web text."""
	name = rule if isinstance(rule, str) else rule.get("name")
	if not name or not frappe.has_permission("Account Suggestion Rule", ptype="read"):
		return []
	if not frappe.has_permission(SOURCE_DOCTYPE, ptype="read"):
		return []
	doc = frappe.get_doc("Account Suggestion Rule", name)
	if not doc.has_permission("read"):
		return []
	links = doc.get("sources") or []
	names = list(dict.fromkeys(row.get("source") for row in links if row.get("source")))
	if not names:
		return []
	readable = {
		row["name"]: row
		for row in frappe.get_list(
			SOURCE_DOCTYPE,
			filters={"name": ["in", names], "enabled": 1},
			fields=SOURCE_FIELDS,
			limit_page_length=0,
		)
	}
	result = []
	seen = set()
	for link in links:
		source = readable.get(link.get("source"))
		identity = (link.get("source"), link.get("reference") or "")
		if not source or identity in seen:
			continue
		seen.add(identity)
		result.append(_evidence(source, link.get("reference")))
	return result


def get_ai_source_evidence() -> list[dict]:
	"""Give optional AI only reviewed, readable summaries, without web retrieval."""
	if not frappe.has_permission(SOURCE_DOCTYPE, ptype="read"):
		return []
	today = nowdate()
	sources = frappe.get_list(
		SOURCE_DOCTYPE,
		filters={"enabled": 1, "summary": ["is", "set"], "reviewed_on": ["<=", today]},
		or_filters=[{"review_due_on": ["is", "not set"]}, {"review_due_on": [">=", today]}],
		fields=SOURCE_FIELDS,
		order_by="reviewed_on desc, source_key asc",
		limit_page_length=8,
	)
	return [
		_evidence(source)
		for source in sources
		if str(source.get("summary") or "").strip() and _review_status(source) == "verified"
	][:8]


def ensure_account_suggestion_sources() -> list[str]:
	"""Create missing app references without changing edits, links or review dates."""
	if not frappe.db.exists("DocType", SOURCE_DOCTYPE):
		return []
	path = Path(frappe.get_app_path("kmu_erp_austria", "data", "account_suggestion_sources.json"))
	created = []
	for source in json.loads(path.read_text()):
		if frappe.db.exists(SOURCE_DOCTYPE, source["source_key"]):
			continue
		created.append(
			frappe.get_doc({"doctype": SOURCE_DOCTYPE, **source}).insert(ignore_permissions=True).name
		)
	return created
