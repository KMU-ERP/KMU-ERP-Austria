from __future__ import annotations

import csv
import io
import unittest
import zipfile
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
from types import SimpleNamespace

from kmu_erp_austria.bmd_export.services.constants import DEFAULT_COLUMNS, FIELD_REGISTRY
from kmu_erp_austria.bmd_export.services.csv_renderer import render_csv
from kmu_erp_austria.bmd_export.services.models import AttachmentPayload
from kmu_erp_austria.bmd_export.services.package import build_zip


class TestBMDCSVAndPackage(unittest.TestCase):
	def profile(self, columns=("satzart", "konto", "betrag", "dokument", "text"), **overrides):
		return SimpleNamespace(
			**{
				"columns": [SimpleNamespace(field_name=name) for name in columns],
				"delimiter": ";",
				"line_ending": "CRLF",
				"date_format": "%d.%m.%Y",
				"decimal_separator": ",",
				"encoding": "utf-8-sig",
				"money_precision": 2,
				"tax_rate_precision": 3,
				"exchange_rate_precision": 8,
				"quantity_precision": 6,
				**overrides,
			},
		)

	def test_csv_has_bom_crlf_decimal_and_sanitized_text(self):
		content = render_csv(
			[{"satzart": 0, "konto": "200000", "betrag": "1200", "text": "A;B\nC"}],
			self.profile(),
		)
		self.assertTrue(content.startswith(b"\xef\xbb\xbf"))
		self.assertIn(b"\r\n", content)
		self.assertIn(b"1200,00", content)
		self.assertIn(b"A,B C", content)

	def test_all_numeric_columns_use_comma_and_keep_identifiers_and_dates_aligned(self):
		values = {
			"satzart": 0,
			"buchcode": 2,
			"konto": "0000300000",
			"gkonto": "005000",
			"belegnr": "0000123",
			"extbelegnr": "001.02",
			"steuercode": "0002",
			"kost": "0010",
			"komengenr": "000007",
			"uva-korrperiode": "202604",
			"buchdatum": datetime(2026, 10, 7, 17, 45),
			"belegdatum": date(2026, 9, 29),
			"betrag": Decimal("1234.565"),
			"steuer": Decimal("-3.985"),
			"fwbetrag": Decimal("9876.545"),
			"fwsteuer": Decimal("-5.595"),
			"kobetrag": Decimal("-33.545"),
			"prozent": Decimal("7.1235"),
			"fwkurs": Decimal("1.123456785"),
			"komenge": Decimal("2.1234565"),
			"text": 'A;B "Waren", C\nD',
		}
		expected_numeric = {
			"betrag": "1234,57",
			"steuer": "-3,99",
			"fwbetrag": "9876,55",
			"fwsteuer": "-5,60",
			"kobetrag": "-33,55",
			"prozent": "7,124",
			"fwkurs": "1,12345679",
			"komenge": "2,123457",
		}
		self.assertEqual(
			set(expected_numeric),
			{name for name, field in FIELD_REGISTRY.items() if field.field_type == "decimal"},
		)
		for columns in (DEFAULT_COLUMNS, ("satzart", *reversed(DEFAULT_COLUMNS[1:-1]), "text")):
			with self.subTest(columns=columns):
				content = render_csv([values], self.profile(columns))
				parsed = list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
				self.assertEqual(parsed[0], list(columns))
				self.assertEqual(len(parsed[1]), len(columns))
				row = dict(zip(parsed[0], parsed[1], strict=True))
				for column, expected in expected_numeric.items():
					with self.subTest(column=column):
						self.assertEqual(row[column], expected)
						self.assertEqual(
							Decimal(row[column].replace(",", ".")), Decimal(expected.replace(",", "."))
						)
				self.assertEqual(row["satzart"], "0")
				self.assertEqual(row["buchcode"], "2")
				for column in (
					"konto",
					"gkonto",
					"belegnr",
					"extbelegnr",
					"steuercode",
					"kost",
					"komengenr",
					"uva-korrperiode",
				):
					self.assertEqual(row[column], values[column])
				self.assertEqual(row["buchdatum"], "07.10.2026")
				self.assertEqual(row["belegdatum"], "29.09.2026")
				self.assertEqual(row["text"], 'A,B "Waren", C D')
				self.assertEqual(row["dokument"], "")

	def test_zero_and_missing_numbers_remain_distinct_for_every_decimal_column(self):
		expected_zero = {
			"betrag": "0,00",
			"steuer": "0,00",
			"fwbetrag": "0,00",
			"fwsteuer": "0,00",
			"kobetrag": "0,00",
			"prozent": "0,000",
			"fwkurs": "0,00000000",
			"komenge": "0,000000",
		}
		rows = [{"satzart": 0, **dict.fromkeys(expected_zero, 0)}, {"satzart": 5, "dokument": "Beleg.pdf"}]
		content = render_csv(rows, self.profile(DEFAULT_COLUMNS))
		booking, document = list(csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
		for column, expected in expected_zero.items():
			with self.subTest(column=column):
				self.assertEqual(booking[column], expected)
				self.assertEqual(document[column], "")
		self.assertEqual(document["satzart"], "5")
		self.assertEqual(document["dokument"], "Beleg.pdf")
		self.assertEqual(document["belegdatum"], "")

	def test_custom_precisions_and_decimal_point_profiles_are_honored(self):
		money_columns = ("betrag", "steuer", "fwbetrag", "fwsteuer", "kobetrag")
		values = {
			**dict.fromkeys(money_columns, Decimal("3.985")),
			"satzart": 0,
			"prozent": Decimal("7.12345"),
			"fwkurs": Decimal("1.12345678905"),
			"komenge": Decimal("2.12345"),
		}
		for separator, expected in (
			(
				",",
				{
					**dict.fromkeys(money_columns, "4"),
					"prozent": "7,12",
					"fwkurs": "1,1234567891",
					"komenge": "2,123",
				},
			),
			(
				".",
				{
					**dict.fromkeys(money_columns, "4"),
					"prozent": "7.12",
					"fwkurs": "1.1234567891",
					"komenge": "2.123",
				},
			),
		):
			with self.subTest(separator=separator):
				profile = self.profile(
					DEFAULT_COLUMNS,
					decimal_separator=separator,
					money_precision=0,
					tax_rate_precision=2,
					exchange_rate_precision=10,
					quantity_precision=3,
				)
				content = render_csv([values], profile)
				row = next(csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
				self.assertEqual({column: row[column] for column in expected}, expected)

	def test_zip_is_flat_and_reproducible(self):
		attachment = AttachmentPayload(
			export_name="AR-1.pdf",
			content=b"%PDF-test",
			sha256=sha256(b"%PDF-test").hexdigest(),
			source_file="FILE-1",
			mime_type="application/pdf",
		)
		first = build_zip("buchungen.csv", b"satzart\r\n0\r\n", [attachment])
		second = build_zip("buchungen.csv", b"satzart\r\n0\r\n", [attachment])
		self.assertEqual(first, second)
		with zipfile.ZipFile(io.BytesIO(first)) as archive:
			self.assertEqual(archive.namelist(), ["buchungen.csv", "AR-1.pdf"])
			self.assertTrue(all("/" not in name for name in archive.namelist()))


if __name__ == "__main__":
	unittest.main()
