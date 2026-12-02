"""Import every tab of the metadata sheet in one ordered, atomic run.

The tabs depend on each other (an indicator names its set and source, a
dashboard row names an indicator), so they are imported in that order inside
one transaction: a failure anywhere leaves the database exactly as it was.
"""

import csv
import logging
import traceback
from dataclasses import dataclass, field
from io import StringIO
from typing import Callable, Container

import requests
import tablib
from django.conf import settings
from django.contrib import messages
from django.utils import timezone
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from import_export.results import RowResult

from base.import_warnings import (
    SHEET_ROW_COLUMN,
    WARNING_TYPES,
    ImportWarning,
    rows_of,
    sheet_row,
    sheet_row_url,
)
from alternative_interface.resources import ExpressViewIndicatorResource
from datasources.resources import SourceSubdivisionResource
from indicators.resources import IndicatorResource
from indicatorsets.models import MetadataImportRun
from indicatorsets.resources import IndicatorSetResource

logger = logging.getLogger(__name__)

# (settings key, resource class, first header cell when the tab has a preamble)
TABS = (
    ("sources", SourceSubdivisionResource, None),
    ("indicator_sets", IndicatorSetResource, None),
    ("indicators", IndicatorResource, None),
    ("express_view_indicators", ExpressViewIndicatorResource, "Menu Item"),
)


@dataclass
class TabResult:
    tab: str
    new: int = 0
    updated: int = 0
    skipped: int = 0
    deleted: int = 0
    warnings: list[ImportWarning] = field(default_factory=list)


class MetadataImportError(Exception):
    def __init__(
        self,
        message: str,
        *,
        results: list[TabResult] = (),
        failures: list[tuple[str, ImportWarning]] = (),
    ):
        super().__init__(message)
        self.results = list(results)
        self.failures = list(failures)


def fetch_csv(url: str) -> str:
    response = requests.get(url, timeout=(5, 30))
    response.raise_for_status()
    return response.content.decode("utf-8")


def load_dataset(csv_text: str, header_first_cell: str | None = None) -> tablib.Dataset:
    """Parse CSV text into a dataset, dropping any preamble before the header row.

    The last column, SHEET_ROW_COLUMN, holds each record's real sheet row. The
    preamble may hold multi-line quoted cells, so records are counted by
    parsing rather than by counting lines.
    """
    # Parse with csv, not tablib: the preamble's width differs from the
    # table's, which tablib rejects.
    records = list(csv.reader(StringIO(csv_text)))
    header_index = 0
    if header_first_cell is not None:
        for header_index, record in enumerate(records):
            if record and record[0] == header_first_cell:
                break
        else:
            raise MetadataImportError(
                f"Header row starting with {header_first_cell!r} not found"
            )
    if header_index >= len(records):
        return tablib.Dataset()
    dataset = tablib.Dataset(headers=[*records[header_index], SHEET_ROW_COLUMN])
    for position, record in enumerate(
        records[header_index + 1 :], start=header_index + 2
    ):
        if record:
            # Like tablib's own CSV loader, pad rows shorter than the header.
            padding = [""] * (len(dataset.headers) - 1 - len(record))
            dataset.append([*record, *padding, position])
    return dataset


def run_metadata_import(
    fetch: Callable[[str], str] = fetch_csv,
) -> list[TabResult]:
    # Download everything before writing anything.
    datasets = {}
    for tab, _resource_class, header_first_cell in TABS:
        try:
            csv_text = fetch(settings.SPREADSHEET_URLS[tab])
            datasets[tab] = load_dataset(csv_text, header_first_cell)
        except requests.RequestException as e:
            logger.exception("Spreadsheet download failed", extra={"tab": tab})
            raise MetadataImportError(f"Could not download {tab}: {e!r}") from e
        except (UnicodeDecodeError, csv.Error, tablib.InvalidDimensions) as e:
            # E.g. an HTML login page served after a sharing change.
            logger.exception("Spreadsheet is not valid CSV", extra={"tab": tab})
            raise MetadataImportError(f"Could not read {tab} as CSV: {e!r}") from e

    results = []
    with transaction.atomic():
        for tab, resource_class, _header_first_cell in TABS:
            resource = resource_class()
            result = resource.import_data(
                datasets[tab],
                dry_run=False,
                raise_errors=False,
                collect_failed_rows=True,
            )
            if result.has_errors() or result.has_validation_errors():
                message, failures = _failures(tab, result, datasets[tab])
                raise MetadataImportError(
                    message,
                    results=[
                        *results,
                        TabResult(tab=tab, warnings=list(resource.warnings)),
                    ],
                    failures=failures,
                )
            results.append(
                TabResult(
                    tab=tab,
                    new=result.totals[RowResult.IMPORT_TYPE_NEW],
                    updated=result.totals[RowResult.IMPORT_TYPE_UPDATE],
                    skipped=result.totals[RowResult.IMPORT_TYPE_SKIP],
                    deleted=resource.deleted_count,
                    warnings=list(resource.warnings),
                )
            )
    for r in results:
        if r.warnings:
            logger.warning(
                "Metadata import warnings for %s:\n%s",
                r.tab,
                "\n".join(_log_line(w) for w in r.warnings),
                extra={"tab": r.tab, "warnings": [w.to_dict(r.tab) for w in r.warnings]},
            )
    return results


def _log_line(warning: ImportWarning) -> str:
    if not warning.rows:
        return warning.message
    return f"[rows {', '.join(map(str, warning.rows))}] {warning.message}"


def _failures(
    tab: str, result, dataset: tablib.Dataset
) -> tuple[str, list[tuple[str, ImportWarning]]]:
    """The failure message and one row_failed entry per failing row.

    invalid_rows are numbered by position in the imported (deduplicated)
    dataset, whose rows carry the real sheet row.
    """
    lines = [f"Import of {tab} failed; nothing was changed."]
    lines.extend(repr(error.error) for error in result.base_errors)
    failures = []
    for _index, errors in result.row_errors():
        for error in errors:
            failures.append(
                (
                    tab,
                    ImportWarning(
                        "row_failed", repr(error.error), rows_of(sheet_row(error.row))
                    ),
                )
            )
    for invalid_row in result.invalid_rows:
        position = invalid_row.number - 1
        number = None
        if 0 <= position < len(dataset):
            number = sheet_row(dict(zip(dataset.headers, dataset[position])))
        failures.append(
            (
                tab,
                ImportWarning(
                    "row_failed", repr(invalid_row.error), rows_of(number)
                ),
            )
        )
    return "\n".join(lines), failures


def record_metadata_import(
    *, source: str, user=None, fetch: Callable[[str], str] | None = None
) -> MetadataImportRun:
    """Run the import and save the outcome, outside the import's transaction."""
    run = MetadataImportRun.objects.create(source=source, triggered_by=user)
    try:
        results = run_metadata_import(fetch or fetch_csv)
    except MetadataImportError as e:
        run.status = MetadataImportRun.Status.FAILED
        run.error = str(e)
        run.warnings = [w.to_dict(tab) for tab, w in e.failures] + _warning_dicts(
            e.results
        )
    except Exception as e:
        run.status = MetadataImportRun.Status.FAILED
        run.error = "".join(traceback.format_exception_only(e)).strip()
        run.finished_at = timezone.now()
        run.save()
        raise
    else:
        run.status = MetadataImportRun.Status.SUCCEEDED
        run.tabs = [
            {
                "tab": r.tab,
                "new": r.new,
                "updated": r.updated,
                "skipped": r.skipped,
                "deleted": r.deleted,
            }
            for r in results
        ]
        run.warnings = _warning_dicts(results)
    run.finished_at = timezone.now()
    run.save()
    return run


def _warning_dicts(results: list[TabResult]) -> list[dict]:
    return [w.to_dict(r.tab) for r in results for w in r.warnings]


def format_run(run: MetadataImportRun) -> list[str]:
    lines = [
        f"{t['tab']}: {t['new']} new, {t['updated']} updated, "
        f"{t['skipped']} skipped, {t['deleted']} deleted"
        for t in run.tabs
    ]
    lines += format_warning_lines(run)
    lines.append(f"Saved as metadata import #{run.pk}")
    return lines


def format_warning_lines(run: MetadataImportRun) -> list[str]:
    lines = []
    for w in run.warnings:
        rows = f"[row {', '.join(str(n) for n in w['rows'])}] " if w["rows"] else ""
        lines.append(f"{w['tab']}: {rows}{w['message']}")
    return lines


@dataclass
class RowLink:
    row: int
    url: str | None


@dataclass
class WarningEntry:
    message: str
    rows: list[RowLink]


@dataclass
class WarningGroup:
    type: str
    label: str
    entries: list[WarningEntry]


@dataclass
class TabSection:
    tab: str
    count: int
    groups: list[WarningGroup]


def _row_link(tab: str, row: int) -> RowLink:
    try:
        return RowLink(row, sheet_row_url(settings.SPREADSHEET_URLS[tab], row))
    except (KeyError, AttributeError):
        return RowLink(row, None)


def run_sections(
    run: MetadataImportRun, types: Container[str] | None = None
) -> list[TabSection]:
    """The run's warnings by tab, then by type, with each row linked to its sheet row.

    types limits the result to those warning types (all when None).
    """
    sections = []
    for tab, _resource, _header in TABS:
        in_tab = [
            w
            for w in run.warnings
            if w["tab"] == tab and (types is None or w["type"] in types)
        ]
        groups = []
        for warning_type, label in WARNING_TYPES.items():
            entries = [
                WarningEntry(w["message"], [_row_link(tab, r) for r in w["rows"]])
                for w in in_tab
                if w["type"] == warning_type
            ]
            if entries:
                groups.append(WarningGroup(warning_type, label, entries))
        if groups:
            sections.append(TabSection(tab, len(in_tab), groups))
    return sections


def split_failure_sections(
    run: MetadataImportRun,
) -> tuple[list[TabSection], list[TabSection]]:
    """A run's row_failed sections, then its remaining warning sections."""
    others = [t for t in WARNING_TYPES if t != "row_failed"]
    return run_sections(run, {"row_failed"}), run_sections(run, others)


def import_metadata_from_admin(admin_instance, request) -> HttpResponse:
    run = record_metadata_import(source=MetadataImportRun.Source.ADMIN, user=request.user)
    if run.status == MetadataImportRun.Status.SUCCEEDED:
        count = run.warning_count
        admin_instance.message_user(
            request,
            f"Import succeeded with {count} warning{'' if count == 1 else 's'}.",
            level=messages.INFO,
        )
    else:
        admin_instance.message_user(
            request, "Import failed; nothing was changed.", level=messages.ERROR
        )
    return redirect(
        reverse("admin:indicatorsets_metadataimportrun_change", args=[run.pk])
    )
