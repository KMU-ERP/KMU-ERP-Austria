from __future__ import annotations

import csv
import io
import unittest
from dataclasses import replace
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kmu_erp_austria.bmd_export.services.constants import DEFAULT_COLUMNS
from kmu_erp_austria.bmd_export.services.csv_renderer import render_csv
from kmu_erp_austria.bmd_export.services.models import NormalizedInvoice, NormalizedItem, NormalizedTax
from kmu_erp_austria.bmd_export.services.transform import (
	TransformError,
	build_booking_lines,
	serialize_booking_lines,
)


class Resolver:
	def __init__(self, mapping):
		self.mapping = mapping

	def party(self, party_type, party):
		return "200000" if party_type == "Customer" else "300000"

	def account(self, account, **kwargs):
		return "4000" if "Sales" in account else "5000"

	def dimensions(self, cost_center, project, accounting_dimensions=()):
		return {"kost": "10"} if cost_center else {}

	def tax(self, **kwargs):
		return self.mapping


def settings(**values):
	defaults = {
		"purchase_belegnr_source": "ERPNext Name",
		"include_booking_date": 0,
		"default_branch": "",
		"default_cost_center": "",
		"use_kore_allocation_rows": 0,
		"include_exchange_rate": 0,
	}
	return SimpleNamespace(**{**defaults, **values})


def invoice(doctype="Sales Invoice", is_return=False, grand="120", currency="EUR"):
	tax = NormalizedTax(
		tax_row="TAX-1",
		account="VAT - C",
		rate=Decimal("20"),
		amount=Decimal("20"),
		taxable_amount=Decimal("100"),
	)
	item = NormalizedItem(
		row_name="ITEM-1",
		item_code="ITEM",
		item_group="Services",
		account="Sales - C" if doctype == "Sales Invoice" else "Expense - C",
		net_amount=Decimal("100"),
		base_net_amount=Decimal("100"),
		cost_center="Main - C",
		project=None,
		description="Rechnung",
		taxes=(tax,),
	)
	return NormalizedInvoice(
		doctype=doctype,
		name="INV-1",
		company="Company",
		posting_date=date(2026, 1, 1),
		belegdatum=date(2026, 1, 1),
		party_type="Customer" if doctype == "Sales Invoice" else "Supplier",
		party="PARTY-1",
		party_name="Musterkunde",
		control_account="Receivable - C" if doctype == "Sales Invoice" else "Payable - C",
		country="Austria",
		tax_category=None,
		currency=currency,
		company_currency="EUR",
		conversion_rate=Decimal("1"),
		base_net_total=Decimal("100"),
		base_grand_total=Decimal(grand),
		grand_total=Decimal(grand),
		is_return=is_return,
		return_against=None,
		return_against_posting_date=None,
		bill_no="SUP-1" if doctype == "Purchase Invoice" else None,
		modified="2026-01-01 00:00:00",
		remarks="Rechnung",
		items=(item,),
	)


class TestBMDTransform(unittest.TestCase):
	def mapping(self, sign_rule="Standard Output Tax", included=1, **values):
		defaults = dict(
			amount_source="ERP Item Tax Detail",
			sign_rule=sign_rule,
			export_tax=1,
			tax_included_in_gross=included,
			default_branch="",
			bmd_tax_code="1",
			oss_target_country="",
			oss_schema="",
			oss_uid="",
		)
		return SimpleNamespace(**{**defaults, **values})

	def test_third_country_zero_mapping_must_distinguish_account_and_territory(self):
		original = invoice(grand="100")
		item = original.items[0]
		tax = replace(item.taxes[0], account="3522 - C", rate=Decimal(0), amount=Decimal(0))
		doc = replace(original, country="Spain", third_country=True, items=(replace(item, taxes=(tax,)),))
		mapping = self.mapping(
			"Zero",
			included=0,
			erp_tax_account="",
			country="",
			country_group="Third Country",
			bmd_tax_code="5",
		)
		resolver = Resolver(mapping)
		resolver.tax = Mock(return_value=mapping)
		with self.assertRaisesRegex(TransformError, "third-country tax mapping"):
			build_booking_lines(doc, settings(), resolver)
		mapping.erp_tax_account = tax.account
		line = build_booking_lines(doc, settings(), resolver)[0]
		self.assertEqual(resolver.tax.call_args.kwargs["country_group"], "Third Country")
		self.assertEqual((line.values["steuercode"], line.gross_amount, line.tax_amount), ("5", 100, 0))

	def test_third_country_reverse_charge_exports_one_output_component_only(self):
		original = invoice("Purchase Invoice", grand="100")
		item = original.items[0]
		debit = replace(item.taxes[0], account="2502 - C", add_deduct_tax="Add")
		credit = replace(item.taxes[0], account="3502 - C", amount=Decimal("-20"), add_deduct_tax="Deduct")
		doc = replace(
			original, country="Switzerland", third_country=True, items=(replace(item, taxes=(debit, credit)),)
		)
		pair = {
			debit.account: self.mapping(
				"Standard Input Tax",
				included=0,
				erp_tax_account=debit.account,
				country="Switzerland",
				input_tax_deductible=1,
				export_tax=0,
			),
			credit.account: self.mapping(
				"Output-side Tax",
				included=0,
				erp_tax_account=credit.account,
				country="Switzerland",
				input_tax_deductible=1,
				bmd_tax_code="19",
			),
		}
		resolver = Resolver(None)
		resolver.tax = Mock(side_effect=lambda **criteria: pair[criteria["erp_tax_account"]])
		line = build_booking_lines(doc, settings(), resolver)[0]
		self.assertEqual((line.values["steuercode"], line.gross_amount, line.tax_amount), ("19", -100, -20))
		for account, field, value in (
			(credit.account, "tax_included_in_gross", 1),
			(credit.account, "amount_source", "Net Amount x Rate"),
			(debit.account, "input_tax_deductible", 0),
			(debit.account, "export_tax", 1),
		):
			with (
				self.subTest(field=field),
				patch.object(pair[account], field, value),
				self.assertRaisesRegex(TransformError, "full input VAT"),
			):
				build_booking_lines(doc, settings(), resolver)

	def test_official_ar_and_gu_signs(self):
		for is_return, amount, tax, symbol in (
			(False, Decimal("120.00"), Decimal("-20.00"), "AR"),
			(True, Decimal("-120.00"), Decimal("20.00"), "GU"),
		):
			line = build_booking_lines(invoice(is_return=is_return), settings(), Resolver(self.mapping()))[0]
			self.assertEqual(line.values["betrag"], amount)
			self.assertEqual(line.values["steuer"], tax)
			self.assertEqual(line.values["buchsymbol"], symbol)
			self.assertEqual(line.values["buchcode"], 1)

	def test_official_er_standard_and_output_side_tax(self):
		standard = self.mapping("Standard Input Tax", included=1)
		line = build_booking_lines(invoice("Purchase Invoice"), settings(), Resolver(standard))[0]
		self.assertEqual(line.values["betrag"], Decimal("-120.00"))
		self.assertEqual(line.values["steuer"], Decimal("20.00"))

		output_side = self.mapping("Output-side Tax", included=0)
		line = build_booking_lines(
			invoice("Purchase Invoice", grand="100"), settings(), Resolver(output_side)
		)[0]
		self.assertEqual(line.values["betrag"], Decimal("-100.00"))
		self.assertEqual(line.values["steuer"], Decimal("-20.00"))

		credit = build_booking_lines(
			invoice("Purchase Invoice", is_return=True, grand="100"),
			settings(),
			Resolver(output_side),
		)[0]
		self.assertEqual(credit.values["betrag"], Decimal("100.00"))
		self.assertEqual(credit.values["steuer"], Decimal("20.00"))

	def test_sales_and_purchase_csv_keep_small_tax_amounts_numeric_and_dates_in_date_columns(self):
		profile = SimpleNamespace(
			columns=[SimpleNamespace(field_name=name) for name in DEFAULT_COLUMNS],
			delimiter=";",
			line_ending="CRLF",
			date_format="%d.%m.%Y",
			decimal_separator=",",
			encoding="utf-8-sig",
		)
		for doctype, is_return, amount_prefix, tax_prefix, sign_rule, tax_code in (
			("Purchase Invoice", False, "-", "", "Standard Input Tax", "2"),
			("Purchase Invoice", True, "", "-", "Standard Input Tax", "2"),
			("Sales Invoice", False, "", "-", "Standard Output Tax", "1"),
			("Sales Invoice", True, "-", "", "Standard Output Tax", "1"),
		):
			for net, tax, gross in (("19.90", "3.98", "23.88"), ("59.80", "11.96", "71.76")):
				with self.subTest(doctype=doctype, tax=tax, is_return=is_return):
					original = invoice(doctype, is_return=is_return)
					item = replace(
						original.items[0],
						net_amount=Decimal(net),
						base_net_amount=Decimal(net),
						taxes=(
							replace(
								original.items[0].taxes[0], amount=Decimal(tax), taxable_amount=Decimal(net)
							),
						),
					)
					normalized = replace(
						original,
						items=(item,),
						base_net_total=Decimal(net),
						base_grand_total=Decimal(gross),
						grand_total=Decimal(gross),
						posting_date=date(2026, 10, 5),
						belegdatum=date(2026, 9, 29),
					)
					lines = build_booking_lines(
						normalized,
						settings(include_booking_date=1),
						Resolver(self.mapping(sign_rule, bmd_tax_code=tax_code)),
					)
					content = render_csv(serialize_booking_lines(lines, ["ER.pdf"]), profile)
					row = next(csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
					self.assertEqual(row["steuer"], tax_prefix + tax.replace(".", ","))
					self.assertEqual(row["betrag"], amount_prefix + gross.replace(".", ","))
					self.assertEqual(row["buchdatum"], "05.10.2026")
					self.assertEqual(row["belegdatum"], "29.09.2026")
					self.assertEqual(row["steuercode"], tax_code)
					self.assertEqual(row["dokument"], "ER.pdf")
					self.assertNotIn(None, row)

	def test_foreign_sales_and_purchases_render_exchange_tax_and_kore_with_decimal_comma(self):
		profile = SimpleNamespace(
			columns=[SimpleNamespace(field_name=name) for name in DEFAULT_COLUMNS],
			delimiter=";",
			line_ending="CRLF",
			date_format="%d.%m.%Y",
			decimal_separator=",",
			encoding="utf-8-sig",
			money_precision=2,
			tax_rate_precision=3,
			exchange_rate_precision=8,
			quantity_precision=6,
		)
		for doctype, is_return, amount_prefix, tax_prefix, sign_rule, tax_code, bookcode, symbol in (
			("Purchase Invoice", False, "-", "", "Standard Input Tax", "2", "2", "ER"),
			("Purchase Invoice", True, "", "-", "Standard Input Tax", "2", "2", "EG"),
			("Sales Invoice", False, "", "-", "Standard Output Tax", "1", "1", "AR"),
			("Sales Invoice", True, "-", "", "Standard Output Tax", "1", "1", "GU"),
		):
			with self.subTest(doctype=doctype, is_return=is_return):
				original = invoice(doctype, is_return=is_return, currency="CHF")
				item = replace(
					original.items[0],
					base_net_amount=Decimal("123.4567891"),
					taxes=(replace(original.items[0].taxes[0], amount=Decimal("24.69135782")),),
				)
				normalized = replace(
					original,
					items=(item,),
					conversion_rate=Decimal("1.234567891"),
					base_net_total=Decimal("123.4567891"),
					base_grand_total=Decimal("148.14814692"),
				)
				resolver = Resolver(self.mapping(sign_rule, bmd_tax_code=tax_code))
				resolver.dimensions = Mock(return_value={"kost": "0010"})
				lines = build_booking_lines(
					normalized,
					settings(include_exchange_rate=1, include_booking_date=1, use_kore_allocation_rows=1),
					resolver,
				)
				rows = serialize_booking_lines(lines, ["one.pdf", "two.pdf"])
				content = render_csv(rows, profile)
				parsed = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
				self.assertEqual([row["satzart"] for row in parsed], ["0", "5", "5", "1"])
				booking, first_document, second_document, kore = parsed
				self.assertEqual(booking["betrag"], amount_prefix + "148,15")
				self.assertEqual(booking["steuer"], tax_prefix + "24,69")
				self.assertEqual(booking["fwbetrag"], amount_prefix + "120,00")
				self.assertEqual(booking["fwsteuer"], tax_prefix + "20,00")
				self.assertEqual(booking["prozent"], "20,000")
				self.assertEqual(booking["fwkurs"], "1,23456789")
				self.assertEqual(booking["buchcode"], bookcode)
				self.assertEqual(booking["buchsymbol"], symbol)
				self.assertEqual(booking["steuercode"], tax_code)
				self.assertEqual(booking["waehrung"], "CHF")
				self.assertEqual(kore["kobetrag"], amount_prefix + "123,46")
				self.assertEqual(kore["kost"], "0010")
				self.assertEqual(first_document["dokument"], "one.pdf")
				self.assertEqual(second_document["dokument"], "two.pdf")
				for row in parsed:
					self.assertNotIn(None, row)
					self.assertEqual(row["komenge"], "")
					for column in (
						"betrag",
						"steuer",
						"fwbetrag",
						"fwsteuer",
						"prozent",
						"fwkurs",
						"kobetrag",
					):
						if row[column]:
							self.assertNotIn(".", row[column])
				for row in parsed[1:]:
					self.assertEqual(row["belegdatum"], "")
					self.assertEqual(row["buchdatum"], "")

	def test_stock_purchase_uses_confirmed_account_with_unchanged_tax_and_return_signs(self):
		for is_return, gross, tax in ((False, "-120.00", "20.00"), (True, "120.00", "-20.00")):
			with self.subTest(is_return=is_return):
				original = invoice("Purchase Invoice", is_return=is_return)
				stock = replace(
					original.items[0],
					account="3310 - C",
					bmd_source_account="5000 - C",
					bmd_source_account_origin="Item Default",
				)
				resolver = Resolver(self.mapping("Standard Input Tax", bmd_tax_code="2"))
				resolver.account = Mock(side_effect=lambda account, **kwargs: {"5000 - C": "5000"}[account])
				line = build_booking_lines(replace(original, items=(stock,)), settings(), resolver)[0]
				self.assertEqual(line.values["gkonto"], "5000")
				self.assertEqual(line.values["prozent"], Decimal("20"))
				self.assertEqual(line.values["steuercode"], "2")
				self.assertEqual(line.values["betrag"], Decimal(gross))
				self.assertEqual(line.values["steuer"], Decimal(tax))
				self.assertEqual(stock.account, "3310 - C")

	def test_mixed_stock_and_service_invoice_uses_distinct_confirmed_sources(self):
		original = invoice("Purchase Invoice")
		stock = replace(
			original.items[0],
			account="3310 - C",
			bmd_source_account="5000 - C",
			bmd_source_account_origin="Item Default",
			net_amount=Decimal("60"),
			base_net_amount=Decimal("60"),
			taxes=(replace(original.items[0].taxes[0], amount=Decimal("12")),),
		)
		service = replace(
			original.items[0],
			row_name="SERVICE",
			account="External services - C",
			net_amount=Decimal("40"),
			base_net_amount=Decimal("40"),
			taxes=(replace(original.items[0].taxes[0], amount=Decimal("8")),),
		)
		resolver = Resolver(self.mapping("Standard Input Tax", bmd_tax_code="2"))
		resolver.account = Mock(
			side_effect=lambda account, **kwargs: {"5000 - C": "5000", "External services - C": "5700"}[
				account
			]
		)
		lines = build_booking_lines(replace(original, items=(stock, service)), settings(), resolver)
		self.assertEqual(
			{line.values["gkonto"]: line.values["betrag"] for line in lines},
			{
				"5000": Decimal("-72.00"),
				"5700": Decimal("-48.00"),
			},
		)
		self.assertEqual(sum(line.values["steuer"] for line in lines), Decimal("20.00"))

	def test_stock_setup_error_blocks_direct_transform_before_account_mapping(self):
		original = invoice("Purchase Invoice")
		stock = replace(
			original.items[0],
			account="3310 - C",
			bmd_source_account_origin="Item Default",
			bmd_source_account_error="Set and save the company expense account.",
			bmd_source_account_error_code="STOCK_ITEM_ACCOUNT_REQUIRED",
		)
		resolver = Resolver(self.mapping("Standard Input Tax"))
		resolver.account = Mock(return_value="3310")
		with self.assertRaises(TransformError) as raised:
			build_booking_lines(replace(original, items=(stock,)), settings(), resolver)
		self.assertEqual(raised.exception.code, "STOCK_ITEM_ACCOUNT_REQUIRED")
		self.assertEqual(raised.exception.context["invoice_account"], "3310 - C")
		resolver.account.assert_not_called()

	def test_kore_and_document_order(self):
		lines = build_booking_lines(invoice(), settings(use_kore_allocation_rows=1), Resolver(self.mapping()))
		rows = serialize_booking_lines(lines, ["one.pdf", "two.pdf"])
		self.assertEqual([row["satzart"] for row in rows], [0, 5, 5, 1])
		self.assertEqual(rows[-1]["kobetrag"], Decimal("100.00"))

	def test_oss_correction_uses_original_invoice_period(self):
		original = invoice(is_return=True)
		original = replace(original, return_against="INV-OLD", return_against_posting_date=date(2026, 4, 1))
		mapping = self.mapping(oss_target_country="DE", oss_schema="1", default_branch="1")
		line = build_booking_lines(original, settings(), Resolver(mapping))[0]
		self.assertEqual(line.values["uva-korrperiode"], "202604")
		self.assertEqual(line.values["oss-zielland"], "DE")

	def test_foreign_currency_variant_one_omits_exchange_rate(self):
		foreign = invoice(currency="CHF")
		foreign_item = replace(foreign.items[0], net_amount=Decimal("98.17"))
		foreign = replace(
			foreign,
			conversion_rate=Decimal("1.01868"),
			grand_total=Decimal("117.80"),
			items=(foreign_item,),
		)
		line = build_booking_lines(foreign, settings(), Resolver(self.mapping()))[0]
		self.assertEqual(line.values["waehrung"], "CHF")
		self.assertEqual(line.values["fwbetrag"], Decimal("117.80"))
		self.assertNotIn("fwkurs", line.values)


if __name__ == "__main__":
	unittest.main()
