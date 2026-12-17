from __future__ import annotations

import re
from collections.abc import Iterable

import frappe
from frappe import _
from frappe.model.document import clear_document_cache

PARTY_NUMBERING_DEFAULTS = {
	"Customer": ("customer", 200000, 299999, 199999),
	"Supplier": ("supplier", 300000, 399999, 299999),
}
PARTY_NUMBERING_LABELS = {
	"Customer": (
		"Customer Account Range Start",
		"Customer Account Range End",
		"Current Customer Account Counter",
	),
	"Supplier": (
		"Supplier Account Range Start",
		"Supplier Account Range End",
		"Current Supplier Account Counter",
	),
}
NUMBERING_FIELDS = [
	f"{prefix}_account_{suffix}"
	for prefix, *_ in PARTY_NUMBERING_DEFAULTS.values()
	for suffix in ("start", "end", "counter")
]


def _number(value, label: str, *, allow_zero: bool = False) -> int:
	text = str(value).strip() if value is not None and not isinstance(value, bool) else ""
	if not re.fullmatch(r"[0-9]{1,10}", text):
		frappe.throw(_("{0} must contain 1 to 10 digits.").format(_(label)))
	if not allow_zero and int(text) == 0:
		frappe.throw(_("{0} must be greater than zero.").format(_(label)))
	return int(text)


def _party_defaults(party_type: str):
	if party_type not in PARTY_NUMBERING_DEFAULTS:
		frappe.throw(_("Party Type must be Customer or Supplier."))
	return PARTY_NUMBERING_DEFAULTS[party_type]


def _values(settings, party_type: str) -> tuple[int, int, int]:
	prefix, default_start, default_end, default_counter = _party_defaults(party_type)
	values = []
	for suffix, default, label in zip(
		("start", "end", "counter"),
		(default_start, default_end, default_counter),
		PARTY_NUMBERING_LABELS[party_type],
		strict=True,
	):
		value = settings.get(f"{prefix}_account_{suffix}")
		values.append(
			_number(default if value is None or value == "" else value, label, allow_zero=suffix == "counter")
		)
	start, end, counter = values
	if start > end:
		frappe.throw(_("{0} account range start must not exceed its end.").format(_(party_type)))
	if counter < start - 1 or counter > end:
		frappe.throw(
			_("{0} account counter must be between range start minus one and range end.").format(
				_(party_type)
			)
		)
	return start, end, counter


def _settings(company: str):
	settings = frappe.db.get_value(
		"BMD Export Settings",
		{"company": company},
		["name", "company", *NUMBERING_FIELDS],
		as_dict=True,
		for_update=True,
	)
	if not settings:
		frappe.throw(
			_("Create BMD Export Settings for company {0} before assigning party account numbers.").format(
				company
			)
		)
	return settings


def _mappings(company: str):
	# Read current rows under the settings lock, including inactive and hidden mappings.
	# A locking read also avoids using an older transaction snapshot after waiting.
	return frappe.db.get_values(
		"BMD Party Mapping",
		{"company": company},
		["name", "party_type", "party", "bmd_person_account"],
		as_dict=True,
		for_update=True,
	)


def _mapped_number(row) -> int | None:
	value = str(row.get("bmd_person_account") or "").strip()
	return int(value) if re.fullmatch(r"[0-9]{1,10}", value) else None


def _write_counter(settings, party_type: str, counter: int) -> None:
	prefix = _party_defaults(party_type)[0]
	fieldname = f"{prefix}_account_counter"
	if str(settings.get(fieldname)) == str(counter):
		return
	frappe.db.set_value("BMD Export Settings", settings.name, fieldname, str(counter), update_modified=False)
	settings[fieldname] = str(counter)
	clear_document_cache("BMD Export Settings", settings.name)


def allocate_account_number(company: str, party_type: str) -> str:
	"""Reserve one number in the current transaction; callers control commit/rollback."""
	_party_defaults(party_type)
	settings = _settings(company)
	_start, end, counter = _values(settings, party_type)
	rows = _mappings(company)
	occupied = {number for row in rows if (number := _mapped_number(row)) is not None}
	next_number = counter + 1
	while next_number <= end and next_number in occupied:
		next_number += 1
	if next_number > end:
		frappe.throw(
			_("The {0} account number range is exhausted. Extend the range in BMD Export Settings.").format(
				_(party_type)
			)
		)
	_write_counter(settings, party_type, next_number)
	return str(next_number)


def update_counter(company: str, party_type: str, account_numbers: Iterable[str]) -> str:
	"""Advance to the highest in-range imported/manual number without moving backwards."""
	_party_defaults(party_type)
	settings = _settings(company)
	start, end, counter = _values(settings, party_type)
	if isinstance(account_numbers, str):
		account_numbers = [account_numbers]
	numbers = [_number(value, "BMD person account") for value in account_numbers]
	counter = max(counter, max((number for number in numbers if start <= number <= end), default=start - 1))
	_write_counter(settings, party_type, counter)
	return str(counter)


def validate_party_numbering_settings(doc) -> None:
	"""Keep issued accounts and concurrent counter reservations safe when settings are saved."""
	previous = frappe.db.get_value(
		"BMD Export Settings",
		{"company": doc.company},
		["name", *NUMBERING_FIELDS],
		as_dict=True,
		for_update=True,
	)
	ranges = {party_type: _values(doc, party_type) for party_type in PARTY_NUMBERING_DEFAULTS}
	customer_start, customer_end, _counter = ranges["Customer"]
	supplier_start, supplier_end, _counter = ranges["Supplier"]
	if customer_start <= supplier_end and supplier_start <= customer_end:
		frappe.throw(_("Customer and supplier account number ranges must not overlap."))
	rows = _mappings(doc.company)
	for party_type, (start, end, counter) in ranges.items():
		prefix = _party_defaults(party_type)[0]
		used = [
			number
			for row in rows
			if row.party_type == party_type and (number := _mapped_number(row)) is not None
		]
		if previous:
			old_start, old_end, old_counter = _values(previous, party_type)
			if old_counter >= old_start and not start <= old_counter <= end:
				frappe.throw(
					_("The {0} account range must include the last assigned account number {1}.").format(
						_(party_type), old_counter
					)
				)
		else:
			old_start, old_end = start, end
		for number in used:
			if old_start <= number <= old_end and not start <= number <= end:
				frappe.throw(
					_("The {0} account range must include the already assigned account number {1}.").format(
						_(party_type), number
					)
				)
		for suffix, value in zip(("start", "end", "counter"), (start, end, counter), strict=True):
			doc.set(f"{prefix}_account_{suffix}", str(value))


def validate_party_mapping_number(doc) -> None:
	"""Serialize explicit and automatic mapping numbers and reject another party's account."""
	_party_defaults(doc.party_type)
	_settings(doc.company)
	if not doc.get("bmd_person_account") and doc.is_new():
		doc.bmd_person_account = allocate_account_number(doc.company, doc.party_type)
	number = _number(doc.get("bmd_person_account"), "BMD person account")
	doc.bmd_person_account = str(doc.bmd_person_account).strip()
	for row in _mappings(doc.company):
		if row.name == doc.name or _mapped_number(row) != number:
			continue
		if row.party_type != doc.party_type or row.party != doc.party:
			frappe.throw(
				_(
					"BMD person account {0} is already assigned to another customer or supplier in this company."
				).format(doc.bmd_person_account)
			)
