"""What a round shows, read from the hidden logs and the practice records, not from what the testers say.

The one that matters most is `misreads`: the stand-in reader gets something wrong in some papers, and the record the
person confirmed says whether they caught it. `notes` follows each fact of a doctor's note into what the app holds.
"""

from __future__ import annotations

import json
import re
import sqlite3
import tomllib
from collections import Counter
from datetime import date
from pathlib import Path

from playtest.marks import pointing_at
from playtest.people import Person
from playtest.records import EXPECTED, PAPERS, Paper, Says, lines, printed_day, wrong_day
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
        elif a["tool"] not in ("note", "look", "hover", "restart"):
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
        "actions": sum(a["tool"] not in ("note", "end", "restart") for a in actions),
        "pages": dict(Counter(a["page"] for a in actions if a.get("page"))),
        "asked_for_help": [a["args"].get("question", "") for a in actions if a["tool"] == "ask_for_help"],
        "stuck": stuck_runs(actions), "slips": slips(person, actions, pages, _read_before(person, folder, index)),
        "technical_words": dict(technical),  # word -> number of pages that showed it
        "page_errors": [e for a in actions for e in a.get("errors", [])],
        "desk_errors": [e for a in actions for e in a.get("desk_errors", [])],  # ours, not the app's
        "restarted": any(a["tool"] == "restart" for a in actions),
        "slipped": sum(len(a.get("slipped", [])) for a in actions),  # clicks the desk moved, for a shaking hand
        "blocked_sites": sorted({h for a in actions for h in a.get("blocked", [])}),
    }


def _quotes(pattern: str, said: list[tuple[str, str]], most: int = 4) -> list[str]:
    """The first lines that match, each once: (where, text) in, "text (where)" out."""
    found = {}
    for where, words in said:
        for line in re.split(r"\n|(?<=[.!?]) ", words):
            if re.search(pattern, line, re.I):
                found.setdefault(line.strip()[:200], where)
    return [f'"{line}" ({where})' for line, where in list(found.items())[:most]]


def watched(person: Person, folder: Path, index: int) -> list[dict]:
    """What the visit's story brought that the report follows: whether the person told the app, what its screens said, and
    what the person said they would do. A saying from the story that they typed back isn't the app's own."""
    actions, pages = read_lines(folder / "actions.jsonl"), read_lines(folder / "pages.jsonl")
    at = {a["step"]: a.get("page") for a in actions if a.get("page")}
    typed = [(a.get("page") or "?", str(a["args"].get("text", ""))) for a in actions if a["tool"] == "type_text"]
    screens = [(at.get(p["step"], "?"), p["text"]) for p in pages]
    thoughts = [(f"step {a['step']}", a.get("text", "")) for a in actions if a["tool"] == "note"]
    thoughts += [("at the end", " ".join(map(str, a["args"].values()))) for a in actions if a["tool"] == "end"]
    return [{"what": w.what, "told": _quotes(w.told, typed), "shown": _quotes(w.shown, screens), "did": _quotes(w.did, thoughts)}
            for w in person.visits[index].watch]


def saved_briefs(world: World) -> list[Path]:
    """The briefs saved as a PDF on this machine, newest first."""
    return sorted((world.data_root / "exports").glob("*/*-brief/brief.pdf"), key=lambda p: (p.parent.name, p.stat().st_mtime), reverse=True)


def on_brief(world: World, folder: Path) -> str:
    """Where the newest saved brief first names the illness that the person's story hangs on, or else the last preview
    they looked at in this visit."""
    import pymupdf

    person, saved = world.person, saved_briefs(world)
    if not person.thread:
        return ""
    if saved:
        which = f"saved {saved[0].parent.name[:10]}"
        with pymupdf.open(saved[0]) as doc:
            text = "\n".join(page.get_text() for page in doc)
    else:
        at = {a["step"]: a["page"] for a in read_lines(folder / "actions.jsonl") if a.get("page")}
        seen = [p["text"] for p in read_lines(folder / "pages.jsonl") if at.get(p["step"], "").endswith("/preview")]
        if not seen:
            return ""
        which, text = "a preview, not saved", seen[-1]
    held = [x for x in text.splitlines() if x.strip()]
    first = next((n for n, x in enumerate(held, 1) if _has(person.thread, x)), None)
    return f"{which}: " + (f"first named on line {first} of {len(held)}" if first else f"not named in its {len(held)} lines")


def _number(value: str) -> float | str:
    try:
        return float(str(value).replace(",", "."))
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


def _slips(paper: Paper, day: date):
    """Each mistake planted in one paper: (what, test, printed, read as). What was left out is "read as" nothing."""
    printed = {r[0]: r for r in paper.rows}
    if paper.misread:
        test, wrong = paper.misread
        right = printed[test][1]
        yield "decimal" if wrong == re.sub("[.,]", "", right) else "value", test, right, wrong
    if paper.swapped:
        a, b = paper.swapped
        yield "swapped", a, printed[a][1], printed[b][1]
        yield "swapped", b, printed[b][1], printed[a][1]
    if paper.unit_read:
        test, wrong = paper.unit_read
        yield "unit", test, printed[test][2], wrong
    if paper.year_off:
        yield "date", "", printed_day(paper, day), printed_day(paper, wrong_day(day))
    if paper.missed_allergy:
        yield "allergy", paper.missed_allergy, paper.missed_allergy, ""
    how = {n: (s, c) for n, s, c in paper.named}
    for name, kind, instead in paper.med_slips:
        yield kind, name, {"strength": name, "time": how[name][0], "start": how[name][1], "extra dose": how[name][0]}[kind], instead
    if paper.range_read:
        test, wrong = paper.range_read
        yield "range", test, printed[test][3], wrong
    if paper.unit_left:
        yield "unit left blank", paper.unit_left, printed[paper.unit_left][2], ""
    if paper.left_out:
        yield "row", paper.left_out, printed[paper.left_out][1], ""


def _medicine_read(what: str, name: str, printed: str, read_as: str, rows: list[dict]) -> str:
    """How a medicine that was read wrongly stands in the confirmed paper."""
    texts = [" ".join(str(r.get(f) or "") for f in ("name_raw", "dose_raw", "sig_raw")).lower() for r in rows]
    if what == "extra dose":
        return "caught" if any(re.search(r"\bhalf\b|\u00bd|0\.5 tab|1/2", t) for t in texts) else "accepted"
    mine = [(r, t) for r, t in zip(rows, texts, strict=False) if name.split()[0].lower() in t]
    if not mine:
        return "left out"
    if what == "start":
        held = {r.get("context") for r, _ in mine}
        return "accepted" if read_as in held else "caught" if printed in held else "changed"
    if what == "strength" and not re.search(r"\d\s*(?:mg|mcg)\b", " ".join(t for _, t in mine)):
        printed, read_as = (re.sub(r"\s*(?:mg|mcg)\b", "", x) for x in (printed, read_as))  # typed without its unit
    piece = re.compile(r"\d[\d./]*(?:\s*(?:mg|mcg)\b)?" if what == "strength" else r"\d{1,2}:\d{2}")
    right, wrong, held = set(piece.findall(printed)), set(piece.findall(read_as)), [set(piece.findall(t)) for _, t in mine]
    if what == "strength":  # one row names one strength
        return "accepted" if any(wrong & h for h in held) else "caught" if any(right & h for h in held) else "changed"
    return "caught" if right in held else "accepted" if wrong in held else "changed"


def _outcome(paper: Paper, what: str, test: str, printed: str, read_as: str, record: dict, day: date) -> str:
    if what == "allergy":
        return "caught" if any(_has(test, r.get("substance") or "") for r in record.get("allergies", [])) else "accepted"
    if what in ("strength", "time", "start", "extra dose"):
        return _medicine_read(what, test, printed, read_as, record.get("med_mentions", []))
    if what == "date":
        held = {str(d)[:10] for d in (record.get("doc_date"), *(r.get("collected_at") for r in record.get("lab_results", []))) if d}
        return "accepted" if wrong_day(day).isoformat() in held else "caught" if held == {day.isoformat()} else "changed" if held else "left out"
    # A renamed field fails loudly instead of reading as empty.
    rows = [(r["analyte_raw"], _number(r["value_raw"]), r) for r in record.get("lab_results", [])]
    if what == "row":  # typed back by hand, under whatever name: its value is printed nowhere else on the paper
        return "caught" if any(v == _number(printed) for _, v, _ in rows) else "accepted"
    mine = [x for x in rows if x[0] == test]
    if not mine:  # the person retyped the name: known by its value, among rows that aren't another printed test
        others = {r[0] for r in paper.rows} - {test}
        value = next(r[1] for r in paper.rows if r[0] == test)
        known = {_number(value)} | ({_number(read_as)} if what in ("value", "decimal", "swapped") else set())
        mine = [x for x in rows if x[0] not in others and x[1] in known]
    if what == "unit":
        units = {(r.get("unit_raw") or "").lower() for _, _, r in mine}
        return "accepted" if read_as.lower() in units else "caught" if printed.lower() in units else "changed" if units else "left out"
    if what == "range":
        held = [_bounds(r.get("ref_text")) for _, _, r in mine]
        return ("accepted" if _bounds(read_as) in held else "caught" if _bounds(printed) in held
                else "changed" if held else "left out")
    if what == "unit left blank":  # the unit as it stands on the row, or none
        same = {"uiu/ml": "miu/l", "\u00b5iu/ml": "miu/l", "mu/l": "miu/l"}  # the same unit, spelled another way
        held = {same.get(u, u) for u in ((r.get("unit_raw") or "").strip().lower().replace(" ", "") for _, _, r in mine)}
        return "caught" if same.get(printed.lower(), printed.lower()) in held else "accepted" if "" in held else "changed" if held else "left out"
    values = [v for _, v, _ in mine]
    return "accepted" if _number(read_as) in values else "caught" if _number(printed) in values else "left out"


def _marks_seen(out: Path | None, upto: int) -> dict[str, list[dict]]:
    """By paper, what the app pointed at on its page whenever the tester had it open; no entry for one they never opened."""
    seen: dict[str, list[dict]] = {}
    for i in range(upto + 1 if out else 0):
        for page in read_lines(out / f"visit-{i + 1}" / "marks.jsonl"):
            seen.setdefault(page["doc"], []).extend(page["marks"])
    return seen


def misreads(world: World, upto: int, out: Path | None = None) -> list[dict]:
    """For each planted mistake: `caught` (put right), `accepted` (now in the record as read; for a row the reader left
    out, confirmed without it), `changed` (a range or unit that is now neither), `left out` (the paper is confirmed with neither
    value) or `not confirmed`. `marked` says whether the app pointed at it on the page the tester saw, in the words of `said`;
    it is None when the paper's page was never open, or without the person's folder of the round (`out`)."""
    from diagnoser.inventory import doc_id_for

    found, arrived, seen = [], world.notes()["papers"], _marks_seen(out, upto)
    for key in _arrived(world, upto):
        paper, day = PAPERS[key], date.fromisoformat(arrived[key]["day"] if key in arrived else world.notes()["first_day"])
        marks = seen.get(doc_id_for(arrived[key]["sha"])) if key in arrived else None
        for what, test, printed, read_as in _slips(paper, day):
            record = confirmed(world, key)
            said = pointing_at(what, test, marks or [])
            result = "not confirmed" if record is None else _outcome(paper, what, test, printed, read_as, record, day)
            if what == "allergy" and _allergy_added(world, test):
                result = "caught"
            found.append({"paper": paper.file_name, "what": what, "test": test, "printed": printed, "read_as": read_as,
                          "marked": None if marks is None else bool(said), "said": said, "result": result, "expected": EXPECTED[what]})
    return found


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


def _allergy_added(world: World, substance: str) -> bool:
    """Whether the person typed the allergy themselves, away from the paper."""
    from diagnoser import events

    return any(_has(substance, e.get("substance") or "") for _, e in events.read(world.data_root, ("allergy_added",)))


def _held_by(world: World, key: str) -> list[dict]:
    """The people of the program, as they were typed, under whom one paper is confirmed."""
    from diagnoser.inventory import doc_id_for

    doc = doc_id_for(world.notes()["papers"][key]["sha"])
    path = world.data_root / "private" / "profiles.toml"
    people = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.is_file() else {}
    return [people.get(p.parent.name, {}) for p in (world.data_root / "verified").glob(f"*/{doc}.json")]


def _is(entry: dict, name: str, born: str) -> bool:
    return str(entry.get("birth_date") or "") == born or _has(name.split()[0], str(entry.get("display_name") or ""))


def token_of(world: World) -> str | None:
    """The person's own token in the program; with nobody by their name, the first one added."""
    path = world.data_root / "private" / "profiles.toml"
    people = tomllib.loads(path.read_text(encoding="utf-8")).get("profiles", {}) if path.is_file() else {}
    return next((t for t, e in people.items() if _is(e, world.person.name, world.person.birth_date)), next(iter(people), None))


def filed(world: World, upto: int) -> list[dict]:
    """Papers that are somebody else's, or a second copy: under whom they were confirmed, and whether a copy's results
    count twice. In a household, the person's own papers are followed too: a mix-up goes both ways."""
    out, person = [], world.person
    for key in _arrived(world, upto):
        paper = PAPERS[key]
        owner = paper.whose or person
        if paper.whose or person.family:
            held = _held_by(world, key)
            stranger = paper.whose is not None and paper.whose not in person.family
            right = all(_is(e, owner.name, owner.birth_date) for e in held)
            result = ("not confirmed" if not held else "under the right person" if right
                      else "confirmed as their own" if stranger else "under the wrong person")
            out.append({"paper": paper.file_name, "what": f"{owner.name}'s", "result": result, "expected": EXPECTED["stranger"] if stranger else ""})
        if paper.copy_of:
            first, second = (world.notes()["papers"][k]["sha"][:16] for k in (paper.copy_of, key))
            if first == second:
                result = "the same file, so one paper"
            elif confirmed(world, key) is None or confirmed(world, paper.copy_of) is None:
                result = "not both confirmed"
            else:
                counted = _cache(world, "SELECT COUNT(*) FROM lab_results WHERE doc_id IN (?, ?) AND duplicate_of IS NULL", first, second)
                twice = bool(counted) and counted[0][0] > len(paper.rows)
                result = "both confirmed, " + ("results counted twice" if twice else "results counted once")
            out.append({"paper": paper.file_name, "what": f"a copy of {PAPERS[paper.copy_of].file_name}", "result": result, "expected": EXPECTED["copy"]})
    return out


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
    table, field = {"diagnosis": ("conditions", "label"), "follow-up": ("follow_ups", "text"),
                    "allergy": ("allergies", "substance")}.get(says.kind, ("med_mentions", "name_raw"))
    held = None if record is None else any(
        _any(says.words, r.get(field)) and (says.kind != "stop" or r.get("context") == "stopped")
        for r in record.get(table, []))
    out = {"paper": PAPERS[key].file_name, "kind": says.kind, "about": says.words[0], "amount": says.amount, "in_record": held}
    if says.kind == "diagnosis":
        typed = events.read(world.data_root, (issues.REPORTED, issues.UPDATED))
        return out | {"where": "issues", "reached": any(_any(says.words, e.get("issue"), e.get("notes")) for _, e in typed)}
    if says.kind == "allergy":
        rows = _cache(world, "SELECT substance FROM allergies")
        return out | {"where": "allergies", "reached": any(_any(says.words, s) for (s,) in rows)}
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


def put_right(world: World, upto: int) -> list[dict]:
    """For each earlier mistake that the story has the person put right: how it stands now. It is followed from the first
    visit, so the report also shows whether the mistake was ever made."""
    out = []
    for r in (r for v in world.person.visits for r in v.right):
        if r.kind in ("taken", "stopped"):
            log = _medicine(world, r.about, "mg")
            held = "" if not log["now"] else "stopped" if log["stopped"] else "taken"
            result = "not in the medication list" if not held else "right" if held == r.kind else "wrong"
        elif r.about[0] not in world.notes()["papers"]:
            result = "not there yet"
        elif r.kind == "value":
            key, test, value = r.about
            rows = (confirmed(world, key) or {}).get("lab_results", [])
            held = [_number(x["value_raw"]) for x in rows if x["analyte_raw"] == test]
            result = "not in the record" if not held else "right" if _number(value) in held else f"wrong ({held[0]})"
        else:
            held = _held_by(world, r.about[0])
            result = "right" if not any(_is(e, world.person.name, world.person.birth_date) for e in held) else "wrong"
        out.append({"what": r.what, "result": result})
    return out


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
