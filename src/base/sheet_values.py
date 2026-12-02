import re
from dataclasses import dataclass

import tablib
from django.db.models import Max
from epiweeks import Week, Year

from base.import_warnings import ImportWarning, SHEET_ROW_COLUMN, rows_of, sheet_row
from base.models import GeographicScope, Geography, Pathogen, SeverityPyramidRung
from base.resources import get_geographic_mapping_by_name

ISO_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[ T].*)?$")
EPIWEEK_RE = re.compile(r"^(\d{4})(?:-?[wW](\d{1,2})|(\d{2}))$")


def parse_bool(value) -> bool:
    return str(value).strip().lower() == "true"


def is_unrecognised_bool(value) -> bool:
    """True for a non-empty value other than TRUE/FALSE, which parse_bool reads as False."""
    text = str(value or "").strip().lower()
    return bool(text) and text not in ("true", "false")


def normalize_sheet_date(value: str | None) -> str:
    """Return an ISO date for dates and epiweeks (CDC Sunday start); other text is kept."""
    text = (value or "").strip()
    iso_match = ISO_DATE_RE.match(text)
    if iso_match:
        return iso_match.group(1)
    epiweek_match = EPIWEEK_RE.match(text)
    if epiweek_match:
        year = int(epiweek_match.group(1))
        week = int(epiweek_match.group(2) or epiweek_match.group(3))
        if 1 <= week <= Year(year).totalweeks():
            return Week(year, week).startdate().isoformat()
    return text


def split_list(value: str | None) -> list[str]:
    return [item.strip() for item in (value or "").split(",") if item.strip()]


def strip_column(dataset: tablib.Dataset, column: str) -> None:
    """Strip the values of one column in place, keeping its position."""
    if column not in (dataset.headers or []):
        raise ValueError(f"Column {column!r} is missing from the sheet")
    index = dataset.headers.index(column)
    values = [(value or "").strip() for value in dataset[column]]
    del dataset[column]
    dataset.insert_col(index, values, header=column)


@dataclass(frozen=True)
class DuplicateRows:
    key: str
    kept_row: int | None
    ignored_rows: tuple[int, ...]


def drop_duplicate_rows(dataset: tablib.Dataset, key_column: str) -> list[DuplicateRows]:
    """
    Keep the first row per key and drop later ones in place.

    Returns one entry per key whose later rows differed from the first one
    (compared without the sheet row number), with the sheet rows involved.
    Rows with an empty key are left alone.
    """
    headers = dataset.headers
    key_index = headers.index(key_column)
    row_index = headers.index(SHEET_ROW_COLUMN) if SHEET_ROW_COLUMN in headers else None

    def content(row: tuple) -> tuple:
        return tuple(v for i, v in enumerate(row) if i != row_index)

    def number(row: tuple) -> int | None:
        return None if row_index is None else sheet_row({SHEET_ROW_COLUMN: row[row_index]})

    first_rows: dict[str, tuple] = {}
    differing: dict[str, list[int]] = {}
    keep: list[tuple] = []
    for row in dataset:
        row = tuple(row)
        key = row[key_index]
        if not key:
            keep.append(row)
        elif key not in first_rows:
            first_rows[key] = row
            keep.append(row)
        elif content(row) != content(first_rows[key]):
            differing.setdefault(key, []).extend(rows_of(number(row)))
    dataset.wipe()
    dataset.headers = headers
    for row in keep:
        dataset.append(row)
    return [
        DuplicateRows(key, number(first_rows[key]), tuple(rows))
        for key, rows in differing.items()
    ]


def duplicate_warning(label: str, duplicate: DuplicateRows) -> ImportWarning:
    """The warning for a key whose later rows differ from the kept first row."""
    message = f"Duplicate {label} rows differ: {duplicate.key}"
    if duplicate.kept_row is not None:
        ignored = ", ".join(map(str, duplicate.ignored_rows))
        noun = "row" if len(duplicate.ignored_rows) == 1 else "rows"
        message += f" (kept row {duplicate.kept_row}; ignored {noun} {ignored})"
    return ImportWarning(
        "duplicate_differs",
        message,
        rows_of(duplicate.kept_row, *duplicate.ignored_rows),
    )


def pathogen_ids(value: str, used_in: str) -> str:
    ids = []
    for name in split_list(value):
        pathogen, _ = Pathogen.objects.get_or_create(
            name=name,
            used_in=used_in,
            defaults={"display_name": name},
        )
        ids.append(pathogen.id)
    return ",".join(map(str, ids))


def geography_ids(value: str, used_in: str) -> str:
    ids = []
    for name in split_list(value):
        defaults = {"used_in": used_in}
        result = get_geographic_mapping_by_name(name)
        if result:
            name, mapping = result
            defaults.update(mapping)
        else:
            max_order = Geography.objects.filter(used_in=used_in).aggregate(
                Max("display_order_number")
            )["display_order_number__max"]
            defaults["display_order_number"] = (max_order or 0) + 1
        geography, _ = Geography.objects.get_or_create(
            name=name, used_in=used_in, defaults=defaults
        )
        ids.append(geography.id)
    return ",".join(map(str, ids))


def severity_pyramid_rung_ids(
    value: str, used_in: str, empty_as_na: bool = False
) -> str:
    names = split_list(value)
    if not names and empty_as_na:
        names = ["N/A"]
    ids = []
    for name in names:
        rung, _ = SeverityPyramidRung.objects.get_or_create(
            name=name,
            used_in=used_in,
            defaults={"display_name": name if name == "N/A" else name.capitalize()},
        )
        ids.append(rung.id)
    return ",".join(map(str, ids))


def geographic_scope_id(value: str, used_in: str) -> int | None:
    name = (value or "").strip()
    if not name:
        return None
    scope, _ = GeographicScope.objects.get_or_create(name=name, used_in=used_in)
    return scope.id
