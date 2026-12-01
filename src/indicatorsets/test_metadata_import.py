from io import StringIO
from unittest.mock import MagicMock, patch

import requests
from django.conf import settings
from django.contrib import admin, messages
from django.contrib.auth.models import User
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from tablib import Dataset, InvalidDimensions

from alternative_interface.models import ExpressViewIndicator
from alternative_interface.resources import ExpressViewIndicatorResource
from base.import_warnings import ImportWarning
from datasources.admin import SourceSubdivisionAdmin
from datasources.models import SourceSubdivision
from datasources.tests import sources_dataset
from indicators.models import Indicator
from indicators.resources import IndicatorResource
from indicators.test_resources import indicators_dataset
from indicatorsets.metadata_import import (
    MetadataImportError,
    TabResult,
    import_metadata_from_admin,
    load_dataset,
    record_metadata_import,
    run_metadata_import,
    run_sections,
    split_failure_sections,
)
from indicatorsets.metadata_import import (
    run_metadata_import as real_run_metadata_import,
)
from indicatorsets.models import IndicatorSet, MetadataImportRun
from indicatorsets.test_resources import sets_dataset

URLS = settings.SPREADSHEET_URLS
DASHBOARD_HEADER = [
    "Menu Item",
    "Indicator Set",
    "Indicator Source",
    "Indicator Name",
    "Pathogen",
    "Indicator API name",
    "text for display legend",
    "tie together for scaling",
    "Display Order",
]
PREAMBLE = '"Dashboard config\nsecond line",,,,,,,,\n'


def dashboard_csv(*rows: dict) -> str:
    dataset = Dataset(headers=DASHBOARD_HEADER)
    for row in rows:
        dataset.append([row.get(column, "") for column in DASHBOARD_HEADER])
    return PREAMBLE + dataset.export("csv")


def dashboard_row(**overrides) -> dict:
    return {
        "Menu Item": "COVID-19",
        "Indicator Source": "chng",
        "Indicator Name": "smoothed_cli",
        "text for display legend": "CLI",
        "Display Order": "1",
        **overrides,
    }


def sheet_csvs(**overrides: str) -> dict[str, str]:
    csvs = {
        URLS["sources"]: sources_dataset({"source": "chng", "db_source": "chng"}).export("csv"),
        URLS["indicator_sets"]: sets_dataset({"indicator_set": "Delphi set"}).export("csv"),
        URLS["indicators"]: indicators_dataset(
            {"source": "chng", "indicator": "smoothed_cli", "indicator_set": "Delphi set"}
        ).export("csv"),
        URLS["express_view_indicators"]: dashboard_csv(dashboard_row()),
    }
    csvs.update({URLS[key]: value for key, value in overrides.items()})
    return csvs


def fake_fetch(csvs: dict[str, str]):
    fetched = []

    def fetch(url: str) -> str:
        fetched.append(url)
        value = csvs[url]
        if isinstance(value, Exception):
            raise value
        return value

    fetch.fetched = fetched
    return fetch


class MetadataImportTests(TestCase):
    def test_imports_tabs_in_order(self):
        results = run_metadata_import(fake_fetch(sheet_csvs()))

        self.assertEqual(
            [r.tab for r in results],
            ["sources", "indicator_sets", "indicators", "express_view_indicators"],
        )
        self.assertEqual([r.new for r in results], [1, 1, 1, 1])
        self.assertTrue(SourceSubdivision.objects.filter(name="chng").exists())
        self.assertTrue(IndicatorSet.objects.filter(name="Delphi set").exists())
        indicator = Indicator.objects.get(name="smoothed_cli")
        self.assertEqual(indicator.source.name, "chng")
        self.assertEqual(
            ExpressViewIndicator.objects.get().indicator_id, indicator.id
        )

    def test_download_failure_changes_nothing(self):
        existing = SourceSubdivision.objects.create(name="old_source")
        fetch = fake_fetch(sheet_csvs(indicators=requests.HTTPError("503")))

        with self.assertRaises(MetadataImportError):
            run_metadata_import(fetch)

        self.assertIn(URLS["sources"], fetch.fetched)
        self.assertEqual(list(SourceSubdivision.objects.all()), [existing])
        self.assertFalse(IndicatorSet.objects.exists())

    def test_row_error_rolls_back_everything(self):
        existing = SourceSubdivision.objects.create(name="old_source")
        failed = MagicMock()
        failed.has_errors.return_value = True
        failed.base_errors = []
        failed.row_errors.return_value = []

        with patch.object(IndicatorResource, "import_data", return_value=failed):
            with self.assertRaises(MetadataImportError):
                run_metadata_import(fake_fetch(sheet_csvs()))

        self.assertEqual(list(SourceSubdivision.objects.all()), [existing])
        self.assertFalse(IndicatorSet.objects.exists())
        self.assertFalse(Indicator.objects.exists())
        self.assertFalse(ExpressViewIndicator.objects.exists())

    def test_dashboard_preamble_skipped(self):
        dataset = load_dataset(
            '"Config text\nmore",,\nMenu Item,Indicator Set\nCOVID-19,X\n',
            "Menu Item",
        )

        self.assertEqual(dataset.headers, ["Menu Item", "Indicator Set", "_sheet_row"])
        self.assertEqual(dataset[0], ("COVID-19", "X", 3))

    def test_load_dataset_without_header_marker_keeps_all_rows(self):
        dataset = load_dataset("a,b\n1,2\n")

        self.assertEqual(dataset.headers, ["a", "b", "_sheet_row"])

    def test_load_dataset_numbers_rows_from_two(self):
        ds = load_dataset("a,b\n1,2\n3,4\n")
        self.assertEqual(ds["_sheet_row"], [2, 3])

    def test_load_dataset_counts_preamble_with_multiline_cell(self):
        ds = load_dataset(PREAMBLE + "Menu Item,x\nCOVID-19,1\n", "Menu Item")
        self.assertEqual(ds["_sheet_row"], [3])

    def test_load_dataset_pads_short_rows_and_keeps_sheet_row(self):
        ds = load_dataset("a,b,c\n1,2,3\n4\n5,6,7\n")
        self.assertEqual(ds[1], ("4", "", "", 3))
        self.assertEqual(ds["_sheet_row"], [2, 3, 4])

    def test_load_dataset_long_row_still_raises(self):
        with self.assertRaises(InvalidDimensions):
            load_dataset("a,b\n1,2,3\n")

    def test_long_row_aborts_import_as_unreadable_csv(self):
        csvs = sheet_csvs(sources="source,name\nx,y,z\n")
        with self.assertRaises(MetadataImportError) as caught:
            run_metadata_import(fake_fetch(csvs))
        self.assertIn("Could not read sources as CSV", str(caught.exception))

    def test_load_dataset_counts_empty_rows(self):
        ds = load_dataset("a,b\n1,2\n,\n3,4\n")
        self.assertEqual(ds["_sheet_row"], [2, 3, 4])

    def test_dashboard_rows_missing_from_sheet_are_deleted(self):
        run_metadata_import(fake_fetch(sheet_csvs()))
        self.assertEqual(ExpressViewIndicator.objects.count(), 1)

        results = run_metadata_import(
            fake_fetch(sheet_csvs(express_view_indicators=dashboard_csv()))
        )

        self.assertEqual(ExpressViewIndicator.objects.count(), 0)
        self.assertEqual(results[-1].deleted, 1)

    def test_dashboard_row_for_unknown_indicator_is_dropped(self):
        results = run_metadata_import(
            fake_fetch(
                sheet_csvs(
                    express_view_indicators=dashboard_csv(
                        dashboard_row(),
                        dashboard_row(**{"Indicator Name": "missing"}),
                    )
                )
            )
        )

        self.assertEqual(ExpressViewIndicator.objects.count(), 1)
        self.assertEqual(results[-1].new, 1)
        [w] = results[-1].warnings
        self.assertEqual(
            w.message,
            "Skipped dashboard row 'COVID-19': indicator chng/missing not found",
        )
        self.assertEqual((w.type, w.rows), ("unknown_indicator", (4,)))

    def test_dashboard_placeholder_rows_are_dropped_quietly(self):
        results = run_metadata_import(
            fake_fetch(
                sheet_csvs(
                    express_view_indicators=dashboard_csv(
                        dashboard_row(),
                        dashboard_row(**{"Indicator Source": "", "Indicator Name": ""}),
                        dashboard_row(**{"Indicator Source": "", "Indicator Name": "soon"}),
                        dashboard_row(**{"Indicator Name": ""}),
                    )
                )
            )
        )

        self.assertEqual(ExpressViewIndicator.objects.count(), 1)
        self.assertEqual(results[-1].warnings, [])

    def test_missing_indicators_column_rolls_back_earlier_tabs(self):
        existing = SourceSubdivision.objects.create(name="old_source")
        indicators = indicators_dataset(
            {"source": "chng", "indicator": "smoothed_cli", "indicator_set": "Delphi set"}
        )
        del indicators["show_in_epiportal"]

        with self.assertRaises(MetadataImportError) as caught:
            run_metadata_import(
                fake_fetch(sheet_csvs(indicators=indicators.export("csv")))
            )

        self.assertIn("indicators", str(caught.exception))
        self.assertIn("show_in_epiportal", str(caught.exception))
        self.assertEqual(list(SourceSubdivision.objects.all()), [existing])
        self.assertFalse(IndicatorSet.objects.exists())
        self.assertFalse(Indicator.objects.exists())
        self.assertFalse(ExpressViewIndicator.objects.exists())

    def test_missing_dashboard_column_aborts_and_keeps_dashboard(self):
        run_metadata_import(fake_fetch(sheet_csvs()))
        csv_text = dashboard_csv(dashboard_row()).replace(
            "Indicator Source", "Source"
        )

        with self.assertRaises(MetadataImportError) as caught:
            run_metadata_import(
                fake_fetch(sheet_csvs(express_view_indicators=csv_text))
            )

        self.assertIn("Indicator Source", str(caught.exception))
        self.assertEqual(ExpressViewIndicator.objects.count(), 1)

    def test_html_instead_of_csv_changes_nothing(self):
        existing = SourceSubdivision.objects.create(name="old_source")
        # The second line is wider than the first, which tablib rejects.
        html = (
            "<!DOCTYPE html><html><head>\n"
            '<meta name="viewport" content="width=device-width, initial-scale=1, '
            'maximum-scale=1"><title>Sign in</title></head>\n'
            "<body><p>Sign in</p></body></html>\n"
        )

        with self.assertRaises(MetadataImportError) as caught:
            run_metadata_import(fake_fetch(sheet_csvs(indicator_sets=html)))

        self.assertIn("Could not read indicator_sets as CSV", str(caught.exception))
        self.assertEqual(list(SourceSubdivision.objects.all()), [existing])
        self.assertFalse(IndicatorSet.objects.exists())

    def test_undecodable_download_changes_nothing(self):
        existing = SourceSubdivision.objects.create(name="old_source")
        error = UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

        with self.assertRaises(MetadataImportError) as caught:
            run_metadata_import(fake_fetch(sheet_csvs(sources=error)))

        self.assertIn("Could not read sources as CSV", str(caught.exception))
        self.assertEqual(list(SourceSubdivision.objects.all()), [existing])

    def test_validation_error_rolls_back_everything(self):
        existing = SourceSubdivision.objects.create(name="old_source")
        invalid = MagicMock()
        invalid.has_errors.return_value = False
        invalid.has_validation_errors.return_value = True
        invalid.base_errors = []
        invalid.row_errors.return_value = []
        invalid.invalid_rows = [MagicMock(number=1, error=ValidationError("bad"))]

        with patch.object(IndicatorResource, "import_data", return_value=invalid):
            with self.assertRaises(MetadataImportError) as caught:
                run_metadata_import(fake_fetch(sheet_csvs()))

        [(tab, failure)] = caught.exception.failures
        self.assertEqual((tab, failure.type, failure.rows), ("indicators", "row_failed", (2,)))
        self.assertIn("bad", failure.message)
        self.assertEqual(list(SourceSubdivision.objects.all()), [existing])
        self.assertFalse(IndicatorSet.objects.exists())

    def test_dashboard_validation_error_is_skipped_with_warning(self):
        with patch.object(
            ExpressViewIndicatorResource,
            "validate_instance",
            side_effect=ValidationError("bad order"),
        ):
            results = run_metadata_import(fake_fetch(sheet_csvs()))

        self.assertFalse(ExpressViewIndicator.objects.exists())
        self.assertEqual(len(results[-1].warnings), 1)
        warning = results[-1].warnings[0]
        self.assertIn("bad order", warning.message)
        self.assertEqual((warning.type, warning.rows), ("row_error", (3,)))

    def test_warnings_are_logged_in_full(self):
        sets = sets_dataset(
            {"indicator_set": "Delphi set"},
            *(
                row
                for i in range(25)
                for row in (
                    {"indicator_set": f"Set {i}", "pathogen": "RSV"},
                    {"indicator_set": f"Set {i}", "pathogen": "Flu"},
                )
            ),
        )

        with patch("indicatorsets.metadata_import.logger") as mock_logger:
            run_metadata_import(
                fake_fetch(sheet_csvs(indicator_sets=sets.export("csv")))
            )

        mock_logger.warning.assert_called_once()
        extra = mock_logger.warning.call_args.kwargs["extra"]
        self.assertEqual(extra["tab"], "indicator_sets")
        self.assertEqual(len(extra["warnings"]), 25)
        self.assertEqual(extra["warnings"][0]["type"], "duplicate_differs")
        self.assertEqual(extra["warnings"][0]["tab"], "indicator_sets")
        self.assertEqual(len(extra["warnings"][0]["rows"]), 2)
        logged = mock_logger.warning.call_args.args[2]
        self.assertEqual(len(logged.splitlines()), 25)
        self.assertTrue(logged.startswith("[rows "))


class ImportMetadataFromAdminTests(TestCase):
    def post(self):
        request = RequestFactory().post("/admin/")
        request.session = {}
        request._messages = FallbackStorage(request)
        request.user = User.objects.create_user("admin-user")
        return request

    def test_admin_button_redirects_to_saved_run(self):
        request = self.post()
        model_admin = SourceSubdivisionAdmin(SourceSubdivision, admin.site)

        with patch(
            "indicatorsets.metadata_import.run_metadata_import",
            return_value=[TabResult("sources", new=1)],
        ):
            response = import_metadata_from_admin(model_admin, request)

        run = MetadataImportRun.objects.get()
        self.assertEqual(
            response.url,
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk]),
        )
        self.assertEqual(run.triggered_by, request.user)
        self.assertEqual(run.source, MetadataImportRun.Source.ADMIN)
        self.assertEqual(
            [(m.level, m.message) for m in request._messages],
            [(messages.INFO, "Import succeeded with 0 warnings.")],
        )

    def test_admin_message_uses_singular_for_one_warning(self):
        request = self.post()
        model_admin = SourceSubdivisionAdmin(SourceSubdivision, admin.site)
        one = ImportWarning("unknown_set", "u", (2,))

        with patch(
            "indicatorsets.metadata_import.run_metadata_import",
            return_value=[TabResult("sources", warnings=[one])],
        ):
            import_metadata_from_admin(model_admin, request)

        self.assertEqual(
            [m.message for m in request._messages],
            ["Import succeeded with 1 warning."],
        )

    def test_admin_button_failure_redirects_to_failed_run(self):
        request = self.post()
        model_admin = SourceSubdivisionAdmin(SourceSubdivision, admin.site)

        with patch(
            "indicatorsets.metadata_import.run_metadata_import",
            side_effect=MetadataImportError("boom"),
        ):
            response = import_metadata_from_admin(model_admin, request)

        run = MetadataImportRun.objects.get()
        self.assertEqual(run.status, "failed")
        self.assertEqual(
            response.url,
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk]),
        )
        stored = list(request._messages)
        self.assertEqual(stored[0].level, messages.ERROR)
        self.assertEqual(stored[0].message, "Import failed; nothing was changed.")


class RunSectionsTests(TestCase):
    def test_run_sections_order_and_links(self):
        run = MetadataImportRun.objects.create(
            source="command",
            warnings=[
                {"tab": "indicators", "type": "duplicate_differs", "message": "d", "rows": []},
                {"tab": "indicators", "type": "unknown_set", "message": "u", "rows": [812]},
                {"tab": "sources", "type": "duplicate_differs", "message": "s", "rows": [2, 3]},
            ],
        )

        sections = run_sections(run)

        self.assertEqual([s.tab for s in sections], ["sources", "indicators"])
        self.assertEqual([s.count for s in sections], [1, 2])
        self.assertEqual(
            [g.type for g in sections[1].groups], ["unknown_set", "duplicate_differs"]
        )
        link = sections[1].groups[0].entries[0].rows[0]
        self.assertEqual(link.row, 812)
        self.assertTrue(link.url.endswith("#gid=968826094&range=A812"))

    def test_run_sections_without_usable_sheet_url_gives_unlinked_rows(self):
        run = MetadataImportRun.objects.create(
            source="command",
            warnings=[
                {"tab": "sources", "type": "unknown_set", "message": "a", "rows": [4]},
                {"tab": "indicators", "type": "unknown_set", "message": "b", "rows": [5]},
            ],
        )
        urls = {"indicators": "not a sheet url"}

        with override_settings(SPREADSHEET_URLS=urls):
            sections = run_sections(run)

        links = [s.groups[0].entries[0].rows[0] for s in sections]
        self.assertEqual([(l.row, l.url) for l in links], [(4, None), (5, None)])


class FailedRunSectionsTests(TestCase):
    def test_split_sections_separates_row_failed(self):
        run = MetadataImportRun.objects.create(
            source="command",
            status="failed",
            warnings=[
                {"tab": "sources", "type": "unknown_set", "message": "w", "rows": [4]},
                {"tab": "indicators", "type": "row_failed", "message": "f", "rows": [9]},
            ],
        )

        failures, others = split_failure_sections(run)

        self.assertEqual([s.tab for s in failures], ["indicators"])
        self.assertEqual([g.type for g in failures[0].groups], ["row_failed"])
        self.assertEqual([s.tab for s in others], ["sources"])


class MetadataImportRunAdminTests(TestCase):
    def setUp(self):
        self.client.force_login(
            User.objects.create_superuser("root", "root@example.com", "pw")
        )

    def test_run_page_shows_every_warning(self):
        run = MetadataImportRun.objects.create(
            source="command",
            warnings=[
                {"tab": "indicators", "type": "unknown_set", "message": f"set {i}", "rows": [i + 2]}
                for i in range(60)
            ],
        )

        response = self.client.get(
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
        )

        self.assertContains(response, "range=A", count=60)
        self.assertContains(response, "Unknown or hidden indicator set (60)")

    def test_run_page_escapes_messages(self):
        run = MetadataImportRun.objects.create(
            source="command",
            warnings=[
                {"tab": "sources", "type": "unknown_set", "message": "<b>x</b>", "rows": []}
            ],
        )

        response = self.client.get(
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
        )

        self.assertContains(response, "&lt;b&gt;x&lt;/b&gt;")
        self.assertNotContains(response, "<b>x</b>")

    def test_failed_run_page_shows_error_and_rollback_note(self):
        run = MetadataImportRun.objects.create(
            source="admin", status="failed", error="boom happened"
        )

        response = self.client.get(
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
        )

        self.assertContains(response, "boom happened")
        self.assertContains(response, "This import was rolled back")

    def test_failed_run_page_orders_error_failures_note_warnings(self):
        run = MetadataImportRun.objects.create(
            source="admin",
            status="failed",
            error="boom happened",
            warnings=[
                {"tab": "sources", "type": "unknown_set", "message": "EARLIER_WARNING", "rows": [4]},
                {"tab": "indicators", "type": "row_failed", "message": "FAILED_ROW", "rows": [9]},
            ],
        )

        html = self.client.get(
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
        ).content.decode()

        positions = [
            html.index(x)
            for x in ("boom happened", "FAILED_ROW", "This import was rolled back", "EARLIER_WARNING")
        ]
        self.assertEqual(positions, sorted(positions))

    def test_successful_run_page_shows_warning_count_per_tab(self):
        run = MetadataImportRun.objects.create(
            source="command",
            tabs=[{"tab": "sources", "new": 1, "updated": 0, "skipped": 0, "deleted": 0}],
            warnings=[
                {"tab": "sources", "type": "unknown_set", "message": "a", "rows": []},
                {"tab": "sources", "type": "unknown_kind", "message": "b", "rows": []},
            ],
        )

        response = self.client.get(
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
        )

        self.assertContains(response, "<th>Warnings</th>")
        self.assertContains(response, "<td>2</td>", html=True)

    def test_run_page_has_delete_link(self):
        run = MetadataImportRun.objects.create(source="command")

        response = self.client.get(
            reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
        )

        self.assertContains(
            response,
            reverse("admin:indicatorsets_metadataimportrun_delete", args=[run.pk]),
        )

    def test_run_cannot_be_added_or_edited(self):
        # The project's custom 403 handler renders with status 200, so check
        # the permissions the admin enforces rather than the response code.
        request = RequestFactory().get("/admin/")
        request.user = User.objects.get(username="root")
        model_admin = admin.site._registry[MetadataImportRun]
        run = MetadataImportRun.objects.create(source="command")

        self.assertFalse(model_admin.has_add_permission(request))
        self.assertFalse(model_admin.has_change_permission(request, run))
        self.assertTrue(model_admin.has_delete_permission(request, run))


TOO_LONG = "x" * 300


class RecordMetadataImportTests(TestCase):
    def test_record_saves_successful_run(self):
        run = record_metadata_import(source="command", fetch=fake_fetch(sheet_csvs()))

        self.assertEqual(run.status, "succeeded")
        self.assertEqual(
            [t["tab"] for t in run.tabs],
            ["sources", "indicator_sets", "indicators", "express_view_indicators"],
        )
        self.assertIsNotNone(run.finished_at)
        self.assertEqual(MetadataImportRun.objects.get(), run)

    def test_record_saves_warnings_with_rows(self):
        indicators = indicators_dataset(
            {"source": "chng", "indicator": "smoothed_cli", "indicator_set": "Delphi set"},
            {"source": "chng", "indicator": "typo_sig", "indicator_set": "Delphy set"},
        )

        run = record_metadata_import(
            source="command",
            fetch=fake_fetch(sheet_csvs(indicators=indicators.export("csv"))),
        )

        [w] = [w for w in run.warnings if w["type"] == "unknown_set"]
        self.assertEqual((w["tab"], w["rows"]), ("indicators", [3]))

    def test_record_saves_failed_run_with_every_failing_row(self):
        sets = sets_dataset(
            *({"indicator_set": f"Set {i}", "short_name": TOO_LONG} for i in range(7))
        )

        run = record_metadata_import(
            source="command", fetch=fake_fetch(sheet_csvs(indicator_sets=sets.export("csv")))
        )

        self.assertEqual(run.status, "failed")
        self.assertIn("indicator_sets", run.error)
        failed = [w for w in run.warnings if w["type"] == "row_failed"]
        self.assertEqual(len(failed), 7)
        self.assertEqual([w["rows"] for w in failed], [[n] for n in range(2, 9)])
        self.assertFalse(IndicatorSet.objects.exists())

    def test_row_failure_after_duplicates_names_sheet_row(self):
        sources = sources_dataset(
            {"source": "ght", "db_source": "ght"},
            {"source": "ght", "db_source": "ght"},
            {"source": "bad", "license": TOO_LONG},
        )

        run = record_metadata_import(
            source="command", fetch=fake_fetch(sheet_csvs(sources=sources.export("csv")))
        )

        [f] = [w for w in run.warnings if w["type"] == "row_failed"]
        self.assertEqual((f["tab"], f["rows"]), ("sources", [4]))

    def test_failed_run_keeps_earlier_tabs_warnings(self):
        sets = sets_dataset(
            {"indicator_set": "Delphi set", "pathogen": "RSV"},
            {"indicator_set": "Delphi set", "pathogen": "Flu"},
        )
        indicators = indicators_dataset(
            {"source": "chng", "indicator": "smoothed_cli", "indicator_set": "Delphi set"}
        )
        del indicators["show_in_epiportal"]

        run = record_metadata_import(
            source="command",
            fetch=fake_fetch(
                sheet_csvs(
                    indicator_sets=sets.export("csv"), indicators=indicators.export("csv")
                )
            ),
        )

        self.assertEqual(run.status, "failed")
        types = {(w["tab"], w["type"]) for w in run.warnings}
        self.assertIn(("indicator_sets", "duplicate_differs"), types)

    def test_download_failure_is_saved(self):
        run = record_metadata_import(
            source="command",
            fetch=fake_fetch(sheet_csvs(indicators=requests.ConnectionError("down"))),
        )

        self.assertEqual((run.status, run.warnings), ("failed", []))
        self.assertIn("Could not download indicators", run.error)

    def test_unexpected_error_marks_run_failed_and_raises(self):
        with patch(
            "indicatorsets.metadata_import.run_metadata_import",
            side_effect=RuntimeError("bug"),
        ):
            with self.assertRaises(RuntimeError):
                record_metadata_import(source="admin")

        run = MetadataImportRun.objects.get()
        self.assertEqual(run.status, "failed")
        self.assertIn("RuntimeError: bug", run.error)
        self.assertIsNotNone(run.finished_at)


class ImportMetadataCommandTests(TestCase):
    def test_command_saves_run_and_prints_rows(self):
        indicators = indicators_dataset(
            {"source": "chng", "indicator": "smoothed_cli", "indicator_set": "Delphi set"},
            {"source": "chng", "indicator": "typo_sig", "indicator_set": "Delphy set"},
        )
        out = StringIO()

        with patch(
            "indicatorsets.metadata_import.fetch_csv",
            fake_fetch(sheet_csvs(indicators=indicators.export("csv"))),
        ):
            call_command("import_metadata", stdout=out)

        run = MetadataImportRun.objects.get()
        self.assertEqual(run.source, "command")
        self.assertIn("indicators: [row 3] Unknown or hidden indicator set", out.getvalue())
        self.assertIn("indicators: 1 new, 0 updated, 1 skipped", out.getvalue())
        self.assertIn(f"Saved as metadata import #{run.pk}", out.getvalue())

    def test_command_failure_exits_non_zero_and_saves_run(self):
        indicators = indicators_dataset(
            {"source": "chng", "indicator": "smoothed_cli", "indicator_set": "Delphi set"}
        )
        del indicators["show_in_epiportal"]

        with patch(
            "indicatorsets.metadata_import.fetch_csv",
            fake_fetch(sheet_csvs(indicators=indicators.export("csv"))),
        ):
            with self.assertRaises(CommandError) as ctx:
                call_command("import_metadata", stdout=StringIO())

        run = MetadataImportRun.objects.get()
        self.assertEqual(run.status, "failed")
        self.assertIn(f"Saved as metadata import #{run.pk}", str(ctx.exception))
        self.assertIn(run.error, str(ctx.exception))
