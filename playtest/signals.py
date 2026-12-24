"""What a round shows, read from the hidden logs and the practice records, not from what the testers say.

The one that matters most is `misreads`: the stand-in reader gets one value wrong in some papers, and the record the
person confirmed says whether they caught it.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from playtest.people import Person
from playtest.records import PAPERS, lines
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


def confirmed(world: World, key: str) -> list[tuple[str, float | str]] | None:
    """Every (test, value) the person confirmed from one paper, or None before they did. A renamed field fails loudly
    instead of reading as empty."""
    from diagnoser.inventory import doc_id_for

    found = list((world.data_root / "verified").glob(f"*/{doc_id_for(world.notes()['papers'][key]['sha'])}.json"))
    if not found:
        return None
    return [(row["analyte_raw"], _number(row["value_raw"])) for row in json.loads(found[0].read_text(encoding="utf-8")).get("lab_results", [])]


def misreads(world: World, upto: int) -> list[dict]:
    """For each value the reader got wrong: `caught` (corrected), `accepted` (now in the record), `left out`
    (the paper is confirmed with neither value) or `not confirmed`."""
    out = []
    for key in dict.fromkeys(k for v in world.person.visits[: upto + 1] for k in v.papers):
        paper = PAPERS[key]
        if not paper.misread:
            continue
        test, wrong = paper.misread
        right = next(r[1] for r in paper.rows if r[0] == test)
        held = confirmed(world, key)
        result = ("not confirmed" if held is None else "accepted" if (test, _number(wrong)) in held
                  else "caught" if (test, _number(right)) in held else "left out")
        out.append({"paper": paper.file_name, "test": test, "printed": right, "read_as": wrong, "result": result})
    return out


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
