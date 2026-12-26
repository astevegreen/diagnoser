"""The regular guests: people who play in every round, compared with their own last rounds.

One run says little, since an AI tester has good and bad days; the same person over several rounds shows whether a change
to the app moved anything. Earlier rounds are read from `playtest/rounds/` on this computer.
"""

from __future__ import annotations

import json
from pathlib import Path

from playtest.people import PEOPLE, called

ROUNDS_BACK = 4


def past(rounds: Path, but: str = "") -> dict[str, list[tuple[str, dict]]]:
    """Each regular's results from earlier rounds, oldest first: (the round's name, the result)."""
    out: dict[str, list[tuple[str, dict]]] = {}
    for file in sorted(rounds.glob("*/*/result.json")):
        name = file.parent.parent.name
        try:
            r = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        person = PEOPLE.get(r.get("person", ""))
        if name != but and person and person.regular and r.get("visits"):
            out.setdefault(person.key, []).append((name, r))
    return {k: v[-ROUNDS_BACK:] for k, v in out.items()}


def _cell(x) -> str:
    return str(x).replace("|", "/").replace("\n", " ")


def _row(name: str, cells: list) -> str:
    return "| " + " | ".join(map(_cell, [name, *cells])) + " |"


def compared(results: list[dict], before: dict[str, list[tuple[str, dict]]]) -> list[str]:
    """The report's part on each regular who played: one column a round, this one last."""
    out: list[str] = []
    for r in results:
        person = PEOPLE[r["person"]]
        earlier = before.get(person.key, [])
        if not person.regular or not earlier or not r["visits"]:
            continue
        runs = [*earlier, ("this round", r)]
        said = [x.get("debrief") or {} for _, x in runs]
        mistakes = [x["visits"][-1].get("misreads", []) for _, x in runs]
        out += ["", f"## {called(r)} over the rounds", "", _row("", [n for n, _ in runs]), "|---" * (len(runs) + 1) + "|",
                _row("Visits played", [len(x["visits"]) for _, x in runs]), _row("Ended", [x["visits"][-1].get("end", "?") for _, x in runs]),
                _row("Ease", [d.get("ease", "?") for d in said]), _row("Useful", [d.get("usefulness", "?") for d in said]),
                _row("Would keep using", [d.get("keep_using", "?") for d in said]),
                _row("Planted mistakes caught", [f"{sum(m['result'] == 'caught' for m in ms)} of {len(ms)}" for ms in mistakes]),
                _row("Times stuck", [sum(len(v.get("stuck", [])) for v in x["visits"]) for _, x in runs]),
                _row("Got stuck on", ["; ".join(map(str, d.get("stuck") or [])) if isinstance(d.get("stuck"), list) else d.get("stuck") or "" for d in said])]
        answers = [{n["what"]: n["answer"] for n in (x.get("needs") or {}).get("needs", [])} for _, x in runs]
        out += [_row(f"Need: {what}", [a.get(what, "not asked") for a in answers]) for what in dict.fromkeys(w for a in answers[::-1] for w in a)]
    return out
