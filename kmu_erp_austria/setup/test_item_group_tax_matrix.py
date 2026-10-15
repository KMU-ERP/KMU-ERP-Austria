"""Historical matrix fixtures remain readable for migrations into shared profiles."""

import csv
import json
import unittest
from collections import Counter
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from kmu_erp_austria.setup import item_group_defaults, tax_templates

DATA_PATH = Path(__file__).resolve().parents[1] / "data"
STANDARD_GROUPS = {"All Item Groups", "Products", "Services", "Raw Material", "Sub Assemblies", "Consumable"}
CATEGORY_ACCOUNTS = {
	"AT Verkauf": ("3500",),
	"DE OSS Verkauf": ("3511",),
	"AT Einkauf": ("2500",),
	"EU Waren Einkauf": ("2501", "3501"),
	"EU Dienstleistung Einkauf": ("2508", "3508"),
	"RC Einkauf": ("2502", "3502"),
	"DE Einkauf": ("2511",),
}
CATEGORY_FAMILIES = {
	"AT Verkauf": "AT Verkauf",
	"DE OSS Verkauf": "DE OSS",
	"AT Einkauf": "AT Einkauf",
	"EU Waren Einkauf": "EU Erwerb",
	"EU Dienstleistung Einkauf": "EU Dienstleistung Einkauf",
	"RC Einkauf": "RC Einkauf",
	"DE Einkauf": "DE Einkauf",
}
SPECIAL_GROUPS = {
	"Reverse Charge Einkauf 20%": {"RC Einkauf": "RC Einkauf 20%"},
	"Einkauf mit deutscher Vorsteuer 19%": {"DE Einkauf": "DE Einkauf 19%"},
	"Einkauf mit deutscher Vorsteuer 7%": {"DE Einkauf": "DE Einkauf 7%"},
}

# These are the old on-disk configuration's contracts, not the active setup.
# Keep the historical fixtures explicit so migrations stay testable after the
# public setup catalog moves to category-free country templates.
LEGACY_SALES_TEMPLATES = tuple(
	{
		"title": category,
		"tax_category": category,
		"rates": tuple({"account_number": number} for number in CATEGORY_ACCOUNTS.get(category, ())),
	}
	for category in ("AT Verkauf", "DE OSS Verkauf", "EU Waren Verkauf", "EU Dienstleistung Verkauf")
)
LEGACY_PURCHASE_TEMPLATES = tuple(
	{
		"title": category,
		"tax_category": category,
		"rates": tuple({"account_number": number} for number in CATEGORY_ACCOUNTS[category]),
	}
	for category in (
		"AT Einkauf",
		"EU Waren Einkauf",
		"EU Dienstleistung Einkauf",
		"RC Einkauf",
		"DE Einkauf",
	)
)
LEGACY_TAX_CATEGORIES = tuple(
	template["tax_category"] for template in (*LEGACY_SALES_TEMPLATES, *LEGACY_PURCHASE_TEMPLATES)
)
LEGACY_ITEM_TAX_TEMPLATES = tuple(  # noqa: RUF005 - legacy fixture plus explicit exemption
	{
		"title": f"{family} {str(rate).replace('.', ',')}%",
		"rate": rate,
		"account_numbers": CATEGORY_ACCOUNTS[category],
	}
	for category, family, rates in (
		("AT Verkauf", "AT Verkauf", (20, 10, 13, 4.9)),
		("AT Einkauf", "AT Einkauf", (20, 10, 13, 4.9)),
		("EU Waren Einkauf", "EU Erwerb", (20, 10, 13, 4.9)),
		("EU Dienstleistung Einkauf", "EU Dienstleistung Einkauf", (20, 10, 13)),
		("RC Einkauf", "RC Einkauf", (20,)),
		("DE OSS Verkauf", "DE OSS", (19, 7)),
		("DE Einkauf", "DE Einkauf", (19, 7)),
	)
	for rate in rates
) + ({"title": "AT Verkauf befreit", "rate": 0, "account_numbers": ("3500",)},)


def chart_accounts(tree):
	for _name, node in tree.items():
		if isinstance(node, dict):
			if node.get("account_number"):
				yield node["account_number"], node
			yield from chart_accounts(node)


def title_rate(title):
	return (
		Decimal(0)
		if title == "AT Verkauf befreit"
		else Decimal(title.rsplit(" ", 1)[1].removesuffix("%").replace(",", "."))
	)


class MatrixDataTestCase(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.manifest = json.loads((DATA_PATH / "item_groups.json").read_text(encoding="utf8"))
		cls.groups = {row["item_group_name"]: row for row in cls.manifest}
		with (DATA_PATH / "item_group_defaults.csv").open(encoding="utf8", newline="") as source:
			reader = csv.DictReader(source, delimiter=";")
			cls.columns = reader.fieldnames
			cls.matrix = list(reader)
		cls.defaults = {row["Item Group"]: row for row in cls.matrix}
		cls.templates = {row["title"]: row for row in LEGACY_ITEM_TAX_TEMPLATES}
		cls.accounts = dict(
			chart_accounts(json.loads((DATA_PATH / "at_standard_kontenplan.json").read_bytes())["tree"])
		)

	def ancestors(self, name):
		parents = []
		while name:
			self.assertNotIn(name, parents, "Item Group hierarchy must be acyclic")
			parents.append(name)
			name = self.groups[name]["parent_item_group"]
		return parents

	def assignments(self, row):
		return {category: row.get(category) for category in CATEGORY_ACCOUNTS if row.get(category)}

	def leaves_in(self, ancestor):
		return [
			name
			for name, group in self.groups.items()
			if not group["is_group"] and ancestor in self.ancestors(name)
		]


class TestCompleteItemGroupTaxMatrix(MatrixDataTestCase):
	def test_manifest_covers_every_domain_group_and_csv_parent_in_native_insert_order(self):
		self.assertEqual(len(self.manifest), len(self.groups))
		self.assertEqual(len(self.matrix), len(self.defaults))
		self.assertEqual(len(self.groups), 70)
		self.assertEqual(len(self.defaults), 64)
		self.assertEqual(len(self.columns), len(set(self.columns)))
		self.assertEqual(set(self.defaults), set(self.groups) - STANDARD_GROUPS)
		self.assertEqual(Counter(group["is_group"] for group in self.manifest), {0: 55, 1: 15})
		self.assertEqual(
			set(self.columns),
			{"Parent Item Group", "Item Group", "Revenue Account", "Expense Account", *CATEGORY_ACCOUNTS},
		)
		seen = set()
		for group in self.manifest:
			name, parent = group["item_group_name"], group["parent_item_group"]
			with self.subTest(group=name):
				self.assertEqual(name, name.strip())
				if parent:
					self.assertIn(parent, seen)
					self.assertEqual(self.groups[parent]["is_group"], 1)
				else:
					self.assertEqual(name, "All Item Groups")
				seen.add(name)
		for row in self.matrix:
			with self.subTest(group=row["Item Group"]):
				self.assertEqual(set(row), set(self.columns))
				self.assertTrue(all(value == value.strip() for value in row.values()))
				self.assertEqual(
					row["Parent Item Group"], self.groups[row["Item Group"]]["parent_item_group"]
				)

	def test_all_assignments_use_correct_native_accounts_rates_and_document_categories(self):
		self.assertEqual(set(item_group_defaults.TAX_CATEGORIES), set(CATEGORY_ACCOUNTS))
		self.assertEqual(len(self.templates), len(LEGACY_ITEM_TAX_TEMPLATES))
		headers = {
			template["tax_category"]: template
			for template in (*LEGACY_SALES_TEMPLATES, *LEGACY_PURCHASE_TEMPLATES)
		}
		for row in self.matrix:
			for category, title in self.assignments(row).items():
				with self.subTest(group=row["Item Group"], category=category):
					self.assertIn(title, self.templates)
					template = self.templates[title]
					self.assertTrue(title.startswith(CATEGORY_FAMILIES[category] + " "))
					self.assertEqual(Decimal(str(template["rate"])), title_rate(title))
					self.assertEqual(tuple(template["account_numbers"]), CATEGORY_ACCOUNTS[category])
					self.assertEqual(
						{tax["account_number"] for tax in headers[category]["rates"]},
						set(CATEGORY_ACCOUNTS[category]),
					)
					for number in template["account_numbers"]:
						account = self.accounts[number]
						self.assertEqual(account["account_type"], "Tax")
						self.assertEqual(account["tax_rate"], 0)
						self.assertEqual(
							account["root_type"], "Asset" if number.startswith("25") else "Liability"
						)
			for column, root_type in (("Revenue Account", "Income"), ("Expense Account", "Expense")):
				if row[column]:
					self.assertEqual(self.accounts[row[column]]["root_type"], root_type)

	def test_every_goods_leaf_has_four_cases_with_matching_austrian_and_independent_german_rates(self):
		goods = self.leaves_in("Products")
		self.assertEqual(len(goods), 23)
		for name in goods:
			with self.subTest(group=name):
				row = self.defaults[name]
				self.assertEqual(
					set(self.assignments(row)),
					{"AT Verkauf", "DE OSS Verkauf", "AT Einkauf", "EU Waren Einkauf"},
				)
				rate = title_rate(row["AT Verkauf"])
				self.assertIn(rate, {Decimal(20), Decimal(10), Decimal(13), Decimal("4.9")})
				self.assertEqual(title_rate(row["AT Einkauf"]), rate)
				self.assertEqual(title_rate(row["EU Waren Einkauf"]), rate)
				self.assertIn(title_rate(row["DE OSS Verkauf"]), {Decimal(19), Decimal(7)})
		# Austrian reductions do not imply the German rate for the same goods.
		self.assertEqual(self.defaults["Arzneimittel"]["DE OSS Verkauf"], "DE OSS 19%")
		self.assertEqual(self.defaults["Brennholz"]["DE OSS Verkauf"], "DE OSS 7%")
		self.assertEqual(
			self.defaults["Milch & Milchmischgetränke (pflanzlich)"]["AT Verkauf"], "AT Verkauf 20%"
		)

	def test_sales_services_do_not_infer_supplier_rates_or_blanket_oss(self):
		services = [
			name for name in self.leaves_in("Services") if "Dienstleistungsbezug" not in self.ancestors(name)
		]
		self.assertEqual(len(services), 23)
		for name in services:
			with self.subTest(group=name):
				assignments = self.assignments(self.defaults[name])
				self.assertEqual(
					set(assignments),
					{"AT Verkauf", "DE OSS Verkauf"}
					if name == "Elektronische Publikation"
					else {"AT Verkauf"},
				)
				self.assertIn(
					title_rate(assignments["AT Verkauf"]), {Decimal(0), Decimal(10), Decimal(13), Decimal(20)}
				)
		self.assertEqual(self.defaults["Elektronische Publikation"]["DE OSS Verkauf"], "DE OSS 7%")
		self.assertIn("Services", self.ancestors("Speisen in der Gastronomie"))

	def test_service_purchase_and_special_cases_have_only_their_explicit_direction(self):
		purchase_services = self.leaves_in("Dienstleistungsbezug")
		self.assertEqual(len(purchase_services), 3)
		self.assertEqual(
			{title_rate(self.defaults[name]["AT Einkauf"]) for name in purchase_services},
			{Decimal(10), Decimal(13), Decimal(20)},
		)
		for name in purchase_services:
			assignments = self.assignments(self.defaults[name])
			self.assertEqual(set(assignments), {"AT Einkauf", "EU Dienstleistung Einkauf"})
			self.assertEqual(
				title_rate(assignments["AT Einkauf"]), title_rate(assignments["EU Dienstleistung Einkauf"])
			)
		self.assertEqual(set(self.leaves_in("Einkauf Sonderfälle")), set(SPECIAL_GROUPS))
		for name, expected in SPECIAL_GROUPS.items():
			self.assertEqual(self.assignments(self.defaults[name]), expected)
		for name, row in self.defaults.items():
			if name not in SPECIAL_GROUPS:
				self.assertFalse(row["RC Einkauf"] or row["DE Einkauf"], name)

	def test_mixed_parents_and_generic_standard_leaves_have_no_blanket_tax(self):
		for name, group in self.groups.items():
			if group["is_group"] or name in STANDARD_GROUPS:
				self.assertFalse(self.assignments(self.defaults.get(name, {})), name)
		used = {title for row in self.matrix for title in self.assignments(row).values()}
		self.assertEqual(len(used), 21)
		self.assertEqual(
			used,
			set(self.templates),
			"Every installed item tax template must be selectable through an explicit group",
		)


class GroupDocument:
	def __init__(self, spec):
		self.name = spec["item_group_name"]
		self.parent_item_group = spec["parent_item_group"]
		self.taxes = []
		self.item_group_defaults = []
		self.save = Mock()

	def get(self, field, default=None):
		return getattr(self, field, default)

	def append(self, field, values):
		getattr(self, field).append(frappe._dict(values))


class TestNativeGroupMatrixRoundTrip(MatrixDataTestCase):
	def test_imported_matrix_is_repeatable_and_native_erpnext_selects_all_125_assignments(self):
		company = "Matrix Austrian Company"
		groups = {spec["item_group_name"]: GroupDocument(spec) for spec in self.manifest}
		templates = {
			f"{title} - MATRIX": frappe._dict(
				name=f"{title} - MATRIX",
				title=title,
				company=company,
				disabled=0,
				taxes=[
					frappe._dict(tax_type=f"{number} - MATRIX", tax_rate=spec["rate"])
					for number in spec["account_numbers"]
				],
			)
			for title, spec in self.templates.items()
		}

		def get_value(doctype, filters, field="name", **kwargs):
			if doctype == "Tax Category":
				return 0 if field == "disabled" else filters
			if doctype == "Account":
				return (
					f"{filters['account_number']} - MATRIX"
					if filters["account_number"] in self.accounts
					else None
				)
			self.assertEqual(doctype, "Item Tax Template")
			if isinstance(filters, dict):
				doc = next(
					(
						doc
						for doc in templates.values()
						if all(doc.get(key) == value for key, value in filters.items())
					),
					None,
				)
			else:
				doc = templates.get(filters)
			return doc.get(field) if doc else None

		def exists(doctype, name):
			return name in groups if doctype == "Item Group" else name in LEGACY_TAX_CATEGORIES

		with patch.object(item_group_defaults, "frappe") as framework:
			framework.db.exists.side_effect = exists
			framework.db.get_value.side_effect = get_value
			framework.get_app_path.side_effect = lambda app, *parts: str(DATA_PATH.parent.joinpath(*parts))
			framework.get_doc.side_effect = lambda doctype, name: groups[name]
			item_group_defaults._assign_defaults(company)
			first = {name: [dict(row) for row in doc.taxes] for name, doc in groups.items()}
			self.assertEqual(sum(len(rows) for rows in first.values()), 125)
			save_counts = {name: doc.save.call_count for name, doc in groups.items()}
			item_group_defaults._assign_defaults(company)
			self.assertEqual({name: [dict(row) for row in doc.taxes] for name, doc in groups.items()}, first)
			self.assertEqual({name: doc.save.call_count for name, doc in groups.items()}, save_counts)
			framework.db.commit.assert_not_called()

		with patch.object(frappe, "logger", return_value=Mock()):
			from erpnext.stock import get_item_details

		def cached_value(doctype, name, fields):
			if doctype == "Account":
				self.assertEqual(fields, "company")
				return company
			self.assertEqual(doctype, "Item Tax Template")
			return [templates[name][field] for field in fields]

		with (
			patch.object(get_item_details.frappe, "get_cached_value", side_effect=cached_value),
			patch.object(
				get_item_details.frappe,
				"get_cached_doc",
				side_effect=lambda doctype, name: (
					groups[name] if doctype == "Item Group" else templates[name]
				),
			),
			patch(
				"frappe.utils.nestedset.get_ancestors_of",
				side_effect=lambda doctype, name: self.ancestors(name)[1:],
			),
		):
			for name, group in self.groups.items():
				if group["is_group"]:
					continue
				item = frappe._dict(item_group=name, taxes=[])
				for category in LEGACY_TAX_CATEGORIES:
					with self.subTest(group=name, category=category):
						ctx = frappe._dict(company=company, tax_category=category, posting_date="2026-10-08")
						selected = get_item_details.get_item_tax_template(ctx, item)
						wanted = self.defaults.get(name, {}).get(category)
						self.assertEqual(selected, f"{wanted} - MATRIX" if wanted else None)
						if wanted:
							self.assertEqual(
								get_item_details.get_item_tax_map(
									doc=ctx, tax_template=selected, as_json=False
								),
								{
									f"{number} - MATRIX": self.templates[wanted]["rate"]
									for number in CATEGORY_ACCOUNTS[category]
								},
							)
			# Another company's invoice cannot inherit these company-specific rows.
			self.assertIsNone(
				get_item_details.get_item_tax_template(
					frappe._dict(company="Other Company", tax_category="AT Verkauf"),
					frappe._dict(item_group="Arzneimittel", taxes=[]),
				)
			)
