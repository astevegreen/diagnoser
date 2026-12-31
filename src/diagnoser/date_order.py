"""Whether a document prints its dates month first or day first (owner, 25 Dec 2026; it replaces D-4's fixed order).

"05/03/2025" is 3 May on one paper and 5 March on another. A document has one order, decided here, on this computer,
from what it prints and what is known, the strongest first:

1. **Proof** in the document: a date with a number above 12 in it, the same date printed again with the month's name or
   the year first, or the person's own date of birth. It has to stand where a date does (`_place_of`): one number of
   that shape elsewhere on the page may be an ID, so it proves nothing, and only makes a setting that says otherwise unsure.
2. **The other order can't be right**: it would put a result, a visit or the document itself after the day the document
   was first read here or before the person's birth, or a collection after the report of it. Only when the order
   chosen has no such trouble with the same date.
3. **The same lab's earlier documents** of that person, when each of them proved its order or had it confirmed by a
   person (`KNOWN`). An order that was only assumed, taken from the setting or passed on teaches nothing.
4. **The person's setting** on Setup (`SETTING_KEY` in `private/profiles.toml`).
5. Nothing: month first.

3 and 4 are doubted when a document of the same lab is known to have the other order, or when one still waiting in
Review proves it. A waiting document only ever casts that doubt: it teaches nothing until a person has checked it.

`hold` says a person has to look before anything is read automatically: the signals of 1 to 3 disagree, or nothing
settles a date that can be read both ways. The setting is a habit, not a fact about the paper, so a stronger signal
overrides it without a disagreement.

A document read automatically keeps its dates when what settled them changes. `doubted` finds it from the files each
time it is asked, and its rows are held for a person meanwhile (`trust.derive_document_tiers`).

The staging file keeps the decision with what it was made from (`date_order`), so it can be made again when the setting
or the lab's history changes. A verified file keeps two plain fields, `date_order` and `date_order_basis`: facts about
the document, never about a row, so no row's key moves.
"""

from __future__ import annotations

import json
import re
import tomllib
from collections.abc import Callable, Iterable
from copy import deepcopy
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from diagnoser import dates
from diagnoser.paths import atomic_write_text

MONTH_FIRST, DAY_FIRST = "month_first", "day_first"
ORDERS = (MONTH_FIRST, DAY_FIRST)
OTHER = {MONTH_FIRST: DAY_FIRST, DAY_FIRST: MONTH_FIRST}
SETTING_KEY = "date_order"  # in private/profiles.toml, per profile

PROOF, RULED_OUT, LAB, SETTING, UNSET, CONFLICT, PERSON = "proof", "ruled_out", "lab", "setting", "unset", "conflict", "person"
BASES = (PROOF, RULED_OUT, LAB, SETTING, UNSET, CONFLICT, PERSON)
KNOWN = (PROOF, PERSON)  # what a lab's later documents may learn from
UNSURE = "date_order_unsure"  # the check on the whole document that keeps every row for a person

# table -> its one printed date. A follow-up's may lie ahead; a vaccination's and a procedure's may be a year or a month.
FIELDS = {
    "lab_results": "collected_at", "measurements": "measured_at", "questionnaires": "answered_at", "cultures": "collected_at",
    "susceptibilities": "collected_at", "immunizations": "given_at", "procedures": "done_at", "follow_ups": "due_by",
}
_AHEAD = "follow_ups"
_HAPPENED = {"immunizations": "given", "procedures": "done"}
_COLLECTED = ("lab_results", "cultures", "susceptibilities")

_WORDS = {MONTH_FIRST: "month first", DAY_FIRST: "day first"}
_WHY = {
    PROOF: "as the document's own dates show",
    RULED_OUT: "because the other way round gives a date that can't be right",
    LAB: "as on this lab's earlier reports",
    SETTING: "as Setup says dates are usually written on this person's papers",
    UNSET: "because nothing on the document says which it is",
    CONFLICT: "but what is known about this document's dates doesn't agree",
    PERSON: "as a person said for this document",
}
SAID_HERE = "as you said on this page"  # the order picked on the page, before Verify keeps it

_NUMBERS_RE = re.compile(r"(?<![A-Za-z0-9])([0-9]{1,2})([/.-])([0-9]{1,2})\2((?:19|20)[0-9]{2}|[0-9]{2})(?:(?=T[0-9])|(?![A-Za-z0-9]|\2[0-9]))")
_YEAR_FIRST_RE = re.compile(r"(?<![0-9A-Za-z])((?:19|20)[0-9]{2})([/-])([0-9]{1,2})\2([0-9]{1,2})(?:(?=T[0-9])|(?![0-9A-Za-z]))")
_NAMED_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?:([0-9]{{1,2}})(?:st|nd|rd|th)?[\s-]+)?{dates._MONTH_NAME}(?:\s+([0-9]{{1,2}})(?:st|nd|rd|th)?)?,?[\s-]+((?:19|20)[0-9]{{2}})(?![0-9])",
    re.IGNORECASE)

_SPACED_RE = re.compile(r"(?<![0-9])([0-9]{1,2}) ?/ ?([0-9]{1,2}) ?/ ?([0-9]{4}|[0-9]{2})(?![0-9])")  # "14 / 03 / 2025"
# The words that say a date follows, and those that say an ID does.
_DATE_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:dates?|dated|day|collected|collection|drawn|draw|sampled|taken|received|registered|requested|ordered|"
    r"tested|performed|completed|reported|resulted|printed|issued|released|authori[sz]ed|validated|verified|approved|signed|sent|updated|"
    r"seen|visit|visited|service|admitted|discharged|period|from|to|until|since|due|by|on|dob|birth|born)" + dates._LABEL_GAP + r"\Z", re.IGNORECASE)
_ID_WORD_RE = re.compile(
    r"(?:#|(?<![A-Za-z0-9])(?:accession|acc|id|ids|no|nr|number|numbers|ref|reference|lot|batch|mrn|phone|tel|fax|code|rev|revision|"
    r"barcode|case|licen[cs]e))[^A-Za-z0-9]*\Z", re.IGNORECASE)
_CLOCK = r"(?:T?[0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?)?"
_JOINED_RE = re.compile(rf"\s*{_CLOCK}\s*(?:[-\u2013\u2014/]|to|and|until)\s*{_CLOCK}\s*")  # between the two ends of a range
_SOME_PROOF_RE = re.compile(r'"proof":\s*\[\s*"')  # in a staging file: its dates prove an order, so it is worth parsing
_NEAR = 80  # how far before a date its word is looked for


# ---- one printed date -------------------------------------------------------------------


@dataclass(frozen=True)
class Printed:
    """A date printed as three numbers, the year last."""

    first: int
    second: int
    year: int  # as printed: 25 when `short`
    short: bool = False

    @property
    def either(self) -> bool:
        """Whether it can be read both ways, to two different days."""
        return self.first != self.second and max(self.first, self.second) <= 12 and min(self.first, self.second) >= 1

    def day(self, order: str, on: date) -> date | None:
        """The day it is in that order, None when it isn't on the calendar. A two-digit year is the latest that isn't ahead."""
        month, day = (self.first, self.second) if order == MONTH_FIRST else (self.second, self.first)
        try:
            if not self.short:
                return date(self.year, month, day)
            got = date(on.year // 100 * 100 + self.year, month, day)
            if got > on + timedelta(days=1) and got.year - 100 >= dates._MIN_SHORT_YEAR:
                got = date(got.year - 100, month, day)
            return got
        except ValueError:
            return None


def _printed(first: str, sep: str, second: str, year: str) -> Printed | None:
    if len(year) == 2 and sep != "/":  # "10-03-14" is as often year first
        return None
    return Printed(int(first), int(second), int(year), len(year) == 2)


def _place_of(line: str, at: int) -> str:
    """Whether what starts at `at` stands where a date does ("date"), where an ID does ("id"), or neither says ("")."""
    words = line[max(0, at - _NEAR):at]
    if _DATE_WORD_RE.search(words):
        return "date"
    if _ID_WORD_RE.search(words):
        return "id"
    return ""


def _numbers(line: str) -> list[tuple[int, int, Printed]]:
    """Each such date in a line, with where it starts and ends. One that runs on into more numbers ("1/03/04/2025") is none."""
    out = []
    for m in _NUMBERS_RE.finditer(line):
        at = m.start()
        if at >= 2 and line[at - 1] == m[2] and line[at - 2].isdigit():
            continue
        if got := _printed(*m.groups()):
            out.append((at, m.end(), got))
    return out


def _plain_days(line: str) -> list[tuple[int, date]]:
    """Each date in a line that reads one way only: the year first, or the month by name."""
    out = []
    for m in _YEAR_FIRST_RE.finditer(line):
        out.append((m.start(), (m[1], m[3], m[4])))
    for m in _NAMED_RE.finditer(line):
        before, name, after, year = m.groups()
        if bool(before) != bool(after):
            out.append((m.start(), (year, dates._MONTHS.index(name[:3].lower()) + 1, before or after)))
    days = []
    for at, parts in out:
        try:
            days.append((at, date(*map(int, parts))))
        except ValueError:
            continue
    return days


def _of(value) -> Printed | None:
    """A stored field's text as such a date, its time of day left out."""
    text = value.strip() if isinstance(value, str) else ""
    m = dates._PRINTED_RE.fullmatch(text) or dates._SHORT_YEAR_RE.fullmatch(text)
    return _printed(*m.groups()[:4]) if m else None


def either_way(value) -> bool:
    """Whether a printed date could be two different days."""
    got = _of(value)
    return got is not None and got.either


def read(table: str, value, order: str, on: date | None = None) -> tuple[str | None, str | None]:
    """A printed date of a table (`record` for the document's own) in that order: (as stored, the print it was read from)."""
    if table in _HAPPENED:
        return dates.read_event_date(value, day_first=order == DAY_FIRST, today=on)
    return dates.read_printed_date(value, past=table != _AHEAD, day_first=order == DAY_FIRST, today=on)


# ---- what a document says ---------------------------------------------------------------


def _label(before: str) -> str:
    """What the words just before a date call it: its owner's birth, a collection, a report, or nothing known."""
    before = before[-60:]
    if born := list(dates._DOB_RE.finditer(before)):
        if not dates._ANY_LABEL_RE.search(before[born[-1].end():]):
            return "born"
    if dates._LABELLED[0].search(before):
        return "collected"
    return "reported" if dates._LABELLED[1].search(before) else ""


def evidence(lines: Iterable[str], stored: Iterable[tuple[str, str]] = (), *, on: date, birth: date | None = None) -> dict | None:
    """What a document says about the order of its own dates; None when it prints no date the order matters to.

    `lines` is its text and `stored` the (table, printed date) pairs that will be kept. `on` is the day it was first read
    here and `birth` the person's birth date. Holds orders, yes and no, and `on`: nothing that was printed."""
    stored = [(table, got) for table, value in stored if (got := _of(value))]
    numbers: list[tuple[str, Printed]] = []
    plain: list[tuple[str, date]] = []
    kept = {p for _, p in stored}
    placed: set[Printed] = set(kept)  # the dates that stand where a date does, so that can prove an order
    loose: set[Printed] = set()
    ends: list[tuple[Printed, Printed]] = []  # an unlabelled date after a range's mark, with the labelled one before it
    for line in lines:
        line = _SPACED_RE.sub(r"\1/\2/\3", line)
        last, where, first = None, "", None
        for at, end, got in _numbers(line):
            joined = last is not None and _JOINED_RE.fullmatch(line, last, at)
            where, start = _place_of(line, at), first if joined and where == "date" else None
            last, first = end, got
            if where != "id" or got in kept:
                numbers.append((_label(line[:at]), got))
                if start is not None:
                    ends.append((start, got))
                else:
                    (placed if where == "date" else loose).add(got)
        plain += [(_label(line[:at]), got) for at, got in _plain_days(line)]
    seen = [p for _, p in numbers] + [p for _, p in stored]
    if not any(p.first != p.second for p in seen):
        return None

    proof: set[str] = set()
    ruled_out: set[str] = set()
    known = {d for _, d in plain}

    def only(fits: Callable[[str], bool]) -> str | None:
        """The one order that fits, or None when both do or neither does."""
        good = [o for o in ORDERS if fits(o)]
        return good[0] if len(good) == 1 else None

    def proves(p: Printed) -> str | None:
        if max(p.first, p.second) > 12:
            return only(lambda o: p.day(o, on) is not None)
        return only(lambda o: p.day(o, on) in known) if p.either else None

    for start, end in ends:  # the end of a range, unless it lies before the start in the order it would prove: then it may be an ID
        order = proves(end)
        days = (start.day(order, on), end.day(order, on)) if order else (None, None)
        (placed if None not in days and days[0] <= days[1] else loose).add(end)
    proof |= {proves(p) for p in placed}
    # Dates in a table's column stand beside no word: two that say the same are enough, one may be an ID.
    alone = [o for p in loose - placed if (o := proves(p))]
    if len(set(alone)) == 1 and len(alone) > 1:
        proof.add(alone[0])
    if birth is not None:
        proof |= {only(lambda o: p.day(o, on) == birth) for label, p in numbers if label == "born" and p.either}  # noqa: B023 - called before the loop moves on

    def possible(p: Printed, order: str) -> bool:
        got = p.day(order, on)
        return got is not None and (birth is None or got >= birth) and got <= on + timedelta(days=1)  # a day's grace: another time zone

    for table, p in stored:
        if table != _AHEAD and p.either and (fits := only(lambda o: possible(p, o))):  # noqa: B023 - called before the loop moves on
            ruled_out.add(OTHER[fits])

    reports = [d for label, d in plain if label == "reported"], [p for label, p in numbers if label == "reported"]
    drawn = [d for label, d in plain if label == "collected"], [p for label, p in numbers if label == "collected"] + [p for t, p in stored if t in _COLLECTED]

    def in_turn(order: str) -> bool:
        """Whether nothing was collected after the last report."""
        reported, collected = ([*days, *(d for p in ps if (d := p.day(order, on)))] for days, ps in (reports, drawn))
        return not reported or not collected or max(collected) <= max(reported)

    if all(max(p.first, p.second) <= 12 for ps in (reports[1], drawn[1]) for p in ps) and (fits := only(in_turn)):
        ruled_out.add(OTHER[fits])
    return {
        "proof": sorted(proof - {None}), "hint": sorted(set(alone)), "ruled_out": sorted(ruled_out), "on": on.isoformat(),
        "numeric": any(p.first != p.second for _, p in stored), "either": any(p.either for _, p in stored),
    }


@dataclass(frozen=True)
class Decision:
    order: str
    basis: str
    hold: bool = False


def decide(found: dict, lab: str | None = None, setting: str | None = None, printed: Iterable[str] = ()) -> Decision:
    """The order of a document from its `evidence`, its lab's known order and the person's setting (the module's own words).

    `printed`: every order the lab's other documents have, the ones still waiting in Review included (`Lab.printed`)."""
    proof, fits = set(found["proof"]), {OTHER[o] for o in found["ruled_out"]}
    said = proof | fits
    disagree = len(said) > 1 or bool(lab and said - {lab})
    if len(proof) == 1:
        order, basis = next(iter(proof)), PROOF
    elif not proof and len(fits) == 1:
        order, basis = next(iter(fits)), RULED_OUT
    elif lab:
        order, basis = lab, LAB
    elif setting in ORDERS:
        order, basis = setting, SETTING
    else:
        order, basis = MONTH_FIRST, UNSET
    if basis == SETTING and set(found.get("hint") or ()) - {order}:  # one lone number says otherwise: not proof, but a doubt
        disagree = True
    if basis in (LAB, SETTING) and found["either"] and set(printed) - {order}:  # the lab has printed the other order too
        disagree = True
    if disagree:
        return Decision(order, CONFLICT, bool(found["numeric"]))
    return Decision(order, basis, basis == UNSET and bool(found["either"]))


# ---- what is known besides --------------------------------------------------------------


def _profile(root: Path, profile: str) -> dict:
    try:
        data = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8"))
        entry = (data.get("profiles") or {}).get(profile)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError):
        return {}
    return entry if isinstance(entry, dict) else {}


def setting_of(entry: dict) -> str | None:
    """The saved setting of a profile's entry; None when it isn't set, or holds a word nobody knows."""
    value = entry.get(SETTING_KEY)
    return value if value in ORDERS else None


def _birth(entry: dict) -> date | None:
    try:
        if entry.get("birth_date"):
            return date.fromisoformat(str(entry["birth_date"]).strip())
        year = entry.get("birth_year")
        return date(year, 1, 1) if isinstance(year, int) and not isinstance(year, bool) else None
    except ValueError:
        return None


def proves(staging: dict) -> str | None:
    """The one order a document's own dates prove; None when they prove neither, or both."""
    proof = (of(staging) or {}).get("proof")
    return proof[0] if isinstance(proof, list) and len(proof) == 1 and proof[0] in ORDERS else None


def _waits(staging) -> bool:
    """Whether a staging file is of a document that still waits for a person, whether or not they have begun."""
    return isinstance(staging, dict) and staging.get("status") == "staged" and isinstance(staging.get("record"), dict)


def _documents(folder: Path) -> list[Path]:
    """The documents' own files in a folder: a sync program's copy or another stray file isn't one."""
    from diagnoser.layout import DOC_ID

    return sorted(p for p in folder.glob("*.json") if re.fullmatch(DOC_ID, p.stem))


def _taught(doc_id: str, rec) -> tuple[str, str, str, bool] | None:
    """The `_known` entry of a verified document; None when it teaches nothing."""
    from diagnoser import trust

    if isinstance(rec, dict) and rec.get("date_order") in ORDERS and rec.get("date_order_basis") in KNOWN and (lab := trust.lab_key(rec)):
        return lab, doc_id, rec["date_order"], True
    return None


def _known(root: Path, profile: str, *, all_of_it: bool = False, verified: dict[str, dict] | None = None) -> list[tuple[str, str, str, bool]]:
    """(lab key, document, order, whether it teaches) of each document of a person whose order is known and whose lab is named.

    A verified one teaches (`KNOWN`). One waiting in Review whose own dates prove one order doesn't, but it is listed too.

    A file that can't be read is passed over; with `all_of_it` its error is raised instead. `verified`: the person's
    verified documents, when the caller has read them already."""
    from diagnoser import trust

    out = []
    for path in _documents(root / "staging" / profile):
        if verified is not None and path.stem in verified:
            continue
        try:
            text = path.read_text(encoding="utf-8")
            staging = json.loads(text) if all_of_it or ('"staged"' in text and _SOME_PROOF_RE.search(text)) else None
        except (OSError, ValueError):
            if all_of_it:
                raise
            continue
        if not _waits(staging) or (root / "verified" / profile / path.name).exists():
            continue
        if (order := proves(staging)) and (lab := trust.lab_key(staging["record"])):
            out.append((lab, path.stem, order, False))
    if verified is not None:
        return out + [got for doc_id, rec in verified.items() if (got := _taught(doc_id, rec))]
    for path in _documents(root / "verified" / profile):
        try:
            text = path.read_text(encoding="utf-8")
            rec = json.loads(text) if all_of_it or '"date_order"' in text else None
        except (OSError, ValueError):
            if all_of_it:
                raise
            continue
        if got := _taught(path.stem, rec):
            out.append(got)
    return out


@dataclass(frozen=True)
class Lab:
    """What the person's other documents from one lab say of its order."""

    order: str | None = None  # the one its verified documents have; None with none, or with both
    printed: frozenset[str] = frozenset()  # every order known of any of them, the waiting ones included


def lab_order(root: Path, profile: str, lab: str, *, but: str = "", known: list[tuple[str, str, str, bool]] | None = None) -> Lab:
    if not lab:
        return Lab()
    its = [(order, teaches) for key, doc_id, order, teaches in (_known(root, profile) if known is None else known) if key == lab and doc_id != but]
    taught = {order for order, teaches in its if teaches}
    return Lab(taught.pop() if len(taught) == 1 else None, frozenset(order for order, _ in its))


def _first_read(root: Path, profile: str, doc_id: str) -> date:
    """The day a document was first read here: kept through a re-extraction, so its dates are judged by the same day."""
    try:
        kept = json.loads((root / "staging" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
        return date.fromisoformat(kept["date_order"]["on"])
    except (OSError, ValueError, KeyError, TypeError):
        return date.today()


def _told(root: Path, profile: str, doc_id: str) -> str | None:
    """The order a person gave this very document when they verified it; None when nobody did."""
    try:
        rec = json.loads((root / "verified" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return rec.get("date_order") if isinstance(rec, dict) and rec.get("date_order_basis") == PERSON and rec.get("date_order") in ORDERS else None


def stored_dates(extraction) -> list[tuple[str, str]]:
    """The (table, printed date) pairs of a reply that `extract.to_record` keeps."""
    return [("record", extraction.doc_date), *(
        (t, getattr(r, f)) for t, f in FIELDS.items() for r in getattr(extraction, t) if t not in _HAPPENED or r.status == _HAPPENED[t])]


def work_out(root: Path, profile: str, doc_id: str, lines: Iterable[str], extraction=None, facility: str | None = None) -> dict | None:
    """The `date_order` of a staging file: the decision, and the evidence it was made from. None when no date needs one."""
    from diagnoser import trust

    entry, on = _profile(root, profile), _first_read(root, profile, doc_id)
    found = evidence(lines, () if extraction is None else stored_dates(extraction), on=on, birth=_birth(entry))
    if found is None:
        return None
    if (told := _told(root, profile, doc_id)) is not None:  # a verified note whose results are read now
        return found | _said(Decision(told, PERSON))
    lab = lab_order(root, profile, trust.lab_key({"facility": facility}), but=doc_id)
    return found | _said(decide(found, lab.order, setting_of(entry), lab.printed))


def _said(got: Decision) -> dict:
    return {"order": got.order, "basis": got.basis, "hold": got.hold}


def again(root: Path, profile: str, staging: dict, known: list[tuple[str, str, str, bool]] | None = None) -> dict | None:
    """The staging file of a waiting document with its order worked out again; None when that changes nothing."""
    from diagnoser import trust

    was = staging.get("date_order")
    if not isinstance(was, dict) or "proof" not in was:
        return None
    lab = lab_order(root, profile, trust.lab_key(staging["record"]), but=str(staging.get("doc_id") or ""), known=known)
    now = was | _said(decide(was, lab.order, setting_of(_profile(root, profile)), lab.printed))
    return None if now == was else reread(staging, now["order"]) | {"date_order": now}


UNREADABLE, CHANGED = "unreadable", "changed"  # why an order doesn't stand (`standing`)


def stands(root: Path, profile: str, staging: dict) -> bool:
    """Whether a document's order would be decided the same way right now, asked before anything of it is read automatically.

    Another reason for the same order is no change. No while any file of the person can't be read: it may prove that the lab prints the other order. What a person said of
    this very document always stands."""
    return not standing(root, profile, staging)


def standing(root: Path, profile: str, staging: dict) -> str:
    """Why a document's order doesn't stand (`stands`): `UNREADABLE` when a file of the person can't be read, `CHANGED`
    when it would be decided otherwise now; "" when it stands."""
    fact = staging.get("date_order")
    if not isinstance(fact, dict) or fact.get("basis") == PERSON:
        return ""
    try:
        now = again(root, profile, staging, _known(root, profile, all_of_it=True))
    except (OSError, ValueError):
        return UNREADABLE
    return "" if now is None or all(now["date_order"][k] == fact.get(k) for k in ("order", "hold")) else CHANGED


def rework(root: Path, profile: str, lifted: list[str] | None = None) -> int:
    """Work out again the documents still waiting for a person, after the setting or a lab's order has changed.

    One that is verified, read automatically, open for a correction or has a saved draft stays as it is. Returns how many changed;
    `lifted` takes the documents that no longer wait for their order."""
    known, changed = _known(root, profile), 0
    for path in sorted((root / "staging" / profile).glob("*.json")):
        try:
            text = path.read_text(encoding="utf-8")
            staging = json.loads(text) if '"date_order"' in text else None
        except (OSError, ValueError):
            continue
        if not _waits(staging) or staging.get("review"):
            continue
        if (root / "verified" / profile / path.name).exists():
            continue
        if (now := again(root, profile, staging, known)) is not None:
            atomic_write_text(path, json.dumps(now, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
            changed += 1
            if lifted is not None and staging["date_order"].get("hold") and not now["date_order"]["hold"]:
                lifted.append(path.stem)
    return changed


# ---- documents already read automatically -------------------------------------------------

NEVER = "never"  # read before the order was kept (month first), so nothing ever settled it
# Why such a document's dates are in doubt now, as Review says it.
DOUBTS = {
    LAB: "Another report from this lab prints its dates the other way round",
    SETTING: "Setup now says dates on this person's papers are usually written the other way round",
    UNSET: "What settled the order of this report's dates when it was read no longer does",
    NEVER: "This report was read before Diagnoser checked whether its dates are month first or day first",
}


def _whole(fact) -> bool:
    """Whether a staging file's `date_order` holds the evidence `decide` needs."""
    return isinstance(fact, dict) and all(isinstance(fact.get(k), list) for k in ("proof", "ruled_out")) and {"numeric", "either"} <= set(fact)


def _own_evidence(root: Path, profile: str, doc_id: str, rec: dict) -> dict | None:
    """What a verified document says of its own dates: the `evidence` its staging file keeps, else what can still be told."""
    try:
        staging = json.loads((root / "staging" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        staging = {}
    staging = staging if isinstance(staging, dict) else {}
    fact = staging.get("date_order")
    if _whole(fact):
        return fact
    if rec.get("date_order") not in ORDERS:  # read before the order was kept, so month first
        printed = [(r.get("table"), r.get("printed")) for r in _reads(staging)]
        return evidence((), printed, on=_on(staging) or date.today())
    # Its staging file is gone. The verified one doesn't say how a date was printed, so each day that could be turned counts.
    days = [rec.get("doc_date"), *(row.get(f) for t, f in FIELDS.items() for row in rec.get(t) or [] if isinstance(row, dict))]
    either = any(turned(d) != d for d in days if isinstance(d, str) and dates.is_iso_day(d[:10]))
    return {"proof": [], "ruled_out": [OTHER[rec["date_order"]]] if rec.get("date_order_basis") == RULED_OUT else [], "numeric": either, "either": either}


def doubted(root: Path, verified: dict[str, tuple[str, dict]]) -> dict[str, str]:
    """The documents read automatically whose dates would be read the other way now, or held for a person: each with why
    (a key of `DOUBTS`). `verified` is every verified document: id -> (person, record).

    Never one that a person verified or gave an order, that proved its own order, or that has no date to be read both
    ways. Worked out from the files each time and written nowhere, so undoing the cause ends the doubt."""
    from diagnoser import trust

    asked: dict[str, list[tuple[str, dict]]] = {}
    for doc_id, (profile, rec) in verified.items():
        if trust.is_auto_read_doc(rec) and rec.get("date_order_basis") not in KNOWN:
            asked.setdefault(profile, []).append((doc_id, rec))
    out: dict[str, str] = {}
    for profile, docs in asked.items():
        setting = setting_of(_profile(root, profile))
        labs: dict[str, list[tuple[str, str, str, bool]]] = {}
        for entry in _known(root, profile, verified={d: rec for d, (who, rec) in verified.items() if who == profile}):
            labs.setdefault(entry[0], []).append(entry)
        for doc_id, rec in docs:
            key, was = trust.lab_key(rec), rec.get("date_order") or MONTH_FIRST
            lab = lab_order(root, profile, key, but=doc_id, known=labs.get(key, []))
            if was == rec.get("date_order") and OTHER[was] not in lab.printed and (lab.order == was or (setting == was and rec.get("date_order_basis") == SETTING)):
                continue  # what settled it still does: no need to open its staging file, and most are like this
            found = _own_evidence(root, profile, doc_id, rec)
            if found is None or not found["either"] or len(found["proof"]) == 1:
                continue
            if why := _doubt(found, was, lab, setting):
                out[doc_id] = NEVER if why == UNSET and rec.get("date_order") not in ORDERS else why
    return out


def _doubt(found: dict, was: str, lab: Lab, setting: str | None) -> str | None:
    """Why dates read in the order `was` would be read the other way now, or held; None when they wouldn't."""
    now = decide(found, lab.order, setting, lab.printed)
    if not now.hold and now.order == was:
        return None
    return LAB if OTHER[was] in lab.printed else SETTING if setting == OTHER[was] else UNSET


def drafts_doubted(root: Path, waiting: dict[str, tuple[str, dict]]) -> dict[str, str]:
    """The same of documents that wait with a saved draft, which `rework` leaves as they are: id -> (person, staging file).

    None whose file says already that its order is unsure, or whose draft holds the order a person gave."""
    from diagnoser import trust

    known: dict[str, list[tuple[str, str, str, bool]]] = {}
    out: dict[str, str] = {}
    for doc_id, (profile, staging) in waiting.items():
        fact, review = staging.get("date_order"), staging.get("review")
        draft = review.get("draft") if isinstance(review, dict) else None
        if not isinstance(draft, dict) or draft.get("date_order_said") == "on" or not _whole(fact) or fact.get("order") not in ORDERS:
            continue
        if fact.get("hold") or fact.get("basis") == PERSON or not fact["either"]:
            continue
        if profile not in known:
            known[profile] = _known(root, profile)
        lab = lab_order(root, profile, trust.lab_key(staging["record"]), but=doc_id, known=known[profile])
        if why := _doubt(fact, fact["order"], lab, setting_of(_profile(root, profile))):
            out[doc_id] = why
    return out


def in_doubt(staging: dict, why: str) -> dict:
    """The staging file of a `doubted` document as Review shows it: its order is unsure. The file on disk isn't touched."""
    now = of(staging)
    if now is None:
        return staging
    record = {k: v for k, v in staging["record"].items() if k not in ("date_order", "date_order_basis")}
    return staging | {"record": record, "date_order": now | {"basis": UNSET if why in (UNSET, NEVER) else CONFLICT, "hold": True}}


# ---- a staged document in one order or the other ----------------------------------------


def day_first(fact: dict | None) -> bool:
    return bool(fact) and fact.get("order") == DAY_FIRST


def of(staging: dict) -> dict | None:
    """The order a staged document's dates stand in and why: `{order, basis, hold}` and its evidence. A correction goes by
    what was verified, and a document staged before this was kept was read month first."""
    record = staging.get("record") or {}
    fact = staging.get("date_order")
    fact = fact if isinstance(fact, dict) and fact.get("order") in ORDERS else None
    if record.get("date_order") in ORDERS:
        return (fact or {}) | {"order": record["date_order"], "basis": record.get("date_order_basis") or UNSET, "hold": False}
    if fact is None and any(either_way(r.get("printed")) for r in _reads(staging)):
        return {"order": MONTH_FIRST, "basis": UNSET, "hold": False}
    return fact


def _reads(staging: dict) -> list[dict]:
    return [r for r in staging.get("date_reads") or [] if isinstance(r, dict)]


def _on(staging: dict) -> date | None:
    try:
        return date.fromisoformat(staging["date_order"]["on"])
    except (KeyError, TypeError, ValueError):
        return None


def _place(record: dict, r: dict) -> dict | None:
    """The part of a record a date read belongs to; None when it isn't there."""
    if r.get("table") == "record":
        return record
    rows, i = record.get(r.get("table")), r.get("i")
    return rows[i] if isinstance(rows, list) and isinstance(i, int) and 0 <= i < len(rows) and isinstance(rows[i], dict) else None


def reread(staging: dict, order: str | None) -> dict:
    """The staging file as if the document had been read in `order`: its dates, what each was read from, the dates offered
    and the warnings about a date that lies ahead. A date somebody has typed since stays. The file on disk isn't touched."""
    now = of(staging)
    if now is None or order not in ORDERS or order == now["order"]:
        return staging
    on, record = _on(staging), deepcopy(staging["record"])
    reads, done = [], set()
    for r in _reads(staging):
        item = _place(record, r)
        table, field = r.get("table"), r.get("field")
        if item is None or item.get(field) != read(table, r.get("printed"), now["order"], on)[0]:
            reads.append(r)
            continue
        done.add((table, r.get("i"), field))
        item[field], printed = read(table, r["printed"], order, on)
        if printed is not None:
            reads.append(r | {"iso": item[field]})
    for table, i, field, item in [("record", None, "doc_date", record), *(
            (t, i, f, row) for t, f in FIELDS.items() for i, row in enumerate(record.get(t) or []) if isinstance(row, dict))]:
        if (table, i, field) not in done and _of(item.get(field)):  # left as printed: it can't be in the first order
            item[field], printed = read(table, item[field], order, on)
            if printed is not None:
                reads.append({"table": table, "i": i, "field": field, "printed": printed, "iso": item[field]})
    if "date_order" in record:
        record["date_order"] = order
    checks = [_second_in(c, order, on) for c in staging.get("checks") or [] if not (isinstance(c, dict) and c.get("kind") == "date_ahead")]
    checks += [{"table": t, "index": i, "page": row.get("page") or 0, "kind": "date_ahead"}
               for t in _HAPPENED for i, row in enumerate(record.get(t) or []) if isinstance(row, dict) and dates.is_ahead(row.get(FIELDS[t]))]
    fact = now | {"order": order}
    out = staging | {"record": record, "date_reads": reads, "checks": checks, "date_order": fact}
    if isinstance(offered := fact.get("offered"), dict):
        out.pop("candidate_dates", None)
        if len(offered.get(order) or []) >= 2:
            out["candidate_dates"] = offered[order]
    return out


def _second_in(check, order: str, on: date | None):
    """A check with what a second model read (`trust.second_checks`), its dates in `order` like the record's own."""
    second = check.get("second") if isinstance(check, dict) else None
    if not isinstance(second, dict):
        return check

    def turn(row, table: str, field: str):
        if not isinstance(row, dict) or not (day := row.get("date_read") or row.get(field)):
            return row
        iso, printed = read(table, day, order, on)
        return row | {field: iso} | ({"date_read": printed} if printed is not None else {})

    rows = {t: [turn(r, t, FIELDS[t]) for r in said] for t, said in second.items() if t in FIELDS and isinstance(said, list)}
    return check | {"second": turn(second, "record", "doc_date") | rows}


def moved(reads: list, gone: dict[str, set[int]]) -> list[dict]:
    """The date reads of a document whose rows in `gone` (table -> places) were taken out: the later rows have moved up."""
    return [r if r.get("i") is None else r | {"i": r["i"] - sum(g < r["i"] for g in gone.get(r.get("table"), ()))}
            for r in reads if isinstance(r, dict) and r.get("i") not in gone.get(r.get("table"), ())]


def settled(staging: dict, kept: dict, gone: dict[str, set[int]]) -> dict:
    """The parts of a staging file that go by the record just verified, for a correction of it: its date reads at the
    rows' new places, and those, the dates offered and the order as they were verified. `kept` is the verified record."""
    fact = of(staging)
    if fact is None:
        return {}
    order, on = kept.get("date_order") or fact["order"], _on(staging)
    out: dict = {"date_reads": [r | {"iso": read(r["table"], r["printed"], order, on)[0]} for r in moved(_reads(staging), gone)]}
    if isinstance(staging.get("date_order"), dict):
        out["date_order"] = staging["date_order"] | {"order": order, "basis": kept.get("date_order_basis") or UNSET, "hold": False}
        if len(offered := (staging["date_order"].get("offered") or {}).get(order) or []) >= 2:
            out["candidate_dates"] = offered
    return out


def turned(day: str) -> str:
    """An ISO day with its month and day the other way round; as it is when that is no day."""
    try:
        return date(int(day[:4]), int(day[8:10]), int(day[5:7])).isoformat() + day[10:]
    except ValueError:
        return day


def how(staging: dict, printed: str | None, said: bool = False) -> str:
    """How a printed date was read, for the line under it: the order, and why when it could be another day.
    `said`: the person has said on the page which order it is."""
    fact, got = of(staging), _of(printed)
    if fact is None or got is None or got.first == got.second:
        return ""
    words = f", {_WORDS[fact['order']]}"
    return f"{words}, {SAID_HERE if said else _WHY[fact['basis']]}" if got.either else words


def shown(staging: dict, said: bool = False) -> dict | None:
    """What Review asks about a document's dates; None when no date of it could be two days and nothing disagrees."""
    fact = of(staging)
    either = [r for r in _reads(staging) if either_way(r.get("printed"))]
    if fact is None or not (either or (fact["basis"] == CONFLICT and fact.get("numeric"))):
        return None
    order = fact["order"]
    # A date typed over, or one whose row has moved since: the switch leaves it, so the page says so.
    apart = sum((_place(staging["record"], r) or {}).get(r.get("field")) != r.get("iso") for r in either)
    return {
        "apart": apart, "standing": len(either) - apart,
        "order": order, "words": _WORDS[order], "why": SAID_HERE if said else _WHY[fact["basis"]],
        "other": OTHER[order], "other_words": _WORDS[OTHER[order]], "said": said, "unsure": bool(fact.get("hold")) and not said,
        "examples": [{"printed": r["printed"], "now": r["iso"], "other": read(r["table"], r["printed"], OTHER[order], _on(staging))[0]} for r in either[:1]],
    }


# ---- what a verified document keeps -----------------------------------------------------


def fields(fact: dict | None) -> dict:
    """The fields a verified file keeps of a decision."""
    return {"date_order": fact["order"], "date_order_basis": fact["basis"]} if fact and "proof" in fact else {}


def verified_fields(staging: dict, asked: str | None, final: Callable[[str, int | None, str], str | None], *, checked: bool, said: bool = False) -> dict:
    """The fields of a document a person verifies, `checked` when they checked every row of it.

    `asked` is the order the page gave its dates in, None from a page that gave none, `said` that the person pressed a
    button for that order, and `final` gives a date as it was verified (None for a row left out). The dates that can be
    two days decide: kept as the page read them, they confirm its order; retyped as the other order reads them, they
    confirm that one; some of each, and the document has no known order. An order nobody was shown, or that stands
    beside rows nobody checked, isn't confirmed. A document that went against its lab's order keeps what it proves itself,
    so a lab that has printed both orders stops teaching either."""
    fact = of(staging)
    if fact is None:
        return {}
    seen = reread(staging, asked)
    order, on, said = (of(seen) or fact)["order"], _on(staging), said and asked in ORDERS
    # A date the page prints besides may be typed over another: that says nothing about the order.
    printed = {str(r.get("iso"))[:10] for r in _reads(seen)} | set(seen.get("candidate_dates") or [])
    kept = other = 0
    for r in _reads(seen):
        item, value = _place(seen["record"], r), (final(r["table"], r.get("i"), r["field"]) or "")[:10]
        now, then = (str(read(r["table"], r.get("printed"), o, on)[0])[:10] for o in (order, OTHER[order]))
        if not value or not either_way(r.get("printed")) or item is None or str(item.get(r["field"]))[:10] != now:
            continue
        kept += value == now
        other += value == then and value not in printed
    if kept and other:
        return {}
    if other:
        return {"date_order": OTHER[order], "date_order_basis": PERSON}
    if said or (kept and checked and asked in ORDERS and fact["basis"] not in KNOWN):
        return {"date_order": order, "date_order_basis": PERSON}
    if fact["basis"] == CONFLICT and set(fact.get("proof") or ()) | {OTHER[o] for o in fact.get("ruled_out") or ()} == {order} and fact.get("proof"):
        return {"date_order": order, "date_order_basis": PROOF}  # only the lab's other reports disagree, and now they no longer teach
    return fields(fact) or ({"date_order": order, "date_order_basis": fact["basis"]} if "date_order" in staging["record"] else {})
