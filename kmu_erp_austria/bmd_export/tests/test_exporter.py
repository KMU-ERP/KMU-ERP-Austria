from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch

from kmu_erp_austria.bmd_export.services import exporter
from kmu_erp_austria.bmd_export.tests.test_transform import invoice, settings


class TestBMDExportAccountPreview(unittest.TestCase):
	def export(self, normalized, bmd_account):
		resolver = Mock()
		resolver.used = set()
		resolver.party.return_value = "300000"
		resolver.dimensions.return_value = {}
		resolver.tax.return_value = SimpleNamespace(
			amount_source="ERP Item Tax Detail",
			sign_rule="Standard Input Tax",
			export_tax=1,
			tax_included_in_gross=1,
			default_branch="",
			bmd_tax_code="2",
			oss_target_country="",
			oss_schema="",
			oss_uid="",
		)

		def mapped_account(account, **criteria):
			self.assertEqual(account, normalized.items[0].mapping_account)
			resolver.used.update({"CONFIRMED-ACCOUNT-MAPPING", f"BMD-{bmd_account}"})
			return bmd_account

		resolver.account.side_effect = mapped_account
		with (
			patch.object(exporter, "load_invoice", return_value=normalized),
			patch.object(exporter, "collect_mapping_errors", return_value=[]),
			patch.object(exporter, "MappingResolver", return_value=resolver),
			patch.object(exporter, "reconcile_gl") as ledger,
			patch.object(exporter, "collect_attachments", return_value=[]),
			patch.object(exporter, "mapping_snapshot", return_value=[]) as mapping_snapshot,
			patch.object(exporter, "settings_snapshot", return_value={}),
		):
			result = exporter.export_invoice(
				normalized.doctype,
				normalized.name,
				settings(company=normalized.company),
				SimpleNamespace(encoding="utf-8-sig", delimiter=";"),
				{"buchungen.csv"},
			)
			ledger.assert_called_once_with(normalized)
			mapping_snapshot.assert_called_once_with(resolver.used)
		return result

	def test_stock_preview_distinguishes_posted_default_and_mapped_bmd_account(self):
		original = invoice("Purchase Invoice")
		stock = replace(
			original.items[0],
			account="3310 - Stock Received But Not Billed - C",
			bmd_source_account="5000 - Purchases - C",
			bmd_source_account_origin="Item Default",
		)
		normalized = replace(original, items=(stock,))

		for bmd_account in ("5000", "5010"):
			with self.subTest(bmd_account=bmd_account):
				result = self.export(normalized, bmd_account)
				self.assertEqual(
					result.account_preview,
					[
						{
							"voucher_type": normalized.doctype,
							"voucher_name": normalized.name,
							"item_row": stock.row_name,
							"item_code": stock.item_code,
							"erpnext_account": stock.account,
							"bmd_source_account": "5000 - Purchases - C",
							"bmd_account": bmd_account,
							"source_reason": "Item Default",
						}
					],
				)
				self.assertEqual(result.rows[0]["gkonto"], bmd_account)
				self.assertEqual(result.rows[0]["steuercode"], "2")
				self.assertEqual(result.rows[0]["prozent"], Decimal("20"))
				self.assertEqual(result.gross_total, Decimal("-120.00"))
				self.assertEqual(result.tax_total, Decimal("20.00"))
				self.assertEqual(
					result.used_mappings,
					{
						"CONFIRMED-ACCOUNT-MAPPING",
						f"BMD-{bmd_account}",
					},
				)
		self.assertEqual(stock.account, "3310 - Stock Received But Not Billed - C")

	def test_nonstock_preview_retains_invoice_account_as_source(self):
		normalized = invoice("Purchase Invoice")
		item = replace(normalized.items[0], account="7021 - Low Value Assets - C")
		normalized = replace(normalized, items=(item,))

		result = self.export(normalized, "7030")

		self.assertEqual(result.account_preview[0]["erpnext_account"], item.account)
		self.assertEqual(result.account_preview[0]["bmd_source_account"], item.account)
		self.assertEqual(result.account_preview[0]["source_reason"], "Invoice")
		self.assertEqual(result.account_preview[0]["bmd_account"], "7030")
		self.assertEqual(result.rows[0]["gkonto"], "7030")


if __name__ == "__main__":
	unittest.main()
