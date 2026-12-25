"""Closing a follow-up (PLAN §5.1 `follow_ups`, §4.5 "follow-up closures" are owner-only).

The owner closes or dismisses an open follow-up on the trends page, optionally
naming the later document that answered it. The page appends a
`follow_up_closed` event; `rebuild` applies the last one per follow-up to
`status`, `closed_by_doc` and `reason`. A follow-up is named in events by its
document and row key (`rowkey.py`), because cache ids change on every rebuild
and its position can change with a correction or a dropped row. `row`, its
position when it was closed, names it only in events from before row keys.

The page also reads the event files, so a follow-up leaves the open list as
soon as it is closed, before the next `rebuild`.

The scanner (PLAN §6 M5) matches each open follow-up against the profile's
later documents and suggests the ones that may answer it (`suggest`), reading a
panel's name ("lipid panel") through the panels the owner accepted (`panels.py`), and lists
the open loops with their due status for the page and the brief (`open_loops`).
It only suggests: nothing closes until the owner closes or dismisses on the page.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from datetime import date
from functools import lru_cache
from pathlib import Path

from diagnoser import body_scans, events, panels, questionnaires, rowkey, test_numbers
from diagnoser.dates import surely_after
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.scrub import Scrubber

KIND = "follow_up_closed"
STATUSES = ("closed", "dismissed")
MAX_REASON = 200
COUNTS = ("follow_ups_closed",)


def _target(ev: dict) -> tuple[str, int] | None:
    """(doc_id, position) for a well-formed event; the position names the follow-up only when there is no `row_key`."""
    try:
        doc_id, row = str(ev["doc_id"]), int(ev["row"])
    except (KeyError, TypeError, ValueError):
        return None
    if not re.fullmatch(DOC_ID, doc_id) or row < 0 or ev.get("status") not in STATUSES:
        return None
    return doc_id, row


def apply(conn: sqlite3.Connection) -> dict[str, int]:
    """Set each closed follow-up's status from the events in the cache; the last event per follow-up wins."""
    last: dict[int, dict] = {}
    rows = rowkey.Resolver(conn, "follow_ups")
    for pid, payload in conn.execute("SELECT profile_id, payload FROM events WHERE kind = ? ORDER BY ts, day, machine, seq, id", (KIND,)):
        ev = json.loads(payload)
        fid = rows.row_id(ev, pid) if _target(ev) else None
        if fid is not None:
            last[fid] = ev
    for fid, ev in sorted(last.items()):
        conn.execute(
            "UPDATE follow_ups SET status = ?, closed_by_doc = ?, reason = ? WHERE id = ?",
            (ev["status"], ev.get("closed_by_doc") or None, ev.get("reason") or None, fid),
        )
    return {"follow_ups_closed": len(last)}


def closed_in_files(root: Path, profile: str, conn: sqlite3.Connection) -> set[tuple[str, int]]:
    """The follow-ups this profile's event files close, including any made since the last rebuild, as (doc_id,
    position) in this cache. A row key the cache doesn't hold closed a row of another revision: rebuild follows it."""
    at = {(doc_id, key): row for (doc_id, row), key in rowkey.by_position(conn, "follow_ups").items()}
    out = set()
    for _p, ev in events.read(root, (KIND,), profile):
        target = _target(ev)
        if target and "row_key" in ev:
            row = at.get((target[0], str(ev["row_key"])))
            target = None if row is None else (target[0], row)
        if target:
            out.add(target)
    return out


def later_documents(conn: sqlite3.Connection, profile: str, doc_id: str) -> list[dict]:
    """The profile's documents dated after the follow-up's own document, oldest first: the "answered by" choices.

    A date known only to the month or year is a span: a document whose date falls inside the
    follow-up's date (or the follow-up's inside the document's), one being a prefix of the other,
    isn't later, so the same day or month never counts."""
    own = conn.execute("SELECT doc_date FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    own = (own[0] if own else None) or ""
    rows = conn.execute(
        """
        SELECT d.doc_id, d.doc_date, d.doc_type FROM documents d JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND d.doc_id != ? AND d.doc_date IS NOT NULL AND d.doc_date != '' AND d.doc_date > ?
          AND NOT (d.verified_at IS NULL AND (d.auto_read_rows > 0 OR d.held_rows > 0))
        ORDER BY d.doc_date, d.doc_id
        """,
        (profile, doc_id, own),
    ).fetchall()
    return [{"doc_id": r[0], "doc_date": r[1], "doc_type": r[2]} for r in rows
            if not own or not (r[1].startswith(own) or own.startswith(r[1]))]


def close(root: Path, conn: sqlite3.Connection, profile: str, form: dict[str, str], machine: str, now: str | None = None) -> dict:
    """Check the page's form against the cache and append the event. Returns it."""
    doc_id, status = form.get("doc_id", ""), form.get("status", "")
    if not re.fullmatch(DOC_ID, doc_id) or status not in STATUSES:
        raise UserError("that follow-up isn't one the page listed")
    if not re.fullmatch(r"[0-9]{1,9}", form.get("row", "")):  # a longer number doesn't fit SQLite's integer
        raise UserError("that follow-up isn't one the page listed")
    row = int(form["row"])
    found = conn.execute(
        """
        SELECT f.status FROM (SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.doc_id ORDER BY f.id) - 1 AS row FROM follow_ups f) f
        JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND f.doc_id = ? AND f.row = ?
        """,
        (profile, doc_id, row),
    ).fetchone()
    if found is None or found[0] != "open" or (doc_id, row) in closed_in_files(root, profile, conn):
        raise UserError("that follow-up isn't one the page listed")
    key = rowkey.by_position(conn, "follow_ups").get((doc_id, row))
    if key is None:
        raise UserError(rowkey.STALE)
    if (form.get("row_key") or None) != key:  # missing or rebuilt since the page was shown, and the rows moved
        raise UserError("that follow-up isn't one the page listed")
    by = (form.get("closed_by_doc_other", "").strip() or form.get("closed_by_doc", "").strip()) if status == "closed" else ""  # a dismissal names no answer
    if by and by not in {d["doc_id"] for d in later_documents(conn, profile, doc_id)}:
        raise UserError("the answering document must be one of this profile's later documents")
    reason = " ".join(form.get("reason", "").split())
    if len(reason) > MAX_REASON:
        raise UserError(f"the reason is longer than {MAX_REASON} characters")
    if reason:
        left = Scrubber.from_identities(root / "private" / "identities.json").survivors(reason, free_text=True)
        if left:
            raise UserError(f"an identifier is in the reason ({', '.join(left)}); remove it, then save")
    event = events.new(KIND, now, doc_id=doc_id, row=row, row_key=key, status=status, closed_by_doc=by or None, reason=reason or None)
    events.append(root, profile, machine, event)
    return event


# ---- the scanner (PLAN §6 M5) ---------------------------------------------------------

MAX_SUGGESTIONS = 3
DUE_SOON_DAYS = 30
DUE_STATUSES = ("overdue", "due_soon", "upcoming", "no_date")
_LOINC_IN_TEXT = re.compile(r"\b\d{1,7}-\d\b")
_PARTIAL_DATE = re.compile(r"\d{4}(?:-\d{2}(?:-\d{2})?)?")


@lru_cache(maxsize=4096)
def _words(text: str | None) -> str:
    return panels.words(text)


def _named(words: str, phrase: str | None, shortest: int = 2) -> bool:
    """Whether `phrase` appears in `words` (made by `_words`) as whole words; a phrase under `shortest`
    characters never does."""
    p = _words(phrase)
    return len(p.strip()) >= shortest and p in words


_GUT = r"(?:gut|stool|fa?ecal|intestinal|gastrointestinal|gi)"
# A gut microbiome test as a follow-up or a note names it. A test is named, or the stool it was
# done on: "the gut microbiome" alone is only talked about.
MICROBIOME_NAMED = (
    rf"(?i:(?:{_GUT}[ -]|(?<!vaginal )(?<!oral )(?<!skin )(?<!scalp )(?<!nasal )(?<!urinary )(?<!salivary )(?<!saliva )(?<!seminal ))"
    r"micro(?:biome|biota) (?:dna )?(?:tests?|testing|analys[ei]s|reports?|sequencing|profil(?:es?|ing)|panels?|screens?|screening)"
    r"|(?:stool|fa?ecal)[ -]microbiome(?! (?:transplant\w*|transfer|therap\w+)))"
)
_MICROBIOME_TEXT = re.compile(rf"(?<![^\W_])(?:{MICROBIOME_NAMED})(?![^\W_])")


# A printed test name this short is often an ordinary word too ("PT", "Na", "CA"); such a test matches by code only.
MIN_TEST_NAME = 3


# Modality codes that are ordinary words in other letters ("call us", "Mr", "pet"): such a code matches only where the
# follow-up writes it in capitals, and never in a text with no lower-case letter ("CALL US").
CAPITALS_ONLY = frozenset({"us", "mr", "pet"})
# The other names a follow-up may give a body scan or another test than the one its report's numbers give it (`_study_of`).
_ALSO_CALLED = {"dxa": ("dxa", "dexa", "bone density", "densitometry"), "bod pod": ("bod pod", "air displacement")}
_ALSO_CALLED["dexa"] = _ALSO_CALLED["dxa"]
_TESTS = {"ecg": ("ecg", "ekg", "electrocardiogram"), "echo": ("echo", "echocardiogram", "echocardiography", "tte", "tee"),
          "holter": ("holter", "heart monitor", "event monitor"), "stress_test": ("stress test", "treadmill test"),
          "lung_function": ("lung function", "pulmonary function", "spirometry", "pfts"), "sleep_study": ("sleep study", "polysomnogram", "polysomnography"),
          "emg": ("emg", "nerve conduction", "electromyography", "electromyogram"),
          "eeg": ("eeg", "electroencephalogram", "electroencephalography"),
          "skin_prick": ("allergy skin test", "allergy skin testing", "skin prick", "skin prick test", "intradermal test", "intradermal testing"),
          "patch_test": ("patch test", "patch testing"), "urodynamics": ("urodynamics", "urodynamic", "cystometry", "cystometrogram"),
          "uroflow": ("uroflowmetry", "uroflow"), "esophageal_manometry": ("esophageal manometry", "oesophageal manometry", "esophageal motility"),
          "anorectal_manometry": ("anorectal manometry",), "ph_study": ("ph study", "ph monitoring", "ph impedance", "ph probe"),
          "gastric_emptying": ("gastric emptying",), "transit_study": ("transit study", "colonic transit", "colon transit", "whole gut transit"),
          "breath_test": tuple(f"{gas} breath" for gas in ("hydrogen", "methane", "lactulose", "glucose", "lactose", "fructose", "sibo")),
          "vng": ("vng", "videonystagmography", "electronystagmography", "caloric test", "caloric testing", "calorics"),
          "vhit": ("vhit", "video head impulse"), "vemp": ("vemp", "vemps", "vestibular evoked myogenic"),
          "rotary_chair": ("rotary chair", "rotational chair"), "posturography": ("posturography",)}
_ALSO_CALLED |= {names[0]: names for names in _TESTS.values()}


def _study_of(kind: str | None, name: str | None, method: str | None, section: str | None = None) -> str | None:
    """The study a measurement's own words name, or None: a test that its number only suggests isn't one."""
    test, said = test_numbers.study(kind, name, method, section) or (None, False)
    return _TESTS[test][0] if said else body_scans.study(kind, name, method)


def _names_modality(text: str | None, words: str, modality: str | None) -> bool:
    """Whether the follow-up's `text` (`words` made from it by `_words`) names an imaging study's modality."""
    code = _words(modality).strip()
    if code in _ALSO_CALLED:
        return any(_named(words, name) for name in _ALSO_CALLED[code])
    if code not in CAPITALS_ONLY:
        return _named(words, modality)
    text = text or ""
    return any(c.islower() for c in text) and re.search(rf"(?<![^\W_]){code.upper()}(?![^\W_])", text) is not None


# A word that names an act on its own, so "repeat colonoscopy" finds "Colonoscopy with polypectomy".
_ACT = re.compile(r"\b((?!anatom|microscop|fluoroscop)\w+(?:scop|tom|plast|centes)(?:y|ies|is|es)|biops(?:y|ies))\b")


def _acts(words: str) -> set[str]:
    return {re.sub(r"(?:ies|y|es|is)$", "", w) for w in _ACT.findall(words)}


def _procedures_named(words: str, name: str | None) -> set[str]:
    """What the follow-up (`words`) names of a procedure: the acts both name, or its whole printed name."""
    return (_acts(words) & _acts(_words(name))) or ({_words(name)} if _named(words, name, MIN_TEST_NAME) else set())


_CULTURE = re.compile(r"\b(?:(\w+) )?(?:re)?cultures?\b")
_ANY_CULTURE = {"repeat", "the", "a", "another", "new", "follow", "up", "final", "same", "this", "that", "of", "for", "and", "or", "with", "check", "obtain", "get", "send", "redo",
                "negative", "positive", "routine", "await", "pending", "in", "on", "his", "her", "your", "next", "second", "recheck", "recommend"}


def _culture_named(words: str, test: str | None, specimen: str | None) -> bool:
    """Whether the follow-up (`words`) names a culture: any, when it doesn't say of what, else one of that sample."""
    own = set(f"{_words(test)} {_words(specimen)}".split())
    return any(m.group(1) is None or m.group(1) in _ANY_CULTURE or m.group(1) in own for m in _CULTURE.finditer(words))


def _day(value: str | None) -> date | None:
    """A date, or a month or year read as its first day; None for anything else."""
    v = (value or "").strip()[:10]
    if not _PARTIAL_DATE.fullmatch(v):
        return None
    try:
        return date.fromisoformat(v + {4: "-01-01", 7: "-01", 10: ""}[len(v)])
    except ValueError:
        return None


def _profile_records(conn: sqlite3.Connection, profile: str) -> tuple[list[tuple], list[tuple], list[tuple], list[tuple]]:
    """The profile's lab results (doc_id, loinc, printed name, specimen), imaging studies (doc_id, modality, region),
    procedures that were done (doc_id, name, date done as printed), and cultures, questionnaires and gut microbiome reports
    (doc_id, table, name, sample, date; a microbiome report has no name or sample, and its date is a sample day or None).

    A document holding the numbers of a DXA, a Bod Pod or a test such as an ECG counts as one study of it."""
    labs = conn.execute(
        """
        SELECT r.doc_id, r.loinc, r.analyte_raw, r.specimen FROM lab_results r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND r.trust NOT IN ('auto_read', 'not_checked') ORDER BY r.doc_id, r.id
        """,
        (profile,),
    ).fetchall()
    imaging = conn.execute(
        """
        SELECT i.doc_id, i.modality, i.region FROM imaging_studies i JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? ORDER BY i.doc_id, i.id
        """,
        (profile,),
    ).fetchall()
    studies = [tuple(r) for r in imaging]
    try:
        measured = conn.execute(
            """
            SELECT m.doc_id, m.kind, m.name, m.method, m.section, m.measured_at FROM measurements m JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
            WHERE p.token = ? AND m.trust NOT IN ('auto_read', 'not_checked') ORDER BY m.doc_id, m.id
            """,
            (profile,),
        ).fetchall()
    except sqlite3.OperationalError:  # a cache from before the table
        measured = []
    held = {(doc, _words(modality).strip()) for doc, modality, _region in studies}
    for doc, modality in dict.fromkeys((r[0], _study_of(*tuple(r)[1:5])) for r in measured):
        code = _words(modality).strip()
        if modality and not any((doc, called) in held for called in (code, *_ALSO_CALLED.get(code, ()))):
            studies.append((doc, modality, None))
    try:  # only what was done: a planned, refused or cancelled one answers nothing
        done = conn.execute(
            """
            SELECT r.doc_id, r.name, r.done_at FROM procedures r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
            WHERE p.token = ? AND r.status = 'done' ORDER BY r.doc_id, r.id
            """,
            (profile,),
        ).fetchall()
    except sqlite3.OperationalError:  # a cache from before the table
        done = []
    other = []
    for table, cols in (("cultures", "r.test, r.specimen, r.collected_at"), ("questionnaires", "r.instrument, NULL, r.answered_at")):
        try:
            other += conn.execute(f"SELECT r.doc_id, '{table}', {cols} FROM {table} r JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) "
                                  "WHERE p.token = ? ORDER BY r.doc_id, r.id", (profile,)).fetchall()
        except sqlite3.OperationalError:  # a cache from before the table
            pass
    # A report is one by its values or by its type. Sequencing takes weeks, so a sample day, where printed, says when it was done.
    sampled = dict.fromkeys((r[0], (r[5] or "")[:10]) for r in measured if r[1] == "microbiome")  # the day: a printed time isn't compared
    of_type = conn.execute("SELECT d.doc_id FROM documents d JOIN profiles p USING (profile_id) WHERE p.token = ? AND d.doc_type = 'microbiome_report' "
                           "ORDER BY d.doc_id", (profile,)).fetchall()
    with_values = {doc for doc, _day in sampled}
    other += [(doc, "microbiome", None, None, day) for doc, day in [*sampled, *((r[0], None) for r in of_type if r[0] not in with_values)]]
    return [tuple(r) for r in labs], studies, [tuple(r) for r in done], [tuple(r) for r in other]


def suggest(conn: sqlite3.Connection, profile: str, doc_id: str, text: str, due_by: str | None = None,
            records: tuple[list[tuple], list[tuple], list[tuple], list[tuple]] | None = None, accepted: list[dict] | None = None) -> list[dict]:
    """The later documents that may answer a follow-up, best first, at most `MAX_SUGGESTIONS`.

    Candidates are `later_documents`: the same profile's documents dated after the
    follow-up's own document, so another profile's document or an earlier one is never
    suggested. A candidate is suggested when it holds evidence, and the evidence is
    lexical (whole words, casefolded), never a reading of what the text means:

    - **a test:** a lab result in it whose LOINC code the follow-up names. The follow-up
      names a code by writing it, by writing the printed name of any of the profile's
      results that carry that code (so "repeat TSH" names TSH's code, and a later
      result printed under another name with that code still matches). A result with no code matches by its printed name alone. A printed name
      under `MIN_TEST_NAME` characters never matches (it is often an ordinary word).
    - **a panel:** a test of an accepted panel (`panels.py`; `accepted`, or those the cache
      holds) that the follow-up names, by code or, with no code, by printed name.
    - **an imaging study:** one whose modality or region the follow-up names, a DXA or a Bod Pod test read from a
      report's measurements included. "US" and "MR"
      count as a modality only in capitals (`CAPITALS_ONLY`).
    - **a procedure:** one recorded as done, on a date surely after the follow-up's own document, that the follow-up
      names (`_procedures_named`). A planned or cancelled one never matches, nor one whose printed date could be earlier:
      a letter's surgical history lists what was done before the follow-up was written too.
    - **a culture or a questionnaire** that the follow-up names (`_culture_named`, `questionnaires.codes`), unless its own
      date is not after the follow-up's document.
    - **a gut microbiome report**, when the follow-up names a microbiome test (`MICROBIOME_NAMED`), unless its sample day
      is not after the follow-up's document.

    The score is the number of distinct things matched: each LOINC code, each
    uncoded test name, each test of a named panel (once, whatever codes it came under), and for each imaging study one for its modality and one for
    its region, each procedure named, each kind of culture or questionnaire named, and one for a microbiome report. Ranking: higher score first; then, with a due date, the document
    nearest it in days either side; without one, the earliest; then date and doc_id.

    Each suggestion is pure data: doc_id, date, type, the matched codes (`loinc`),
    the counts of matched results (`labs`), studies (`imaging`), procedures (`procedures`) and microbiome reports (`microbiome`), how much of each named
    panel it holds (`panels`, from `panels.count`), those counts in words (`holds`), the `score`, and
    `days_from_due` (negative when before the due date; None without one).

    When a named panel finds no such evidence, the later documents with results that have
    no code and no name it knows are given instead, with a `score` of 0: they may hold the
    panel, and nothing can tell until their results have codes.
    """
    later = later_documents(conn, profile, doc_id)
    if not later:
        return []
    labs, imaging, done, other = records if records is not None else _profile_records(conn, profile)
    words = _words(text)
    codes = set(_LOINC_IN_TEXT.findall(text or ""))
    codes |= {code for _doc, code, name, _specimen in labs if code and _named(words, name, MIN_TEST_NAME)}
    asked = panels.named(text, panels.from_cache(conn) if accepted is None else accepted)
    due = _day(due_by)
    labs_in, imaging_in = defaultdict(list), defaultdict(list)
    for doc, code, name, specimen in labs:
        labs_in[doc].append((code, name, specimen))
    for doc, modality, region in imaging:
        imaging_in[doc].append((modality, region))
    own = conn.execute("SELECT doc_date FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
    procedures_in = defaultdict(list)
    for doc, name, when in done:
        if surely_after(when, own[0] if own else None) and (hits := _procedures_named(words, name)):
            procedures_in[doc].append(hits)
    others_in: dict[str, set[tuple[str, str]]] = defaultdict(set)
    microbiome = _MICROBIOME_TEXT.search(text or "") is not None
    for doc, table, name, sample, when in other:
        if when and own and own[0] and not surely_after(when[:10], own[0]):  # the day: a printed time isn't compared
            continue
        if table == "cultures" and _culture_named(words, name, sample):
            others_in[doc].add((table, _words(sample or name)))
        elif table == "questionnaires" and any(_named(words, code, MIN_TEST_NAME) for code in questionnaires.codes(name)):
            others_in[doc].add((table, _words(name)))
        elif table == "microbiome" and microbiome:
            others_in[doc].add((table, ""))
    out, unread = [], []
    for d in later:
        things, matched, lab_rows, alone, studies, score = set(), set(), 0, 0, 0, 0
        for code, name, specimen in labs_in[d["doc_id"]]:
            tests = [t["key"] for p in asked if (t := panels.test_of(p, code, name, specimen)) is not None]
            if tests:
                things.add(("test", tests[0]))  # one test has one key in every panel
            elif (code in codes) if code else _named(words, name, MIN_TEST_NAME):
                things.add(("code", code) if code else ("name", _words(name)))
                alone += 1
            else:
                continue
            lab_rows += 1
            if code:
                matched.add(code)
        for modality, region in imaging_in[d["doc_id"]]:
            hits = int(_names_modality(text, words, modality)) + int(_named(words, region))
            if hits:
                studies += 1
                score += hits
        procedures = procedures_in[d["doc_id"]]
        others = Counter(table for table, _name in others_in[d["doc_id"]])
        score += len(things) + len(set().union(*procedures)) + sum(others.values())
        counts = [c for c in (panels.count(p, labs_in[d["doc_id"]]) for p in asked) if c["held"] or c["conditional"] or c["not_coded"]]
        if not score and not counts:
            continue
        when = _day(d["doc_date"])
        days = (when - due).days if due and when else None
        holds = [f"{alone} result{'s' if alone != 1 else ''}"] if alone else []
        holds += [panels.count_text(c) for c in counts]
        holds += [f"{studies} imaging stud{'ies' if studies != 1 else 'y'}"] if studies else []
        holds += [f"{len(procedures)} procedure{'s' if len(procedures) != 1 else ''}"] if procedures else []
        holds += [f"{n} {word}{'s' if n != 1 else ''}" for table, word in (("cultures", "culture"), ("questionnaires", "questionnaire"), ("microbiome", "gut microbiome report")) if (n := others[table])]
        (out if score else unread).append(d | {
            "loinc": sorted(matched), "labs": lab_rows, "imaging": studies, "procedures": len(procedures), "microbiome": others["microbiome"], "panels": counts, "holds": ", ".join(holds), "score": score,
            "days_from_due": days})
    out = out or unread
    out.sort(key=lambda s: (-s["score"], abs(s["days_from_due"]) if s["days_from_due"] is not None else float("inf"),
                            s["doc_date"], s["doc_id"]))
    return out[:MAX_SUGGESTIONS]


def due_status(due_by: str | None, today: date | str) -> tuple[str, int | None]:
    """(one of `DUE_STATUSES`, days until due): due soon is from today to `DUE_SOON_DAYS` ahead; a month or
    year alone counts from its first day."""
    due, now = _day(due_by), today if isinstance(today, date) else _day(today)
    if due is None or now is None:
        return "no_date", None
    days = (due - now).days
    return ("overdue" if days < 0 else "due_soon" if days <= DUE_SOON_DAYS else "upcoming"), days


def open_loops(conn: sqlite3.Connection, profile: str, today: date | str,
               closed: set[tuple[str, int]] = frozenset()) -> list[dict]:
    """The profile's open follow-ups as the brief and the page consume them: pure data, no free text.

    One entry per open follow-up (`closed` names those closed in the event files since the
    last rebuild; they are left out): its document and position (`doc_id`, `row`), the
    document's date, `due_by`, `due` (one of `DUE_STATUSES`), `days` until due (negative
    when overdue) and `suggested` (see `suggest`). Ordered by due date, undated last, then
    by the document's date, doc_id and row.
    """
    rows = conn.execute(
        """
        SELECT f.doc_id, f.row, d.doc_date, f.due_by, f.text
        FROM (SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.doc_id ORDER BY f.id) - 1 AS row FROM follow_ups f) f
        JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
        WHERE p.token = ? AND f.status = 'open'
        ORDER BY COALESCE(f.due_by, '9999'), COALESCE(d.doc_date, ''), f.doc_id, f.row
        """,
        (profile,),
    ).fetchall()
    records, accepted = _profile_records(conn, profile), panels.from_cache(conn)
    out = []
    for doc_id, row, doc_date, due_by, text in (tuple(r) for r in rows):
        if (doc_id, row) in closed:
            continue
        due, days = due_status(due_by, today)
        out.append({
            "doc_id": doc_id, "row": row, "doc_date": doc_date, "due_by": due_by, "due": due, "days": days,
            "suggested": suggest(conn, profile, doc_id, text, due_by, records, accepted),
        })
    return out
