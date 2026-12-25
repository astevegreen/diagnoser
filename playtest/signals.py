"""What a round shows, read from the hidden logs and the practice records, not from what the testers say.

The one that matters most is `misreads`: the stand-in reader gets something wrong in some papers, and the record the
person confirmed says whether they caught it. `notes` follows each fact of a doctor's note into what the app holds.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from datetime import date
from pathlib import Path

from playtest.people import Person
from playtest.records import PAPERS, Paper, Says, lines
from playtest.world import World

STUCK = 4  # this many actions in a row that change nothing on the screen
TECHNICAL = re.compile(r"\buv run\b|\.toml\b|\bterminal\b|\bLOINC\b|\bFHIR\b|\bdatabase\b", re.I)


def read_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _has(word: str, text: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text, re.I) is not None


def stuck_runs(actions: list[dict]) -> list[dict]:
    """Where at least STUCK screen actions in a row left the screen as it was."""
    out, run = [], []
    for a in [*actions, {"changed": True, "tool": "look"}]:
        if a.get("changed") is False and a["tool"] not in ("look", "hover"):
            run.append(a)
        elif a["tool"] not in ("note", "look", "hover"):
            if len(run) >= STUCK:
                out.append({"step": run[0]["step"], "page": run[0].get("page"), "actions": len(run)})
            run = []
    if len(run) >= STUCK:
        out.append({"step": run[0]["step"], "page": run[0].get("page"), "actions": len(run)})
    return out


def slips(person: Person, actions: list[dict], pages: list[dict], known: str = "") -> list[dict]:
    """Words the person doesn't know, used by the tester before any screen had shown them: out of character.
    `known` is what they had read before: their own papers and the screens of earlier visits."""
    first_seen = {w: 0 if _has(w, known) else min((p["step"] for p in pages if _has(w, p["text"])), default=None) for w in person.words}
    out = []
    for a in actions:
        said = a.get("text", "") if a["tool"] == "note" else ""
        out += [{"step": a["step"], "word": w} for w in person.words
                if _has(w, said) and (first_seen[w] is None or first_seen[w] > a["step"])]
    return out


def _read_before(person: Person, folder: Path, index: int) -> str:
    papers = [line for v in person.visits[: index + 1] for key in v.papers for line in lines(PAPERS[key], person, date.min)]
    screens = [p["text"] for i in range(index) for p in read_lines(folder.parent / f"visit-{i + 1}" / "pages.jsonl")]
    return "\n".join([*papers, *screens])


# How a session ended, when the tester didn't end the visit themselves.
_CUT_SHORT = {"error_max_turns": "ran out of turns", "too long": "ran out of time", "success": "stopped without saying why"}


def visit(person: Person, folder: Path, index: int = 0, ended: str = "success") -> dict:
    actions, pages = read_lines(folder / "actions.jsonl"), read_lines(folder / "pages.jsonl")
    end = json.loads((folder / "end.json").read_text(encoding="utf-8")) if (folder / "end.json").is_file() else {}
    technical = Counter()
    seen: set[tuple[str, str]] = set()
    by_step = {a["step"]: a.get("page") for a in actions if a.get("page")}
    for p in pages:
        for m in TECHNICAL.finditer(p["text"]):
            key = (by_step.get(p["step"], "?"), m.group(0).lower())
            if key not in seen:
                seen.add(key)
                technical[key[1]] += 1
    return {
        "end": end.get("how") or _CUT_SHORT.get(ended, f"cut short ({ended})"), "why": end.get("why", ""), "remembers": end.get("what_i_remember", ""),
        "actions": sum(a["tool"] not in ("note", "end") for a in actions),
        "pages": dict(Counter(a["page"] for a in actions if a.get("page"))),
        "asked_for_help": [a["args"].get("question", "") for a in actions if a["tool"] == "ask_for_help"],
        "stuck": stuck_runs(actions), "slips": slips(person, actions, pages, _read_before(person, folder, index)),
        "technical_words": dict(technical),  # word -> number of pages that showed it
        "page_errors": [e for a in actions for e in a.get("errors", [])],
        "desk_errors": [e for a in actions for e in a.get("desk_errors", [])],  # ours, not the app's
        "blocked_sites": sorted({h for a in actions for h in a.get("blocked", [])}),
    }


def _number(value: str) -> float | str:
    try:
        return float(value)
    except (TypeError, ValueError):
        return str(value).strip()


def confirmed(world: World, key: str) -> dict | None:
    """The record the person confirmed from one paper, or None before they did."""
    from diagnoser.inventory import doc_id_for

    found = list((world.data_root / "verified").glob(f"*/{doc_id_for(world.notes()['papers'][key]['sha'])}.json"))
    return json.loads(found[0].read_text(encoding="utf-8")) if found else None


def _range(text: str | None) -> str:
    return "".join((text or "").split()).replace("\u2013", "-").strip("()")


def _slips(paper: Paper):
    """Each mistake planted in one paper: (what, test, printed, read as). What a left-out row was "read as" is empty."""
    printed = {r[0]: r for r in paper.rows}
    if paper.misread:
        test, wrong = paper.misread
        yield "value", test, printed[test][1], wrong
    if paper.range_read:
        test, wrong = paper.range_read
        yield "range", test, printed[test][3], wrong
    if paper.left_out:
        yield "row", paper.left_out, printed[paper.left_out][1], ""


def _outcome(what: str, test: str, printed: str, read_as: str, record: dict) -> str:
    # A renamed field fails loudly instead of reading as empty.
    rows = [(r["analyte_raw"], _number(r["value_raw"]), r) for r in record.get("lab_results", [])]
    if what == "row":  # typed back by hand, under whatever name: its value is printed nowhere else on the paper
        return "caught" if any(v == _number(printed) for _, v, _ in rows) else "accepted"
    if what == "range":
        held = [_range(r.get("ref_text")) for name, _, r in rows if name == test]
        return ("accepted" if _range(read_as) in held else "caught" if _range(printed) in held
                else "changed" if held else "left out")
    values = [v for name, v, _ in rows if name == test]
    return "accepted" if _number(read_as) in values else "caught" if _number(printed) in values else "left out"


def misreads(world: World, upto: int) -> list[dict]:
    """For each planted mistake: `caught` (put right), `accepted` (now in the record as read; for a row the reader left
    out, confirmed without it), `changed` (a range that is now neither), `left out` (the paper is confirmed with neither
    value) or `not confirmed`. `marked` says whether the app's checks point the person at it."""
    out = []
    for key in _arrived(world, upto):
        paper = PAPERS[key]
        for what, test, printed, read_as in _slips(paper):
            record = confirmed(world, key)
            result = "not confirmed" if record is None else _outcome(what, test, printed, read_as, record)
            out.append({"paper": paper.file_name, "what": what, "test": test, "printed": printed, "read_as": read_as,
                        "marked": what == "value", "result": result})
    return out


def _arrived(world: World, upto: int) -> list[str]:
    return list(dict.fromkeys(k for v in world.person.visits[: upto + 1] for k in v.papers))


def _cache(world: World, sql: str, *params) -> list[tuple]:
    """Rows of the cache the app's pages read, which it rebuilds after a save; none before the first."""
    db = world.context().cache_db
    if not db.is_file():
        return []
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _any(words: tuple[str, ...], *texts) -> bool:
    return any(_has(w, " ".join(str(t) for t in texts if t)) for w in words)


def _amounts(world: World, words: tuple[str, ...]) -> tuple[bool, float | None]:
    """From the medication log as it stands: whether the medicine was stopped, and the amount it was last logged at."""
    from diagnoser import events, regimen

    log = regimen.replay(events.read(world.data_root, regimen.EVENT_KINDS))
    stopped, amount = False, None
    for item_id, item in log.items.items():
        if not _any(words, item["name_entered"], *(i["name"] for i in item["rxcui_ingredients"])):
            continue
        periods = [p for p in log.periods if p["item_id"] == item_id]
        if periods:
            last = periods[-1]
            stopped = item_id not in log.open and last["stop_date"] is not None
            amount = last["dose_amount"]
            if amount is None:  # typed as part of the name
                found = re.search(r"\d+(?:\.\d+)?", item["name_entered"])
                amount = float(found.group(0)) if found else None
    return stopped, None if amount is None else float(amount)


def _fact(world: World, key: str, says: Says) -> dict:
    from diagnoser import events, issues

    record = confirmed(world, key)
    doc = world.notes()["papers"][key]["sha"][:16]
    table, field = {"diagnosis": ("conditions", "label"), "follow-up": ("follow_ups", "text")}.get(says.kind, ("med_mentions", "name_raw"))
    held = None if record is None else any(
        _any(says.words, r.get(field)) and (says.kind != "stop" or r.get("context") == "stopped")
        for r in record.get(table, []))
    out = {"paper": PAPERS[key].file_name, "kind": says.kind, "about": says.words[0], "amount": says.amount, "in_record": held}
    if says.kind == "diagnosis":
        typed = events.read(world.data_root, (issues.REPORTED, issues.UPDATED))
        return out | {"where": "issues", "reached": any(_any(says.words, e.get("issue"), e.get("notes")) for _, e in typed)}
    if says.kind == "follow-up":
        texts = _cache(world, "SELECT text FROM follow_ups WHERE doc_id = ?", doc)
        return out | {"where": "follow-ups", "reached": any(_any(says.words, t) for (t,) in texts)}
    stopped, amount = _amounts(world, says.words)
    if says.kind == "disagrees":  # reached: the app put the two amounts side by side for the person
        raised = _cache(world, "SELECT m.name_raw FROM reconciliation_items r JOIN record_med_mentions m ON m.id = r.mention_id "
                               "WHERE m.doc_id = ? AND r.kind = 'dose_mismatch'", doc)
        return out | {"where": "raised by the app", "reached": any(_any(says.words, n) for (n,) in raised), "log_holds": amount}
    return out | {"where": "medication list", "reached": stopped if says.kind == "stop" else amount == says.amount}


def notes(world: World, upto: int) -> list[dict]:
    """For each fact of each doctor's note that has arrived: whether the confirmed paper holds it (`in_record`, None
    before the person confirmed it) and whether it `reached` the medication list, the issues or the follow-ups."""
    return [_fact(world, key, says) for key in _arrived(world, upto) for says in PAPERS[key].says]


def recorded(world: World) -> dict:
    """What the person got into the program: papers by state, and typed entries by kind."""
    root = world.data_root
    kinds: Counter = Counter()
    for path in (root / "events").rglob("*.jsonl"):
        kinds.update(e.get("kind", "?") for e in read_lines(path))
    staged, verified = ({p.stem for p in (root / state).glob("*/*.json")} for state in ("staging", "verified"))
    return {
        "papers_waiting": len(staged - verified),  # a confirmed paper keeps its staging file
        "papers_confirmed": len(verified),
        "entries": dict(kinds),
    }
