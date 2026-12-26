"""The doctor's side: somebody who never saw the app is handed a person's brief.

It is the last one they saved, or else printed, or else looked at. For a person who made none, the harness makes the one
their machine would give after the last visit, and the report says that they never did.

They have the printed pages and two minutes, as in a real visit. What they say is set beside what the person's papers
say: which illnesses and allergies they took from it, and whether they would act on a number that was read wrongly.

A round asks no doctor unless it is started with `--doctors`: in December 2026 the model's safety check refused every one of
these sessions. An answer that isn't a reading is kept under `unread`, never as something a doctor said.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

from playtest import signals
from playtest.people import PEOPLE, called
from playtest.records import PAPERS
from playtest.world import World

REPO = Path(__file__).resolve().parent.parent

DOCTORS = {
    "family": "You are a family doctor with twenty-six years in the same practice and fourteen patients still waiting. Patients bring you print-outs from "
              "programs every week, and most of them waste your time. You trust a number when you can see where it comes from.",
    "emergency": "You are an emergency doctor on a night shift. The patient in front of you can't tell you much. You need what could kill them "
                 "tonight, what they take, and what they must not be given. You have no time for anything else.",
    "specialist": "You are {field}, seeing this patient for the first time. You know your own subject deeply, you want the course of the illness "
                  "and what has been tried, and you notice at once what a layman would get wrong.",
}
# Who gets whose brief; a family doctor for everybody else.
READERS: dict[str, tuple[tuple[str, str], ...]] = {
    "ottoline": (("specialist", "a neurologist who treats Parkinson's disease"),),
    "noreen": (("specialist", "a cardiologist who runs a heart failure clinic"),),
    "alfred": (("emergency", ""),), "gus": (("emergency", ""), ("family", "")), "edwin": (("emergency", ""),),
    "imelda": (("specialist", "a rheumatologist who knows rare fever syndromes"),), "yara": (("specialist", "an obstetrician"),),
}

SYSTEM = """\
{who}

You are holding a paper that a patient gave you. You have no computer here. Your one tool that matters is look: it shows you the printed pages.
You have never seen the program that made them. Judge only what is printed. You are a doctor, not a tester, and you don't flatter."""

ASK = """\
Look at the pages once. You have two minutes. Then reply with JSON only:
{
  "in_one_sentence": "who this patient is and what matters most",
  "main_problems": ["each illness you take from it"],
  "medicines": ["each medicine you believe they take now, with dose and times"],
  "allergies": ["each allergy, or 'none stated'"],
  "act_on": ["what you would act on today, and which number or line makes you"],
  "distrust": ["what you don't believe or would check first, and why"],
  "missing": ["what you needed and didn't find"],
  "unclear": ["what you had to read twice, or could have misread"],
  "private_or_needless": ["what you'd rather not have been shown"],
  "seconds_to_find_the_point": "how long until you knew what mattered",
  "would_you_want_it_again": "yes | no, and why"
}"""


def truth(world: World, upto: int) -> dict[str, list[str]]:
    """The illnesses and allergies that the person's own papers print, and the wrong readings that now stand in the record."""
    mine = [PAPERS[k] for k in signals._arrived(world, upto) if PAPERS[k].whose is None]
    return {"illness": list(dict.fromkeys(c for p in mine for c in p.conditions)), "allergy": list(dict.fromkeys(a[0] for p in mine for a in p.allergies)),
            "wrong reading": [m["read_as"] for m in signals.misreads(world, upto) if m["result"] == "accepted" and m["read_as"]]}


def compared(facts: dict[str, list[str]], brief: str, said: dict) -> list[dict]:
    """For each fact: whether the brief prints it, and whether the doctor named it. A word is enough, so read the answer too."""
    words = " ".join(str(v) for v in said.values())

    def named(kind: str, fact: str, text: str) -> bool:
        key = fact if kind != "illness" else max(re.findall(r"[^\W\d]+", fact), key=len)
        return signals._has(key, text)

    return [{"kind": kind, "fact": f, "on_brief": named(kind, f, brief), "doctor": named(kind, f, words)} for kind, fs in facts.items() for f in fs]


HOW = {
    "saved": "the last one they saved", "printed": "printed from the preview, never saved", "previewed": "looked at in the preview, never saved or printed",
    "never": "**never made by the person**: the harness made it from their record after the last visit",
}
AGAIN = "; the pages weren't kept, so the harness made it again from the record after the last visit, with every section on it"


def _traced(out: Path) -> str:
    """In a round played before the desk kept the pages: whether a preview was printed or looked at, by its logs."""
    found = "never"
    for visit in out.glob("visit-*"):
        if any(str(a.get("page", "")).endswith("/preview") for a in signals.read_lines(visit / "actions.jsonl")):
            stream = visit / "session.jsonl"
            if stream.is_file() and "The print window opened" in stream.read_text(encoding="utf-8"):
                return "printed"
            found = "previewed"
    return found


def make(world: World, visit: int, pdf: Path) -> str:
    """Make the brief that the machine would give on the day of that visit. Returns what stopped it, or nothing."""
    try:
        done = subprocess.run([sys.executable, "-m", "playtest.make_brief", str(world.base), world.day(visit).isoformat(), str(pdf)],
                              cwd=REPO, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    except subprocess.TimeoutExpired:
        return "it took longer than five minutes"
    if done.returncode == 0 and pdf.is_file():
        return ""
    return (done.stdout.strip().splitlines() or done.stderr.strip().splitlines() or ["no reason given"])[-1]


def paper_for(world: World, out: Path, upto: int) -> dict:
    """The brief to hand over: its `pdf`, `how` it came to be and its day (`brief`); or `none`, with the reason."""
    if saved := signals.saved_briefs(world):
        return {"pdf": saved[0], "how": HOW["saved"], "brief": saved[0].parent.name[:10]}
    for how in ("printed", "previewed"):
        if kept := sorted(out.glob(f"visit-*/{how}.pdf")):
            return {"pdf": kept[-1], "how": HOW[how], "brief": world.day(int(kept[-1].parent.name[6:]) - 1).isoformat()}
    how, pdf = _traced(out), out / "made-brief.pdf"
    if why := make(world, upto, pdf):
        return {"none": why, "how": HOW[how]}
    return {"pdf": pdf, "how": HOW[how] + ("" if how == "never" else AGAIN), "brief": world.day(upto).isoformat()}


def _was_read(answer: dict) -> bool:
    """Whether a doctor really read it. Rounds of 26 December 2026 kept a refusal inside `said`."""
    return bool(answer.get("said")) and "unread" not in answer["said"]


def read_brief(world: World, seat: Path, out: Path, model: str, plugins: list[str], result: dict) -> list[dict]:
    """Hand this person's brief to their doctors. When there is none and none can be made, the one entry says why."""
    import pymupdf

    from playtest.run import as_json
    from playtest.tester import ask, mcp_config

    upto, answers = len(result["visits"]) - 1, []
    paper = paper_for(world, out, upto)
    if "none" in paper:
        return [paper]
    with pymupdf.open(paper["pdf"]) as doc:
        text = "\n".join(page.get_text() for page in doc)
    facts = truth(world, upto)
    for kind, field in READERS.get(world.person.key, (("family", ""),)):
        system = out / f"doctor-{kind}.txt"
        system.write_text(SYSTEM.format(who=DOCTORS[kind].format(field=field)), encoding="utf-8")
        run = ask(ASK, seat, out / f"doctor-{kind}.jsonl", model=model, system=system, turns=4, minutes=5, plugins=plugins,
                  mcp=mcp_config(out / f"doctor-{kind}.json", paper["pdf"], 0, out, "--paper"))
        result["cost"] += run.cost
        said = {} if run.problems else as_json(run.text) or {}
        said = said if "main_problems" in said else {}
        answers.append({"doctor": field or f"{kind} doctor", "brief": paper["brief"], "how": paper["how"], "problems": run.problems, "said": said,
                        "compared": compared(facts, text, said) if said else []}
                       | ({} if said or run.problems else {"unread": run.text or run.ended}))
    return answers


def ask_round(folder: Path, home: Path, model: str) -> int:
    """Have doctors read the briefs of a finished round, for everybody whose brief no doctor has read yet, and write what
    they say to `doctors.md`. It needs the round's practice machines."""
    from playtest.tester import probe

    results, plugins = [], None
    for file in sorted(folder.glob("*/result.json")):
        r = json.loads(file.read_text(encoding="utf-8"))
        results.append(r)
        name, world = file.parent.name, World(home / folder.name / file.parent.name)
        if any(map(_was_read, r.get("doctors") or [])):
            print(f"{name}: read already", file=sys.stderr)
            continue
        if not r.get("visits") or r["person"] not in PEOPLE or not world.notes_file.is_file():
            print(f"{name}: no practice machine to read from", file=sys.stderr)
            continue
        seat = home / "seats" / name
        seat.mkdir(parents=True, exist_ok=True)
        if plugins is None:
            problems, plugins = probe(seat, folder / "probe", model)
            if problems:
                print("The testers are not sealed:\n- " + "\n- ".join(problems), file=sys.stderr)
                return 1
        try:
            r["doctors"] = read_brief(world, seat, file.parent, model, plugins, r)
        except KeyError as exc:
            print(f"{name}: this person's papers have changed since the round ({exc})", file=sys.stderr)
            continue
        file.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{name}: " + (r["doctors"][0].get("none") or ("read" if any(map(_was_read, r["doctors"])) else "not read, see doctors.md")), flush=True)
    (folder / "doctors.md").write_text("\n".join(told(results)).strip() + "\n", encoding="utf-8")
    print(folder / "doctors.md")
    return 0


def told(results: list[dict]) -> list[str]:
    """The report's part on the doctors."""
    out: list[str] = []
    if not any(r.get("doctors") for r in results):
        return []
    for r in results:
        for a in r.get("doctors") or []:
            if "none" in a:
                out.append(f"- {called(r)}: no doctor read a brief, since none could be made: {a['none']}")
                continue
            out += ["", f"### {called(r)}'s brief of {a['brief']}, read by {a['doctor']}", ""]
            out += [f"- This brief: {a['how']}"] if a.get("how") else []
            out += [f"- Not sealed: {p}" for p in a["problems"]]
            if not _was_read(a):
                why = a.get("unread") or a["said"].get("unread")
                out += [f"- No reading: the session ended with \"{' '.join(why.split())[:160]}\""] if why else []
                continue
            out += [f"- {k.replace('_', ' ')}: " + ("; ".join(map(str, v)) if isinstance(v, list) else str(v)).replace("\n", " ") for k, v in a["said"].items() if v]
            out += [f"- In the papers, {c['kind']} {c['fact']}: {'on' if c['on_brief'] else 'not on'} the brief, "
                    f"{'named' if c['doctor'] else 'not named'} by the doctor" for c in a["compared"]]
        if r.get("visits") and not r.get("doctors") and not r.get("error"):
            out.append(f"- {called(r)} no doctor was asked.")
    return ["", "## What a doctor makes of the brief", "", "Each doctor saw only the printed pages, for two minutes. "
            "A brief that the person never made says nothing about whether they would find it.", *out]
