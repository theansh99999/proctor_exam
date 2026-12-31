"""
core/csv_safe.py
----------------
Neutralise spreadsheet formulas in exported CSV.

A cell whose text starts with =, +, - or @ is a formula to Excel, LibreOffice and
Google Sheets. Candidate and assessment names are user-supplied, so a name like
`=HYPERLINK("http://evil.example","click")` runs when a teacher opens the export.
Prefixing the cell with an apostrophe makes the spreadsheet show the literal text
and evaluate nothing. Numbers are left alone: only strings are checked, and a
real number never starts with one of these characters.
"""
from typing import Any

FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def csv_cell(value: Any) -> Any:
    """Return a CSV-safe version of one cell."""
    if value is None:
        return ""
    if not isinstance(value, str):
        return value
    if value[:1] in FORMULA_PREFIXES:
        return "'" + value
    return value
