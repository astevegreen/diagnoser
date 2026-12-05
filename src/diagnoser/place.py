"""A row's place in its document, as every screen and the brief print it (PLAN §6.4, "Lines instead of pages").

A row of a PDF cites a page; a row of a text or tabular document cites a line,
or a run of lines (`line` to `line_end`, inclusive); a FHIR row neither. One
label for all of them: "page 3", "line 12", "lines 12-14", or "" when the row
cites nothing.
"""

from __future__ import annotations

import re


def _n(v) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 1 else None


def place(row) -> str:
    """The label for a mapping with `page`, `line` and `line_end` (any may be missing)."""
    get = row.get if hasattr(row, "get") else (lambda k: getattr(row, k, None))
    line, end = _n(get("line")), _n(get("line_end"))
    if line is not None:
        return f"lines {line}-{end}" if end is not None and end > line else f"line {line}"
    page = _n(get("page"))
    return f"page {page}" if page is not None else ""


_LINES = re.compile(r"\s*([1-9]\d{0,5})\s*(?:[-–]\s*([1-9]\d{0,5})\s*)?")


def parse_lines(text: str | None) -> tuple[int | None, int | None]:
    """`12` or `12-14` typed on a page -> (line, line_end); empty -> (None, None). ValueError for anything else."""
    if not (text or "").strip():
        return None, None
    m = _LINES.fullmatch(text)
    if not m:
        raise ValueError("not a line or a run of lines")
    line, end = int(m.group(1)), int(m.group(2)) if m.group(2) else None
    if end is not None and end < line:
        raise ValueError("the run of lines ends before it starts")
    return line, (end if end != line else None)
