from __future__ import annotations

import csv
import io
import re
from collections import defaultdict
from decimal import Decimal
from pathlib import PurePath
from uuid import uuid4

import frappe
from babel import Locale
from frappe import _
from frappe.utils import cint
from openpyxl import load_workbook

from kmu_erp_austria.bmd_export.services.account_import import _file
from kmu_erp_austria.bmd_export.services.party_numbering import PARTY_NUMBERING_DEFAULTS, update_counter

NUMBER_HEADERS = {"konto", "kto-nr", "kto-nr.", "kontonummer", "account_number", "bmd_person_account"}
NAME_HEADERS = {
	"name",
	"nachname",
	"bezeichnung",
	"kontobezeichnung",
	"party_name",
	"customer_name",
	"supplier_name",
	"kundenname",
	"lieferantenname",
}
ID_HEADERS = {"erpnext_id", "erpnext-id", "party", "kunde/lieferant"}
ADDRESS_HEADERS = {
	"address_line1": {"strasse", "straße", "street", "adresse", "address", "address_line1"},
	"address_line2": {"strasse2", "straße2", "adresszusatz", "address_line2"},
	"pincode": {"plz", "postleitzahl", "postal_code", "zip", "pincode"},
	"city": {"ort", "stadt", "city", "town"},
	"country": {"land", "country", "country_code", "laenderkennzeichen", "länderkennzeichen"},
	"state": {"bundesland", "state", "province"},
}
SOURCES = {"BMD File", "ERPNext"}
MAX_IMPORT_ROWS = 20000


def _number(value) -> str:
	if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
		number = Decimal(str(value))
		if not number.is_finite() or number != number.to_integral_value():
			raise ValueError(_("Person account numbers must be whole numbers."))
		value = str(int(number))
	value = str(value or "").strip()
	if not re.fullmatch(r"[0-9]{1,10}", value) or int(value) <= 0:
		raise ValueError(_("Person account numbers must contain 1 to 10 digits and be greater than zero."))
	return value


def _read_rows(filename: str, content: bytes) -> list[dict]:
	extension = PurePath(filename).suffix.lower()
	if extension == ".xlsx":
		workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
		try:
			rows = list(workbook.active.iter_rows(values_only=True))
		finally:
			workbook.close()
	elif extension == ".csv":
		try:
			text = content.decode("utf-8-sig")
		except UnicodeDecodeError:
			text = content.decode("cp1252")
		try:
			dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
		except csv.Error:
			first_line = text.splitlines()[0] if text.splitlines() else ""
			dialect = csv.excel
			dialect = type(
				"PartyImportDialect", (csv.excel,), {"delimiter": max(";,\t", key=first_line.count)}
			)
		rows = list(csv.reader(io.StringIO(text), dialect, strict=True))
	else:
		raise ValueError(_("Only XLSX and CSV party files are supported."))
	if not rows:
		raise ValueError(_("The party import file is empty."))
	headers = [str(value or "").strip().casefold() for value in rows[0]]
	for aliases in (NUMBER_HEADERS, NAME_HEADERS, ID_HEADERS, *ADDRESS_HEADERS.values()):
		if sum(header in aliases for header in headers) > 1:
			raise ValueError(_("The party file has ambiguous account, name, ERPNext ID or address columns."))
	number_index = next((i for i, header in enumerate(headers) if header in NUMBER_HEADERS), None)
	name_index = next((i for i, header in enumerate(headers) if header in NAME_HEADERS), None)
	id_index = next((i for i, header in enumerate(headers) if header in ID_HEADERS), None)
	if number_index is None or (name_index is None and id_index is None):
		raise ValueError(_("Party file needs an account-number column and a name or ERPNext ID column."))
	first_name_index = next((i for i, header in enumerate(headers) if header == "vorname"), None)
	tax_id_index = next(
		(i for i, header in enumerate(headers) if header in {"uid", "uidnummer", "uid-nummer", "tax_id"}),
		None,
	)
	address_indices = {
		field: next((i for i, header in enumerate(headers) if header in aliases), None)
		for field, aliases in ADDRESS_HEADERS.items()
	}
	result = []
	for line, row in enumerate(rows[1:], start=2):
		if not any(value is not None and str(value).strip() for value in row):
			continue

		def cell(index):
			return row[index] if index is not None and index < len(row) else ""

		party_name = str(cell(name_index) or "").strip()
		if name_index is not None and headers[name_index] == "nachname" and cell(first_name_index):
			party_name = f"{str(cell(first_name_index)).strip()} {party_name}".strip()
		result.append(
			{
				"row": line,
				"account_number": cell(number_index),
				"party_name": party_name,
				"party": str(cell(id_index) or "").strip(),
				"tax_id": str(cell(tax_id_index) or "").strip(),
				"address": {field: _address_text(cell(index)) for field, index in address_indices.items()},
			}
		)
		if len(result) > MAX_IMPORT_ROWS:
			raise ValueError(_("A party import may contain at most 20,000 rows."))
	if not result:
		raise ValueError(_("The party import file contains no accounts."))
	return result


def _address_text(value) -> str:
	if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
		number = Decimal(str(value))
		if number.is_finite() and number == number.to_integral_value():
			return str(int(number))
	return str(value if value is not None else "").strip()


def _country_lookup() -> dict[str, str]:
	lookup = {}
	german = Locale.parse("de")
	for row in frappe.get_all("Country", fields=["name", "code"]):
		# Frappe's cached country translations can use the session language even
		# for an explicit German request. Resolve ISO aliases in German directly.
		german_name = german.territories.get(str(row.code or "").strip().upper())
		for alias in (row.name, row.code, _(row.name), _(row.name, lang="de"), german_name):
			if alias:
				lookup[str(alias).strip().casefold()] = row.name
	return lookup


def _linked_addresses(party_type: str, *, locked: bool = False) -> dict[str, list]:
	addresses = _visible_rows(
		"Address",
		locked=locked,
		filters=[["Dynamic Link", "link_doctype", "=", party_type], ["Address", "disabled", "=", 0]],
		fields=["name", *ADDRESS_HEADERS, "is_primary_address", "`tabDynamic Link`.link_name as party"],
	)
	by_party = defaultdict(list)
	for row in addresses:
		by_party[row.party].append(row)
	return by_party


def _address_key(address) -> tuple[str, ...]:
	return tuple(" ".join(str(address.get(field) or "").split()).casefold() for field in ADDRESS_HEADERS)


def _plan_address(row: dict, countries: dict, company_country: str, addresses: dict) -> None:
	address = row.get("address") or {}
	if not any(address.values()):
		return
	if not address.get("address_line1") or not address.get("city"):
		raise ValueError(
			_(
				"An import address requires a street/address line and a city. Complete the address or leave all address columns empty."
			)
		)
	country = address.get("country") or company_country
	resolved = countries.get(str(country or "").strip().casefold())
	if not resolved:
		raise ValueError(
			_("Unknown address country: {0}. Use a country name or a two-letter ISO code.").format(
				country or "—"
			)
		)
	address["country"] = resolved
	for field in ("address_line1", "address_line2"):
		if len(address.get(field) or "") > 240:
			raise ValueError(_("Import address lines must not exceed 240 characters."))
	row["address_status"] = "New"
	for existing in addresses.get(row["party"], []):
		if _address_key(existing) == _address_key(address):
			row.update(address_status="Existing", address_name=existing.name)
			break


def _state(company: str, party_type: str, *, locked: bool = False) -> dict:
	if party_type not in {"Customer", "Supplier"}:
		raise ValueError(_("Party Type must be Customer or Supplier."))
	settings = frappe.get_doc("BMD Export Settings", company)
	settings.check_permission("read")
	prefix, start, end, counter = PARTY_NUMBERING_DEFAULTS[party_type]
	values = frappe.db.get_value(
		"BMD Export Settings",
		company,
		[f"{prefix}_account_{suffix}" for suffix in ("start", "end", "counter")],
		as_dict=True,
		for_update=locked,
	)

	def value(suffix, default):
		return int(values.get(f"{prefix}_account_{suffix}") or default)

	return {
		"start": value("start", start),
		"end": value("end", end),
		"current_counter": value("counter", counter),
	}


def _visible_rows(doctype: str, *, locked: bool = False, **kwargs):
	if locked:
		return (
			frappe.get_list(doctype, run=False, limit_page_length=0, **kwargs).for_update().run(as_dict=True)
		)
	return frappe.get_list(doctype, limit_page_length=0, **kwargs)


def _plan(
	company: str,
	party_type: str,
	file_url: str | None,
	source: str,
	create_missing: bool,
	*,
	locked: bool = False,
) -> dict:
	if source not in SOURCES:
		raise ValueError(_("Unknown party import source."))
	state = _state(company, party_type, locked=locked)
	name_field = f"{party_type.lower()}_name"
	parties = _visible_rows(
		party_type, locked=locked, fields=["name", name_field, "disabled"], order_by="name asc"
	)
	by_id = {party.name: party for party in parties}
	by_name = defaultdict(list)
	for party in parties:
		by_name[str(party.get(name_field) or "").strip().casefold()].append(party)
	mappings = _visible_rows(
		"BMD Party Mapping",
		locked=locked,
		filters={"company": company},
		fields=["name", "party_type", "party", "bmd_person_account", "active", "valid_from", "valid_to"],
	)
	by_party = defaultdict(list)
	by_number = defaultdict(list)
	for mapping in mappings:
		by_party[(mapping.party_type, mapping.party)].append(mapping)
		by_number[int(_number(mapping.bmd_person_account))].append(mapping)
	if source == "BMD File":
		if not file_url:
			raise ValueError(_("Select a party import file first."))
		filename, content = _file(file_url)
		raw_rows = _read_rows(filename, content)
	else:
		raw_rows = [
			{
				"row": i,
				"party": party.name,
				"party_name": party.get(name_field),
				"account_number": "",
				"tax_id": "",
			}
			for i, party in enumerate(parties, start=1)
			if not party.disabled
		]
		if len(raw_rows) > MAX_IMPORT_ROWS:
			raise ValueError(_("A party import may contain at most 20,000 rows."))
	has_addresses = any(any((row.get("address") or {}).values()) for row in raw_rows)
	countries = _country_lookup() if has_addresses else {}
	company_country = frappe.get_cached_value("Company", company, "country") if has_addresses else ""
	addresses = _linked_addresses(party_type, locked=locked) if has_addresses else {}
	seen_numbers, seen_parties = set(), set()
	counter = state["current_counter"]
	rows = []
	for raw in raw_rows:
		row = {
			**raw,
			"account_number": str(raw.get("account_number") or ""),
			"status": "New",
			"error": "",
			"create_party": False,
			"address_status": "",
		}
		try:
			if raw["party"]:
				party = by_id.get(raw["party"])
				if not party:
					raise ValueError(_("The ERPNext party ID does not exist or is not accessible."))
			else:
				matches = by_name.get(str(raw["party_name"]).strip().casefold(), [])
				if len(matches) > 1:
					raise ValueError(
						_("Multiple ERPNext parties have this name; provide an erpnext_id column.")
					)
				party = matches[0] if matches else None
				if not party:
					if not create_missing:
						raise ValueError(
							_(
								"No matching ERPNext party was found. Supply erpnext_id or enable creation of missing parties."
							)
						)
					if not raw["party_name"]:
						raise ValueError(_("Party name is required to create a customer or supplier."))
					row["create_party"] = True
			if party:
				if party.disabled:
					raise ValueError(_("The ERPNext party is disabled."))
				row.update(party=party.name, party_name=party.get(name_field))
			party_key = (party_type, row["party"] or str(row["party_name"]).casefold())
			if party_key in seen_parties:
				raise ValueError(_("Duplicate customer or supplier in import file."))
			seen_parties.add(party_key)
			existing = by_party.get((party_type, row["party"]), []) if party else []
			if source == "ERPNext" and existing:
				row.update(
					status="Existing",
					account_number=", ".join(sorted({mapping.bmd_person_account for mapping in existing})),
				)
			else:
				if source == "ERPNext":
					counter += 1
					while counter in by_number or counter in seen_numbers:
						counter += 1
					if counter > state["end"]:
						raise ValueError(_("The selected person-account number range is exhausted."))
					number = str(counter)
				else:
					number = _number(raw["account_number"])
					if not state["start"] <= int(number) <= state["end"]:
						raise ValueError(
							_("Account number is outside the configured range for this party type.")
						)
				if int(number) in seen_numbers:
					raise ValueError(_("Duplicate person account number in import file."))
				seen_numbers.add(int(number))
				row["account_number"] = number
				if any(
					mapping.party_type != party_type or mapping.party != row["party"]
					for mapping in by_number.get(int(number), [])
				):
					raise ValueError(_("This person account number is already assigned to another party."))
				if existing:
					if any(int(_number(mapping.bmd_person_account)) != int(number) for mapping in existing):
						raise ValueError(
							_(
								"An existing party mapping uses a different account number and will not be overwritten."
							)
						)
					row["status"] = "Existing"
			_plan_address(row, countries, company_country, addresses)
		except (ValueError, frappe.ValidationError) as error:
			row.update(status="Invalid", error=str(error))
		rows.append(row)
	valid_numbers = [
		int(row["account_number"])
		for row in rows
		if row["status"] != "Invalid"
		and (source == "BMD File" or row["status"] == "New")
		and re.fullmatch(r"[0-9]+", row["account_number"])
		and state["start"] <= int(row["account_number"]) <= state["end"]
	]
	return {
		"company": company,
		"party_type": party_type,
		"source": source,
		"rows": rows,
		"total": len(rows),
		"new": sum(row["status"] == "New" for row in rows),
		"existing": sum(row["status"] == "Existing" for row in rows),
		"invalid": sum(row["status"] == "Invalid" for row in rows),
		"new_addresses": sum(row["status"] != "Invalid" and row["address_status"] == "New" for row in rows),
		"existing_addresses": sum(
			row["status"] != "Invalid" and row["address_status"] == "Existing" for row in rows
		),
		"start": str(state["start"]),
		"end": str(state["end"]),
		"current_counter": str(state["current_counter"]),
		"proposed_counter": str(max([state["current_counter"], *valid_numbers])),
	}


def preview_party_accounts(
	company: str,
	party_type: str,
	file_url: str | None = None,
	source: str = "BMD File",
	create_missing: int | str = 0,
) -> dict:
	return _plan(company, party_type, file_url, source, bool(cint(create_missing)))


def import_party_accounts(
	company: str,
	party_type: str,
	file_url: str | None = None,
	source: str = "BMD File",
	create_missing: int | str = 0,
	party_group: str | None = None,
	territory: str | None = None,
	skip_invalid: int | str = 0,
) -> dict:
	savepoint = f"bmd_party_import_{uuid4().hex}"
	frappe.db.savepoint(savepoint)
	try:
		frappe.db.get_value("BMD Export Settings", company, "name", for_update=True)
		plan = _plan(company, party_type, file_url, source, bool(cint(create_missing)), locked=True)
		if plan["invalid"] and not cint(skip_invalid):
			raise ValueError(_("Party import contains invalid rows; nothing was written."))
		if not plan["total"]:
			raise ValueError(_("No customers or suppliers are available for import."))
		valid_rows = [row for row in plan["rows"] if row["status"] != "Invalid"]
		if not valid_rows:
			raise ValueError(
				_("No valid rows are available for import. Correct the errors and preview again.")
			)
		skipped_rows = [
			{
				"row": row["row"],
				"party_name": row["party_name"],
				"account_number": row["account_number"],
				"error": row["error"],
			}
			for row in plan["rows"]
			if row["status"] == "Invalid"
		]
		if any(row["create_party"] for row in valid_rows) and not party_group:
			settings_type = "Selling Settings" if party_type == "Customer" else "Buying Settings"
			party_group = frappe.db.get_single_value(settings_type, f"{party_type.lower()}_group") or None
		created = parties_created = addresses_created = 0
		addresses = _linked_addresses(party_type, locked=True) if plan["new_addresses"] else {}
		for row in valid_rows:
			if row["create_party"]:
				prefix = party_type.lower()
				party = frappe.get_doc(
					{
						"doctype": party_type,
						f"{prefix}_name": row["party_name"],
						f"{prefix}_type": "Company",
						**({f"{prefix}_group": party_group} if party_group else {}),
						"tax_id": row["tax_id"],
						**({"territory": territory} if party_type == "Customer" and territory else {}),
					}
				).insert()
				row["party"] = party.name
				parties_created += 1
			if row["status"] == "New":
				mapping = frappe.get_doc(
					{
						"doctype": "BMD Party Mapping",
						"company": company,
						"party_type": party_type,
						"party": row["party"],
						"bmd_person_account": row["account_number"] if source == "BMD File" else "",
						"active": 1,
					}
				).insert()
				row["account_number"] = mapping.bmd_person_account
				created += 1
			if row["address_status"] == "New":
				frappe.get_doc(
					{
						"doctype": "Address",
						"address_title": row["party_name"],
						"address_type": "Billing",
						**row["address"],
						"is_primary_address": int(
							not any(a.is_primary_address for a in addresses.get(row["party"], []))
						),
						"links": [{"link_doctype": party_type, "link_name": row["party"]}],
					}
				).insert()
				addresses_created += 1
		update_counter(
			company,
			party_type,
			[
				row["account_number"]
				for row in valid_rows
				if (source == "BMD File" or row["status"] == "New")
				and re.fullmatch(r"[0-9]+", row["account_number"])
			],
		)
		state = _state(company, party_type, locked=True)
		return {
			"created": created,
			"parties_created": parties_created,
			"addresses_created": addresses_created,
			"addresses_existing": plan["existing_addresses"],
			"existing": plan["existing"],
			"total": plan["total"],
			"imported": len(valid_rows),
			"skipped": len(skipped_rows),
			"skipped_rows": skipped_rows,
			"counter": str(state["current_counter"]),
			"company": company,
			"party_type": party_type,
		}
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		frappe.clear_document_cache("BMD Export Settings", company)
		raise
