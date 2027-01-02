"""Search on the page (`/search`): one box in the header, over one person's records, with no AI and nothing sent out.

**Where the words may go.** They arrive in a form POST and are printed back on that one answer page: never in an
address, a redirect, a page title (the browser's history keeps both), a cookie, a file or a log. They are matched
here, never handed to SQLite, so no database error can quote them; an error in a search is logged by its type and
place alone (`_log`).

**What is searched.** What the documents hold comes from the database. The issues, check-ins, medication log and typed home readings come
from the files their own pages read, so a hit is always on the page its link opens.

**Never a false "nothing found".** Every source that couldn't be read, or that may be behind, is in `Answer.problems`,
and documents not read in yet are in `Answer.notes`; the page says "nothing found" only when both are empty. A new
source must fail into `problems`, never into zero hits.
"""

from __future__ import annotations

import re
import sqlite3
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Request

from diagnoser import (
    address, diaries, docname, events, home_readings, ideas, inventory, issues, measurements, medications, pages,
    phone_queue, questionnaires, rebuild, review_queue, review_words, rowkey, safety_rules, trends, trust,
    versioning,
)
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.place import place
from diagnoser.records import HAPPENED, TABLE_NAMES
from diagnoser.serve import loose_ends, upkeep

PATH = "/search"
SHOWN = 20  # hits listed per kind, newest first; the page says when there are more
MAX_CHARS = 100
BEFORE, AFTER = 60, 160  # characters of a long text shown around its first match
KINDS = (
    ("results", "Results"), ("notes", "Notes"), ("medications", "Medications"), ("conditions", "Conditions and allergies"),
    ("symptoms", "Symptoms"), ("ideas", "Ideas, not facts"),
    ("measurements", "Measurements"), ("imaging", "Imaging"), ("immunizations", "Vaccinations"), ("procedures", "Procedures"), ("family_history", "Family history"),
    ("questionnaires", "Questionnaires"), ("cultures", "Cultures and antibiotics"), ("follow_ups", "Follow-ups"), ("issues", "Issues"), ("diaries", "Diaries"),
)
_FIELD_END = "\x00"  # between two fields: words typed as one ("25-hydroxy") never match across it


# ---- words ------------------------------------------------------------------------------------------------------


@lru_cache(maxsize=4096)
def _fold_char(ch: str) -> str:
    plain = unicodedata.normalize("NFKD", unicodedata.normalize("NFKD", ch).casefold())
    return "".join(c for c in plain if not unicodedata.combining(c) and unicodedata.category(c) != "Cf")


def _fold(text: str) -> str:
    """Any case, with or without accents: "CAFÉ" and "cafe" are the same."""
    return text.lower() if text.isascii() else "".join(map(_fold_char, text))


def patterns(typed: str) -> list[re.Pattern]:
    """One pattern per typed word, matching the word or the start of one. A word with marks in it ("25-hydroxy",
    "5.6") matches its parts next to each other. Marks alone are no word, so the list may be empty."""
    out = []
    for word in _fold(typed).split():
        if parts := re.findall(r"[^\W_]+", word):
            out.append(re.compile(r"(?<![^\W_])" + rf"(?:(?!{_FIELD_END})[\W_])+".join(map(re.escape, parts))))
    return out


def _spans(text: str, pats: list[re.Pattern]) -> list[tuple[int, int]]:
    """Where the patterns match in `text` itself, in order, overlaps joined."""
    folded = _fold(text)
    found = sorted(m.span() for p in pats for m in p.finditer(folded))
    if not found:
        return []
    if not text.isascii():  # folding can change the length: back to the characters of `text`
        at = [i for i, ch in enumerate(text) for _ in _fold_char(ch)]
        found = [(at[a], at[b - 1] + 1) for a, b in found]
    out = [found[0]]
    for a, b in found[1:]:
        if a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def _marked(text: str, pats: list[re.Pattern], *, cut: bool = False) -> list[tuple[str, bool]]:
    """`text` as (piece, matched) pairs, which the template escapes and marks; `cut` keeps what is around the first match."""
    spans = _spans(text, pats)
    start, end = 0, len(text)
    if cut and len(text) > BEFORE + AFTER:
        first = spans[0] if spans else (0, 0)
        start, end = max(0, first[0] - BEFORE), min(len(text), first[1] + AFTER)
        if start and (gap := re.search(r"\s", text[start:first[0]])):
            start += gap.end()
        if end < len(text) and (gap := re.search(r"\s\S*\Z", text[first[1]:end])):
            end = first[1] + gap.start()
    out, at = [("… ", False)] if start else [], start
    for a, b in spans:
        if a >= end:
            break
        out += [(text[at:a], False), (text[a:min(b, end)], True)]
        at = min(b, end)
    out += [(text[at:end], False), (" …" if end < len(text) else "", False)]
    return [(piece, hit) for piece, hit in out if piece]


# ---- the answer -------------------------------------------------------------------------------------------------


@dataclass
class Hit:
    title: list[tuple[str, bool]]
    date: str  # "" when the record gives none
    detail: str
    found: list[tuple[str, list[tuple[str, bool]]]]  # (field, its text) for each field besides the title that matched
    href: str
    source: str = ""


@dataclass
class Group:
    key: str
    label: str
    hits: list[Hit] = field(default_factory=list)
    total: int = 0

    @property
    def capped(self) -> bool:
        return self.total > len(self.hits)


@dataclass
class Answer:
    groups: list[Group] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)  # what couldn't be searched, or may be behind
    notes: list[dict] = field(default_factory=list)  # {"text", "href", "link"}: what a search can't reach yet
    searched: bool = False  # at least one source was read
    database: bool = True  # False: the page links to Update database

    @property
    def total(self) -> int:
        return sum(g.total for g in self.groups)


class _Finder:
    """Collects the hits of one kind."""

    def __init__(self, pats: list[re.Pattern]):
        self.pats = pats
        self.hits: dict[str, list[Hit]] = {key: [] for key, _label in KINDS}

    def matches(self, texts: Iterable[str], context: str = "") -> bool:
        """Every word is in `texts` or `context`, and at least one is in `texts`."""
        own = _FIELD_END.join(_fold(t.replace(_FIELD_END, " ")) for t in texts if t)
        hit = [bool(p.search(own)) for p in self.pats]
        if not any(hit):
            return False
        around = _fold(context.replace(_FIELD_END, " "))
        return all(h or p.search(around) for h, p in zip(hit, self.pats, strict=False))

    def add(self, kind: str, title: str, fields: Iterable[tuple[str, object]] = (), *, date="", detail="", href="", source="",
            context: str = "", heading: str = "") -> bool:
        """Keep the item if it holds the words. `context` counts only beside a match in the item itself; `heading` is this
        module's own name for an item without a title, shown but never searched."""
        filled = [(label, str(text)) for label, text in fields if text not in (None, "")]
        if not self.matches([title, *(text for _label, text in filled)], context):
            return False
        found = [(label, _marked(text, self.pats, cut=True)) for label, text in filled if _spans(text, self.pats)]
        self.hits[kind].append(Hit(_marked(title, self.pats) or [(heading, False)], date or "", detail, found, href, source))
        return True


# ---- the sources ------------------------------------------------------------------------------------------------


_DOCS = "JOIN documents d ON d.doc_id = r.doc_id JOIN profiles p ON p.profile_id = d.profile_id"


def _rows(conn: sqlite3.Connection, table: str, profile: str) -> list[dict]:
    """A record table's rows for one person, each with its document and its row key."""
    rows = conn.execute(
        f"SELECT r.*, d.doc_type, d.doc_date AS document_date, k.key AS row_key FROM {TABLE_NAMES.get(table, table)} r {_DOCS} "
        "LEFT JOIN row_keys k ON k.tbl = ? AND k.row_id = r.id WHERE p.token = ? ORDER BY r.id", (table, profile))
    return [dict(r) for r in rows]


def row_anchor(table: str, row_key: str | None) -> str:
    """The id of a row on a document's Rows page: its content's print, so a correction elsewhere doesn't move it."""
    return f"{table}-{row_key.split('.', 1)[1]}" if row_key else ""


def _at(profile: str, table: str, r: dict) -> dict:
    """The date, link and source of a row of a verified document."""
    anchor = row_anchor(table, r["row_key"])
    where = ", ".join(x for x in (docname.label(r["doc_type"], r["document_date"]), place(r)) if x)
    return {"date": local_day(r["document_date"]), "source": where,
            "href": f"/review/{profile}/{r['doc_id']}/rows" + (f"#{anchor}" if anchor else "")}


def _join(*parts) -> str:
    return " ".join(str(p) for p in parts if p not in (None, ""))


def _results(conn, profile: str, find: _Finder) -> None:
    kept: set[int] = set()
    rows = _rows(conn, "lab_results", profile)
    # A copy of a result counted once elsewhere may be the only one holding the word, under another lab's name for it.
    for r in sorted(rows, key=lambda r: r["duplicate_of"] is not None):
        first = r["duplicate_of"] or r["id"]
        if first in kept:
            continue
        shown = _join((r["comparator"] or "") + (r["value_raw"] or r["value_text"] or ""), r["unit_raw"])
        at = _at(profile, "lab_results", r)
        at["date"] = local_day(r["collected_at"]) or at["date"]
        said = r["value_text"] if r["value_raw"] and r["value_text"] != r["value_raw"] else None
        detail = " · ".join(x for x in (shown, trust.mark(r.get("trust"))) if x)
        if find.add("results", r["analyte_raw"], [
            ("Result", shown), ("Result text", said), ("Printed range", r["ref_text"]), ("Flag", r["flag"]), ("Specimen", r["specimen"]),
            ("Lab", r["vendor"]), ("LOINC", r["loinc"]),
        ], detail=detail, **at):
            kept.add(first)


def _notes(conn, profile: str, find: _Finder) -> None:
    # Notes have no id and so no stored key: it is worked out here as `rowkey` does, from the row as the file holds it.
    rows = [dict(r) for r in conn.execute(
        f"SELECT r.*, d.doc_type, d.doc_date AS document_date FROM notes r {_DOCS} WHERE p.token = ? ORDER BY r.rowid", (profile,))]
    by_doc: dict[str, list[dict]] = {}
    for r in rows:
        by_doc.setdefault(r["doc_id"], []).append(r)
    for mine in by_doc.values():
        prints = rowkey.prints([{k: r[k] for k in ("page", "line", "line_end", "section", "text")} for r in mine])
        for r, p in zip(mine, prints, strict=True):
            r["row_key"] = f"cache.{p}"
            section = "" if r["section"] in (None, "full_text") else r["section"]
            find.add("notes", section, [("", r["text"])], heading=docname.label(r["doc_type"], None), **_at(profile, "notes", r))


def _mentions(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "med_mentions", profile):
        find.add("medications", r["name_raw"],
                 [("Dose", r["dose_raw"]), ("How taken", r["sig_raw"]), ("Where named", (r["context"] or "").replace("_", " "))],
                 detail=_join("named in a document", f"({r['dose_raw']})" if r["dose_raw"] else ""), **_at(profile, "med_mentions", r))


def _conditions(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "conditions", profile):
        find.add("conditions", r["label"], [("ICD-10", r["icd10"]), ("Status", r["status"]), ("Onset", r["onset"])],
                 detail=", ".join(x for x in (r["status"], f"onset {day_words(r['onset'])}" if r["onset"] else "") if x), **_at(profile, "conditions", r))


def _allergies(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "allergies", profile):
        find.add("conditions", r["substance"], [("", "Allergy"), ("", "Not confirmed" if r["certainty"] else ""), ("Reaction", r["reaction"]), ("Severity", r["severity"]), ("Basis", r["basis"])],
                 detail=", ".join(x for x in ("allergy", "not confirmed" if r["certainty"] else "", r["reaction"], r["severity"]) if x), **_at(profile, "allergies", r))
    # The ones the person added on Briefs have no document (allergy_log.py).
    for r in conn.execute("SELECT r.substance, r.reaction FROM allergies r JOIN profiles p USING (profile_id) WHERE p.token = ? AND r.doc_id IS NULL ORDER BY r.id", (profile,)):
        find.add("conditions", r["substance"], [("", "Allergy"), ("Reaction", r["reaction"])],
                 detail=", ".join(x for x in ("allergy", r["reaction"]) if x), source="added on Briefs", href=f"/briefs?profile={profile}#allergies")


def _symptoms(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "symptoms", profile):
        status = ideas.STATUS_LABELS.get(r["status"], "")
        find.add("symptoms", r["title"],
                 [("Where", r["body_site"]), ("Now", status), ("Began", r["onset"]), ("Ended", r["ended"]), ("How it has gone", r["course"]),
                  ("What brings it on", r["triggers"]), ("What eases it", r["relief"]), ("What was tried", r["treatment_tried"]), ("Detail", r["detail"])],
                 detail=", ".join(x for x in (r["body_site"], f"began {day_words(r['onset'])}" if r["onset"] else "", f"ended {day_words(r['ended'])}" if r["ended"] else "") if x),
                 **_at(profile, "symptoms", r))


def _ideas(conn, profile: str, find: _Finder) -> None:
    """Whose idea it is comes with every one, so none reads as a fact."""
    for r in _rows(conn, "ideas", profile):
        kind, by = ideas.KIND_LABELS.get(r["kind"], r["kind"]), ideas.PEOPLE_LABELS.get(r["raised_by"], r["raised_by"])
        out = f"ruled out by: {ideas.PEOPLE_LABELS.get(r['ruled_out_by'], r['ruled_out_by'])}" if r["ruled_out_by"] else ""
        find.add("ideas", r["label"], [("", kind), ("Raised by", by), ("", out), ("Reason given", r["detail"])],
                 detail=", ".join(x for x in ("not confirmed", kind, f"raised by: {by}", out) if x), **_at(profile, "ideas", r))


def _measurements(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "measurements", profile):
        shown = _join(r["value_raw"] or r["value_text"], r["unit_raw"])
        control = measurements.is_control(r["kind"], r["name"], r["section"])
        under = measurements.measured_under(r) if r["kind"] in measurements.LESS_COMMON else None  # a wheal and a flare of one allergen, two phases of one test
        at = _at(profile, "measurements", r)
        # An undated home reading isn't of the visit's day. `get`: a cache from before the two columns has neither.
        at["date"] = local_day(r["measured_at"]) or ("" if r.get("setting") == "home" else at["date"])
        detail_parts = [x for x in (shown, under) if x]
        if said := trust.mark(r.get("trust")):
            detail_parts.append(said)
        find.add("measurements", _join(r["name"], f"({r['site']})" if r["site"] else ""), [
            ("Value", shown), ("Method", r["method"]), ("Section", r["section"]), ("Control", "skin test control" if control else ""),
            ("Taken at", dict(review_words.SETTING_LABELS).get(r.get("setting"))), ("Position", r.get("position")), ("Printed range", r["ref_text"]), ("Flag", r["flag"]),
            ("Kind", measurements.KIND_LABELS.get(r["kind"], r["kind"])),
        ], detail=", ".join(detail_parts), **at)


def _typed_readings(log: home_readings.Log, profile: str, find: _Finder) -> None:
    for r in log.readings.values():
        find.add("measurements", r.sign.label, [
            ("Value", r.value), ("Method", r.device), ("Body site", r.site), ("Taken at", dict(review_words.SETTING_LABELS)["home"]), ("Position", r.position), ("Meal or bedtime", r.context),
            ("Kind", measurements.KIND_LABELS[measurements.VITAL]),
        ], detail=r.value, date=r.taken_at[:10], source="typed on Trends", href=f"/trends?profile={profile}#{r.id}")


def _diaries(book: diaries.Book, profile: str, find: _Finder) -> None:
    for e in book.entries.values():
        said = [("Answer", e.said)] if e.none else [(a.question, a.words) for a in e.answers.values()]
        find.add("diaries", f"{e.diary.label} diary", said, detail=e.when, date=e.day, source="from the phone" if e.phone else "typed on Diaries", href=f"/diaries?profile={profile}&diary={address.code('diary', e.diary.key)}#{e.id}")


def _event(r: dict, table: str, profile: str) -> tuple[str, dict]:
    """(its status in words, its date and link) of a vaccination or procedure: always with the status, and with no date
    unless the record gives one, since the document's would read as the day it was done."""
    when, happened = HAPPENED[table]
    status = dict(review_words.STATUS_LABELS[table])[r["status"]]
    if r["status"] == happened and not r[when]:
        status += ", date not printed"
    return status, _at(profile, table, r) | {"date": r[when] or ""}


def _immunizations(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "immunizations", profile):
        status, at = _event(r, "immunizations", profile)
        find.add("immunizations", r["vaccine"], [
            ("Status", status), ("Dose", r["dose"]), ("Manufacturer", r["manufacturer"]), ("Body site", r["site"]), ("Given at", r["given_where"]),
            ("CVX", r["cvx"]),
        ], detail=status, **at)


def _procedures(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "procedures", profile):
        status, at = _event(r, "procedures", profile)
        find.add("procedures", _join(r["name"], f"({_join(r['side'], r['site'])})" if r["side"] or r["site"] else ""), [
            ("Status", status), ("Findings", r["findings"]), ("Outcome", r["outcome"]), ("Specimen", r["specimen"]), ("Diagnosis", r["diagnosis"]),
            ("Grade", r["grade"]), ("Margin", r["margin"]), (r["code_system"] or "Code", r["code"]),
        ], detail=status, **at)


def _family(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "family_history", profile):
        status = dict(review_words.STATUS_LABELS["family_history"])[r["status"]]
        find.add("family_history", f"{r['relation'].capitalize()}: {r['condition']}", [
            ("Status", status), ("Age when it began", r["onset_age"]), ("Age at death, from this", r["death_age"]), ("Detail", r["detail"]),
        ], detail=status, **_at(profile, "family_history", r))


def _questionnaires(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "questionnaires", profile):
        at = _at(profile, "questionnaires", r)
        find.add("questionnaires", _join(r["instrument"], r["subscale"]), [("Score", questionnaires.printed(r)), ("Severity", r["severity"])],
                 detail=questionnaires.printed(r), **at | {"date": local_day(r["answered_at"]) or at["date"]})


def _cultures(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "cultures", profile):
        at = _at(profile, "cultures", r)
        find.add("cultures", _join(r["test"] or "Culture", f"({r['specimen']})" if r["specimen"] else ""), [
            ("Organism", r["organism"]), ("Amount", r["growth"]), ("Result", r["result"]), ("Isolate", r["isolate"]),
        ], detail=_join(r["organism"] or r["result"], r["growth"]), **at | {"date": local_day(r["collected_at"]) or at["date"]})
    for r in _rows(conn, "susceptibilities", profile):
        at = _at(profile, "susceptibilities", r)
        found = _join(r["result"], r["value_raw"], r["unit_raw"] if r["value_raw"] else "")
        find.add("cultures", f"{r['antibiotic']} against {r['organism']}", [
            ("Result", found), ("Method", r["method"]), ("Sample", r["specimen"]), ("Isolate", r["isolate"]),
        ], detail=found, **at | {"date": local_day(r["collected_at"]) or at["date"]})


def _imaging(conn, profile: str, find: _Finder) -> None:
    for r in _rows(conn, "imaging_studies", profile):
        extra = r["incidental"] if r["incidental"] not in ("0", "1") else None  # some records hold only yes or no
        find.add("imaging", _join(r["modality"], r["region"]),
                 [("Impression", r["impression"]), ("Incidental finding", extra)], heading="Imaging study", **_at(profile, "imaging_studies", r))


def _follow_ups(conn, root: Path, profile: str, find: _Finder) -> None:
    from diagnoser import followups

    closed = followups.closed_in_files(root, profile, conn)  # one closed since the last update isn't on Trends any more
    seen: dict[str, int] = {}
    for r in _rows(conn, "follow_ups", profile):  # in id order, so counting gives each its place in its document
        row = seen.get(r["doc_id"], 0)
        seen[r["doc_id"]] = row + 1
        at = _at(profile, "follow_ups", r)
        status = "closed" if r["status"] == "open" and (r["doc_id"], row) in closed else r["status"]
        if status == "open":
            at["href"] = f"/trends?profile={profile}#fu-{r['doc_id']}-{row}"
        find.add("follow_ups", r["text"], [("Due by", r["due_by"]), ("Reason", r["reason"])],
                 detail=", ".join(x for x in (status, f"due {day_words(r['due_by'])}" if r["due_by"] else "") if x), **at)


def _med_log(log, profile: str, find: _Finder, today: str) -> None:
    periods: dict[str, list[dict]] = {}
    for p in log.periods:
        periods.setdefault(p["item_id"], []).append(p)
    for item_id, item in log.items.items():
        if item["profile"] != profile:
            continue
        mine = periods.get(item_id, [])
        state = log.state(item_id, today)[0]
        fields = [("Type", medications.KIND_LABELS.get(item["kind"], item["kind"])), ("Form and route", item["form_route"]),
                  ("Ingredients", ", ".join(i.get("name") or "" for i in item["rxcui_ingredients"]))]
        for p in reversed(mine):
            fields += [("Dose", medications._dose_text(p)), ("Why it's taken", p["reason"]), ("Why it ended", p["stop_reason"]),
                       ("Side effect", "Stopped because of a side effect" if p["stopped_for_side_effect"] else None),
                       ("Where on the body", p["body_site"]), ("Prescriber", p["prescriber"]), ("Notes", p["notes"])]
        said = {"current": "on the current list", "planned": "planned"}.get(state or "", "not on the current list" if mine else "not started")
        last = mine[-1] if mine else None
        find.add("medications", item["name_entered"], list(dict.fromkeys(fields)), date=(last["start_date"] or "") if last else "",
                 detail=", ".join(x for x in (said, medications._dose_text(last) if last else "") if x),
                 source="medication log, date it was last started or changed" if last and last["start_date"] else "medication log",
                 href=f"/medications?profile={profile}#med-{item_id}")


def _checkin_fields(c: dict) -> list[tuple[str, object]]:
    return [("Character", c["character"]), ("Triggers", c["triggers"]), ("Helped", c["relief"]), ("Function", c["function_note"]),
            ("Treatment", c["treatment"]), ("Ticked", ", ".join(safety_rules.labels(c["signs"] or []))),
            ("Ticked, but not one of the boxes", ", ".join(c["signs_unread"])), ("Notes", c["notes"])]


def _issues(book, profile: str, find: _Finder) -> None:
    page = f"/issues?profile={profile}"
    for (who, issue_id), i in book.issues.items():
        if who != profile:
            continue
        # The page lists only an active issue's newest entries; an older check-in links to its issue.
        listed = {r["event_id"] for r in issues._timeline(book, issue_id) if r["kind"] == "checkin"} if i["status"] == "active" else set()
        history = [("History", f"{a['question']} {_join(a['answer'], a['detail'])}") for a in book.answers.get((profile, issue_id), {}).values()]
        changes = [("Reason", h["reason"]) for h in book.history if h["issue_id"] == issue_id and h["reason"]]
        state = f"{i['status']}, ended {day_words(i['ended'])}" if i["ended"] else i["status"]
        find.add("issues", i["title"], [("Where", i["body_site"]), ("Background", i["notes"]), *changes, *history],
                 date=i["onset"] or "", detail=state, source="issue, date it started" if i["onset"] else "issue",
                 href=f"{page}#issue-{issue_id}")
        for c in book.checkins:
            if c["issue_id"] != issue_id:
                continue
            anchor = f"entry-{c['event_id']}" if c["event_id"] and c["event_id"] in listed else f"issue-{issue_id}"
            find.add("issues", "", _checkin_fields(c), heading="Check-in", context=i["title"], date=issues.day_of(c), detail=i["title"],
                     source="check-in", href=f"{page}#{anchor}")
    for c in book.unmatched:
        find.add("issues", c["name"] or "", _checkin_fields(c), heading="Check-in with no issue", date=issues.day_of(c), detail="matches no issue yet",
                 source="check-in", href=f"{page}#unmatched")


def _not_read_in(root: Path, profile: str) -> tuple[int, int]:
    """(this person's documents that no record was made of yet, documents no person is picked for)."""
    path = root / "private" / "inventory.json"
    if not path.is_file():  # `load_or_empty` reads one that isn't there as "no documents"
        raise UserError("there is no inventory yet")
    inv = inventory.Inventory.load_or_empty(path)
    owners = inventory.root_owners(root)
    folder = root / "verified" / profile
    read_in = {p.stem for p in folder.iterdir() if p.suffix == ".json"} if folder.exists() else set()
    mine, nobody = {doc_id for who, doc_id in review_queue.queue(root) if who == profile}, 0
    for doc_id, e in inv.entries.items():
        if pages.is_web_asset(e.kind, e.format):
            continue
        who = inventory.profile_of(e, owners)
        if who == profile:
            mine.add(doc_id)
        nobody += who is None
    return len(mine - read_in), nobody


# ---- one search -------------------------------------------------------------------------------------------------


def _log(state, exc: Exception) -> None:
    """The error's type and where it happened, without its text: a message can quote what was being read or searched."""
    state.log(RuntimeError(f"search: {type(exc).__name__}").with_traceback(exc.__traceback__))


def _attempt(state, answer: Answer, what: str, step, reason: str = "it couldn't be read"):
    """`step()`, or None with `what` listed as not searched."""
    try:
        return step()
    except Exception as exc:  # a source that fails must be named, never read as no match
        if not isinstance(exc, (UserError, OSError, sqlite3.Error)):
            _log(state, exc)
        answer.problems.append(f"{what}: {reason}")
        return None


def _open(state) -> sqlite3.Connection | None:
    """The database, read from one snapshot; raises when it is locked or damaged."""
    conn = trends.open_cache(state.ctx.cache_db)
    if conn is None:
        return None
    try:
        conn.execute("BEGIN")
        conn.execute("SELECT COUNT(*) FROM documents").fetchone()
    except BaseException:
        conn.close()
        raise
    return conn


def run(state, root: Path | None, profile: str, pats: list[re.Pattern], today: str) -> Answer:
    """Every source, for one person."""
    answer, find = Answer(), _Finder(pats)
    if root is None or not root.is_dir():
        answer.problems.append("Everything: the records folder isn't open")
        return answer

    documents = "Everything read from documents (results, notes, conditions, imaging, follow-ups)"
    before = len(answer.problems)
    conn = _attempt(state, answer, documents, lambda: _open(state), "the database couldn't be read")
    if conn is None:
        answer.database = False
        if len(answer.problems) == before:
            answer.problems.append(f"{documents}: there is no database yet")
    else:
        try:
            for what, step in (
                ("Results", lambda: _results(conn, profile, find)),
                ("Notes", lambda: _notes(conn, profile, find)),
                ("Medications named in documents", lambda: _mentions(conn, profile, find)),
                ("Conditions", lambda: _conditions(conn, profile, find)),
                ("Allergies", lambda: _allergies(conn, profile, find)),
                ("Symptoms", lambda: _symptoms(conn, profile, find)),
                ("Ideas", lambda: _ideas(conn, profile, find)),
                ("Measurements", lambda: _measurements(conn, profile, find)),
                ("Imaging", lambda: _imaging(conn, profile, find)),
                ("Vaccinations", lambda: _immunizations(conn, profile, find)),
                ("Procedures", lambda: _procedures(conn, profile, find)),
                ("Family history", lambda: _family(conn, profile, find)),
                ("Questionnaires", lambda: _questionnaires(conn, profile, find)),
                ("Cultures and antibiotics", lambda: _cultures(conn, profile, find)),
                ("Follow-ups", lambda: _follow_ups(conn, root, profile, find)),
            ):
                failed = len(answer.problems)
                _attempt(state, answer, what, step)
                answer.searched |= len(answer.problems) == failed
        finally:
            conn.close()
        why = _attempt(state, answer, "Newer entries", lambda: loose_ends._database(state, root, profile), "the database couldn't be checked")
        if why is not None and versioning.cache_skew(state.ctx.cache_db, rebuild.SCHEMA_VERSION):
            why = "the database was made by another version of Diagnoser"
        if why:
            answer.problems.append(f"Newer entries: {why}")
        answer.database = why == ""

    # `events.read` leaves out what it can't read without saying so; this names it.
    if problem := _attempt(state, answer, "Saved entries", lambda: events.problem(root)):
        answer.problems.append(f"Saved entries: {problem}")
    log = _attempt(state, answer, "Medication log", lambda: medications.load(root, profile))
    if log is not None:
        answer.searched = True
        _attempt(state, answer, "Medication log", lambda: _med_log(log, profile, find, today))
        if log.skipped:
            answer.problems.append("Medication log: some saved entries were skipped")
    book = _attempt(state, answer, "Issues and check-ins", lambda: issues.load(root, profile))
    if book is not None:
        answer.searched = True
        _attempt(state, answer, "Issues and check-ins", lambda: _issues(book, profile, find))
        if book.skipped:
            answer.problems.append("Issues and check-ins: some saved entries were skipped")

    typed = _attempt(state, answer, "Typed home readings", lambda: home_readings.load(root, profile))
    if typed is not None:
        answer.searched = True
        _attempt(state, answer, "Typed home readings", lambda: _typed_readings(typed, profile, find))
        if typed.unread:
            answer.problems.append("Typed home readings: some saved entries can't be read by this version")

    kept = _attempt(state, answer, "Diaries", lambda: diaries.load(root, profile))
    if kept is not None:
        answer.searched = True
        _attempt(state, answer, "Diaries", lambda: _diaries(kept, profile, find))
        if kept.unread:
            answer.problems.append("Diaries: some saved entries can't be read by this version")

    left = _attempt(state, answer, "Documents not read in yet", lambda: _not_read_in(root, profile), "they couldn't be counted")
    # `review_queue.queue`, which the count uses, leaves out a staged file it can't read.
    if _attempt(state, answer, "Documents waiting for review", lambda: upkeep._unreadable_staging(root)):
        answer.problems.append("Documents waiting for review: some files can't be read")
    if left and left[0]:
        n = left[0]
        answer.notes.append({"text": f"{n} document{' of this person isn' if n == 1 else 's of this person aren'}'t read in yet, so {'its' if n == 1 else 'their'} words can't be found.",
                             "href": "/inventory", "link": "Inventory"})
    if left and left[1]:
        n = left[1]
        answer.notes.append({"text": f"{n} document{' has' if n == 1 else 's have'} no person picked yet, so {'it isn' if n == 1 else 'they aren'}'t searched for anyone.",
                             "href": "/inventory", "link": "Inventory"})
    waiting = _attempt(state, answer, "Phone entries waiting for you", lambda: phone_queue.page_model(root, profile))
    if waiting and (n := len(waiting["answers"]) + len(waiting["waiting"]) + len(waiting["notes"]) + len(waiting["diary"])):
        answer.notes.append({"text": f"{n} phone entr{'y waits' if n == 1 else 'ies wait'} for you and {'isn' if n == 1 else 'aren'}'t searched.",
                             "href": f"/phone?profile={profile}", "link": "Phone queue"})

    for key, label in KINDS:
        hits = sorted(find.hits[key], key=lambda h: h.date, reverse=True)
        if hits:
            answer.groups.append(Group(key, label, hits[:SHOWN], len(hits)))
    return answer


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import (
        _closed, _load, _logs_hint, _profiles, _render, _resolve_profile, _set_profile_cookie,
    )

    r = APIRouter()

    def page(request: Request, cfg, profile: str, status: int = 200, **model):
        return _render("search.html", status, mode=state.mode, nav=build_nav_context(state, request, cfg, profile),
                       **({"typed": "", "typed_search": model.get("typed", ""), "problem": "", "answer": None, "kinds": KINDS} | model))

    def people(cfg) -> list[str]:
        return [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []

    @r.get(PATH)
    async def search_page(request: Request):
        """The empty page: where switching person or appearance on an answer leads. It reads nothing from its address."""
        cfg = _load(state)
        tokens = people(cfg)
        problem = "" if tokens else "Couldn't search: the list of people couldn't be read, or nobody is on it yet."
        return page(request, cfg, _resolve_profile(request, tokens), problem=problem)

    @r.post(PATH)
    async def search(request: Request):
        try:
            return answer_page(request, await request.form())
        except Exception as exc:  # app.py would log the error with its text, which may quote the words
            _log(state, exc)
            return _closed(request, 500, "The search couldn't finish", (
                "Nothing can be said about what your records hold: this is not \"nothing found\". "
                f"For the details, look for the newest error file in {_logs_hint(state)}."
            ))

    def answer_page(request: Request, form):
        from datetime import date

        cfg = _load(state)
        tokens = people(cfg)
        typed, profile = (v if isinstance(v, str) else "" for v in (form.get("q"), form.get("profile")))
        typed = " ".join(typed.split())
        if profile not in tokens:  # never someone else's records instead
            return page(request, cfg, _resolve_profile(request, tokens), 422, typed=typed[:MAX_CHARS], problem=(
                "Nobody's records were searched: the person this box was for couldn't be found in the list of people. Reload the page and try again."))
        if len(typed) > MAX_CHARS:
            resp = page(request, cfg, profile, 422, typed=typed[:MAX_CHARS], problem=f"Not searched: that is over {MAX_CHARS} characters. Use a few words.")
        elif not (pats := patterns(typed)):
            resp = page(request, cfg, profile, 422, typed=typed, problem="Not searched: type a word, or the start of one.")
        else:
            resp = page(request, cfg, profile, typed=typed, answer=run(state, cfg.data_root, profile, pats, date.today().isoformat()))
        _set_profile_cookie(resp, profile)
        return resp

    return r
