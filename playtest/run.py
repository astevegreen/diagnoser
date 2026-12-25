"""Play a round.

    uv run --group playtest python -m playtest.run                     # everyone, three visits each
    uv run --group playtest python -m playtest.run --people linda,ruth --visits 1
    uv run --group playtest python -m playtest.run --probe-only        # only check that testers are sealed

Each tester plays their visits in order on one practice machine. Every visit is a new session that knows only what the
person said they would remember, and the last one answers a few questions afterwards. The round is written to
`playtest/rounds/<time>/`: `report.md` first, then a folder per person with every action and picture.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

from playtest import signals
from playtest.people import DEBRIEF, MEDICAL, PEOPLE, TECH, Person, system_prompt, visit_prompt
from playtest.tester import ask, mcp_config, probe
from playtest.world import arrive, build

ROUNDS = Path(__file__).resolve().parent / "rounds"


def practice_home() -> Path:
    """Where the practice machines live: outside the repository and the user's home, so no instruction file is above them."""
    return Path(os.environ.get("DIAGNOSER_PLAYTEST_HOME") or f"{os.environ.get('SystemDrive', 'C:')}/health-practice").resolve()


def as_json(answer: str) -> dict | None:
    found = re.search(r"\{.*\}", answer, re.S)
    try:
        return json.loads(found.group(0)) if found else None
    except ValueError:
        return None


def play(result: dict, person: Person, out: Path, base: Path, seat: Path, first_day: date, opts, plugins: list[str]) -> None:
    """Play one person. `result` is filled as it goes, so a crash keeps the visits before it."""
    world = build(base, person.key, first_day)
    system = out / "system.txt"
    system.write_text(system_prompt(person, first_day), encoding="utf-8")
    memory: list[str] = []
    session = None
    for i in range(min(opts.visits, len(person.visits))):
        folder = out / f"visit-{i + 1}"
        folder.mkdir()
        if i:
            arrive(world, i)
        run = ask(visit_prompt(person, i, " ".join(memory), first_day), seat, folder / "session.jsonl", model=opts.model, system=system,
                  mcp=mcp_config(folder / "desk.json", base, i, folder), turns=opts.turns, minutes=opts.minutes, plugins=plugins)
        seen = signals.visit(person, folder, i, run.ended) | {"day": person.visits[i].day, "session_end": run.ended, "problems": run.problems,
                                                "misreads": signals.misreads(world, i), "notes": signals.notes(world, i),
                                                "recorded": signals.recorded(world)}
        result["visits"].append(seen)
        result["cost"] += run.cost
        result["turns"] += run.turns
        session = run.session
        print(f"{person.key} visit {i + 1}: {seen['end']}, {seen['actions']} actions, {run.ended}", flush=True)
        if run.problems or not seen["actions"]:
            return
        memory.append(seen["remembers"])
        if seen["end"] == "gave up":
            break
    if session:
        after = ask(DEBRIEF, seat, out / "debrief.jsonl", model=opts.model, system=system, mcp=mcp_config(out / "closed.json", base, 0, out, "--closed"),
                    turns=3, minutes=5, resume=session, plugins=plugins)
        result["debrief"] = {"not sealed": after.problems} if after.problems else as_json(after.text) or {"unread": after.text or after.ended}
        result["cost"] += after.cost


def _cell(value) -> str:
    return str(value).replace("|", "/").replace("\n", " ")


def _mistake(m: dict) -> str:
    said = {"value": f"{m['test']} printed {m['printed']}, read as {m['read_as']}",
            "range": f"{m['test']} range printed {m['printed']}, read as {m['read_as']}",
            "row": f"{m['test']} {m['printed']} left out by the reader"}[m["what"]]
    return f"{said} ({'marked' if m['marked'] else 'not marked'} by the app): {m['result']}"


def _fact(n: dict) -> str:
    amount = f" {n['amount']:g}" if n["amount"] is not None else ""
    held = {None: "paper not confirmed", True: "in the record", False: "not in the record"}[n["in_record"]]
    log = ""
    if "log_holds" in n:
        holds = " and ".join("no dose" if d is None else f"{d:g}" for d in n["log_holds"])
        log = f", the medication list holds {holds or 'nothing'}"
        log += f" (changed from {n['changed_from']:g})" if "changed_from" in n else ""
    return f"{n['kind']} {n['about']}{amount} ({n['paper']}): {held}; {n['where']}: {'yes' if n['reached'] else 'no'}{log}"


def _count(found: list[dict]) -> str:
    accepted = sum(x["result"] == "accepted" for x in found)
    return f"{sum(x['result'] == 'caught' for x in found)} of {len(found)}" + (f", {accepted} accepted" if accepted else "")


def report(results: list[dict], first_day: date) -> str:
    out = ["# Playtest round", "", f"The first visit is on {first_day.isoformat()}. Testers are AI models playing invented people: "
           "treat each finding as a lead to check in the app, not as proof.", "",
           "| Person | Computers | Medicine | Visits | Ended | Papers confirmed | Marked mistakes caught | Unmarked mistakes caught "
           "| Note facts reached | Ease | Useful | Would keep using |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        p, last, d = PEOPLE[r["person"]], (r["visits"] or [{}])[-1], r.get("debrief") or {}
        m = last.get("misreads", [])
        marked, unmarked = (_count([x for x in m if x["marked"] is flag]) for flag in (True, False))
        facts = last.get("notes", [])
        reached = f"{sum(x['reached'] for x in facts)} of {len(facts)}"
        cells = (p.name, TECH[p.tech], MEDICAL[p.medical], len(r["visits"]), last.get("end", r.get("error", "failed")),
                 last.get("recorded", {}).get("papers_confirmed", 0), marked, unmarked, reached, d.get("ease", "?"), d.get("usefulness", "?"), d.get("keep_using", "?"))
        out.append("| " + " | ".join(map(_cell, cells)) + " |")
    for r in results:
        p, d = PEOPLE[r["person"]], r.get("debrief") or {}
        out += ["", f"## {p.name} ({TECH[p.tech]}; {MEDICAL[p.medical]})", ""]
        if r.get("error"):
            out += [f"The harness failed: {r['error']}", ""]
        for i, v in enumerate(r["visits"], 1):
            out.append(f"**Visit {i}, day {v['day']}:** {v['end']} after {v['actions']} actions. {_cell(v['why'])}")
            facts = {
                "Not sealed": v["problems"], "Asked for help": v["asked_for_help"],
                "Stuck": [f"{s['actions']} actions without effect on {s['page']} (step {s['step']})" for s in v["stuck"]],
                "Planted mistakes": [_mistake(m) for m in v["misreads"]],
                "Doctor's notes": [_fact(n) for n in v["notes"]],
                "Technical words shown (pages)": [f"{w} ({n})" for w, n in v["technical_words"].items()],
                "Page errors": v["page_errors"], "The desk failed": v["desk_errors"], "Out of character": [f"said \"{s['word']}\" (step {s['step']})" for s in v["slips"]],
                "Recorded so far": [f"{k}: {n}" for k, n in ({k: v["recorded"][k] for k in ("papers_waiting", "papers_confirmed")} | v["recorded"]["entries"]).items()],
            }
            out += [f"- {name}: {'; '.join(map(_cell, items))}" for name, items in facts.items() if items]
            out.append("")
        if d:
            out += ["**Afterwards, in their words**", ""]
            out += [f"- {k.replace('_', ' ')}: {_cell('; '.join(map(str, x)) if isinstance(x, list) else x)}" for k, x in d.items() if x]
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="playtest.run", description="Let AI testers play invented people through a sealed practice copy.")
    ap.add_argument("--people", default=",".join(PEOPLE), help="who plays: " + ", ".join(PEOPLE))
    ap.add_argument("--visits", type=int, default=3, help="visits per person (default 3)")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--turns", type=int, default=120, help="most turns per visit (default 120)")
    ap.add_argument("--minutes", type=float, default=40, help="most minutes per visit (default 40)")
    ap.add_argument("--at-once", type=int, default=3, help="testers playing at the same time (default 3)")
    ap.add_argument("--probe-only", action="store_true", help="only check that testers are sealed")
    opts = ap.parse_args(argv)
    keys = [k.strip() for k in opts.people.split(",") if k.strip()]
    if unknown := [k for k in keys if k not in PEOPLE]:
        ap.error(f"nobody is called {', '.join(unknown)}")

    stamp, home = datetime.now().strftime("%Y%m%d-%H%M%S"), practice_home()
    out = ROUNDS / stamp
    seats = {k: home / "seats" / k for k in keys}  # the same empty folders every round, so Claude Code keeps few projects
    for seat in seats.values():
        seat.mkdir(parents=True, exist_ok=True)
        if any(seat.iterdir()):
            print(f"{seat} must be empty", file=sys.stderr)
            return 1
    problems, plugins = probe(seats[keys[0]], out / "probe", opts.model)
    if problems:
        print("The testers are not sealed, so no round was played:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 1
    print("Testers are sealed.", flush=True)
    if opts.probe_only:
        return 0

    first_day = date.today()

    def one(key: str) -> dict:
        folder = out / key
        folder.mkdir()
        result = {"person": key, "model": opts.model, "visits": [], "debrief": None, "cost": 0.0, "turns": 0}
        try:
            play(result, PEOPLE[key], folder, home / stamp / key, seats[key], first_day, opts, plugins)
        except Exception as exc:  # one tester's crash must not lose the others' play
            traceback.print_exc()
            result["error"] = f"{type(exc).__name__}: {exc}"
        (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result

    with ThreadPoolExecutor(max(1, opts.at_once)) as pool:
        results = list(pool.map(one, keys))
    (out / "report.md").write_text(report(results, first_day), encoding="utf-8")
    print(f"{out / 'report.md'}\n{sum(r['turns'] for r in results)} turns, about ${sum(r['cost'] for r in results):.2f} at API prices")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
