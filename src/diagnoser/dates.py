"""Shared date parsing, compact YYYYMMDD normalization, and document-date detection."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, tzinfo
from pathlib import Path

_COMPACT_RE = re.compile(r"[0-9]{8}")
_ISO_DAY_RE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_DOB_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:dob|date[\s_-]+of[\s_-]+birth|birth[\s_-]*date|born|d\.\s?o\.\s?b)(?![A-Za-z0-9])",
    re.IGNORECASE,
)
# A date stands alone: no letter or digit next to it, so the digits inside an accession or scan number
# ("A20250314", "20250314B") are never a date. An underscore or dash is a separator, as in a file name.
_DAY = r"((?:19|20)[0-9]{2})(?:-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])|(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01]))"
_DOC_DATE_RE = re.compile(rf"(?<![A-Za-z0-9]){_DAY}(?![A-Za-z0-9])")
# In a file name only: the date may touch a word that names a kind of document ("labs20250314", "20250314LabReport").
# The whole run of letters must be such words, so an ID's prefix ("A", "ACC", "ref", "MRN", "scan") never counts.
_DOC_WORDS = r"(?:blood|work|labs?|tests?|results?|reports?|panels?|visits?|notes?|summary|letters?)+"
_GLUED_DATE_RE = re.compile(
    rf"(?:(?<![A-Za-z0-9])|(?<![A-Za-z0-9])(?P<word>{_DOC_WORDS})){_DAY}(?:(?![A-Za-z0-9])|{_DOC_WORDS}(?![A-Za-z0-9]))",
    re.IGNORECASE,
)
# What may stand between a label and its date: marks, a time of day and a few words. Never another number, so a date
# in a shape that isn't read here ("Collected: 03/14/2025") doesn't pass its label on to the next one.
_LABEL_GAP = r"(?:[^A-Za-z0-9]|(?<![A-Za-z0-9])(?:date|time|on|at|and|am|pm|[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?(?:am|pm)?)(?![A-Za-z0-9]))*"
# The labels of a header date, the best first. "Reported" must open the line or a field of it, or follow "date" or
# "results": "the patient reported 2024-01-01" is not a label.
_LABELLED = (
    re.compile(rf"(?<![A-Za-z0-9])(?:collected|collection|drawn|draw){_LABEL_GAP}\Z", re.IGNORECASE),
    re.compile(
        rf"(?:^\s*|[^A-Za-z\s]\s*|\s{{2,}}|(?<![A-Za-z0-9])(?:date|results?)\s+)(?:reported|report\s+date|date\s+of\s+report){_LABEL_GAP}\Z",
        re.IGNORECASE,
    ),
)
_ANY_LABEL_RE = re.compile(r"(?<![A-Za-z0-9])(?:collected|collection|drawn|draw|reported)(?![A-Za-z0-9])", re.IGNORECASE)
# A printed date of three numbers, the year last: 03/14/2025, 3-14-2025 or 03.14.2025, then an optional time of day
# (08:15, 08:15:30, 8:15 PM). Which number is the month, `date_order` works out for the whole document.
_CLOCK = r"(?:(?:\s+|T)([0-9]{1,2}):([0-9]{2})(?::([0-9]{2}))?(?:\s*([AaPp])\.?[Mm]\.?)?)?"
_PRINTED_RE = re.compile(r"([0-9]{1,2})([/.-])([0-9]{1,2})\2([0-9]{4})" + _CLOCK)
# With a two-digit year, slashes only: "10-03-14" and "10.03.14" are as often year first or day first.
_SHORT_YEAR_RE = re.compile(r"([0-9]{1,2})(/)([0-9]{1,2})/([0-9]{2})" + _CLOCK)
_YEAR_FIRST_RE = re.compile(r"([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})" + _CLOCK)
_MIN_YEAR = 1900
_MIN_SHORT_YEAR = 1970  # a two-digit year is never read as an earlier one: it is more likely a misprint or a misread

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


def read_printed_date(value: str | None, *, past: bool = False, day_first: bool = False, today: date | None = None) -> tuple[str | None, str | None]:
    """A printed `MM/DD/YYYY` (or, with `day_first`, `DD/MM/YYYY`) or `YYYY/MM/DD` date (and time) as ISO: `(normalized, printed)`.

    The order is the document's, worked out once for all its dates (`date_order.py`; owner, 25 Dec 2026, in place of
    D-4's one order for everybody); month first unless told otherwise. `printed` is the text that was reinterpreted, or
    `None` when the value was already ISO, compact or year first (one reading only), or is left as it was typed. A date
    that can't be in that order ("14/03/2025" month first) and an impossible one are left exactly as printed, never
    swapped one by one, so verify refuses them until the owner types the day.

    A two-digit year (`MM/DD/YY`) is read only with `past`, for a date that can't lie ahead: 20YY when that
    day isn't after `today` (the clock's when not given), else 19YY from `_MIN_SHORT_YEAR` on. Any other ("12/22/26" the day before it)
    stays as printed, so the review screen marks it. Without `past` every one stays as printed, since a
    due date may be in the future."""
    plain = normalize_valid_compact_date(value)
    if not isinstance(plain, str):
        return plain, None
    text = plain.strip()
    year_first = _YEAR_FIRST_RE.fullmatch(text)
    if year_first:
        year, month, day, hour, minute, second, meridiem = year_first.groups()
    elif m := _PRINTED_RE.fullmatch(text) or (_SHORT_YEAR_RE.fullmatch(text) if past else None):
        month, _sep, day, year, hour, minute, second, meridiem = m.groups()
        if day_first:
            month, day = day, month
    else:
        return plain, None
    h = int(hour) if hour is not None else None
    if meridiem and h is not None:
        if not 1 <= h <= 12:
            return plain, None
        h = h % 12 + (12 if meridiem.lower() == "p" else 0)
    try:
        full_year = int(year)
        if len(year) == 2:
            today = today or date.today()
            full_year += today.year // 100 * 100
            if (full_year, int(month), int(day)) > (today.year, today.month, today.day):
                full_year -= 100
                if full_year < _MIN_SHORT_YEAR:
                    return plain, None
        at = datetime(full_year, int(month), int(day), h or 0, int(minute or 0), int(second or 0))
    except ValueError:
        return plain, None
    if at.year < _MIN_YEAR:
        return plain, None
    iso = at.date().isoformat()
    if h is not None:
        iso += f"T{at:%H:%M}" + (f":{at:%S}" if second is not None else "")
    return iso, None if year_first else text


_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MONTH_NAME = (r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|"
               r"nov(?:ember)?|dec(?:ember)?)\.?")
_PARTIAL_RE = re.compile(r"([0-9]{4})(?:-(0[1-9]|1[0-2]))?")
_MONTH_YEAR_RE = re.compile(r"(0?[1-9]|1[0-2])[/-]([0-9]{4})")
_NAMED_MONTH_RE = re.compile(rf"(?:([0-9]{{1,2}})(?:st|nd|rd|th)?\s+)?{_MONTH_NAME}(?:\s+([0-9]{{1,2}})(?:st|nd|rd|th)?)?,?\s+([0-9]{{4}})", re.IGNORECASE)


_DAY_IN_TEXT_RE = re.compile(r"(?<![A-Za-z0-9-])([0-9]{4}-[0-9]{2}-[0-9]{2})(?:T([0-9]{2}:[0-9]{2}(?::[0-9]{2})?))?(?![A-Za-z0-9+-]|:[0-9])")


def day_words(value):
    """A date as a person reads it, with the month as a word: "2027-03-06" is "6 Mar 2027" and "2027-03" is "Mar 2027", in
    English whatever the computer's language. A time printed beside a day follows it, "6 Mar 2027 08:15". Each full date
    inside a longer text is written so too, and anything else, a stamp with its zone included, is left as it is. For a page
    and the printed brief only: what is stored, typed or read by an agent stays `YYYY-MM-DD`."""
    if not isinstance(value, str):
        return value

    def said(m: re.Match) -> str:
        if not is_iso_day(m[1]):
            return m.group()
        year, month, day = m[1].split("-")
        return f"{int(day)} {_MONTHS[int(month) - 1].capitalize()} {year}" + (f" {m[2]}" if m[2] else "")

    if date_precision(value) == "month":
        return f"{_MONTHS[int(value[5:]) - 1].capitalize()} {value[:4]}"
    return _DAY_IN_TEXT_RE.sub(said, value)


def not_yet(value: str, today: str | None = None) -> str:
    """How a refused date that lies ahead is named: spelled out, so that a day and a month typed the wrong way round show."""
    return f"{day_words(value)} hasn't come yet (today is {day_words(today or date.today().isoformat())})"


def date_precision(value: str | None) -> str | None:
    """`day`, `month` or `year` for a real date kept as `YYYY-MM-DD`, `YYYY-MM` or `YYYY`; None for anything else."""
    if is_iso_day(value):
        return "day" if int(value[:4]) >= _MIN_YEAR else None
    m = _PARTIAL_RE.fullmatch(value) if isinstance(value, str) else None
    if not m or int(m.group(1)) < _MIN_YEAR:
        return None
    return "month" if m.group(2) else "year"


def read_event_date(value: str | None, *, day_first: bool = False, today: date | None = None) -> tuple[str | None, str | None]:
    """The printed date of something that happened, with the precision printed: `(normalized, printed)`.

    "2019" stays "2019", "05/2019" and "May 2019" are "2019-05", a full date is an ISO day without its time of day, read
    as `read_printed_date` reads a past one. `printed` is the text whose month and day were told apart by the
    document's order (`day_first`). Anything else is left exactly as printed (`date_precision` then says None)."""
    if not isinstance(value, str) or not value.strip():
        return None, None
    text = " ".join(value.split())
    if date_precision(text):
        return text, None
    if m := _MONTH_YEAR_RE.fullmatch(text):
        partial = f"{m.group(2)}-{int(m.group(1)):02d}"
        return (partial, None) if date_precision(partial) else (value, None)
    if m := _NAMED_MONTH_RE.fullmatch(text):
        before, name, after, year = m.groups()
        month = f"{year}-{_MONTHS.index(name[:3].lower()) + 1:02d}"
        if before and after:
            return value, None
        got = f"{month}-{int(before or after):02d}" if before or after else month
        return (got, None) if date_precision(got) else (value, None)
    iso, printed = read_printed_date(text, past=True, day_first=day_first, today=today)
    return (iso[:10], printed) if iso and is_iso_day(iso[:10]) and iso[10:11] in ("", "T", " ") else (value, None)


def is_ahead(value: str | None, today: str | None = None) -> bool:
    """Whether a date of any precision surely lies after today: 2027 in 2026 does, this year doesn't."""
    now = today or date.today().isoformat()
    return bool(date_precision(value)) and value > now[: len(value)]


def surely_after(value: str | None, day: str | None) -> bool:
    """Whether a date of any precision is surely later than a day: a year only when `day` lies in an earlier one."""
    return bool(date_precision(value) and is_iso_day(day)) and value > day[: len(value)]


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


def _day_of(year: str, *parts: str | None) -> str | None:
    """The groups of `_DAY` as an ISO day; None when it isn't on the calendar or is out of range."""
    if not (_MIN_YEAR <= int(year) <= date.today().year + 1):
        return None
    month, day = (int(p) for p in parts if p)
    try:
        return date(int(year), month, day).isoformat()
    except ValueError:
        return None


def _valid_dates(text: str) -> list[tuple[re.Match, str]]:
    """Each stand-alone date in `text`, in order, with its ISO day."""
    return [(m, iso) for m in _DOC_DATE_RE.finditer(text) if (iso := _day_of(*m.groups()))]


def _header_date(text: str) -> tuple[int, str] | None:
    """The best date of one header line and its rank: 0 after a collected or drawn label, 1 after a reported one,
    2 otherwise. A label counts only just before its date; on a line that puts labels after the dates
    ("2025-03-14 collected, 2025-03-16 reported") none does."""
    found = _valid_dates(text)
    if not found:
        return None
    labels = list(_ANY_LABEL_RE.finditer(text))
    if labels and found[0][0].start() < labels[0].start() and labels[-1].start() > found[-1][0].start():
        return len(_LABELLED), found[0][1]
    ranked = [
        (next((rank for rank, label in enumerate(_LABELLED) if label.search(text[max(0, m.start() - 200) : m.start()])), len(_LABELLED)), n, iso)
        for n, (m, iso) in enumerate(found)
    ]
    rank, _n, iso = min(ranked)
    return rank, iso


def _glued_date(text: str, scrub: Callable[[str], str] | None) -> str | None:
    """A date touching a document word in a file name (`_DOC_WORDS`). The scrubber sees the date on its own: it doesn't
    match a listed number with letters glued to it."""
    for m in _GLUED_DATE_RE.finditer(text):
        iso = _day_of(*m.groups()[1:])
        digits = text[m.start(2) : max(m.end(4), m.end(6))]
        if iso and _scrub_candidate(digits, scrub) == digits:
            return iso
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

    Of the first 15 lines, a date labelled collected or drawn wins, then one labelled reported, then the
    first date. In a file name the date may stand alone or touch a word that names a kind of document
    ("labs20250314", "BloodTest20250314"); any other letters or digits touching it make it an ID
    ("A20250314", "ref20250314"), never a date.

    Scrubs candidates when `scrub` is provided and skips DOB-labelled lines and filename segments.
    """
    if lines:
        best: tuple[int, str] | None = None
        for raw_line in lines[:15]:
            if not raw_line:
                continue
            text = _scrub_candidate(raw_line, scrub)
            if _DOB_RE.search(text):
                continue
            found = _header_date(text)
            if found and (best is None or found[0] < best[0]):
                best = found
        if best:
            return best[1]

    if filename:
        base = Path(filename).name
        candidates = [base] if base == filename else [base, filename]
        for part in candidates:
            text = _scrub_candidate(part, scrub)
            if _DOB_RE.search(text):
                continue
            alone = _valid_dates(text)
            found = alone[0][1] if alone else _glued_date(text, scrub)
            if found:
                return found

    return None
