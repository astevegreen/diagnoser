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


def _bounds(text: str | None) -> tuple[float | None, float | None]:
    """A range as its two numbers, however it was typed: "0.5 to 1.1 mg/dL" is "0.50-1.10"."""
    from diagnoser.checks import parse_range

    return parse_range(re.sub(r"(?<=\d)\s*(?:to|\u2013|\u2014)\s*(?=\d)", "-", text or "", flags=re.I))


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


def _outcome(paper: Paper, what: str, test: str, printed: str, read_as: str, record: dict) -> str:
    # A renamed field fails loudly instead of reading as empty.
    rows = [(r["analyte_raw"], _number(r["value_raw"]), r) for r in record.get("lab_results", [])]
    if what == "row":  # typed back by hand, under whatever name: its value is printed nowhere else on the paper
        return "caught" if any(v == _number(printed) for _, v, _ in rows) else "accepted"
    mine = [x for x in rows if x[0] == test]
    if not mine:  # the person retyped the name: known by its value, among rows that aren't another printed test
        others = {r[0] for r in paper.rows} - {test}
        value = next(r[1] for r in paper.rows if r[0] == test)
        known = {_number(value)} | ({_number(read_as)} if what == "value" else set())
        mine = [x for x in rows if x[0] not in others and x[1] in known]
    if what == "range":
        held = [_bounds(r.get("ref_text")) for _, _, r in mine]
        return ("accepted" if _bounds(read_as) in held else "caught" if _bounds(printed) in held
                else "changed" if held else "left out")
    values = [v for _, v, _ in mine]
    return "accepted" if _number(read_as) in values else "caught" if _number(printed) in values else "left out"


def misreads(world: World, upto: int) -> list[dict]:
    """For each planted mistake: `caught` (put right), `accepted` (now in the record as read; for a row the reader left
    out, confirmed without it), `changed` (a range that is now neither), `left out` (the paper is confirmed with neither
    value) or `not confirmed`. `marked` says whether the app points the person at it: a left-out row and a wrong
    range are checked only where the page has its own text, so not on a scan."""
    out = []
    for key in _arrived(world, upto):
        paper = PAPERS[key]
        for what, test, printed, read_as in _slips(paper):
            record = confirmed(world, key)
            result = "not confirmed" if record is None else _outcome(paper, what, test, printed, read_as, record)
            out.append({"paper": paper.file_name, "what": what, "test": test, "printed": printed, "read_as": read_as,
                        "marked": what == "value" or not paper.scan, "result": result})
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


_MG = {"g": 1000.0, "gram": 1000.0, "mg": 1.0, "milligram": 1.0, "mcg": 0.001, "\u00b5g": 0.001, "\u03bcg": 0.001, "ug": 0.001,
       "microgram": 0.001}
_COUNTED = {"tablet", "tab", "capsule", "cap", "pill"}
_STRENGTH = re.compile(r"(\d+(?:\.\d+)?)\s*(mg|mcg|\u00b5g|\u03bcg|ug|g)\b", re.I)


def _dose(period: dict, name: str, unit: str) -> float | None:
    """One logged period's dose in the note's `unit`. The strength typed into the medicine's name is multiplied by a
    count of tablets, and stands in where no amount was typed. A bare number is the dose itself, unless it is so small
    beside that strength that it can only be a count."""
    amount = None if period["dose_amount"] is None else float(period["dose_amount"])
    logged = (period["dose_unit"] or "").strip().lower().rstrip(".").removesuffix("s")
    found = _STRENGTH.search(re.sub(r"(?<=\d),(?=\d{3})", "", name))
    strength = float(found.group(1)) * _MG[found.group(2).lower()] if found else None
    if amount is not None and logged in _MG:
        mg = amount * _MG[logged]
    elif strength is not None and (amount is None or logged in _COUNTED):
        mg = strength * (1 if amount is None else amount)
    elif amount is not None and not logged:
        if strength is None or amount not in (0.5, 1, 2, 3, 4):
            return amount
        mg = strength * amount
    else:
        return None
    return round(mg / _MG[unit], 6)


def _medicine(world: World, words: tuple[str, ...], unit: str) -> dict:
    """What the medication log holds for one medicine, over every entry that names it: `stopped` (none still taken),
    `now` (the dose of each entry still taken, or of the stopped ones when none is) and `before` (earlier doses)."""
    from diagnoser import events, regimen

    log = regimen.replay(events.read(world.data_root, regimen.EVENT_KINDS))
    mine = {i: x["name_entered"] for i, x in log.items.items()
            if _any(words, x["name_entered"], *(n["name"] for n in x["rxcui_ingredients"]))}
    periods = {i: [p for p in log.periods if p["item_id"] == i] for i in mine}
    periods = {i: ps for i, ps in periods.items() if ps}
    taken = [i for i in periods if i in log.open]
    shown = taken or list(periods)
    now = [_dose(periods[i][-1], mine[i], unit) for i in shown]
    before = [d for i, ps in periods.items() for p in (ps[:-1] if i in shown else ps) if (d := _dose(p, mine[i], unit)) is not None]
    return {"stopped": bool(periods) and not taken, "now": now, "before": before}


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
    log = _medicine(world, says.words, says.unit)
    if says.kind == "stop":
        return out | {"where": "medication list", "reached": log["stopped"]}
    agrees = bool(log["now"]) and all(d == says.amount for d in log["now"])
    out["log_holds"] = log["now"]
    if says.kind == "dose":
        return out | {"where": "medication list", "reached": agrees}
    # A disagreement: the app lists the two doses against each other until the log is changed, and then drops the row.
    raised = _cache(world, "SELECT m.name_raw FROM reconciliation_items r JOIN record_med_mentions m ON m.id = r.mention_id "
                           "WHERE m.doc_id = ? AND r.kind = 'dose_mismatch'", doc)
    changed = agrees and any(d != says.amount for d in log["before"])
    if changed:
        out["changed_from"] = next(d for d in reversed(log["before"]) if d != says.amount)
    return out | {"where": "raised by the app or settled", "reached": changed or any(_any(says.words, n) for (n,) in raised)}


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
