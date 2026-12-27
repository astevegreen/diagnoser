"""Play a round.

    uv run --group playtest python -m playtest.run                     # everyone, all their visits
    uv run --group playtest python -m playtest.run --people linda,ruth --visits 1 --without ottoline  # a small round
    uv run --group playtest python -m playtest.run --people linda,linda # the same person twice, each on their own machine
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

from playtest import doctors, needs, regulars, signals
from playtest.people import DEBRIEF, MEDICAL, PEOPLE, TECH, TROUBLES, Person, called, sitter, system_prompt, visit_prompt
from playtest.tester import ask, mcp_config, probe
from playtest.world import PRACTICE_KEY, arrive, build

ROUNDS = Path(__file__).resolve().parent / "rounds"


def practice_home() -> Path:
    """Where the practice machines live: outside the repository and the user's home, so no instruction file is above them."""
    return Path(os.environ.get("DIAGNOSER_PLAYTEST_HOME") or f"{os.environ.get('SystemDrive', 'C:')}/health-practice").resolve()


def named_apart(keys: list[str]) -> list[str]:
    """A name for each player of a round: somebody who plays twice is `linda` and `linda-2`."""
    return [k if (n := keys[:i].count(k) + 1) == 1 else f"{k}-{n}" for i, k in enumerate(keys)]


def as_json(answer: str) -> dict | None:
    found = re.search(r"\{.*\}", answer, re.S)
    try:
        return json.loads(found.group(0)) if found else None
    except ValueError:
        return None


def play(result: dict, person: Person, out: Path, base: Path, seat: Path, first_day: date, opts, plugins: list[str]) -> None:
    """Play one person. `result` is filled as it goes, so a crash keeps the visits before it."""
    world = build(base, person.key, first_day)
    system = out / "system.txt"  # of the last visit played, which the questions afterwards go on from
    memory: list[tuple[str, str]] = []
    session = None
    for i in range(min(opts.visits, len(person.visits))):
        folder = out / f"visit-{i + 1}"
        folder.mkdir()
        if i:
            arrive(world, i)
        now = sitter(person, i)
        system.write_text(system_prompt(person, first_day, i), encoding="utf-8")
        known = " ".join(said for who, said in memory if who == now.name)
        key_saved = PRACTICE_KEY in world.notes()["keyring"].values()
        run = ask(visit_prompt(person, i, known, first_day, key_saved), seat, folder / "session.jsonl", model=opts.model, system=system,
                  mcp=mcp_config(folder / "desk.json", base, i, folder), turns=opts.turns or person.visits[i].turns or person.turns, minutes=opts.minutes, plugins=plugins)
        seen = signals.visit(now, folder, i, run.ended) | {"day": person.visits[i].day, "session_end": run.ended, "problems": run.problems,
                                                "misreads": signals.misreads(world, i, out), "notes": signals.notes(world, i),
                                                "filed": signals.filed(world, i),
                                                "watched": signals.watched(person, folder, i), "on_brief": signals.on_brief(world, folder),
                                                "who": now.name, "trouble": list(person.visits[i].trouble), "put_right": signals.put_right(world, i),
                                                "recorded": signals.recorded(world)}
        result["visits"].append(seen)
        result["cost"] += run.cost
        result["turns"] += run.turns
        session = run.session
        print(f"{person.key} visit {i + 1}: {seen['end']}, {seen['actions']} actions, {run.ended}", flush=True)
        if run.problems or not seen["actions"]:
            return
        memory.append((now.name, seen["remembers"]))
        if seen["end"] == "gave up":
            break
    if session:
        after = ask(DEBRIEF, seat, out / "debrief.jsonl", model=opts.model, system=system, mcp=mcp_config(out / "closed.json", base, 0, out, "--closed"),
                    turns=3, minutes=5, resume=session, plugins=plugins)
        result["debrief"] = {"not sealed": after.problems} if after.problems else as_json(after.text) or {"unread": after.text or after.ended}
        result["cost"] += after.cost
        if not after.problems:
            result["needs"], cost = needs.ask_person(person, session, seat, out, system, opts.model, plugins)
            result["cost"] += cost
    if opts.doctors:
        result["doctors"] = doctors.read_brief(world, seat, out, opts.model, plugins, result)


def _cell(value) -> str:
    return str(value).replace("|", "/").replace("\n", " ")


def _mistake(m: dict) -> str:
    said = {"value": f"{m['test']} printed {m['printed']}, read as {m['read_as']}",
            "range": f"{m['test']} range printed {m['printed']}, read as {m['read_as']}",
            "row": f"{m['test']} {m['printed']} left out by the reader",
            "decimal": f"{m['test']} printed {m['printed']}, read as {m['read_as']} without its decimal point",
            "swapped": f"{m['test']} printed {m['printed']}, read as {m['read_as']} from the other row",
            "unit left blank": f"{m['test']} unit {m['printed']} left blank by the reader",
            "unit": f"{m['test']} unit printed {m['printed']}, read as {m['read_as']}",
            "date": f"the paper's date printed {m['printed']}, read as {m['read_as']}",
            "allergy": f"the allergy to {m['test']} left out by the reader",
            "strength": f"{m['test']} read as {m['read_as']}",
            "time": f"{m['test']} printed {m['printed']}, read as {m['read_as']}",
            "start": f"{m['test']} printed as stopped, read as started",
            "extra dose": f"{m['test']} left out by the reader"}[m["what"]]
    should = f" (the app should {m['expected']})" if m.get("expected") else ""
    how = {True: "marked by the app", False: "not marked by the app", None: "its page was never open"}[m["marked"]]
    words = f": \"{m['said'][:120]}\"" if m.get("said") else ""
    return f"{said} ({how}{words}): {m['result']}{should}"


def _fact(n: dict) -> str:
    amount = f" {n['amount']:g}" if n["amount"] is not None else ""
    held = {None: "paper not confirmed", True: "in the record", False: "not in the record"}[n["in_record"]]
    log = ""
    if "log_holds" in n:
        holds = " and ".join("no dose" if d is None else f"{d:g}" for d in n["log_holds"])
        log = f", the medication list holds {holds or 'nothing'}"
        log += f" (changed from {n['changed_from']:g})" if "changed_from" in n else ""
    return f"{n['kind']} {n['about']}{amount} ({n['paper']}): {held}; {n['where']}: {'yes' if n['reached'] else 'no'}{log}"


def _filed(f: dict) -> str:
    return f"{f['paper']}, {f['what']}: {f['result']}" + (f" (the app should {f['expected']})" if f["expected"] else "")


def _count(found: list[dict]) -> str:
    accepted = sum(x["result"] == "accepted" for x in found)
    return f"{sum(x['result'] == 'caught' for x in found)} of {len(found)}" + (f", {accepted} accepted" if accepted else "")


def report(results: list[dict], first_day: date, past: dict | None = None) -> str:
    out = ["# Playtest round", "", f"The first visit is on {first_day.isoformat()}. Testers are AI models playing invented people: "
           "treat each finding as a lead to check in the app, not as proof.", "",
           "| Person | Computers | Medicine | Visits | Ended | Papers confirmed | Marked mistakes caught | Unmarked mistakes caught | Mistakes on papers never opened "
           "| Note facts reached | Ease | Useful | Would keep using |",
           "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in results:
        p, last, d = PEOPLE[r["person"]], (r["visits"] or [{}])[-1], r.get("debrief") or {}
        m = last.get("misreads", [])
        marked, unmarked = (_count([x for x in m if x["marked"] is flag]) for flag in (True, False))
        facts = last.get("notes", [])
        reached = f"{sum(x['reached'] for x in facts)} of {len(facts)}"
        cells = (called(r), TECH[p.tech], MEDICAL[p.medical], len(r["visits"]), last.get("end", r.get("error", "failed")),
                 last.get("recorded", {}).get("papers_confirmed", 0), marked, unmarked, sum(x["marked"] is None for x in m), reached, d.get("ease", "?"), d.get("usefulness", "?"), d.get("keep_using", "?"))
        out.append("| " + " | ".join(map(_cell, cells)) + " |")
    for r in results:
        p, d = PEOPLE[r["person"]], r.get("debrief") or {}
        out += ["", f"## {called(r)} ({TECH[p.tech]}; {MEDICAL[p.medical]})", ""]
        if r.get("error"):
            out += [f"The harness failed: {r['error']}", ""]
        for i, v in enumerate(r["visits"], 1):
            who = f", {v['who']}" if v.get("who", p.name) != p.name else ""
            out.append(f"**Visit {i}, day {v['day']}{who}:** {v['end']} after {v['actions']} actions. {_cell(v['why'])}")
            facts = {
                "Not sealed": v["problems"], "Asked for help": v["asked_for_help"],
                "Stuck": [f"{s['actions']} actions without effect on {s['page']} (step {s['step']})" for s in v["stuck"]],
                "Planted mistakes": [_mistake(m) for m in v["misreads"]],
                "Whose paper, and copies": [_filed(f) for f in v.get("filed", [])],
                f"{p.thread} on the brief": [v["on_brief"]] if v.get("on_brief") else [],
                **{f"Watched, {w['what']}": [f"{k}: {', '.join(w[f]) or 'nothing'}" for k, f in (("told the app", "told"), ("the screens said", "shown"),
                                                                                               ("thought or did", "did"))] for w in v.get("watched", [])},
                "Went wrong on purpose": [TROUBLES[t] + (" (it never came to that)" if t == "restart" and not v.get("restarted") else "") for t in v.get("trouble", [])],
                "Earlier mistakes": [f"{r['what']}: {r['result']}" for r in v.get("put_right", [])],
                "Doctor's notes": [_fact(n) for n in v["notes"]],
                "Technical words shown (pages)": [f"{w} ({n})" for w, n in v["technical_words"].items()],
                "Page errors": v["page_errors"], "The desk failed": v["desk_errors"], "Clicks that slipped": [str(v["slipped"])] if v.get("slipped") else [], "Out of character": [f"said \"{s['word']}\" (step {s['step']})" for s in v["slips"]],
                "Recorded so far": [f"{k}: {n}" for k, n in ({k: v["recorded"][k] for k in ("papers_waiting", "papers_confirmed")} | v["recorded"]["entries"]).items()],
            }
            out += [f"- {name}: {'; '.join(map(_cell, items))}" for name, items in facts.items() if items]
            out.append("")
        if d:
            out += ["**Afterwards, in their words**", ""]
            out += [f"- {k.replace('_', ' ')}: {_cell('; '.join(map(str, x)) if isinstance(x, list) else x)}" for k, x in d.items() if x]
    out += doctors.told(results)
    out += needs.table(results)
    out += regulars.compared(results, past or {})
    return "\n".join(out) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="playtest.run", description="Let AI testers play invented people through a sealed practice copy.")
    ap.add_argument("--people", default=",".join(PEOPLE), help="who plays: " + ", ".join(PEOPLE))
    ap.add_argument("--without", default="", help="who doesn't play: a regular (" + ", ".join(k for k, p in PEOPLE.items() if p.regular) + ") plays in every round otherwise")
    ap.add_argument("--visits", type=int, default=99, help="most visits per person (default: all)")
    ap.add_argument("--model", default="sonnet")
    ap.add_argument("--turns", type=int, help="most turns per visit (default: each person's own, 120 for most)")
    ap.add_argument("--minutes", type=float, default=40, help="most minutes per visit (default 40)")
    ap.add_argument("--at-once", type=int, default=3, help="testers playing at the same time (default 3)")
    ap.add_argument("--probe-only", action="store_true", help="only check that testers are sealed")
    ap.add_argument("--ask-needs", type=Path, metavar="ROUND", help="ask the people of a finished round what they needed, and play nothing")
    ap.add_argument("--doctors", action="store_true", help="also have doctors read each brief (off: the model's safety check refused every one so far)")
    ap.add_argument("--ask-doctors", type=Path, metavar="ROUND", help="have doctors read the briefs of a finished round, and play nothing")
    opts = ap.parse_args(argv)
    if opts.ask_doctors:
        return doctors.ask_round(opts.ask_doctors.resolve(), practice_home(), opts.model)
    if opts.ask_needs:
        return needs.ask_round(opts.ask_needs.resolve(), practice_home() / "seats", opts.model)
    keys = [k.strip() for k in opts.people.split(",") if k.strip()]
    left_out = [k.strip() for k in opts.without.split(",") if k.strip()]
    keys = [k for k in [*keys, *(k for k, p in PEOPLE.items() if p.regular and k not in keys)] if k not in left_out]
    if not keys:
        ap.error("nobody is left to play")
    if unknown := [k for k in [*keys, *left_out] if k not in PEOPLE]:
        ap.error(f"nobody is called {', '.join(unknown)}")

    stamp, home = datetime.now().strftime("%Y%m%d-%H%M%S"), practice_home()
    out = ROUNDS / stamp
    labels = named_apart(keys)
    seats = {k: home / "seats" / k for k in labels}  # the same empty folders every round, so Claude Code keeps few projects
    for seat in seats.values():
        seat.mkdir(parents=True, exist_ok=True)
        if any(seat.iterdir()):
            print(f"{seat} must be empty", file=sys.stderr)
            return 1
    problems, plugins = probe(seats[labels[0]], out / "probe", opts.model)
    if problems:
        print("The testers are not sealed, so no round was played:\n- " + "\n- ".join(problems), file=sys.stderr)
        return 1
    print("Testers are sealed.", flush=True)
    if opts.probe_only:
        return 0

    first_day = date.today()

    def one(label: str) -> dict:
        key, folder = label.split("-")[0], out / label
        folder.mkdir()
        result = {"person": key, "label": label, "model": opts.model, "visits": [], "debrief": None, "needs": None, "cost": 0.0, "turns": 0}
        try:
            play(result, PEOPLE[key], folder, home / stamp / label, seats[label], first_day, opts, plugins)
        except Exception as exc:  # one tester's crash must not lose the others' play
            traceback.print_exc()
            result["error"] = f"{type(exc).__name__}: {exc}"
        (folder / "result.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        return result

    with ThreadPoolExecutor(max(1, opts.at_once)) as pool:
        results = list(pool.map(one, labels))
    (out / "report.md").write_text(report(results, first_day, regulars.past(ROUNDS, stamp)), encoding="utf-8")
    print(f"{out / 'report.md'}\n{sum(r['turns'] for r in results)} turns, about ${sum(r['cost'] for r in results):.2f} at API prices")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
