"""Exercise the central editable HTML in Jinja's sandbox using ERPNext snapshots."""

import json
import unittest
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.utils import cint, cstr, flt, fmt_money
from frappe.utils.number_format import NumberFormat
from jinja2.sandbox import SandboxedEnvironment
from lxml import html

SOURCE = Path(__file__).parents[1] / "templates" / "print_formats" / "kmu_tax_summary.html"


def render_summary(doc):
	# Use native numeric and money helpers; only database-backed locale/settings
	# lookups are fixed. Sandboxing matches Frappe's HTML rendering boundary.
	environment = SandboxedEnvironment(autoescape=False)  # nosemgrep: bandit.B701
	environment.globals.update(
		_=lambda value: value,
		json=json,
		frappe=SimpleNamespace(utils=SimpleNamespace(cint=cint, cstr=cstr, flt=flt, fmt_money=fmt_money)),
	)
	with (
		patch.object(frappe, "get_system_settings", return_value="Commercial Rounding"),
		patch("frappe.utils.data.get_number_format", return_value=NumberFormat.from_string("#.###,##")),
		patch.object(frappe.defaults, "get_global_default", return_value="1"),
	):
		return environment.from_string(SOURCE.read_text()).render(doc=doc)


def get_print_tax_rows(doc):
	before = deepcopy(doc)
	root = html.fromstring("<main>" + render_summary(doc) + "</main>")
	assert before == doc, "Printing must not mutate the source document"
	rows = []
	for idx, row in enumerate(root.xpath('//tr[contains(@class, "kmu-tax-row")]'), 1):
		rate = row.get("data-tax-rate")
		rows.append(
			{
				"idx": idx,
				"description": "".join(
					row.xpath('.//td[contains(@class, "kmu-tax-description")]//text()')
				).strip(),
				"rate": float(rate) if rate else None,
				"tax_amount_after_discount_amount": float(row.get("data-tax-amount")),
				"account_head": row.get("data-tax-account"),
				"formatted_amount": "".join(
					row.xpath('.//td[contains(@class, "kmu-tax-amount")]//text()')
				).strip(),
			}
		)
	return rows


def tax_row(name="VAT", account="3500 - TEST", description="Umsatzsteuer Österreich", amount=30, **values):
	return frappe._dict(
		{
			"name": name,
			"account_head": account,
			"description": description,
			"rate": 0,
			"charge_type": "On Net Total",
			"tax_amount": amount,
			"tax_amount_after_discount_amount": amount,
			**values,
		}
	)


def document(taxes=None, details=None, **values):
	return frappe._dict(
		{
			"doctype": "Sales Invoice",
			"currency": "EUR",
			"conversion_rate": 1,
			"taxes": taxes or [],
			"item_wise_tax_details": details or [],
			"items": [],
			"precision": lambda *args: 2,
			**values,
		}
	)


def detail(tax, rate, amount):
	return frappe._dict(tax_row=tax.name, rate=rate, amount=amount)


class TestPrintTaxSummary(unittest.TestCase):
	def test_mixed_effective_rates_sum_all_items_instead_of_the_account_placeholder(self):
		tax = tax_row(amount=50)
		doc = document([tax], [detail(tax, 20, 20), detail(tax, 10, 10), detail(tax, 20, 20)])
		rows = get_print_tax_rows(doc)
		self.assertEqual(
			[(row["description"], row["tax_amount_after_discount_amount"]) for row in rows],
			[("Umsatzsteuer Österreich (20%)", 40), ("Umsatzsteuer Österreich (10%)", 10)],
		)
		self.assertEqual([row["idx"] for row in rows], [1, 2])

	def test_oss_rates_and_regimes_are_preserved_even_when_rates_match(self):
		at = tax_row(amount=10)
		oss = tax_row("OSS", "3511 - TEST", "Umsatzsteuer Deutschland \u2013 OSS", 26)
		foreign = tax_row("OTHER", "3512 - TEST", "Umsatzsteuer anderes Land \u2013 OSS", 10)
		doc = document(
			[at, oss, foreign],
			[
				detail(at, 10, 10),
				detail(oss, 19, 19),
				detail(oss, 7, 7),
				detail(foreign, 10, 10),
			],
		)
		rows = get_print_tax_rows(doc)
		self.assertEqual(len(rows), 4)
		self.assertEqual([row["rate"] for row in rows], [10, 19, 7, 10])
		self.assertIn("Deutschland \u2013 OSS (19%)", rows[1]["description"])
		self.assertIn("anderes Land \u2013 OSS (10%)", rows[3]["description"])

	def test_duplicate_account_rows_are_combined_and_discounted_totals_are_authoritative(self):
		first = tax_row("FIRST", amount=27)
		second = tax_row("SECOND", amount=9)
		doc = document([first, second], [detail(first, 20, 18), detail(first, 10, 9), detail(second, 20, 9)])
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [27, 9])
		self.assertEqual(sum(row["tax_amount_after_discount_amount"] for row in rows), 36)

	def test_foreign_currency_details_are_converted_and_reconciled_to_each_saved_row(self):
		first, second = tax_row(amount=0.03), tax_row("SECOND", amount=0.05)
		doc = document(
			[first, second],
			[
				detail(first, 20, 0.009),
				detail(first, 10, 0.006),
				detail(second, 13, 0.025),
			],
			conversion_rate=0.5,
		)
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [0.02, 0.01, 0.05])
		self.assertEqual(
			sum(Decimal(str(row["tax_amount_after_discount_amount"])) for row in rows), Decimal("0.08")
		)

	def test_credit_note_preserves_negative_amounts_and_fractional_rates(self):
		tax = tax_row(amount=-14.9)
		doc = document([tax], [detail(tax, 4.9, -4.9), detail(tax, 10, -10)])
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [-4.9, -10])
		self.assertIn("(4,9%)", rows[0]["description"])

	def test_rounding_adjustment_on_last_exempt_detail_is_allocated_to_taxable_rates(self):
		for conversion_rate, amount, taxable, exempt in ((1, 20.01, 20, 0.01), (0.95, 20, 18.99, 0.01)):
			with self.subTest(conversion_rate=conversion_rate):
				tax = tax_row(amount=amount)
				rows = get_print_tax_rows(
					document(
						[tax],
						[detail(tax, 20, taxable), detail(tax, 0, exempt)],
						conversion_rate=conversion_rate,
					)
				)
				self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [amount, 0])
				self.assertEqual([row["rate"] for row in rows], [20, 0])

	def test_nonzero_tax_with_only_zero_rate_details_does_not_claim_a_zero_percent_tax(self):
		tax = tax_row(amount=0.01)
		rows = get_print_tax_rows(document([tax], [detail(tax, 0, 0.01)]))
		self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich")
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 0.01)

	def test_transient_details_work_for_unsaved_documents_and_persisted_snapshots_take_priority(self):
		tax = tax_row(amount=30)
		transient = [frappe._dict(tax=tax, rate=20, amount=20), frappe._dict(tax=tax, rate=10, amount=10)]
		doc = document([tax], _item_wise_tax_details=transient)
		self.assertEqual([row["rate"] for row in get_print_tax_rows(doc)], [20, 10])
		doc.item_wise_tax_details = [detail(tax, 13, 30)]
		self.assertEqual([row["rate"] for row in get_print_tax_rows(doc)], [13])

	def test_legacy_json_snapshots_use_transaction_currency_and_saved_item_mapping_supports_discounts(self):
		tax = tax_row(amount=27)
		tax.item_wise_tax_detail = json.dumps({"ITEM-A": [20, 20], "ITEM-B": [10, 10]})
		doc = document([tax], conversion_rate=2)
		self.assertEqual(
			[row["tax_amount_after_discount_amount"] for row in get_print_tax_rows(doc)], [18, 9]
		)
		tax.item_wise_tax_detail = ""
		doc.items = [
			frappe._dict(net_amount=100, item_tax_rate=json.dumps({tax.account_head: 20})),
			frappe._dict(net_amount=100, item_tax_rate=json.dumps({tax.account_head: 10})),
		]
		self.assertEqual(
			[row["tax_amount_after_discount_amount"] for row in get_print_tax_rows(doc)], [18, 9]
		)

	def test_unknown_placeholder_rate_and_real_actual_charges_do_not_claim_zero_percent(self):
		tax, shipping = tax_row(amount=30), tax_row("SHIPPING", "Shipping - TEST", "Versandkosten", 12)
		shipping.charge_type = "Actual"
		doc = document([tax, shipping])
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["description"] for row in rows], ["Umsatzsteuer Österreich", "Versandkosten"])
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [30, 12])

	def test_quantity_based_charges_keep_the_description_without_a_percentage_unit(self):
		tax = tax_row(description="Verpackung je Stück", amount=10, rate=5, charge_type="On Item Quantity")
		rows = get_print_tax_rows(document([tax], [detail(tax, 5, 10)]))
		self.assertEqual(rows[0]["description"], "Verpackung je Stück")
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 10)

	def test_malformed_snapshots_are_ignored_and_explicit_not_applicable_rates_are_respected(self):
		tax = tax_row(amount=10)
		tax.item_wise_tax_detail = "invalid json"
		doc = document([tax], [detail(tax, "NaN", "Infinity")])
		doc.items = [frappe._dict(net_amount=100, item_tax_rate=json.dumps({tax.account_head: "N/A"}))]
		self.assertEqual(get_print_tax_rows(doc)[0]["description"], "Umsatzsteuer Österreich")

	def test_explicit_reverse_charge_and_intra_community_categories_have_distinct_zero_rows(self):
		for category, text in (
			("EU Dienstleistung Verkauf", "Reverse Charge"),
			("RC Verkauf", "Reverse Charge"),
			("Reverse Charge Inland", "Reverse Charge"),
			("EU Waren Verkauf", "Steuerfreie innergemeinschaftliche Lieferung"),
		):
			with self.subTest(category=category):
				rows = get_print_tax_rows(document(tax_category=category))
				self.assertEqual(len(rows), 1)
				self.assertIn(text, rows[0]["description"])
				self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 0)
		self.assertEqual(
			get_print_tax_rows(
				document(tax_category="AT Verkauf", tax_id="DE123", shipping_country="Germany")
			),
			[],
		)

	def test_explicit_zero_item_rate_is_kept_beside_taxable_items(self):
		tax = tax_row(amount=20)
		rows = get_print_tax_rows(document([tax], [detail(tax, 20, 20), detail(tax, 0, 0)]))
		self.assertEqual(
			[row["description"] for row in rows],
			["Umsatzsteuer Österreich (20%)", "Umsatzsteuer Österreich (0%)"],
		)

	def test_existing_zero_tax_row_shows_zero_rate_and_explicit_reverse_charge_category(self):
		tax = tax_row(amount=0)
		rows = get_print_tax_rows(document([tax], tax_category="EU Dienstleistung Verkauf"))
		self.assertEqual(
			rows[0]["description"], "Reverse Charge: Steuerschuldnerschaft des Leistungsempfängers (0%)"
		)
		rows = get_print_tax_rows(document([tax], tax_category="AT Verkauf"))
		self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich (0%)")

	def test_actual_shipping_does_not_suppress_explicit_reverse_charge_or_exemption_notice(self):
		shipping = tax_row("SHIPPING", "Shipping - TEST", "Versandkosten", 12, charge_type="Actual")
		for category, text in (
			("EU Dienstleistung Verkauf", "Reverse Charge"),
			("EU Waren Verkauf", "Steuerfreie innergemeinschaftliche Lieferung"),
		):
			with self.subTest(category=category):
				doc = document([shipping], tax_category=category)
				original = deepcopy(doc)
				rows = get_print_tax_rows(doc)
				self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [12, 0])
				self.assertEqual(rows[0]["description"], "Versandkosten")
				self.assertIn(text, rows[1]["description"])
				self.assertEqual(doc, original)

	def test_purchase_reverse_charge_keeps_both_signed_components_and_omits_valuation(self):
		add = tax_row("INPUT", "2502 - TEST", "Vorsteuer Reverse Charge", 20)
		deduct = tax_row("OUTPUT", "3502 - TEST", "Umsatzsteuer Reverse Charge", 20)
		deduct.add_deduct_tax = "Deduct"
		valuation = tax_row("VALUE", amount=5)
		valuation.category = "Valuation"
		doc = document([add, deduct, valuation], [detail(add, 20, 20), detail(deduct, 20, -20)])
		doc.doctype = "Purchase Order"
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [20, -20])
		self.assertEqual(sum(row["tax_amount_after_discount_amount"] for row in rows), 0)

	def test_quotation_alternatives_do_not_contribute_to_legacy_rate_fallback(self):
		tax = tax_row(amount=20)
		doc = document([tax])
		doc.doctype = "Quotation"
		doc.items = [
			frappe._dict(net_amount=100, item_tax_rate={tax.account_head: 20}),
			frappe._dict(net_amount=100, item_tax_rate={tax.account_head: 10}, is_alternative=1),
		]
		self.assertEqual([row["rate"] for row in get_print_tax_rows(doc)], [20])

	def test_saved_zero_after_discount_is_authoritative_over_nonzero_original_amount(self):
		tax = tax_row(amount=30, tax_amount_after_discount_amount=0)
		rows = get_print_tax_rows(document([tax], [detail(tax, 20, 0), detail(tax, 10, 0)]))
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [0, 0])
		tax.item_wise_tax_detail = {"A": [20, 20], "B": [10, 10]}
		rows = get_print_tax_rows(document([tax]))
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [0, 0])

	def test_zero_net_tax_preserves_different_positive_and_negative_rate_groups(self):
		tax = tax_row(amount=0)
		rows = get_print_tax_rows(document([tax], [detail(tax, 20, 10), detail(tax, 10, -10)]))
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [10, -10])

	def test_zero_net_tax_does_not_scale_away_opposing_float_amounts(self):
		tax = tax_row(amount=0)
		rows = get_print_tax_rows(
			document(
				[tax],
				[detail(tax, 20, 0.1), detail(tax, 10, 0.2), detail(tax, 13, -0.3)],
			)
		)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [0.1, 0.2, -0.3])

	def test_foreign_currency_opposing_amounts_are_not_rescaled_by_their_tiny_net_sum(self):
		tax = tax_row(amount=0.01)
		rows = get_print_tax_rows(
			document(
				[tax],
				[detail(tax, 20, 100), detail(tax, 10, -99.99)],
				conversion_rate=1.5,
			)
		)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [66.67, -66.66])

	def test_fine_exchange_rates_reconcile_without_exceeding_the_jinja_range_limit(self):
		for sign in (1, -1):
			with self.subTest(sign=sign):
				tax = tax_row(amount=47900 * sign)
				rows = get_print_tax_rows(
					document(
						[tax],
						[
							detail(tax, rate, base * sign)
							for rate, base in ((20, 0.02), (13, 0.01), (10, 0.01), (4.9, 0.01), (0, 0))
						],
						conversion_rate=0.000001,
					)
				)
				self.assertEqual(
					sum(Decimal(str(row["tax_amount_after_discount_amount"])) for row in rows),
					Decimal(47900 * sign),
				)
				self.assertEqual(rows[-1]["rate"], 0)
				self.assertEqual(rows[-1]["tax_amount_after_discount_amount"], 0)

	def test_fine_exchange_rate_information_loss_never_invents_an_opposite_sign_tax_group(self):
		for sign in (1, -1):
			with self.subTest(sign=sign):
				tax = tax_row(amount=47900 * sign)
				rows = get_print_tax_rows(
					document(
						[tax],
						[
							detail(tax, rate, base * sign)
							for rate, base in ((0, 0), (4.9, 0), (10, 0.01), (13, 0.02), (20, 0.02))
						],
						conversion_rate=0.000001,
					)
				)
				self.assertEqual(len(rows), 1)
				self.assertIsNone(rows[0]["rate"])
				self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich")
				self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 47900 * sign)

	def test_zero_and_three_decimal_precision_use_native_rounding_and_exact_formatter_precision(self):
		for precision, amount, first, second, expected in (
			(0, 3, 1.5, 1.5, [1, 2]),
			(3, 0.003, 0.0015, 0.0015, [0.001, 0.002]),
		):
			with self.subTest(precision=precision):
				tax = tax_row(amount=amount, precision=lambda *args, p=precision: p)
				doc = document([tax], [detail(tax, 20, first), detail(tax, 10, second)])
				rows = get_print_tax_rows(doc)
				self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], expected)
				self.assertEqual(
					[row["formatted_amount"] for row in rows],
					[format(value, f".{precision}f").replace(".", ",") for value in expected],
				)

	def test_tax_row_precision_overrides_parent_precision(self):
		tax = tax_row(amount=1.234, precision=lambda *args: 3)
		rows = get_print_tax_rows(document([tax], [detail(tax, 20, 1.234)]))
		self.assertEqual(rows[0]["formatted_amount"], "1,234")
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 1.234)

	def test_cash_rounding_does_not_change_vat_breakdown(self):
		tax = tax_row(amount=20.01)
		rows = get_print_tax_rows(
			document(
				[tax],
				[detail(tax, 20, 20.01)],
				grand_total=120.01,
				rounded_total=120,
				rounding_adjustment=-0.01,
			)
		)
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 20.01)

	def test_inclusive_tax_details_are_shown_without_recalculating_gross_item_prices(self):
		tax = tax_row(amount=30, included_in_print_rate=1)
		rows = get_print_tax_rows(
			document(
				[tax],
				[detail(tax, 20, 20), detail(tax, 10, 10)],
				items=[frappe._dict(amount=230, net_amount=200)],
			)
		)
		self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [20, 10])

	def test_percentage_on_previous_rows_uses_saved_breakdown_and_discounted_row_total(self):
		for charge_type in ("On Previous Row Amount", "On Previous Row Total"):
			with self.subTest(charge_type=charge_type):
				tax = tax_row(amount=9, charge_type=charge_type, rate=20)
				rows = get_print_tax_rows(
					document(
						[tax],
						[detail(tax, 20, 10.8), detail(tax, 10, 7.2)],
						conversion_rate=2,
					)
				)
				self.assertEqual([row["tax_amount_after_discount_amount"] for row in rows], [5.4, 3.6])

	def test_actual_and_quantity_charges_use_signed_discounted_amount_without_percentage(self):
		for charge_type in ("Actual", "On Item Quantity"):
			with self.subTest(charge_type=charge_type):
				tax = tax_row(
					amount=12,
					tax_amount_after_discount_amount=10.8,
					description="Gutschrift Fracht",
					charge_type=charge_type,
					add_deduct_tax="Deduct",
					rate=5,
				)
				rows = get_print_tax_rows(document([tax], [detail(tax, 5, -12)], doctype="Purchase Order"))
				self.assertEqual(rows[0]["description"], "Gutschrift Fracht")
				self.assertEqual(rows[0]["tax_amount_after_discount_amount"], -10.8)

	def test_absolute_value_matches_native_display_setting_and_keeps_signed_reconciliation(self):
		tax = tax_row(amount=-20)
		for absolute_value, expected in ((0, "-20,00"), (1, "20,00")):
			with self.subTest(absolute_value=absolute_value):
				rows = get_print_tax_rows(
					document([tax], [detail(tax, 20, -20)], absolute_value=absolute_value)
				)
				self.assertEqual(rows[0]["formatted_amount"], expected)
				self.assertEqual(rows[0]["tax_amount_after_discount_amount"], -20)

	def test_historical_header_rate_is_not_presented_as_effective_item_rate(self):
		tax = tax_row(amount=47.9, rate=20, description="Umsatzsteuer Österreich (20%)")
		rows = get_print_tax_rows(document([tax]))
		self.assertIsNone(rows[0]["rate"])
		self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich")

	def test_saved_eu_account_labels_generate_notices_without_querying_current_master_data(self):
		for description, text in (
			("Steuerfreie innergemeinschaftliche Lieferung", "Steuerfreie innergemeinschaftliche Lieferung"),
			("Nicht steuerbare EU-Dienstleistungen", "Reverse Charge"),
		):
			with self.subTest(description=description):
				tax = tax_row(account="CUSTOM - TEST", description=description, amount=0)
				rows = get_print_tax_rows(document([tax], [detail(tax, 0, 0)]))
				self.assertIn(text, rows[0]["description"])

	def test_saved_descriptions_are_escaped_and_existing_percentage_suffix_is_replaced(self):
		tax = tax_row(description='<script>alert("tax")</script> (20%)', amount=10)
		doc = document([tax], [detail(tax, 10, 10)])
		rendered = render_summary(doc)
		self.assertNotIn("<script>", rendered)
		self.assertIn("&lt;script&gt;", rendered)
		self.assertEqual(get_print_tax_rows(doc)[0]["description"], '<script>alert("tax")</script> (10%)')

	def test_missing_document_precision_and_empty_taxes_render_safely(self):
		doc = document()
		del doc["precision"]
		self.assertEqual(get_print_tax_rows(doc), [])

	def test_transient_tax_object_identity_distinguishes_unsaved_rows_with_no_names(self):
		first = tax_row(name=None, amount=20, account="AT")
		second = tax_row(name=None, amount=7, account="DE")
		doc = document(
			[first, second],
			_item_wise_tax_details=[
				frappe._dict(tax=first, rate=20, amount=20),
				frappe._dict(tax=second, rate=7, amount=7),
			],
		)
		rows = get_print_tax_rows(doc)
		self.assertEqual([row["rate"] for row in rows], [20, 7])

	def test_brackets_quotes_and_numeric_pairs_inside_legacy_item_codes_are_not_tax_details(self):
		for code in ("A[13,10]", "A:[13,10]", 'A"Q:[13,10]', "A\\[13,10]", "A, B: [13,10]"):
			with self.subTest(code=code):
				tax = tax_row(amount=20, item_wise_tax_detail=json.dumps({code: [20, 20]}))
				rows = get_print_tax_rows(document([tax]))
				self.assertEqual(
					[(row["rate"], row["tax_amount_after_discount_amount"]) for row in rows], [(20, 20)]
				)

	def test_legacy_item_rate_mapping_handles_commas_quotes_and_unicode_in_account_names(self):
		for ensure_ascii in (False, True):
			with self.subTest(ensure_ascii=ensure_ascii):
				tax = tax_row(account='3500 - USt, Österreich "Waren" - TEST', amount=10, rate=20)
				items = [
					frappe._dict(
						net_amount=100,
						item_tax_rate=json.dumps(
							{tax.account_head: 10},
							ensure_ascii=ensure_ascii,
						),
					)
				]
				rows = get_print_tax_rows(document([tax], items=items))
				self.assertEqual(
					[(row["rate"], row["tax_amount_after_discount_amount"]) for row in rows], [(10, 10)]
				)

	def test_ambiguous_legacy_item_mapping_omits_guessed_header_percentage(self):
		for mapping in ("not json", '{"invalid":', '{"unrelated": 0}'):
			with self.subTest(mapping=mapping):
				tax = tax_row(amount=10, rate=20)
				rows = get_print_tax_rows(
					document([tax], items=[frappe._dict(net_amount=100, item_tax_rate=mapping)])
				)
				self.assertIsNone(rows[0]["rate"])
				self.assertEqual(rows[0]["description"], "Umsatzsteuer Österreich")

	def test_merged_account_rate_groups_keep_highest_source_precision(self):
		first = tax_row(name="ONE", amount=1.23, precision=lambda *args: 2)
		second = tax_row(name="TWO", amount=0.004, precision=lambda *args: 3)
		rows = get_print_tax_rows(
			document(
				[first, second],
				[detail(first, 20, 1.23), detail(second, 20, 0.004)],
			)
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["tax_amount_after_discount_amount"], 1.234)
		self.assertEqual(rows[0]["formatted_amount"], "1,234")
