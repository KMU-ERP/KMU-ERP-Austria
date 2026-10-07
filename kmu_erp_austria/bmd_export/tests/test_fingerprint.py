from __future__ import annotations

import unittest
from dataclasses import replace
from unittest.mock import Mock

from kmu_erp_austria.bmd_export.services.exporter import settings_snapshot
from kmu_erp_austria.bmd_export.services.fingerprint import make_fingerprint
from kmu_erp_austria.bmd_export.tests.test_transform import invoice


class TestBMDAccountFingerprint(unittest.TestCase):
	def setUp(self):
		self.invoice = invoice("Purchase Invoice")
		self.item = replace(
			self.invoice.items[0],
			account="3310 - Stock Received But Not Billed - C",
			bmd_source_account="5000 - Purchases - C",
			bmd_source_account_origin="Item Default",
		)
		self.invoice = replace(self.invoice, items=(self.item,))
		self.mappings = [{"doctype": "BMD Account Mapping", "name": "MAP-5000"}]

	def fingerprint(self, normalized=None):
		return make_fingerprint(normalized or self.invoice, {}, self.mappings, [])

	def test_changed_item_default_invalidates_preview_without_invoice_changes(self):
		changed = replace(self.item, bmd_source_account="5300 - Materials Consumption - C")
		self.assertNotEqual(
			self.fingerprint(), self.fingerprint(replace(self.invoice, items=(changed,)))
		)
		self.assertEqual(changed.account, self.item.account)

	def test_removing_item_default_invalidates_preview(self):
		changed = replace(self.item, bmd_source_account=None, bmd_source_account_origin=None)
		self.assertNotEqual(
			self.fingerprint(), self.fingerprint(replace(self.invoice, items=(changed,)))
		)

	def test_swapping_accounts_between_rows_invalidates_same_mapping_set(self):
		other = replace(
			self.item,
			row_name="ITEM-2",
			item_code="OTHER-ITEM",
			bmd_source_account="5300 - Materials Consumption - C",
		)
		before = replace(self.invoice, items=(self.item, other))
		after = replace(
			before,
			items=(
				replace(self.item, bmd_source_account=other.bmd_source_account),
				replace(other, bmd_source_account=self.item.bmd_source_account),
			),
		)
		self.mappings.append({"doctype": "BMD Account Mapping", "name": "MAP-5300"})
		self.assertNotEqual(self.fingerprint(before), self.fingerprint(after))

	def test_account_source_is_fingerprinted_even_with_same_effective_account(self):
		posted = replace(
			self.item,
			account=self.item.bmd_source_account,
			bmd_source_account=None,
			bmd_source_account_origin=None,
		)
		confirmed = replace(
			posted,
			bmd_source_account=posted.account,
			bmd_source_account_origin="Item Default",
		)
		self.assertEqual(posted.mapping_account, confirmed.mapping_account)
		self.assertNotEqual(
			self.fingerprint(replace(self.invoice, items=(posted,))),
			self.fingerprint(replace(self.invoice, items=(confirmed,))),
		)

	def test_identical_normalized_accounts_have_stable_fingerprint(self):
		copy = replace(self.invoice, items=(replace(self.item),))
		self.assertEqual(self.fingerprint(), self.fingerprint(copy))

	def test_decimal_separator_update_invalidates_existing_preview(self):
		settings = Mock()
		settings.as_dict.return_value = {"company": self.invoice.company}
		profile = Mock()
		profile.as_dict.return_value = {
			"name": "BMD NTCS Standard", "delimiter": ";", "decimal_separator": ".",
		}
		previous_snapshot = settings_snapshot(settings, profile)
		previous_fingerprint = make_fingerprint(self.invoice, previous_snapshot, self.mappings, [])

		profile.as_dict.return_value = {**profile.as_dict.return_value, "decimal_separator": ","}
		current_snapshot = settings_snapshot(settings, profile)

		self.assertNotEqual(
			previous_fingerprint, make_fingerprint(self.invoice, current_snapshot, self.mappings, []),
		)
		self.assertEqual(previous_snapshot["profile"]["decimal_separator"], ".")


if __name__ == "__main__":
	unittest.main()
