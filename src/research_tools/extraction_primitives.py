"""Pure extraction mechanics; no financial meaning, source choice or file IO.

These functions consume caller-selected literals/cells, never complete reports.
They do not create financial records, stable IDs or missing-value reasons.
"""
from __future__ import annotations

from decimal import Decimal
import re


def parse_number_literal(raw, *, decimal_separator=".", grouping_separator=","):
    """Recognize an entire literal under an explicit punctuation convention.

    Supports a leading sign (including Unicode minus), balanced negative
    parentheses, and a trailing percent sign. Percent digits are NOT divided
    by 100. Interior whitespace, currency symbols, footnotes and exponents
    are not stripped or guessed. A dash/blank is never a numeric zero or a
    statement that the company did not disclose a value. Original text stays
    byte-for-character intact in ``raw`` (decoding belongs to the caller).
    """
    if not isinstance(raw, str):
        raise TypeError("raw must be a string")
    if decimal_separator not in {".", ","}:
        raise ValueError("decimal_separator must be '.' or ','")
    if grouping_separator not in {None, ".", ",", " ", "\u00a0", "\u202f", "'"} or grouping_separator == decimal_separator:
        raise ValueError("grouping_separator must be distinct and explicitly supported")
    result = {"raw": raw, "status": "unrecognized", "decimal": None,
              "percent": False, "diagnostics": []}
    text = raw.strip()
    if not text:
        result["status"] = "blank"
        return result
    if text in {"-", "−", "—", "–"}:
        result["status"] = "marker"
        return result
    percent = text.endswith("%")
    if percent:
        text = text[:-1]
    negative_parentheses = text.startswith("(") and text.endswith(")")
    if negative_parentheses:
        text = text[1:-1]
    if "(" in text or ")" in text:
        result["diagnostics"].append("unbalanced_or_nested_parentheses")
        return result
    sign = ""
    if text[:1] in {"+", "-", "−"}:
        if negative_parentheses:
            result["diagnostics"].append("sign_inside_negative_parentheses")
            return result
        sign, text = text[0], text[1:]
    integer = r"[0-9]+"
    if grouping_separator is not None:
        integer = "(?:" + integer + "|[0-9]{1,3}(?:" + re.escape(grouping_separator) + r"[0-9]{3})+)"
    point = re.escape(decimal_separator)
    number = "(?:" + integer + "(?:" + point + r"[0-9]+)?|" + point + r"[0-9]+)"
    if not re.fullmatch(number, text):
        result["diagnostics"].append("literal_does_not_match_declared_number_convention")
        return result
    if grouping_separator is not None:
        text = text.replace(grouping_separator, "")
    text = text.replace(decimal_separator, ".")
    prefix = "-" if negative_parentheses or sign in {"-", "−"} else ""
    result.update(status="number", decimal=format(Decimal(prefix + text), "f"), percent=percent)
    return result


def table_span_layout(row_groups, *, max_slots=100_000):
    """Place caller-supplied cells within explicit HTML-style row groups.

    Input: list of groups, each a list of rows, each a list of dicts with unique
    ``cell_id`` and optional ``rowspan``/``colspan`` (integer or ASCII digits).
    Missing/None spans mean one; rowspan zero covers the remaining actual rows
    in that group. Columns and table-global rows are zero-based, ends exclusive.
    Gaps are not invented cells. Overlap, invalid spans and extension beyond a
    supplied group fail explicitly; this is not browser table repair or CSS
    layout. Caller keeps the cell IDs bound to original text and DOM locators.
    """
    if type(max_slots) is not int or max_slots < 1:
        raise ValueError("max_slots must be a positive integer")
    if not isinstance(row_groups, list):
        raise TypeError("row_groups must be an explicit list")
    placements, seen = [], set()
    row_offset = slots = width = 0

    def span(cell, name, minimum):
        value = cell.get(name)
        if value is None:
            return 1
        if isinstance(value, str) and re.fullmatch(r"[0-9]+", value):
            value = int(value)
        if type(value) is not int or value < minimum:
            raise ValueError(f"{cell['cell_id']}: invalid {name}")
        return value

    for group_index, group in enumerate(row_groups):
        if not isinstance(group, list):
            raise TypeError("each row group must be a list")
        occupied = set()
        for row_index, row in enumerate(group):
            if not isinstance(row, list):
                raise TypeError("each row must be a list of cells")
            column = 0
            for cell in row:
                if not isinstance(cell, dict) or not isinstance(cell.get("cell_id"), str) or not cell["cell_id"]:
                    raise ValueError("each cell requires a nonempty cell_id")
                cell_id = cell["cell_id"]
                if cell_id in seen:
                    raise ValueError(f"duplicate cell_id: {cell_id}")
                seen.add(cell_id)
                height = span(cell, "rowspan", 0) or len(group) - row_index
                length = span(cell, "colspan", 1)
                if row_index + height > len(group):
                    raise ValueError(f"{cell_id}: rowspan extends beyond supplied row group")
                slots += height * length
                if slots > max_slots:
                    raise ValueError("expanded table exceeds max_slots")
                while (row_index, column) in occupied:
                    column += 1
                for r in range(row_index, row_index + height):
                    for c in range(column, column + length):
                        if (r, c) in occupied:
                            raise ValueError(f"{cell_id}: overlapping cell spans")
                        occupied.add((r, c))
                placements.append({"cell_id": cell_id, "group": group_index,
                                   "row": row_offset + row_index, "row_end": row_offset + row_index + height,
                                   "column": column, "column_end": column + length})
                column += length
                width = max(width, column)
        row_offset += len(group)
    return {"scope": "explicit_cell_spans_only", "row_count": row_offset,
            "column_count": width, "placements": placements}
