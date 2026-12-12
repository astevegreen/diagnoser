"""Shared date parsing, compact YYYYMMDD normalization, and document-date detection."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, tzinfo
from pathlib import Path

_COMPACT_RE = re.compile(r"[0-9]{8}")
_ISO_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DOB_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:dob|date[\s_-]+of[\s_-]+birth|birth[\s_-]*date|born)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_DOC_DATE_RE = re.compile(
    r"(?<!\d)((?:19|20)[0-9]{2})(?:-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])|(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01]))(?!\d)"
)
_MIN_YEAR = 1900

# The zone a stored UTC stamp is read in to give its local day. None is the machine's own, the zone
# `date.today()` and the page's check-in days use; tests pin one.
LOCAL_ZONE: tzinfo | None = None


def local_day(stamp) -> str:
    """The local day (`YYYY-MM-DD`) of a stored stamp: "2026-12-06T02:00:00Z" is 5 Dec west of UTC.

    A value without a zone (a bare day, a naive time) is already a local day and keeps its first ten
    characters, as does one that isn't a time at all."""
    text = str(stamp or "")
    try:
        at = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text[:10]
    if at.tzinfo is None:
        return text[:10]
    return at.astimezone(LOCAL_ZONE).date().isoformat()


def is_iso_day(value: str | None) -> bool:
    """Whether `value` is a real calendar date in exact `YYYY-MM-DD` form."""
    if not isinstance(value, str) or not _ISO_DAY_RE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def normalize_compact_date(value: str | None) -> str | None:
    """Convert compact 8-digit `YYYYMMDD` to `YYYY-MM-DD` (even if invalid day, so calendar checks catch it).

    Returns `None` when empty or `None`, or the stripped input unchanged for any other shape.
    """
    if value is None:
        return None
    v = value.strip()
    if not v:
        return None
    if _COMPACT_RE.fullmatch(v):
        iso = f"{v[:4]}-{v[4:6]}-{v[6:8]}"
        try:
            date.fromisoformat(iso)
        except ValueError:
            return iso
        return iso
    return v


def normalize_valid_compact_date(value: str | None) -> str | None:
    """Convert compact 8-digit `YYYYMMDD` to `YYYY-MM-DD` only when it is a valid calendar date."""
    if isinstance(value, str):
        v = value.strip()
        if _COMPACT_RE.fullmatch(v):
            iso = f"{v[:4]}-{v[4:6]}-{v[6:8]}"
            return iso if is_iso_day(iso) else value
    return value


def resolve_date_form(form: dict, key: str) -> str:
    """Resolve paired `<input type="date" name="<key>">` + `<key>_partial` + `<key>_was_partial`."""
    exact = (form.get(key) or "").strip()
    partial = (form.get(f"{key}_partial") or "").strip()
    was_partial = (form.get(f"{key}_was_partial") or "").strip()
    if partial and partial != was_partial:
        return partial
    if exact:
        return exact
    return partial


def _find_valid_date(text: str) -> str | None:
    max_year = date.today().year + 1
    for m in _DOC_DATE_RE.finditer(text):
        y = int(m.group(1))
        if not (_MIN_YEAR <= y <= max_year):
            continue
        mo = int(m.group(2) or m.group(4))
        d = int(m.group(3) or m.group(5))
        try:
            parsed = date(y, mo, d)
        except ValueError:
            continue
        return parsed.isoformat()
    return None


def _scrub_candidate(text: str, scrub: Callable[[str], str] | None) -> str:
    if scrub is None:
        return text
    return scrub(scrub(text).replace("_", " "))


def detect_doc_date(
    filename: str | None,
    lines: list[str] | None = None,
    scrub: Callable[[str], str] | None = None,
) -> str | None:
    """Detect a plausible `YYYY-MM-DD` document date from header lines first, then filename segments.

    Scrubs candidates when `scrub` is provided and skips DOB-labelled lines and filename segments.
    """
    if lines:
        for raw_line in lines[:15]:
            if not raw_line:
                continue
            text = _scrub_candidate(raw_line, scrub)
            if _DOB_RE.search(text):
                continue
            found = _find_valid_date(text)
            if found:
                return found

    if filename:
        base = Path(filename).name
        candidates = [base] if base == filename else [base, filename]
        for part in candidates:
            text = _scrub_candidate(part, scrub)
            if _DOB_RE.search(text):
                continue
            found = _find_valid_date(text)
            if found:
                return found

    return None
