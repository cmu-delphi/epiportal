"""Warnings raised while importing the metadata sheet, each tied to sheet rows."""

import re
from dataclasses import dataclass
from typing import Mapping
from urllib.parse import parse_qs, urlparse

# Column load_dataset appends: the real Google Sheet row of each record.
SHEET_ROW_COLUMN = "_sheet_row"

# Warning type -> group heading, in display order: data-dropping types first,
# duplicates (which drop nothing) last.
WARNING_TYPES: dict[str, str] = {
    "row_failed": "Rows that failed the import",
    "unknown_set": "Unknown or hidden indicator set",
    "unknown_source": "Unknown source",
    "unknown_kind": "Unknown kind",
    "unknown_indicator": "Dashboard indicator not found",
    "row_error": "Rows skipped because of errors",
    "unrecognised_value": "Unrecognised show_in_epiportal value (hidden)",
    "duplicate_differs": "Duplicate rows that differ (first row kept)",
}


@dataclass(frozen=True)
class ImportWarning:
    type: str
    message: str
    rows: tuple[int, ...] = ()

    def __post_init__(self):
        if self.type not in WARNING_TYPES:
            raise ValueError(f"Unknown import warning type: {self.type!r}")

    def to_dict(self, tab: str) -> dict:
        return {
            "tab": tab,
            "type": self.type,
            "message": self.message,
            "rows": list(self.rows),
        }


def sheet_row(row: Mapping) -> int | None:
    """The sheet row of an imported row, or None when it carries no row number."""
    value = row.get(SHEET_ROW_COLUMN)
    if value is None or value == "":
        return None
    return int(value)


def rows_of(*numbers: int | None) -> tuple[int, ...]:
    return tuple(number for number in numbers if number is not None)


def sheet_row_url(export_url: str, row: int) -> str:
    """Link to a row of the tab that export_url downloads."""
    spreadsheet_id = re.search(r"/spreadsheets/d/([\w-]+)/(?:export|edit)", export_url).group(1)
    gid = parse_qs(urlparse(export_url).query)["gid"][0]
    return (
        f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"
        f"/edit#gid={gid}&range=A{row}"
    )
