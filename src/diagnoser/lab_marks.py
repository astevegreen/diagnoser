"""The lab's own marks, repeated after Verify and on Home (owner, 26 Dec 2026), with nothing judged.

A lab prints a letter or a word beside a result it calls high, low or something else of note. The page repeats how many a paper has and
sends the person to their doctor's office, in the owner's words (`sentence`, `other_sentence`). It says nothing else about them.

**What counts** is a mark that was printed. One that says a direction (H, L, HH, LL, an arrow, and the same in words: `way`) is counted
as high or low. Any other ("A", "Abnormal", "*", "Critical", "Positive") is counted apart, in a sentence of its own (`other`), unless it
plainly means a normal result ("N", "Negative") or nothing ("Final", a dot, a dash). Nothing is ever
worked out from a range, so a result printed outside its range without a mark isn't counted. Only `lab_results` rows are
looked at, not `measurements` (gut bacteria, breath tests, lung function, bone density). The page says so under its list.

**Which papers:** those a person checked, and those read automatically, less the rows still waiting in Review. A paper that the person or
an AI wrote has no lab's marks. A health-record download or a spreadsheet isn't one paper, so neither is listed.

It is read from the verified files and the events, not from the database, so a correction, a dropped row or a paper that
went to somebody else counts at once. A paper open for a correction stands as it was checked until the correction is saved.

**The line on Home stays until the person takes it off.** `lab_marks_seen` names the marked rows they were shown, by paper and by the row's
print (`rowkey.prints`, a hash); a paper with another marked row, after a correction, is listed again. `lab_marks_unseen` puts papers
back. Both belong to one person, so a paper filed under somebody else waits for them."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from diagnoser import docname, events, rowdrop, rowkey, trust
from diagnoser.brief import _NO_FLAG, NORMAL_FLAGS
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, iter_files
from diagnoser.paper_medicines import plain_day
from diagnoser.records import PAGED_KINDS, TEXT

SEEN, UNSEEN = "lab_marks_seen", "lab_marks_unseen"
KINDS = (SEEN, UNSEEN)
ON_HOME = 3  # the papers Home names; the rest are behind one link
CHANGED = "these papers changed since you opened the page. Look at them again, then press the button"

_WAYS = {**dict.fromkeys(("h", "hh", "hu", "hi", "high"), "high"), **dict.fromkeys(("l", "ll", "lu", "lo", "low"), "low")}
# Not the hollow △ and ▽, which some labs print for a change since the last test.
_SIGNS = str.maketrans({**dict.fromkeys("↑⇑⇈⬆▲🔺", " high "), **dict.fromkeys("↓⇓⇊⬇▼🔻", " low ")})
# Words a lab prints with "high" or "low" that leave it high or low. Any other word ("high normal", "high risk") may not.
# "A" (abnormal) and "C" (critical) are how a lab shortens two of them beside an H or an L.
_STRONGER = frozenset({"critical", "critically", "crit", "c", "very", "extremely", "abnormal", "abnormally", "a", "panic", "alert", "flag"})
# "Above high normal", "Below lower panic limits": past the bound it names. "Above low normal" is past neither, so it says nothing.
_PAST = re.compile(r"(?:above (?:high |upper )?|below (?:low |lower )?)(?:normal|(?:(?:normal|panic|reference) )?(?:range|limits?))")

# More marks that mean a normal result or nothing, beside the brief's own list, which also decides what the brief prints.
_PLAIN = NORMAL_FLAGS | {"normal range", "not abnormal", "no abnormality", "no abnormalities", "none detected", "not detected", "unremarkable", "not flagged",
                         "no flag", "none", "n/a", "na", "f", "final",
                         "final result", "normal limits", "not reactive", "no abnormality detected", "none seen", "not seen", "undetected", "not applicable"}

MESSAGES = {
    "marks_seen": ("ok", "Taken off Home. The paper and its results are unchanged."),
    "marks_back": ("ok", "Back on Home."),
}


def way(flag) -> str | None:
    """"high" or "low" as the printed mark says it; None when it says neither, or both."""
    said = re.sub(r"[\W_]+", " ", flag.casefold().translate(_SIGNS)).strip() if isinstance(flag, str) else ""
    if _PAST.fullmatch(said):
        return "high" if said.startswith("above") else "low"
    words = said.removesuffix(" out of range").split()
    ways = {_WAYS[w] for w in words if w in _WAYS}
    return ways.pop() if len(ways) == 1 and all(w in _WAYS or w in _STRONGER for w in words) else None


def other(flag) -> bool:
    """Whether the lab printed a mark that says neither high nor low, and that doesn't plainly mean a normal result."""
    said = " ".join(flag.casefold().split()).strip(_NO_FLAG) if isinstance(flag, str) else ""
    return bool(said.strip("-\u2013\u2014 ")) and said not in _PLAIN and way(flag) is None


def sentence(n: int) -> str:
    """The owner's words about the marks that say high or low."""
    if n == 1:
        return "The lab marked 1 result on this paper as high or low. Ask your doctor's office about it."
    return f"The lab marked {n} results on this paper as high or low. Ask your doctor's office about them."


def other_sentence(n: int) -> str:
    """The owner's words about the other marks (26 Dec 2026). With `sentence`, all the app says about marks."""
    if n == 1:
        return 'The lab put another mark, such as "abnormal", on 1 result on this paper. Ask your doctor\'s office about it.'
    return f'The lab put another mark, such as "abnormal", on {n} results on this paper. Ask your doctor\'s office about them.'


@dataclass(frozen=True)
class Paper:
    doc_id: str
    name: str  # "Lab report of 3 Mar 2025"
    day: str  # its printed date, "" when it has none
    rows: tuple[str, ...]  # the marked rows' prints
    seen: bool
    others: int = 0  # how many of `rows` have a mark that says neither high nor low

    @property
    def text(self) -> str:
        ways = len(self.rows) - self.others
        return " ".join([sentence(ways)] * bool(ways) + [other_sentence(self.others)] * bool(self.others))

    @property
    def shown(self) -> str:
        """What a form says it showed: the paper and its marked rows."""
        return f"{self.doc_id}:{','.join(self.rows)}"


@dataclass(frozen=True)
class Marks:
    papers: tuple[Paper, ...] = ()  # newest first, those without a date last
    unread: bool = False  # a paper or a saved entry couldn't be read, so a line may be missing or here too long

    @property
    def waiting(self) -> list[Paper]:
        return [p for p in self.papers if not p.seen]

    @property
    def settled(self) -> list[Paper]:
        return [p for p in self.papers if p.seen]


def _marked(rec: dict, counts) -> set[int]:
    """The rows whose mark `counts` (`way` or `other`)."""
    rows = rec.get("lab_results")
    return {i for i, r in enumerate(rows if isinstance(rows, list) else []) if isinstance(r, dict) and counts(r.get("flag"))}


@lru_cache(maxsize=4096)
def _read(path: Path, _mtime: int, _size: int) -> dict | None:
    """A verified paper with a marked result, or None for any other document. Kept by the file's time and size, because
    Home asks for every paper each time it opens. Raises ValueError for a file that isn't a record."""
    rec = json.loads(path.read_bytes().decode("utf-8"))
    if not isinstance(rec, dict):
        raise ValueError("not a record")
    if rec.get("source_kind") not in (TEXT, *PAGED_KINDS) or rec.get("authored_by") not in (None, "provider"):
        return None
    return rec if _marked(rec, way) or _marked(rec, other) else None


def _records(root: Path, profile: str) -> tuple[dict[str, dict], bool]:
    """(doc_id -> record of each paper with a marked result, whether a file couldn't be read)."""
    base, found, bad = root / "verified" / profile, {}, []
    for rel, path in iter_files(base, onerror=bad.append) if base.exists() else ():
        if rel.endswith(".json") and re.fullmatch(DOC_ID, rel[:-5]):
            try:
                at = path.stat()
                rec = _read(path, at.st_mtime_ns, at.st_size)
            except (OSError, ValueError) as exc:
                bad.append(exc)
                continue
            if rec is not None:
                found[rel[:-5]] = rec
    return found, bool(bad)


def _held(root: Path, profile: str, records: dict[str, dict], auto_read: bool) -> dict[str, set[int]]:
    """doc_id -> the results of a paper read automatically that still wait in Review: nobody stands behind those yet."""
    from diagnoser import review

    mine = {d: rec for d, rec in records.items() if trust.is_auto_read_doc(rec)}
    if not mine:
        return {}
    ctx = review._load_trust_context(root)
    tiers = {d: review._auto_read_tier_counts(profile, d, rec, auto_read=auto_read, trust_ctx=ctx)[2] for d, rec in mine.items()}
    return {d: {i for i, tier in enumerate(t.get("lab_results", [])) if tier == trust.NEEDS_REVIEW} for d, t in tiers.items()}


def _seen(evs: Iterable[dict]) -> dict[str, set[str]]:
    """doc_id -> the marked rows the person has said they saw."""
    out: dict[str, set[str]] = {}
    for ev in evs:
        papers = ev.get("papers")
        if ev.get("kind") == SEEN and isinstance(papers, dict):
            for doc_id, rows in papers.items():
                if isinstance(rows, list):
                    out.setdefault(doc_id, set()).update(r for r in rows if isinstance(r, str))
        elif ev.get("kind") == UNSEEN and isinstance(papers, list):
            for doc_id in papers:
                if isinstance(doc_id, str):
                    out.pop(doc_id, None)
    return out


def load(root: Path, profile: str, *, auto_read: bool) -> Marks:
    """The person's papers with a result the lab marked."""
    records, unread = _records(root, profile)
    if not records:
        return Marks(unread=unread)
    evs, skipped = events.read_counted(root, (*KINDS, rowdrop.KIND, rowkey.REVISED), profile)
    evs = [ev for _who, ev in evs]
    drops, held, seen = rowdrop._fold(evs, records), _held(root, profile, records, auto_read), _seen(evs)
    papers = []
    for doc_id, rec in records.items():
        prints = rowkey.prints(rec["lab_results"])
        gone = drops.get(doc_id, {}).get("lab_results", set()) | held.get(doc_id, set())
        others = _marked(rec, other) - gone
        rows = tuple(prints[i] for i in sorted((_marked(rec, way) - gone) | others))
        if rows:
            day = rec.get("doc_date") if isinstance(rec.get("doc_date"), str) else ""
            name = docname.label(rec.get("doc_type"), None)
            papers.append(Paper(doc_id, f"{name[:1].upper()}{name[1:]}{f' of {plain_day(day)}' if day else ''}", day, rows, set(rows) <= seen.get(doc_id, set()), len(others)))
    papers.sort(key=lambda p: p.doc_id)
    papers.sort(key=lambda p: p.day, reverse=True)
    return Marks(tuple(papers), unread or bool(skipped))


def paper(root: Path, profile: str, doc_id: str, *, auto_read: bool) -> Paper | None:
    """One paper's marks, for the page after Verify; None when the lab marked nothing on it."""
    return next((p for p in load(root, profile, auto_read=auto_read).papers if p.doc_id == doc_id), None)


def see(root: Path, profile: str, machine: str, shown: Iterable[str], *, auto_read: bool) -> str:
    """Take the papers a page showed (`Paper.shown`) off Home; the event's id, for its Undo. One that changed since stays."""
    with events.WRITE:
        now = {p.shown: p for p in load(root, profile, auto_read=auto_read).waiting}
        picked = [now[s] for s in dict.fromkeys(shown) if s in now]
        if not picked:
            raise UserError(CHANGED)
        ev = events.new(SEEN, papers={p.doc_id: list(p.rows) for p in picked})
        events.append(root, profile, machine, ev)
    return ev["id"]


def undoable(root: Path, profile: str, event_id: str, marks: Marks) -> list[str]:
    """The papers a press took off Home that are still off it, for its Undo; empty when there is no such press."""
    settled = {p.doc_id for p in marks.settled}
    for _who, ev in events.read(root, (SEEN,), profile):
        if ev.get("id") == event_id and isinstance(ev.get("papers"), dict):
            return [d for d in ev["papers"] if d in settled]
    return []


def put_back(root: Path, profile: str, machine: str, doc_ids: Iterable[str], *, auto_read: bool) -> None:
    """List papers on Home again."""
    with events.WRITE:
        settled = {p.doc_id for p in load(root, profile, auto_read=auto_read).settled}
        if picked := sorted(settled & set(doc_ids)):
            events.append(root, profile, machine, events.new(UNSEEN, papers=picked))
