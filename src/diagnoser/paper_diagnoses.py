"""The diagnoses a checked letter names, offered to the person's issues one by one after Verify (owner, 26 Dec 2026).

A letter's `conditions` rows are what was read as a diagnosis, in the letter's own words (`contract.py`). Nothing here judges
one: no words are sorted, matched to a disease or left out. Each is shown beside the printed line, where a "no", a "family history of" or a
"rule out" can be seen, and the person says what it is: add it to their issues, it is there already, or leave it. Nothing is added
without a press, and nothing at all while the printed line can't be shown (`serve/paper_diagnoses.py`).

**Which papers:** letters and reports a person checked. A health-record download and a spreadsheet hold no line to look at.

**A line** is a diagnosis by its words, the label, the status, the start and the code as read (`line_id`, a hash), once per paper. So a
correction that leaves the words alone leaves the answer, new words are asked about again, and a paper that comes back after "This paper
isn't mine" still has its answers. The answers are the person's: a paper filed under somebody else waits for them.

- **Add** makes an issue through the Issues page's own code (`issues.act`); its `issue_reported` names the paper
  (`from_condition`: `doc_id`, `line`).
- `diagnosis_answered` holds the other answers: `doc_id`, `line`, `choice` (`listed` with the `issue_id` it is, `leave`,
  or `open`, which takes either back). The last one per line stands.

A line whose words are an issue's title, now or before, needs no answer (`same`): a title is used once, so it can't be added twice. One
that was added or picked on another paper in the very same words needs none either (`carried`), while that issue is there. "Not now, or
not mine" stays with its own paper: the next letter may say the same words of the person, not of their mother. A line that Review
marked always waits. An issue added from words the paper no longer has is named (`gone`) until the person says that a line
the paper has now is that issue, or closes it. They say so on this paper: a line with the same words, answered with that issue on
another letter, waits here all the same.

Read from the files, so it is right before any Update database."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from diagnoser import events, issues, rowdrop, rowkey, trust
from diagnoser.dates import date_precision, read_event_date
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, iter_files
from diagnoser.paper_medicines import plain_day  # noqa: F401 - the pages print a day the same way
from diagnoser.records import PAGED_KINDS, TEXT

TABLE = "conditions"
ANSWERED = "diagnosis_answered"
LISTED, LEAVE, OPEN = "listed", "leave", "open"
ADD = "add"
CHOICES = (LISTED, LEAVE, OPEN)
_WORDS = ("label", "status", "onset", "icd10")
NOT_CHECKED = "nobody has checked how this line was read"
TO_REVIEW = "Correct it on Review"  # the page's button that opens the paper on Review again

MESSAGES = {
    "dx_verified": ("ok", "Checked and saved. Next, the diagnoses on it."),
    "dx_added": ("ok", "Added to your issues."),
    "dx_listed": ("ok", "Saved. Your issues stay as they are."),
    "dx_left": ("ok", "Saved. Your issues stay as they are."),
    "dx_open": ("ok", "Taken back. It waits for your answer again."),
    "dx_gone": ("warn", "That press saved nothing, because this paper's diagnoses can't be found now. Your issues below are as they stand."),
}


class Moved(UserError):
    """What the page showed isn't so any more; nothing was written."""


@dataclass
class Line:
    id: str
    doc_id: str
    label: str
    status: str
    onset: str
    icd10: str
    pages: list[int] = field(default_factory=list)
    places: list[tuple[int, int]] = field(default_factory=list)  # a note's own lines
    count: int = 1
    marks: list[str] = field(default_factory=list)  # what Review doubted about these words
    state: str = "waiting"  # waiting, add, listed, leave, same, carried
    choice: str = ""  # the answer that stands, here or (`carried`) on another paper
    issue: dict | None = None
    same: dict | None = None  # the issue that has these words as its title, so it can't be added again

    @property
    def waiting(self) -> bool:
        return self.state == "waiting"

    @property
    def more(self) -> list[tuple[str, str]]:
        """What was read beside the name, in the letter's words."""
        return [(k, v) for k, v in (("status", self.status), ("since", self.onset), ("code", self.icd10)) if v]


@dataclass
class Paper:
    doc_id: str
    doc_type: str | None
    day: str
    kind: str
    day_first: bool
    lines: list[Line]
    gone: list[dict] = field(default_factory=list)  # the open issues added from words the paper doesn't have now

    @property
    def waiting(self) -> list[Line]:
        return [x for x in self.lines if x.waiting]

    @property
    def settled(self) -> list[Line]:
        return [x for x in self.lines if not x.waiting]

    @property
    def images(self) -> bool:
        return self.kind in PAGED_KINDS


@dataclass
class Step:
    papers: list[Paper]
    paper: Paper
    issues: list[dict]  # the person's, the active ones first
    files_skipped: int

    def line(self, line_id: str) -> Line:
        if (found := next((x for x in self.paper.lines if x.id == line_id), None)) is None:
            raise Moved("that line isn't on this paper now; look at its lines again")
        return found

    def pick(self, line: Line) -> list[tuple[str, list[dict]]]:
        """(heading, issues) to pick from: those that share a word with the line first. Only the order; it says nothing of what they are."""
        words = _telling(line.label)
        near = [i for i in self.issues if words & _telling(i["title"])]
        rest = [i for i in self.issues if i not in near]
        return [(h, g) for h, g in (("With a word in common", near), ("Your other issues" if near else "Your issues", rest)) if g]


def _squash(text) -> str:
    return " ".join(str(text or "").casefold().split())


def _telling(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if len(w) > 3}


def line_id(row: dict) -> str:
    text = json.dumps([_squash(row.get(k)) for k in _WORDS], ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def named(value) -> dict | None:
    """The paper's line an event names, as `{"doc_id", "line"}`, or None."""
    if not isinstance(value, dict) or not re.fullmatch(DOC_ID, str(value.get("doc_id"))) or not re.fullmatch(r"[0-9a-f]{16}", str(value.get("line"))):
        return None
    return {"doc_id": value["doc_id"], "line": value["line"]}


# ---- the papers ------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def _read(path: Path, _mtime: int, _size: int) -> dict | None:
    """A paper a person checked that names a diagnosis, or None for any other document. Kept by the file's time and size."""
    try:
        rec = json.loads(path.read_bytes().decode("utf-8"))
    except ValueError:
        return None
    rows = rec.get(TABLE) if isinstance(rec, dict) else None
    if not isinstance(rows, list) or not rows or not rec.get("verified_at") or rec.get("source_kind") not in (TEXT, *PAGED_KINDS):
        return None
    return rec


def _records(root: Path, profile: str) -> dict[str, dict]:
    base, out = root / "verified" / profile, {}
    for rel, path in iter_files(base) if base.exists() else ():
        if rel.endswith(".json") and re.fullmatch(DOC_ID, rel[:-5]):
            try:
                at = path.stat()
                rec = _read(path, at.st_mtime_ns, at.st_size)
            except OSError:
                continue
            if rec is not None:
                out[rel[:-5]] = rec
    return out


def _lines(doc_id: str, rec: dict, gone: set[int]) -> list[Line]:
    unchecked = trust.listed_rows(rec, trust.NOT_CHECKED, TABLE)
    out: dict[str, Line] = {}
    for i, row in enumerate(rec[TABLE]):
        if i in gone or not isinstance(row, dict) or not _squash(row.get("label")):
            continue
        lid = line_id(row)
        if lid in out:
            out[lid].count += 1
        else:
            out[lid] = Line(lid, doc_id, *(" ".join(str(row.get(k) or "").split()) for k in _WORDS))
        x = out[lid]
        page, a, b = row.get("page"), row.get("line"), row.get("line_end")
        if isinstance(page, int) and page > 0 and page not in x.pages:
            x.pages.append(page)
        if isinstance(a, int) and a > 0:
            x.places.append((a, b if isinstance(b, int) and b >= a else a))
        if i in unchecked and NOT_CHECKED not in x.marks:
            x.marks.append(NOT_CHECKED)
    return list(out.values())


def marked(kept: dict) -> list[dict]:
    """The doubts about a diagnosis that a staging file holds: [{"line": its id, "kind"}], with no text of the paper. A correction starts
    with no checks, so `review_save.reopen` keeps these as `diagnosis_marks`, as it does a medicine's (`paper_medicines.marked`)."""
    rows, checks, earlier = (kept.get("record") or {}).get(TABLE), kept.get("checks"), kept.get("diagnosis_marks")
    out = [{"line": m["line"], "kind": m["kind"]} for m in (earlier if isinstance(earlier, list) else [])
           if isinstance(m, dict) and isinstance(m.get("line"), str) and isinstance(m.get("kind"), str)]
    for c in checks or []:
        i = c.get("index") if isinstance(c, dict) and c.get("table") == TABLE else None
        if isinstance(i, int) and isinstance(rows, list) and 0 <= i < len(rows) and isinstance(rows[i], dict):
            m = {"line": line_id(rows[i]), "kind": str(c.get("kind"))}
            if m not in out:
                out.append(m)
    return out


def here(said: str) -> str:
    """Review's words about a line, for this page, which has no Drop box: they lead to Review, where the line can be dropped."""
    return said.replace("tick Drop", "open the paper on Review and tick its Drop box there")


def _add_marks(root: Path, profile: str, paper: Paper) -> None:
    """Put beside each line what Review doubted about those very words."""
    from diagnoser import review_files, review_words

    path = review_files.staging_path(root, profile, paper.doc_id)
    try:
        at = path.stat()
        found = _marked_file(path, at.st_mtime_ns, at.st_size)
    except OSError:
        return
    for lid, kind in found:
        said = here(review_words.CHECK_LABELS.get(kind, kind.replace("_", " ")))
        for x in paper.lines:
            if x.id == lid and said not in x.marks:
                x.marks.append(said)


@lru_cache(maxsize=2048)
def _marked_file(path: Path, _mtime: int, _size: int) -> tuple[tuple[str, str], ...]:
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return ()
    return tuple((m["line"], m["kind"]) for m in marked(kept)) if isinstance(kept, dict) else ()


# ---- the answers -----------------------------------------------------------------------


def _answers(evs: Iterable[dict]) -> dict[tuple[str, str], dict]:
    """(doc_id, line) -> the last answer: `choice`, and the `issue_id` of an issue added or picked."""
    out: dict[tuple[str, str], dict] = {}
    for ev in evs:
        if ev.get("kind") == issues.REPORTED:
            at, choice = named(ev.get("from_condition")), ADD
        else:
            at, choice = named(ev), ev.get("choice")
        if at is not None and choice in (ADD, *CHOICES):
            out[at["doc_id"], at["line"]] = {"choice": choice, "issue_id": ev.get("issue_id")}
    return out


def _load(root: Path, profile: str, book: issues.Book | None = None) -> tuple[list[Paper], list[dict], int]:
    """(the papers that name a diagnosis, newest first; the person's issues; how many event files couldn't be opened)."""
    records = _records(root, profile)
    book = book or issues.load(root, profile)
    mine = {i["issue_id"]: i for i in book.issues.values() if i["profile"] == profile}
    listed = sorted(mine.values(), key=lambda i: (i["status"] != "active", i["title"].casefold(), i["issue_id"]))
    if not records:
        return [], listed, book.files_skipped
    evs, skipped = events.read_counted(root, (ANSWERED, issues.REPORTED, rowdrop.KIND, rowkey.REVISED), profile)
    evs = [ev for _who, ev in evs]
    drops = rowdrop._fold([ev for ev in evs if ev["kind"] in (rowdrop.KIND, rowkey.REVISED)], records)
    said = _answers(ev for ev in evs if ev["kind"] in (ANSWERED, issues.REPORTED))
    elsewhere: dict[str, dict] = {}  # the same words added or picked on any paper, the last one read
    for (_doc, lid), a in said.items():
        if a["choice"] in (ADD, LISTED) and a["issue_id"] in mine:
            elsewhere[lid] = a
    papers = []
    for doc_id, rec in records.items():
        day = rec.get("doc_date") if isinstance(rec.get("doc_date"), str) else ""
        paper = Paper(doc_id, rec.get("doc_type"), day, rec["source_kind"], rec.get("date_order") == "day_first",
                      _lines(doc_id, rec, drops.get(doc_id, {}).get(TABLE, set())))
        _add_marks(root, profile, paper)
        now = {x.id for x in paper.lines}
        lost = [a["issue_id"] for (d, lid), a in said.items() if d == doc_id and lid not in now and a["choice"] == ADD
                and mine.get(a["issue_id"], {}).get("status") == "active"]
        for x in paper.lines:
            x.same = mine.get(book.titles.get((profile, issues._fold(x.label[:issues.TEXT_MAX]))))
            a = said.get((doc_id, x.id))
            if a and a["choice"] == ADD and a["issue_id"] not in mine:  # another computer's issue took that title first
                a = None
            if a and a["choice"] != OPEN:
                x.state = x.choice = a["choice"]
                x.issue = mine.get(a["issue_id"])
            elif x.marks or (x.same and x.same["issue_id"] in lost):
                continue  # only the person can say
            elif x.same:
                x.state, x.issue = "same", x.same
            elif a is None and x.id in elsewhere and elsewhere[x.id]["issue_id"] not in lost:  # one added here and lost waits
                a = elsewhere[x.id]
                x.state, x.choice, x.issue = "carried", a["choice"], mine[a["issue_id"]]
        stand = {x.issue["issue_id"] for x in paper.lines if x.issue}
        paper.gone = [mine[i] for i in lost if i not in stand]
        if paper.lines or paper.gone:
            papers.append(paper)
    papers.sort(key=lambda p: p.doc_id)
    papers.sort(key=lambda p: p.day, reverse=True)
    return papers, listed, max(skipped, book.files_skipped)


def papers(root: Path, profile: str) -> list[Paper]:
    """The papers with a diagnosis that waits for an answer, newest first."""
    return [p for p in _load(root, profile)[0] if p.waiting]


def open_count(root: Path, profile: str) -> int:
    """How many diagnoses wait for an answer, for the brief. One that two papers name is one diagnosis."""
    return len({_squash(x.label) for p in _load(root, profile)[0] for x in p.waiting})


def step(root: Path, profile: str, doc_id: str) -> Step | None:
    """One paper's diagnoses beside the person's issues; None when it names none, or isn't a checked paper of theirs."""
    every, listed, skipped = _load(root, profile)
    paper = next((p for p in every if p.doc_id == doc_id), None)
    if paper is None:
        return None
    return Step(every, paper, listed, skipped)


def for_issues(root: Path, profile: str, book: issues.Book) -> tuple[dict[str, list[Paper]], list[Paper]]:
    """For the Issues page: issue_id -> the papers whose diagnosis the person added it from, or said it is; and every paper that names one."""
    out: dict[str, list[Paper]] = {}
    every = _load(root, profile, book)[0]
    for p in every:
        for i in (x.issue for x in p.lines if x.state in (ADD, LISTED)):
            if i is not None and p not in out.setdefault(i["issue_id"], []):
                out[i["issue_id"]].append(p)
    return out, every


# ---- saving ----------------------------------------------------------------------------


def first_fill(paper: Paper, line: Line) -> dict:
    """What the form to add a line holds when it opens: the letter's words, and its start where that is a date. Whether it is over is asked."""
    onset = read_event_date(line.onset, day_first=paper.day_first)[0] if line.onset else None
    return {"title": line.label[:issues.TEXT_MAX], "onset": onset if date_precision(onset) else "", "over": "", "ended": ""}


def _fresh(root: Path, profile: str, doc_id: str) -> Step:
    now = step(root, profile, doc_id)
    if now is None:
        raise Moved("this paper has no diagnosis to answer now")
    if now.files_skipped:
        raise UserError(f"{events.files_said(now.files_skipped)} just now, so an answer or an issue may be missing. Try again in a moment")
    return now


def answer(root: Path, profile: str, machine: str, doc_id: str, line: str, form: dict) -> str:
    """Save one answer; the key of what the page says. Raises UserError with a reason, and Moved when the line isn't as it was shown."""
    do = form.get("do")
    with events.WRITE:
        now = _fresh(root, profile, doc_id)
        x = now.line(line)
        if x.state == ADD:
            raise Moved(f"you added this to your issues already, as “{x.issue['title']}”")
        if do == ADD:
            if form.get("over") not in ("0", "1"):
                raise UserError("say whether you still have it")
            issues.act(root, profile, {k: form.get(k) for k in _FIELDS if form.get(k)} | {"action": "create"}, machine,
                       from_condition={"doc_id": doc_id, "line": x.id})
            return "dx_added"
        if do == LISTED:
            if form.get("issue_id") not in {i["issue_id"] for i in now.issues}:
                raise UserError("pick one of your issues")
            events.append(root, profile, machine, events.new(ANSWERED, doc_id=doc_id, line=x.id, choice=LISTED, issue_id=form["issue_id"]))
            return "dx_listed"
        if do == LEAVE and x.state != LEAVE or do == OPEN and x.state in (LISTED, LEAVE):
            events.append(root, profile, machine, events.new(ANSWERED, doc_id=doc_id, line=x.id, choice=do))
        elif do not in (LEAVE, OPEN):
            raise Moved("pick one of the answers")
    return "dx_left" if do == LEAVE else "dx_open"


_FIELDS = ("title", "onset", "onset_partial", "onset_was_partial", "over", "ended", "ended_partial", "ended_was_partial")


def leave_all(root: Path, profile: str, machine: str, doc_id: str, shown: set[str]) -> str:
    """Leave the issues as they are for every line a page showed as waiting."""
    with events.WRITE:
        for x in _fresh(root, profile, doc_id).paper.waiting:
            if x.id in shown:
                events.append(root, profile, machine, events.new(ANSWERED, doc_id=doc_id, line=x.id, choice=LEAVE))
    return "dx_left"
