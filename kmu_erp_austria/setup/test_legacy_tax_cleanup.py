"""Safety coverage for retiring original VAT defaults while retaining history."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import frappe

from kmu_erp_austria.setup import legacy_tax_cleanup as cleanup


def document(**values):
	return frappe._dict(
		{
			"name": "Legacy default",
			"company": "Austria A",
			"disabled": 0,
			"save": Mock(),
			"meta": SimpleNamespace(get_custom_fields=lambda: []),
			**values,
		}
	)


class CleanupTestCase(unittest.TestCase):
	def setUp(self):
		self.framework = self.enterContext(patch.object(cleanup, "frappe"))
		self.framework.LinkExistsError = frappe.LinkExistsError
		self.framework.ValidationError = frappe.ValidationError
		self.framework.DoesNotExistError = frappe.DoesNotExistError
		self.framework.generate_hash.return_value = "fixed"
		self.framework.db.get_value.side_effect = self.account_lookup
		self.framework.db.exists.return_value = False
		self.enterContext(patch.object(cleanup.click, "echo"))
		self.accounts = {}

	def account_lookup(self, doctype, name, fields=None, **kwargs):
		self.assertEqual(doctype, "Account")
		return self.accounts.get(name)

	def account_link(self, number, *, company="Austria A"):
		name = f"{number} - {company}"
		rate = int(number[3:]) if number in cleanup.LEGACY_ACCOUNT_NUMBERS else 0
		input_tax = number.startswith("250")
		self.accounts[name] = frappe._dict(
			account_number=number,
			company=company,
			account_name=f"{'Vorsteuer' if input_tax else 'Umsatzsteuer'} {rate}%",
			account_type="Tax",
			is_group=0,
			root_type="Asset" if input_tax else "Liability",
			report_type="Balance Sheet",
			tax_rate=rate,
		)
		return name

	def item_template(self, title, rates):
		return document(
			doctype="Item Tax Template",
			title=title,
			taxes=[
				frappe._dict(tax_type=self.account_link(number), tax_rate=rate, not_applicable=0)
				for number, rate in rates.items()
			],
		)

	def header_template(self, country="Österreich", *, purchase=False):
		title = f"{country} - {'Einkaufssteuern' if purchase else 'Verkaufssteuern'}"
		rates = (0, 7, 19) if country == "Deutschland" else (0, 10, 13, 20)
		prefix = "250" if purchase else "350"
		return document(
			doctype="Purchase Taxes and Charges Template" if purchase else "Sales Taxes and Charges Template",
			title=title,
			is_default=0,
			tax_category=None,
			taxes=[
				frappe._dict(
					account_head=self.account_link(f"{prefix}{rate:02d}"),
					charge_type="On Net Total",
					rate=0,
					description=title,
					category="Total",
					add_deduct_tax="Add",
				)
				for rate in rates
			],
		)

	def legacy_account(self, number="35020"):
		input_tax = number.startswith("250")
		rate = int(number[3:])
		return document(
			doctype="Account",
			account_number=number,
			account_type="Tax",
			is_group=0,
			account_name=f"{'Vorsteuer' if input_tax else 'Umsatzsteuer'} {rate}%",
			root_type="Asset" if input_tax else "Liability",
			report_type="Balance Sheet",
			tax_rate=rate,
		)


class TestOriginalDefaultRecognition(CleanupTestCase):
	def test_selected_account_and_original_complete_placeholder_shapes_are_recognized(self):
		cases = (
			("AT USt 20%", 20, {"35020": 20}),
			("AT USt 10%", 10, {"35010": 10, "25010": 10}),
			("AT VSt 13%", 13, {"25013": 13}),
			("AT USt 20%", 20, {"35000": 0, "35010": 0, "35013": 0, "35020": 20}),
			("AT USt 10%", 10, {"35000": 0, "35010": 10, "35013": 0, "35020": 0, "25010": 10}),
			("AT VSt 20%", 20, {"25000": 0, "25010": 0, "25013": 0, "25020": 20}),
			("DE MwSt 19%", 19, {"35019": 19}),
			("DE MwSt 7%", 7, {"35000": 0, "35007": 7, "35019": 0}),
			("AT USt 0%", 0, {"35000": 0, "25000": 0}),
		)
		for title, rate, rows in cases:
			with self.subTest(title=title, rows=rows):
				self.assertTrue(cleanup._matches_legacy_item_template(self.item_template(title, rows), rate))

	def test_partial_placeholders_wrong_rates_and_wrong_direction_are_preserved(self):
		for title, rate, rows in (
			("AT USt 20%", 20, {"35020": 20, "35010": 0}),
			("AT USt 20%", 20, {"35020": 20, "25010": 0}),
			("AT USt 20%", 20, {"35020": 19}),
			("AT USt 20%", 20, {"35010": 20}),
			("AT VSt 20%", 20, {"35020": 20}),
			("DE MwSt 19%", 19, {"35019": 19, "35007": 0}),
			("AT USt 7%", 7, {"35007": 7}),
			("AT USt 20%", 20, {"3500": 20}),
			("AT USt 20%", 20, {}),
		):
			with self.subTest(title=title, rows=rows):
				self.assertFalse(cleanup._matches_legacy_item_template(self.item_template(title, rows), rate))

	def test_item_custom_fields_foreign_accounts_and_inapplicable_or_duplicate_rows_are_preserved(self):
		for change in ("custom_header", "custom_row", "foreign_account", "not_applicable", "duplicate"):
			with self.subTest(change=change):
				doc = self.item_template("AT USt 20%", {"35020": 20})
				if change.startswith("custom"):
					target = doc if change == "custom_header" else doc.taxes[0]
					target.meta = SimpleNamespace(
						get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_scope")]
					)
					target.custom_scope = "Custom configuration"
				elif change == "foreign_account":
					doc.taxes[0].tax_type = self.account_link("35020", company="Austria B")
				elif change == "not_applicable":
					doc.taxes[0].not_applicable = 1
				else:
					doc.taxes.append(frappe._dict(doc.taxes[0]))
				self.assertFalse(cleanup._matches_legacy_item_template(doc, 20))

	def test_all_four_original_document_headers_require_complete_zero_rate_rows(self):
		for country in ("Österreich", "Deutschland"):
			for purchase in (False, True):
				with self.subTest(country=country, purchase=purchase):
					doc = self.header_template(country, purchase=purchase)
					self.assertTrue(cleanup._matches_legacy_header(doc))
					doc.taxes.pop()
					self.assertFalse(cleanup._matches_legacy_header(doc))

	def test_original_positive_header_rates_and_native_company_cost_center_are_recognized(self):
		self.framework.get_cached_value.return_value = "Company default - A"
		for country in ("Österreich", "Deutschland"):
			for purchase in (False, True):
				with self.subTest(country=country, purchase=purchase):
					doc = self.header_template(country, purchase=purchase)
					for row in doc.taxes:
						row.rate = int(self.accounts[row.account_head].account_number[3:])
						row.cost_center = "Company default - A"
					self.assertTrue(cleanup._matches_legacy_header(doc))
					# A mixture of some original positive rates and zeroed rates
					# is a modification, not either original complete shape.
					doc.taxes[-1].rate = 0
					self.assertFalse(cleanup._matches_legacy_header(doc))

	def test_arbitrary_cost_center_is_preserved_even_when_rates_are_original(self):
		self.framework.get_cached_value.return_value = "Company default - A"
		doc = self.header_template()
		for row in doc.taxes:
			row.rate = int(self.accounts[row.account_head].account_number[3:])
		doc.taxes[0].cost_center = "Specific business division - A"
		self.assertFalse(cleanup._matches_legacy_header(doc))

	def test_customized_document_headers_are_never_retired(self):
		for field, value in (("is_default", 1), ("tax_category", "Custom"), ("title", "Custom sales taxes")):
			with self.subTest(field=field):
				doc = self.header_template()
				doc[field] = value
				self.assertFalse(cleanup._matches_legacy_header(doc))
		for field, value in (
			("rate", 20),
			("charge_type", "Actual"),
			("description", "Custom description"),
			("included_in_print_rate", 1),
			("cost_center", "Custom cost center"),
			("category", "Valuation"),
			("add_deduct_tax", "Deduct"),
		):
			with self.subTest(tax_field=field):
				doc = self.header_template(purchase=True)
				doc.taxes[0][field] = value
				self.assertFalse(cleanup._matches_legacy_header(doc))

	def test_header_duplicate_foreign_and_custom_rows_are_preserved(self):
		for change in ("duplicate", "foreign_account", "custom_row"):
			with self.subTest(change=change):
				doc = self.header_template()
				if change == "duplicate":
					doc.taxes.append(frappe._dict(doc.taxes[0]))
				elif change == "foreign_account":
					doc.taxes[0].account_head = self.account_link("35000", company="Austria B")
				else:
					doc.taxes[0].meta = SimpleNamespace(
						get_custom_fields=lambda: [SimpleNamespace(fieldname="custom_scope")]
					)
					doc.taxes[0].custom_scope = "Override"
				self.assertFalse(cleanup._matches_legacy_header(doc))

	def test_only_original_leaf_accounts_and_historical_rates_qualify(self):
		for number in cleanup.LEGACY_ACCOUNT_NUMBERS:
			with self.subTest(number=number):
				self.assertTrue(cleanup._matches_legacy_account(self.legacy_account(number)))
		for field, value in (
			("account_number", "3500"),
			("account_name", "Custom VAT"),
			("account_type", "Payable"),
			("root_type", "Asset"),
			("is_group", 1),
			("tax_rate", 0),
		):
			with self.subTest(field=field):
				doc = self.legacy_account()
				doc[field] = value
				self.assertFalse(cleanup._matches_legacy_account(doc))

	def test_customized_balance_report_freeze_and_currency_accounts_are_preserved(self):
		self.framework.get_cached_value.return_value = "EUR"
		self.assertTrue(cleanup._matches_legacy_account(self.legacy_account()))
		for field, value in (
			("report_type", "Profit and Loss"),
			("balance_must_be", "Credit"),
			("freeze_account", "Yes"),
			("account_currency", "USD"),
		):
			with self.subTest(field=field):
				doc = self.legacy_account()
				doc[field] = value
				self.assertFalse(cleanup._matches_legacy_account(doc))

	def test_input_only_template_with_added_output_or_custom_title_is_preserved(self):
		self.assertFalse(
			cleanup._matches_legacy_item_template(
				self.item_template("AT VSt 20%", {"25020": 20, "35020": 20}), 20
			)
		)
		self.assertFalse(
			cleanup._matches_legacy_item_template(self.item_template("Custom 20%", {"35020": 20}), 20)
		)

	def test_manual_header_amounts_and_item_details_are_preserved(self):
		for field, value in (
			("tax_amount", 12),
			("base_total", 112),
			("item_wise_tax_detail", '{"ITEM":[20,12]}'),
		):
			with self.subTest(field=field):
				doc = self.header_template()
				doc.taxes[0][field] = value
				self.assertFalse(cleanup._matches_legacy_header(doc))

	def test_item_template_with_modified_account_is_preserved_despite_original_title_and_rows(self):
		for field, value in (
			("account_type", "Receivable"),
			("is_group", 1),
			("root_type", "Income"),
			("report_type", "Profit and Loss"),
			("tax_rate", 0),
			("account_name", "Custom tax account"),
		):
			with self.subTest(field=field):
				doc = self.item_template("AT USt 20%", {"35020": 20})
				self.accounts[doc.taxes[0].tax_type][field] = value
				self.assertFalse(cleanup._matches_legacy_item_template(doc, 20))

	def test_document_template_with_modified_linked_account_is_preserved(self):
		doc = self.header_template()
		self.accounts[doc.taxes[0].account_head].account_name = "Custom account name"
		self.assertFalse(cleanup._matches_legacy_header(doc))


class TestCompleteMetadataLinkDiscovery(CleanupTestCase):
	def setUp(self):
		super().setUp()
		self.doc = self.legacy_account()
		self.static_fields = []
		self.dynamic_fields = []
		self.records = {}
		self.metadata = {}
		self.singles = {}
		self.enterContext(patch("frappe.model.delete_doc.get_linked_docs", return_value=[]))
		self.enterContext(patch("frappe.model.delete_doc.get_dynamic_linked_docs", return_value=[]))
		self.enterContext(
			patch("frappe.model.rename_doc.get_link_fields", side_effect=lambda doctype: self.static_fields)
		)
		self.enterContext(
			patch(
				"frappe.model.dynamic_links.get_dynamic_link_map",
				return_value={"Account": self.dynamic_fields},
			)
		)
		self.framework.get_meta.side_effect = lambda doctype: self.metadata[doctype]
		self.framework.db.get_values.side_effect = self.get_values
		self.framework.db.get_single_value.side_effect = lambda doctype, field: self.singles[doctype].get(
			field
		)

	def meta(self, doctype, *, table=False, single=False):
		self.metadata[doctype] = SimpleNamespace(istable=table, issingle=single)

	def get_values(self, doctype, filters, fields, **kwargs):
		self.assertEqual(kwargs, {"as_dict": True, "order_by": None})
		return [
			frappe._dict({field: row.get(field) for field in fields})
			for row in self.records.get(doctype, [])
			if all(row.get(field) == value for field, value in filters.items())
		]

	def static(self, doctype, field="tax_account"):
		self.static_fields.append(
			{"parent": doctype, "fieldname": field, "issingle": self.metadata[doctype].issingle}
		)

	def dynamic(self, doctype):
		self.dynamic_fields.append(
			frappe._dict(parent=doctype, options="reference_type", fieldname="reference_name")
		)

	def test_native_ignored_static_configuration_link_is_still_discovered(self):
		self.meta("Custom Configuration")
		self.static("Custom Configuration")
		self.records["Custom Configuration"] = [frappe._dict(name="Custom A", tax_account=self.doc.name)]
		self.assertEqual(
			cleanup._get_linked_references(self.doc),
			[
				{
					"reference_doctype": "Custom Configuration",
					"reference_docname": "Custom A",
				}
			],
		)

	def test_cancelled_dynamic_child_link_resolves_to_historical_parent(self):
		self.meta("Custom Invoice Row", table=True)
		self.dynamic("Custom Invoice Row")
		self.records["Custom Invoice Row"] = [
			frappe._dict(
				name="Row A",
				docstatus=2,
				parent="Cancelled Invoice",
				parenttype="Sales Invoice",
				reference_type="Account",
				reference_name=self.doc.name,
			)
		]
		self.assertEqual(
			cleanup._get_linked_references(self.doc),
			[
				{
					"reference_doctype": "Sales Invoice",
					"reference_docname": "Cancelled Invoice",
				}
			],
		)

	def test_custom_static_child_link_resolves_to_active_parent(self):
		self.meta("Custom Group Row", table=True)
		self.static("Custom Group Row", "custom_tax_account")
		self.records["Custom Group Row"] = [
			frappe._dict(
				name="Row A", parent="Group A", parenttype="Item Group", custom_tax_account=self.doc.name
			)
		]
		self.assertEqual(
			cleanup._get_linked_references(self.doc),
			[
				{
					"reference_doctype": "Item Group",
					"reference_docname": "Group A",
				}
			],
		)

	def test_singleton_static_and_dynamic_links_are_discovered_once(self):
		self.meta("Custom Settings", single=True)
		self.static("Custom Settings")
		self.dynamic("Custom Settings")
		self.singles["Custom Settings"] = {
			"tax_account": self.doc.name,
			"reference_type": "Account",
			"reference_name": self.doc.name,
		}
		self.assertEqual(
			cleanup._get_linked_references(self.doc),
			[
				{
					"reference_doctype": "Custom Settings",
					"reference_docname": "Custom Settings",
				}
			],
		)
		self.framework.db.get_values.assert_not_called()

	def test_child_rows_with_missing_parent_metadata_still_count_as_references(self):
		self.meta("Custom Row", table=True)
		self.static("Custom Row")
		self.records["Custom Row"] = [
			frappe._dict(name="Orphan Row", parent=None, parenttype=None, tax_account=self.doc.name)
		]
		self.assertEqual(
			cleanup._get_linked_references(self.doc),
			[
				{
					"reference_doctype": "Custom Row",
					"reference_docname": "Orphan Row",
				}
			],
		)

	def test_self_links_are_excluded_without_losing_other_account_links(self):
		self.meta("Account")
		self.static("Account", "custom_account")
		self.records["Account"] = [
			frappe._dict(name=self.doc.name, custom_account=self.doc.name),
			frappe._dict(name="Another Account", custom_account=self.doc.name),
		]
		self.assertEqual(
			cleanup._get_linked_references(self.doc),
			[
				{
					"reference_doctype": "Account",
					"reference_docname": "Another Account",
				}
			],
		)

	def test_unrelated_dynamic_type_and_missing_singleton_value_are_not_false_links(self):
		self.meta("Custom Reference")
		self.dynamic("Custom Reference")
		self.records["Custom Reference"] = [
			frappe._dict(name="Other A", reference_type="Item", reference_name=self.doc.name)
		]
		self.meta("Custom Settings", single=True)
		self.static("Custom Settings")
		self.singles["Custom Settings"] = {"tax_account": None}
		self.assertEqual(cleanup._get_linked_references(self.doc), [])
		self.framework.db.delete.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_missing_custom_doctype_metadata_is_conservatively_preserved(self):
		self.static_fields.append(
			{"parent": "Removed Custom Configuration", "fieldname": "tax_account", "issingle": False}
		)
		self.framework.get_meta.side_effect = frappe.DoesNotExistError("Removed custom metadata")
		references = cleanup._get_linked_references(self.doc)
		self.assertTrue(cleanup._has_active_references(self.doc, references))
		self.framework.db.get_values.assert_not_called()
		self.framework.delete_doc.assert_not_called()


class TestReferenceSafety(CleanupTestCase):
	def test_native_discovery_includes_static_and_dynamic_link_references(self):
		static = {"reference_doctype": "Item", "reference_docname": "Item A"}
		dynamic = {"reference_doctype": "Custom Configuration", "reference_docname": "Custom A"}
		with (
			patch("frappe.model.delete_doc.get_linked_docs", return_value=[static]) as static_links,
			patch("frappe.model.delete_doc.get_dynamic_linked_docs", return_value=[dynamic]) as dynamic_links,
			patch.object(cleanup, "_get_all_metadata_links", return_value=[]),
		):
			doc = self.legacy_account()
			self.assertEqual(cleanup._get_linked_references(doc), [static, dynamic])
		static_links.assert_called_once_with(doc)
		dynamic_links.assert_called_once_with(doc)

	def references(self, doctype, *, docstatus=0, disabled=0, singleton=False):
		self.enterContext(
			patch.object(
				cleanup,
				"_get_linked_references",
				return_value=[
					{
						"reference_doctype": doctype,
						"reference_docname": "Reference",
					}
				],
			)
		)
		self.framework.get_meta.return_value = SimpleNamespace(
			has_field=lambda field: field == "disabled", issingle=singleton
		)
		row = frappe._dict(docstatus=docstatus, disabled=disabled)
		self.framework.db.get_value.side_effect = None
		self.framework.db.get_value.return_value = row
		self.framework.get_doc.return_value = row

	def test_active_master_data_and_open_transactions_keep_defaults_enabled(self):
		for doctype, status in (
			("Item", 0),
			("Item Group", 0),
			("Tax Rule", 0),
			("Company", 0),
			("Item Tax Template", 0),
			("Sales Taxes and Charges Template", 0),
			("Sales Invoice", 0),
			("Purchase Invoice", 0),
			("Sales Order", 1),
			("Purchase Order", 1),
			("Custom Configuration", 1),
		):
			with self.subTest(doctype=doctype, status=status):
				self.references(doctype, docstatus=status)
				self.assertTrue(cleanup._has_active_references(self.legacy_account()))

	def test_submitted_history_cancelled_docs_and_disabled_defaults_do_not_block_retirement(self):
		for doctype, status, disabled in (
			("Sales Invoice", 1, 0),
			("Purchase Invoice", 1, 0),
			("Journal Entry", 1, 0),
			("Purchase Receipt", 1, 0),
			("Item", 0, 1),
			("Sales Order", 2, 0),
		):
			with self.subTest(doctype=doctype, status=status, disabled=disabled):
				self.references(doctype, docstatus=status, disabled=disabled)
				self.assertFalse(cleanup._has_active_references(self.legacy_account()))

	def test_ledger_and_bmd_account_mappings_remain_available_for_history(self):
		for doctype in cleanup.LEDGER_DOCTYPES | cleanup.BMD_ACCOUNT_REFERENCE_DOCTYPES:
			with self.subTest(doctype=doctype):
				self.references(doctype)
				self.assertFalse(cleanup._has_active_references(self.legacy_account()))
		self.references("BMD Tax Mapping")
		self.assertTrue(cleanup._has_active_references(self.item_template("AT USt 20%", {"35020": 20})))

	def test_singleton_configuration_is_read_as_native_single_document(self):
		self.references("Accounts Settings", singleton=True)
		self.assertTrue(cleanup._has_active_references(self.legacy_account()))
		self.framework.get_doc.assert_called_once_with("Accounts Settings")
		self.framework.db.get_value.assert_not_called()


class TestNativeRetirementTransactions(CleanupTestCase):
	def setUp(self):
		super().setUp()
		self.active = self.enterContext(patch.object(cleanup, "_has_active_references", return_value=False))
		self.references = self.enterContext(patch.object(cleanup, "_get_linked_references", return_value=[]))
		self.doc = self.legacy_account()

	def test_unused_original_default_is_deleted_without_forcing_or_committing(self):
		cleanup._retire_document(self.doc)
		self.framework.delete_doc.assert_called_once_with("Account", self.doc.name, ignore_permissions=True)
		self.framework.db.savepoint.assert_called_once()
		self.framework.db.release_savepoint.assert_called_once()
		self.framework.db.rollback.assert_not_called()
		self.doc.save.assert_not_called()
		self.framework.db.commit.assert_not_called()

	def test_disabled_original_default_is_deleted_when_completely_unlinked(self):
		self.doc.disabled = 1
		cleanup._retire_document(self.doc)
		self.framework.delete_doc.assert_called_once_with("Account", self.doc.name, ignore_permissions=True)
		self.doc.save.assert_not_called()

	def test_any_historical_disabled_or_orphan_reference_prevents_a_delete_attempt(self):
		for doctype in ("Sales Invoice", "Disabled custom template", "Missing parent"):
			with self.subTest(doctype=doctype):
				self.doc.disabled = 0
				self.doc.save.reset_mock()
				self.references.return_value = [
					{"reference_doctype": doctype, "reference_docname": "Historical A"}
				]
				cleanup._retire_document(self.doc)
				self.assertEqual((self.doc.disabled, self.doc.tax_rate), (1, 20))
				self.doc.save.assert_called_once_with(ignore_permissions=True)
		self.framework.delete_doc.assert_not_called()

	def test_already_disabled_linked_account_is_unchanged(self):
		self.doc.disabled = 1
		self.references.return_value = [{"reference_doctype": "GL Entry", "reference_docname": "GL A"}]
		cleanup._retire_document(self.doc)
		self.framework.delete_doc.assert_not_called()
		self.doc.save.assert_not_called()
		self.framework.db.savepoint.assert_not_called()

	def test_native_link_failure_rechecks_new_active_usage_before_disabling(self):
		self.framework.delete_doc.side_effect = frappe.LinkExistsError("New active reference")
		self.active.side_effect = [False, True]
		self.framework.get_doc.return_value = self.doc
		cleanup._retire_document(self.doc)
		self.assertEqual((self.doc.disabled, self.doc.tax_rate), (0, 20))
		self.doc.save.assert_not_called()
		self.framework.db.rollback.assert_called_once_with(save_point="retire_legacy_tax_fixed")

	def test_active_reference_preserves_default_without_delete_or_disable(self):
		self.active.return_value = True
		cleanup._retire_document(self.doc)
		self.assertEqual(self.doc.disabled, 0)
		self.framework.delete_doc.assert_not_called()
		self.doc.save.assert_not_called()
		self.framework.db.savepoint.assert_not_called()

	def test_ledger_account_skips_native_delete_and_retains_historical_rate(self):
		self.framework.db.exists.return_value = True
		cleanup._retire_document(self.doc)
		self.assertEqual((self.doc.disabled, self.doc.tax_rate), (1, 20))
		self.framework.db.exists.assert_called_once_with("GL Entry", {"account": self.doc.name})
		self.framework.delete_doc.assert_not_called()
		self.doc.save.assert_called_once_with(ignore_permissions=True)
		self.framework.db.commit.assert_not_called()

	def test_link_failure_rolls_back_nestedset_hooks_then_reloads_before_disabling(self):
		self.framework.delete_doc.side_effect = frappe.LinkExistsError("Historical invoice")
		reloaded = self.legacy_account()
		self.framework.get_doc.return_value = reloaded
		cleanup._retire_document(self.doc)
		self.assertEqual((reloaded.disabled, reloaded.tax_rate), (1, 20))
		self.assertEqual(self.doc.disabled, 0)
		self.doc.save.assert_not_called()
		reloaded.save.assert_called_once_with(ignore_permissions=True)
		self.assertEqual(
			self.framework.mock_calls,
			[
				call.db.exists("GL Entry", {"account": self.doc.name}),
				call.generate_hash(length=10),
				call.db.savepoint("retire_legacy_tax_fixed"),
				call.delete_doc("Account", self.doc.name, ignore_permissions=True),
				call.db.rollback(save_point="retire_legacy_tax_fixed"),
				call.clear_document_cache("Account", self.doc.name),
				call.clear_last_message(),
				call.get_doc("Account", self.doc.name),
				call.db.release_savepoint("retire_legacy_tax_fixed"),
				call.generate_hash(length=10),
				call.db.savepoint("disable_legacy_tax_fixed"),
				call.db.release_savepoint("disable_legacy_tax_fixed"),
			],
		)

	def test_native_delete_validation_rolls_back_and_preserves_account_enabled(self):
		self.framework.delete_doc.side_effect = frappe.ValidationError("Native validation")
		cleanup._retire_document(self.doc)
		self.framework.db.rollback.assert_called_once_with(save_point="retire_legacy_tax_fixed")
		self.framework.clear_document_cache.assert_called_once_with("Account", self.doc.name)
		self.framework.db.release_savepoint.assert_called_once_with("retire_legacy_tax_fixed")
		self.doc.save.assert_not_called()
		self.assertEqual((self.doc.disabled, self.doc.tax_rate), (0, 20))

	def test_native_save_validation_rolls_back_all_hook_writes_and_keeps_original_rate(self):
		self.doc.save.side_effect = frappe.ValidationError("Company default cannot be disabled")
		cleanup._disable_document(self.doc)
		self.framework.db.rollback.assert_called_once_with(save_point="disable_legacy_tax_fixed")
		self.framework.clear_document_cache.assert_called_once_with("Account", self.doc.name)
		self.framework.db.release_savepoint.assert_called_once_with("disable_legacy_tax_fixed")
		self.assertEqual(self.doc.tax_rate, 20)
		self.assertEqual(self.doc.disabled, 0)
		self.framework.db.commit.assert_not_called()

	def test_failed_header_disable_restores_default_and_disabled_values(self):
		doc = self.header_template()
		doc.is_default = 1
		doc.save.side_effect = frappe.ValidationError("Native validation failure")
		cleanup._disable_document(doc)
		self.assertEqual((doc.disabled, doc.is_default), (0, 1))
		self.framework.db.rollback.assert_called_once_with(save_point="disable_legacy_tax_fixed")

	def test_unexpected_save_error_rolls_back_before_propagating(self):
		self.doc.save.side_effect = RuntimeError("Database unavailable")
		with self.assertRaisesRegex(RuntimeError, "Database unavailable"):
			cleanup._disable_document(self.doc)
		self.framework.db.rollback.assert_called_once_with(save_point="disable_legacy_tax_fixed")
		self.framework.db.release_savepoint.assert_called_once_with("disable_legacy_tax_fixed")

	def test_already_disabled_historical_account_is_unchanged(self):
		self.doc.disabled = 1
		cleanup._disable_document(self.doc)
		self.framework.db.savepoint.assert_not_called()
		self.doc.save.assert_not_called()
		self.assertEqual(self.doc.tax_rate, 20)

	def test_unexpected_database_error_propagates_after_releasing_savepoint(self):
		self.framework.delete_doc.side_effect = RuntimeError("Database unavailable")
		with self.assertRaisesRegex(RuntimeError, "Database unavailable"):
			cleanup._retire_document(self.doc)
		self.framework.db.release_savepoint.assert_called_once_with("retire_legacy_tax_fixed")
		self.framework.db.rollback.assert_called_once_with(save_point="retire_legacy_tax_fixed")
		self.doc.save.assert_not_called()


if __name__ == "__main__":
	unittest.main()
