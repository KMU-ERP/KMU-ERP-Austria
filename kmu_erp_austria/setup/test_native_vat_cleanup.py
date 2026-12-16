"""Keep native generic VAT retirement scoped, reference-safe and repeatable."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.setup import legacy_tax_cleanup as cleanup
from kmu_erp_austria.setup.company import KMU_CHART_OF_ACCOUNTS


def document(**values):
	return frappe._dict(
		{
			"company": "Austrian Company",
			"disabled": 0,
			"docstatus": 0,
			"save": Mock(),
			"meta": SimpleNamespace(get_custom_fields=lambda: []),
			**values,
		}
	)


def native_account(**values):
	return document(
		**{
			"doctype": "Account",
			"name": "VAT - AT",
			"account_name": "VAT",
			"account_number": "",
			"root_type": "Liability",
			"report_type": "Balance Sheet",
			"account_type": "Tax",
			"is_group": 0,
			"tax_rate": 20,
			"parent_account": "Duties and Taxes - AT",
			**values,
		}
	)


def native_template(doctype="Item Tax Template", **values):
	if doctype == "Item Tax Template":
		tax = frappe._dict(tax_type="VAT - AT", tax_rate=20, not_applicable=0)
	else:
		tax = frappe._dict(
			account_head="VAT - AT",
			rate=20,
			charge_type="On Net Total",
			description="VAT @ 20.0",
			cost_center="Main - AT",
			category="Total",
			add_deduct_tax="Add",
		)
	return document(
		**{
			"doctype": doctype,
			"name": "Austria Tax - AT",
			"title": "Austria Tax",
			"tax_category": None,
			"is_default": 0,
			"taxes": [tax],
			**values,
		}
	)


class NativeVatTestCase(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(cleanup, "frappe"))
		self.framework.LinkExistsError = frappe.LinkExistsError
		self.framework.ValidationError = frappe.ValidationError
		self.framework.generate_hash.return_value = "fixed"
		self.framework.get_cached_value.side_effect = lambda doctype, name, field: {
			"cost_center": "Main - AT",
			"default_currency": "EUR",
		}[field]
		self.enterContext(patch.object(cleanup.click, "echo"))

	def config(self, **values):
		return frappe._dict(
			{
				"country": "Austria",
				"chart_of_accounts": KMU_CHART_OF_ACCOUNTS,
				"create_chart_of_accounts_based_on": "Standard Template",
				"existing_company": None,
				**values,
			}
		)


class TestNativeVatScopeAndRecognition(NativeVatTestCase):
	def test_only_austrian_kmu_charts_and_alias_qualify(self):
		for config, expected in (
			(self.config(), True),
			(self.config(country="Österreich"), True),
			(self.config(country="Germany"), False),
			(self.config(chart_of_accounts="Standard"), False),
			(self.config(chart_of_accounts=None), False),
			(None, False),
		):
			with self.subTest(config=config):
				self.framework.db.get_value.return_value = config
				self.assertEqual(cleanup._uses_kmu_chart("Austrian Company"), expected)

	def test_inherited_effective_chart_matches_native_company_selection(self):
		config = self.config(
			chart_of_accounts="",
			create_chart_of_accounts_based_on="Existing Company",
			existing_company="Parent Company",
		)
		for parent_chart, expected in (
			(KMU_CHART_OF_ACCOUNTS, True),
			("Other Austrian Chart", False),
			(None, False),
		):
			with self.subTest(parent_chart=parent_chart):
				self.framework.db.get_value.reset_mock()
				self.framework.db.get_value.side_effect = [config, parent_chart]
				self.assertEqual(cleanup._uses_kmu_chart("Austrian Company"), expected)
				self.assertEqual(
					self.framework.db.get_value.call_args_list[-1],
					call("Company", "Parent Company", "chart_of_accounts"),
				)

	def test_only_pristine_unnumbered_tax_leaf_with_original_positive_rate_qualifies(self):
		for number in (None, ""):
			self.assertTrue(cleanup._matches_native_vat_account(native_account(account_number=number)))
		self.assertTrue(cleanup._matches_native_vat_account(native_account(account_currency="EUR")))
		for field, value in (
			("account_number", "3500"),
			("account_number", "2500"),
			("account_number", "35020"),
			("account_name", "Custom VAT"),
			("account_type", "Payable"),
			("root_type", "Asset"),
			("report_type", "Profit and Loss"),
			("tax_rate", 0),
			("tax_rate", 19),
			("is_group", 1),
			("balance_must_be", "Credit"),
			("freeze_account", "Yes"),
			("account_currency", "USD"),
		):
			with self.subTest(field=field, value=value):
				self.assertFalse(cleanup._matches_native_vat_account(native_account(**{field: value})))

	def test_native_account_with_custom_values_is_preserved(self):
		doc = native_account(custom_assignment="Company-specific")
		doc.meta = SimpleNamespace(get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_assignment")])
		self.assertFalse(cleanup._matches_native_vat_account(doc))

	def test_native_item_and_both_native_document_templates_qualify(self):
		for doctype in (
			"Item Tax Template",
			"Sales Taxes and Charges Template",
			"Purchase Taxes and Charges Template",
		):
			with self.subTest(doctype=doctype):
				self.assertTrue(
					cleanup._matches_native_vat_template(native_template(doctype), native_account())
				)
				self.assertTrue(
					cleanup._matches_native_vat_template(
						native_template(doctype, is_default=1), native_account()
					)
				)

	def test_modified_item_templates_are_preserved(self):
		for field, value in (("tax_type", "3500 - AT"), ("tax_rate", 10), ("not_applicable", 1)):
			with self.subTest(field=field):
				doc = native_template()
				doc.taxes[0][field] = value
				self.assertFalse(cleanup._matches_native_vat_template(doc, native_account()))

	def test_customized_header_amounts_categories_and_purchase_directions_are_preserved(self):
		for field, value in (
			("rate", 10),
			("account_head", "3500 - AT"),
			("description", "Special VAT"),
			("cost_center", "Other division - AT"),
			("charge_type", "Actual"),
			("included_in_print_rate", 1),
			("included_in_paid_amount", 1),
			("project", "Project A"),
			("tax_amount", 20),
			("base_tax_amount", 20),
			("item_wise_tax_detail", '{"ITEM":[20,20]}'),
			("add_deduct_tax", "Deduct"),
			("category", "Valuation"),
		):
			with self.subTest(field=field):
				doc = native_template("Purchase Taxes and Charges Template")
				doc.taxes[0][field] = value
				self.assertFalse(cleanup._matches_native_vat_template(doc, native_account()))

	def test_foreign_modified_duplicate_empty_and_custom_template_shapes_are_preserved(self):
		for change in (
			"foreign_company",
			"title",
			"category",
			"duplicate",
			"empty",
			"custom_header",
			"custom_row",
		):
			with self.subTest(change=change):
				doc = native_template("Sales Taxes and Charges Template")
				if change == "foreign_company":
					doc.company = "Other Company"
				elif change == "title":
					doc.title = "Custom VAT template"
				elif change == "category":
					doc.tax_category = "Custom Tax Category"
				elif change == "duplicate":
					doc.taxes.append(frappe._dict(doc.taxes[0]))
				elif change == "empty":
					doc.taxes = []
				else:
					target = doc if change == "custom_header" else doc.taxes[0]
					target.meta = SimpleNamespace(
						get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_value")]
					)
					target.custom_value = "Custom"
				self.assertFalse(cleanup._matches_native_vat_template(doc, native_account()))


class TestNativeVatRetirement(NativeVatTestCase):
	def setUp(self):
		super().setUp()
		self.account = native_account()
		self.documents = {(self.account.doctype, self.account.name): self.account}
		for doctype in (
			"Item Tax Template",
			"Sales Taxes and Charges Template",
			"Purchase Taxes and Charges Template",
		):
			doc = native_template(doctype)
			self.documents[(doctype, doc.name)] = doc
		self.history = set()
		self.extra_references = {}
		self.ledger_count = 0
		self.orphan_headers = False
		self.framework.get_all.side_effect = self.get_all
		self.framework.get_doc.side_effect = lambda doctype, name: self.documents[(doctype, name)]
		self.framework.db.get_value.side_effect = self.get_value
		self.framework.db.exists.side_effect = self.exists
		self.framework.delete_doc.side_effect = self.delete_document
		self.framework.get_meta.return_value = SimpleNamespace(
			has_field=lambda field: field == "disabled", issingle=False
		)
		self.enterContext(patch.object(cleanup, "_get_linked_references", side_effect=self.references))

	def get_all(self, doctype, filters, *, pluck):
		self.assertEqual(pluck, "name")
		if self.orphan_headers and doctype in (
			"Sales Taxes and Charges Template",
			"Purchase Taxes and Charges Template",
		):
			return ["Missing Austria Tax parent"]
		return [
			name
			for (kind, name), doc in self.documents.items()
			if kind == doctype and all(doc.get(field) == value for field, value in filters.items())
		]

	def get_value(self, doctype, name, fields, *, as_dict=False):
		if doctype == "Company":
			return self.config()
		return self.documents.get((doctype, name))

	def exists(self, doctype, name):
		if doctype == "GL Entry":
			self.assertEqual(name, {"account": self.account.name})
			return bool(self.ledger_count)
		return (doctype, name) in self.documents

	def references(self, doc):
		links = list(self.extra_references.get((doc.doctype, doc.name), []))
		if doc.doctype == "Account":
			links.extend(
				{"reference_doctype": kind, "reference_docname": name}
				for (kind, name), template in self.documents.items()
				if kind.endswith("Template")
				and any(row.get("tax_type", row.get("account_head")) == doc.name for row in template.taxes)
			)
			if self.ledger_count:
				links.append({"reference_doctype": "GL Entry", "reference_docname": "Historical GL"})
		return links

	def delete_document(self, doctype, name, **kwargs):
		self.assertEqual(kwargs, {"ignore_permissions": True})
		if (doctype, name) in self.history:
			raise frappe.LinkExistsError("Existing historical invoice")
		self.documents.pop((doctype, name))

	def add_reference(self, doc, doctype, *, disabled=0, docstatus=0):
		name = "Linked active configuration"
		self.documents[(doctype, name)] = document(
			doctype=doctype, name=name, disabled=disabled, docstatus=docstatus
		)
		self.extra_references[(doc.doctype, doc.name)] = [
			{"reference_doctype": doctype, "reference_docname": name}
		]

	def test_unused_native_templates_are_deleted_before_unused_vat_account(self):
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual(
			self.framework.delete_doc.call_args_list,
			[
				call("Item Tax Template", "Austria Tax - AT", ignore_permissions=True),
				call("Sales Taxes and Charges Template", "Austria Tax - AT", ignore_permissions=True),
				call("Purchase Taxes and Charges Template", "Austria Tax - AT", ignore_permissions=True),
				call("Account", "VAT - AT", ignore_permissions=True),
			],
		)
		self.assertFalse(self.documents)
		self.framework.db.commit.assert_not_called()
		self.framework.db.delete.assert_not_called()

	def test_disabled_unused_native_defaults_are_still_deleted_without_reactivation(self):
		docs = list(self.documents.values())
		for doc in docs:
			doc.disabled = 1
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertFalse(self.documents)
		self.assertEqual(self.framework.delete_doc.call_count, 4)
		for doc in docs:
			doc.save.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_cancelled_custom_dynamic_reference_keeps_template_and_account(self):
		doc = self.documents[("Item Tax Template", "Austria Tax - AT")]
		self.add_reference(doc, "Custom Cancelled Invoice", docstatus=2)
		reference = self.documents[("Custom Cancelled Invoice", "Linked active configuration")]
		before = dict(reference)
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual((doc.disabled, self.account.disabled, self.account.tax_rate), (1, 1, 20))
		self.assertEqual(dict(reference), before)
		self.assertNotIn(
			call(doc.doctype, doc.name, ignore_permissions=True), self.framework.delete_doc.call_args_list
		)
		self.assertNotIn(
			call("Account", self.account.name, ignore_permissions=True),
			self.framework.delete_doc.call_args_list,
		)
		self.framework.db.set_value.assert_not_called()

	def test_historical_ledger_retains_disabled_vat_and_original_rate_without_ledger_writes(self):
		self.ledger_count = 4
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual((self.account.disabled, self.account.tax_rate), (1, 20))
		self.account.save.assert_called_once_with(ignore_permissions=True)
		self.assertNotIn(
			call("Account", "VAT - AT", ignore_permissions=True), self.framework.delete_doc.call_args_list
		)
		self.framework.db.set_value.assert_not_called()
		self.framework.db.delete.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_historical_default_header_is_disabled_with_default_cleared_and_rows_unchanged(self):
		doc = self.documents[("Sales Taxes and Charges Template", "Austria Tax - AT")]
		doc.is_default = 1
		self.history.add((doc.doctype, doc.name))
		self.ledger_count = 4
		before = dict(doc.taxes[0])
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual((doc.disabled, doc.is_default), (1, 0))
		self.assertEqual(dict(doc.taxes[0]), before)
		doc.save.assert_called_once_with(ignore_permissions=True)
		self.framework.db.rollback.assert_called_once_with(save_point="retire_legacy_tax_fixed")
		self.framework.clear_document_cache.assert_called_once_with(doc.doctype, doc.name)
		self.assertEqual((self.account.disabled, self.account.tax_rate), (1, 20))

	def test_active_item_assignment_keeps_its_native_template_and_vat_usable(self):
		doc = self.documents[("Item Tax Template", "Austria Tax - AT")]
		self.add_reference(doc, "Item")
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual((doc.disabled, self.account.disabled), (0, 0))
		doc.save.assert_not_called()
		self.account.save.assert_not_called()
		self.assertNotIn(
			call(doc.doctype, doc.name, ignore_permissions=True), self.framework.delete_doc.call_args_list
		)
		self.assertNotIn(
			call("Account", "VAT - AT", ignore_permissions=True), self.framework.delete_doc.call_args_list
		)

	def test_active_rule_preserves_its_native_header_and_account(self):
		doc = self.documents[("Sales Taxes and Charges Template", "Austria Tax - AT")]
		self.add_reference(doc, "Tax Rule")
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual((doc.disabled, self.account.disabled), (0, 0))
		doc.save.assert_not_called()
		self.account.save.assert_not_called()

	def test_customized_native_title_template_blocks_disabling_its_account(self):
		doc = self.documents[("Sales Taxes and Charges Template", "Austria Tax - AT")]
		doc.taxes[0].description = "Custom tax treatment"
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual((doc.disabled, self.account.disabled), (0, 0))
		doc.save.assert_not_called()
		self.account.save.assert_not_called()

	def test_orphan_headers_are_never_loaded_or_deleted(self):
		for doctype in ("Sales Taxes and Charges Template", "Purchase Taxes and Charges Template"):
			del self.documents[(doctype, "Austria Tax - AT")]
		self.orphan_headers = True
		self.ledger_count = 4
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertFalse(
			any(args[0][1] == "Missing Austria Tax parent" for args in self.framework.get_doc.call_args_list)
		)
		self.assertFalse(
			any(
				args[0][1] == "Missing Austria Tax parent"
				for args in self.framework.delete_doc.call_args_list
			)
		)
		self.framework.db.delete.assert_not_called()
		self.assertEqual((self.account.disabled, self.account.tax_rate), (1, 20))

	def test_second_run_does_not_resave_retired_records_or_change_historical_rate(self):
		self.ledger_count = 4
		cleanup.retire_native_vat_setup(self.account.company)
		calls = list(self.framework.delete_doc.call_args_list)
		cleanup.retire_native_vat_setup(self.account.company)
		self.assertEqual(self.framework.delete_doc.call_args_list, calls)
		self.account.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(self.account.tax_rate, 20)

	def test_foreign_chart_skips_all_account_and_template_work(self):
		self.framework.db.get_value.side_effect = None
		self.framework.db.get_value.return_value = self.config(chart_of_accounts="Other Austrian Chart")
		cleanup.retire_native_vat_setup(self.account.company)
		self.framework.get_all.assert_not_called()
		self.framework.get_doc.assert_not_called()
		self.framework.delete_doc.assert_not_called()

	def test_numbered_tax_accounts_and_native_group_are_not_retired(self):
		self.account.account_number = "3500"
		cleanup.retire_native_vat_setup(self.account.company)
		self.framework.delete_doc.assert_not_called()
		self.account.save.assert_not_called()
		self.framework.get_doc.assert_called_once_with("Account", self.account.name)

	def test_existing_legacy_entry_point_also_runs_scoped_native_cleanup(self):
		self.framework.get_all.side_effect = None
		self.framework.get_all.return_value = []
		with patch.object(cleanup, "retire_native_vat_setup") as native_cleanup:
			cleanup.retire_legacy_tax_setup(self.account.company)
		native_cleanup.assert_called_once_with(self.account.company)


if __name__ == "__main__":
	unittest.main()
