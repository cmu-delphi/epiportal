from django.test import SimpleTestCase

from base.import_warnings import ImportWarning, rows_of, sheet_row, sheet_row_url


class ImportWarningTests(SimpleTestCase):
    def test_unknown_type_rejected(self):
        with self.assertRaises(ValueError):
            ImportWarning("nope", "msg")

    def test_to_dict(self):
        w = ImportWarning("unknown_set", "msg", (12, 14))
        self.assertEqual(
            w.to_dict("indicators"),
            {"tab": "indicators", "type": "unknown_set", "message": "msg", "rows": [12, 14]},
        )

    def test_sheet_row(self):
        self.assertEqual(sheet_row({"_sheet_row": "7"}), 7)
        self.assertIsNone(sheet_row({}))
        self.assertIsNone(sheet_row({"_sheet_row": ""}))

    def test_rows_of_drops_none(self):
        self.assertEqual(rows_of(3, None, 5), (3, 5))

    def test_sheet_row_url(self):
        url = sheet_row_url(
            "https://docs.google.com/spreadsheets/d/ABC123/export?format=csv&gid=968826094",
            812,
        )
        self.assertEqual(
            url,
            "https://docs.google.com/spreadsheets/d/ABC123/edit#gid=968826094&range=A812",
        )

    def test_sheet_row_url_rejects_published_url(self):
        with self.assertRaises(AttributeError):
            sheet_row_url(
                "https://docs.google.com/spreadsheets/d/e/2PACX-abc/pub?output=csv&gid=1",
                5,
            )
