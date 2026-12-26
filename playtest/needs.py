"""What each person would want from a program like this, and whether they found it.

After the usual questions, whose first is what they wanted and couldn't do, each person gets a list of needs of someone
like them, and says for each whether it worked, how much it matters, and what would make them choose something else. The
list comes last, so that it leads no earlier answer. A need is `tried` when the story or the papers gave them something
of their own to keep or see, and only talked about otherwise.

A tester may miss a thing that exists, so each answer stands beside what the logs hold: the pages whose text showed the
need's words (`trace`), and whether the person typed them. That is a lead, not proof: a word can stand on a page that
does something else.

    uv run --group playtest python -m playtest.run --ask-needs playtest/rounds/<time>

asks the people of a finished round, by going on from their last session.
"""

from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from playtest.people import PEOPLE, Person, called
from playtest.signals import read_lines

ANSWERS = ("worked", "fell short", "not found", "didn't look")
MATTERS = ("must have", "nice", "don't care")


@dataclass(frozen=True)
class Need:
    what: str
    trace: str  # a pattern, matched on the screens' text whatever its case
    tried: bool


def _needs(block: str) -> tuple[Need, ...]:
    """One need a line: `what ~ trace`, with a star in front when the story or the papers put it to the test."""
    out = []
    for line in block.strip().splitlines():
        what, trace = line.rsplit(" ~ ", 1)
        out.append(Need(what.strip().removeprefix("* "), trace.strip(), what.strip().startswith("* ")))
    return tuple(out)


NEEDS: dict[str, tuple[Need, ...]] = {k: _needs(v) for k, v in {
    "linda": r"""
* the dates of my jabs, and when the next one is due ~ vaccin|immuni[sz]|influenza|shingles
the dates of my screenings, such as breast and bowel ~ screening|mammogra|colonoscop
a reminder on the right day, without my looking ~ remind
* my cholesterol now and before, side by side ~ trend|LDL
* what each of my tests means, in plain words ~ what (?:this|it) (?:means|measures)|in plain words
* a paper to take to the doctor ~ brief
my daughter and nephew able to see it from their own homes ~ share
what each pill looks like, and what it is for ~ what (?:it is|it's) for|taken for|reason
big print ~ larger (?:text|type|print)|text size
""",
    "marcus": r"""
* my results as a file my own script can read (CSV or JSON) ~ CSV|JSON|export
an API or a command line for my own data ~ \bAPI\b|command line
* results from several portals in one place ~ inventory|papers
importing straight from a patient portal ~ portal|FHIR
* a chart of one marker, with when I started a medicine on it ~ trend
* exact knowledge of what leaves my computer ~ Gemini|leaves|sent
my watch and sleep data beside the blood tests ~ garmin|wearable|watch
keyboard shortcuts, and doing many papers at once ~ shortcut|all at once|confirm all
a history of every change, with undo ~ undo|history
an encrypted backup I control ~ backup
""",
    "ruth": r"""
* blood pressure at home, twice a day, with an average ~ blood pressure
* blood sugar and HbA1c over time against my dose ~ A1c
glucose readings from my own meter ~ glucose
* a symptom with when it began and how it goes ~ issue|symptom
* a medicine's old and new dose with the dates ~ dose
* one page for a new doctor ~ brief
foot, eye and kidney checks that a diabetic is due ~ eye (?:exam|check)|foot (?:exam|check)|due
a check of whether my medicines go together ~ interaction
who entered or changed something, and when ~ changed|entered
printing without fiddling ~ print
""",
    "anand": r"""
* the source document of every number, one click away ~ source|page \d
* the lab's own range from that report, not a generic one ~ range
* TSH against levothyroxine dose over time ~ TSH
* what the reader was unsure about ~ check|unsure|couldn't be read
* one page I would hand to a colleague ~ brief
units converted without hiding the original ~ unit|converted
a differential with the evidence for and against ~ possibilit|against
interactions and contraindications with their source ~ interaction|label
ECG and imaging reports, and the images themselves ~ ECG|imaging
an export in a standard format (FHIR) for another system ~ FHIR|export
""",
    "sam": r"""
* a copy of the important things on my partner's phone ~ share|phone
* how bad the heartburn was, day by day ~ flare|check-in|severity
what I ate before it got worse ~ food|meal|trigger
* what I take, prescriptions and supplements together ~ magnesium
the children's jabs and papers ~ add (?:a |another )?person|vaccin
* what to ask at the check-up ~ question
reminders for refills and appointments ~ remind|refill
finishing something useful in ten minutes ~ next step|to do
my cholesterol in one glance: better or worse ~ trend
""",
    "dex": r"""
* my own target for a marker, beside the lab's range ~ target|my range|optimal|set range
* every marker over time, with many on one screen ~ trend
* supplements with cycles, such as eight weeks on and four off ~ cycle|berberine|paused
* entering a whole list at once ~ paste|one per line|several at once|bulk
* heart rate variability, sleep and resting heart rate ~ \bHRV\b|heart rate|sleep
* VO2 max ~ VO2
* a glucose sensor's readings ~ glucose
* the same marker from labs with different units on one line ~ converted|nmol|mmol
* what changed when I started or stopped something ~ before and after|started|stopped
* everything out in a file for my spreadsheet ~ CSV|export|spreadsheet
biological age and scores from several markers ~ score|HOMA|biological age
my DNA results ~ genom|DNA
""",
    "kaylee": r"""
* body fat, muscle and the parts of a DEXA scan ~ body fat|lean mass|DEXA|DXA
* weight and waist over time ~ weight|waist
* my lifts and personal records ~ deadlift|strength
* a before and after of everything ~ before|trend|compare
* a picture I can post, without my name and birth date ~ share|picture|hide
* whether training explains a strange result ~ training|exercise|workout
* protein, creatine and pre-workout ~ creatine\b|protein|pre-workout
macros and calories ~ calorie|macro
my cycle and its effect on training ~ \bcycle\b|period|menstru
an app on my phone ~ phone
my watch's workouts ~ garmin|watch|wearable
a plain answer to 'is it dangerous?' ~ urgent|danger|see a doctor
""",
    "noreen": r"""
* two people kept apart, with no chance of mixing them up ~ Walter|whose|everyone
* his daily weight, and a warning when it jumps ~ weight
* swelling and breathlessness day by day ~ swell|ankle|breathless
how much he drinks ~ fluid|drink
* what changed after hospital: started, stopped, new dose ~ started|stopped|changed
* an allergy where nobody can miss it ~ allerg
who gave which pill, and whether today's were taken ~ given|taken today|who gave
* a weekly list for filling the pill box ~ morning|evening|weekly|pill box
* one sheet for a new cardiologist ~ brief
my brother able to see and add from his own house ~ share|phone
whom to ring, and at what point ~ ring|call|nurse
* my own health too, without its getting lost ~ Noreen|headache
""",
    "alfred": r"""
* big, dark letters ~ larger (?:text|type|print)|text size
* a list for my wallet in case I fall ~ wallet|card|emergency
the screen read aloud to me ~ read aloud|listen
* today's dose of the blood thinner, and nothing else ~ warfarin
* my INR and dose side by side, like the yellow book ~ INR
* what to do about a nosebleed on warfarin ~ bleed
a reminder at pill time ~ remind
* what is wrong with me and what I take, on one sheet ~ brief
fewer things on each screen ~ simple|fewer
speaking instead of typing ~ microphone|dictat|speak
my granddaughter able to look in from Canada ~ share
""",
    "ottoline": r"""
* my symptoms beside my doses, meals and sleep over time, to see what goes with my Parkinson's ~ pattern|meal|sleep
* a problem linked to Parkinson's by a doctor, with who said so ~ linked|said (?:so|by)|because of|due to
* a problem I only suspect is Parkinson's, kept apart as "not sure" ~ not sure|suspect|unsure
* one page that tells a new neurologist the whole story of my Parkinson's, not five lists ~ brief
* what to ask which doctor ~ question|ask
* doses at 7, 11, 3 and 7 o'clock, not only "4 times a day" ~ \b(?:7:00|07:00|11:00|15:00|19:00)\b|times? of day
* half a tablet, and one only when needed ~ half|as needed|when needed
* a quick way to note on and off, and how long a dose took to work ~ wear(?:s|ing)? off|\bon/off\b|kick
* one letter with several changes, handled in one go ~ proposed|all at once|\d changes
* a medicine that is planned but not at the pharmacy yet ~ planned|not started
* prescribed and never taken, or tried without help, and why ~ never (?:took|taken|started)|didn't help|did not help
* doses that were missed or spoiled ~ missed|spoiled|less than
* the same medicine under two names, without its looking like two, and a list for another pharmacist ~ same medicine|also called|careldopa
* choosing what a doctor sees and what stays private ~ leave out|hide|private|include
a helper who can see only part of it ~ share|helper
a reminder at each dose time ~ remind
* large targets for a shaky hand, and keeping my place when I stop halfway ~ larger|draft|saved|carry on
""",
    "gus": r"""
* a pile of papers done in one go, not one at a time ~ all at once|confirm all|\d+ papers|next paper
* being told first what can't wait ~ urgent|critical|first|look at this
* my pills as they are now, with what changed and when ~ changed|dose
* noticing that my old list doesn't match the letters ~ differ|mismatch|doesn't match|says
* the same paper twice counted once ~ duplicate|copy|same (?:file|paper)
* what I never did that a letter asked for ~ follow-up|to do|overdue
* a card with my heart trouble, pills and allergy for the van ~ wallet|card|emergency
one chart of my kidneys and potassium ~ trend|potassium
reading it all on my phone in a lay-by ~ phone
a nudge when something has been waiting for months ~ remind|waiting
""",
    "tilda": r"""
* undoing something I did last week ~ undo|take (?:it )?back|correct
* putting a wrong number right after I had saved it ~ correct|change|edit
* moving a paper to somebody else ~ belongs to|another person|wrong person|move
* seeing what I changed, and that it is right now ~ history|changed|corrected
* a wrong stop taken back, as if it had never been ~ still tak|undo|reopen|restart
* certainty that no mistake is left on what the doctor gets ~ brief
being asked before something can't be undone ~ are you sure|can't be undone
saving quickly between two customers ~ save|later
my sister able to have her own ~ add (?:a |another )?person|share
""",
    "edwin": r"""
* opening it and seeing at once what it is about me ~ overview|Edwin
* my pills on one sheet to take with me ~ brief|medication
* a new letter put in without Juno ~ new papers|letter
* writing down that I was dizzy, and when ~ dizz|symptom|issue
* no fear that I break what Juno set up ~ undo|can't break|saved
big letters ~ larger (?:text|type|print)|text size
Juno able to help from her own home ~ share|phone
* fewer words and buttons ~ simple|fewer
being told what to do next, one step at a time ~ next step|step \d
the difference between what my pills are for ~ what (?:it is|it's) for|taken for|reason
""",
    "odile": r"""
* each medicine with its strength, form, dose, times and "when needed" kept apart ~ strength|as needed|when needed
* a warning when two of my medicines don't go together ~ interact|serotonin|together
* the source of such a warning ~ source|label|openFDA
* mg and mcg never mixed up ~ mcg
* times that must stay apart, such as thyroid tablet and calcium ~ hours apart|empty stomach|calcium
* a medicine prescribed and never taken ~ never (?:took|taken|started)|not started
* when a pack runs out ~ refill|run(?:s|ning)? out|supply
* each time I took a "when needed" tablet ~ taken on|doses? taken|times? this
* the prescriber's words beside what I really take ~ differ|mismatch|letter says
a list in the form a pharmacy uses ~ medication list|print
brand and generic names as one medicine ~ brand|generic|also called
a patient of mine managing it without me ~ help|tour
""",
    "wendy": r"""
* what a flagged result means, in words I understand ~ what (?:this|it) (?:means|measures)|in plain words
* how far out of range is really worrying ~ slightly|far (?:above|outside)|how far
* whom to ring, and how soon ~ call|ring|urgent
* what the doctor said, kept so that I can read it again ~ visit|note
* questions to ask at the next visit ~ question
* when the next check is due, so that I can forget it until then ~ follow-up|due
* an old and a new result side by side, to see that it went back ~ trend|previous
* no word that frightens without an explanation ~ cancer|malignan
honesty that a program can't tell me it isn't cancer ~ not a diagnosis|can't tell|doctor
hiding a result until I have somebody with me ~ hide|later
""",
    "miroslav": r"""
* my papers in German read right, with comma and day first ~ Glukose|Kreatinin|Gesamtcholesterin
* sugar in mmol/L and mg/dL shown as the same thing ~ converted|mmol
* the names of my tests and illnesses in English for the doctor here ~ Glucose|Hypercholest|Prediabet
* the program in my language ~ language|Sprache|Deutsch
* short, easy sentences ~ next step
* a paper with a password opened ~ password|locked
* one page for a new doctor ~ brief
* pain in the chest: what to do now ~ urgent|emergency|call
dates as I write them ~ \d{1,2}\.\d{1,2}\.\d{4}
my son able to look and to help ~ share|phone
""",
    "bertram": r"""
* a plain statement of what leaves my computer, to whom, before it does ~ Gemini|Google|leaves
* everything usable without sending anything ~ by hand|type (?:it|them) in|without
* a record of what was sent, when and to whom ~ \bsent\b|log
* deleting a paper with everything made from it, and proof of it ~ delet|remov|erase
* throwing out a stranger's paper ~ not (?:mine|yours)|another person|wrong person
* choosing exactly what a doctor gets ~ leave out|hide|include
* no sentence that says less than it seems to ~ may be|anonym|pseudonym
who can open it on this computer ~ password|encrypt|lock
how long anything is kept, and where ~ kept|folder|stored
an export, so that I am not tied to it ~ export|CSV|JSON
the name of who is responsible for it ~ licen[cs]e|author|contact
""",
    "imelda": r"""
* each attack with its days, fever and pain, and how often they come ~ flare|attack|episode
* the course over years on one page, for a doctor who has never seen this illness ~ brief
* one line for CRP, whatever the laboratory's unit ~ C-reactive|CRP
* the same paper twice counted once ~ duplicate|copy|same (?:file|paper)
* a big pile that I can leave and go on with another day ~ waiting|\d+ papers|later
* who said what, among nine specialists ~ said|clinic|facility
* everything that was tried, the dose and why it stopped ~ tried|stopped|because
* the gene test as the ground for the diagnosis ~ MEFV|gene
* what belongs to the attacks and what doesn't ~ during|between|pattern
* old scans and their findings ~ CT|ultrasound|imaging
* a warning sign for the kidneys over time ~ protein|albumin|creatinine
an emergency sheet that says what not to operate on ~ wallet|card|emergency
""",
    "yara": r"""
* the week of pregnancy, worked out and right ~ weeks?\b.{0,20}(?:pregnan|\d)|due date
* the pregnancy hormone from test to test, and whether it rises as it should ~ hCG
* progesterone, estradiol and thyroid beside it ~ progesterone|estradiol
* ranges for pregnant women, not for everybody ~ pregnan
* a warning about medicines that aren't for pregnancy ~ ramipril.{0,120}pregnan|pregnan.{0,120}ramipril
* my blood pressure at home, and when to ring ~ blood pressure
* the sugar test and the ultrasound reports ~ glucose|ultrasound
* the baby's kicks, each evening ~ kick
* my cycle before, and the date of my last period ~ period|cycle
* photos from my phone instead of scans ~ photo|picture|IMG_
* one page for the midwife with only what matters now ~ brief
the lost pregnancy kept, without its being thrown at me each time ~ miscarriage|pregnanc(?:y|ies)
""",
}.items()}


def prompt(person: Person) -> str:
    listed = "\n".join(f"{n}. {need.what}" for n, need in enumerate(NEEDS[person.key], 1))
    return f"""\
Two more questions and a list, as yourself, from what you saw. "Not found" is a fine answer, and so is "didn't look". Don't
be polite. For each thing on the list say whether you found it in this program:
{listed}

Reply with JSON only:
{{
  "needs": [{{"n": 1, "answer": "worked | fell short | not found | didn't look", "how": "where you found it, or how it fell short", "matters": "must have | nice | don't care"}}],
  "not_on_the_list": ["anything else someone like you would need from it"],
  "choose_something_else": "what would make someone like you choose something else, and what that would be",
  "rather_not_see": ["what is here that someone like you doesn't need and would rather not see"]
}}"""


def seen(folder: Path, trace: str) -> dict:
    """Where the need's words stood on a screen in any visit of one person's folder, and whether they typed them."""
    pages: list[str] = []
    typed = False
    for visit in sorted(folder.glob("visit-*")):
        actions = read_lines(visit / "actions.jsonl")
        at = {a["step"]: a.get("page") for a in actions if a.get("page")}
        pages += [at.get(p["step"], "?") for p in read_lines(visit / "pages.jsonl") if re.search(trace, p["text"], re.I)]
        typed = typed or any(re.search(trace, str(a.get("args", {}).get("text", "")), re.I) for a in actions if a["tool"] == "type_text")
    places = [re.sub(r"/(?:p[a-z]|[0-9a-f]{16})(?=/|$)", "/*", p) for p in pages]  # one page, whoever and whatever it shows
    return {"pages": list(dict.fromkeys(places))[:4], "typed": typed}


def _one_of(said, allowed: tuple[str, ...]) -> str:
    text = str(said or "").strip().lower().replace("\u2019", "'")
    return next((a for a in allowed if text.startswith(a)), "no answer")


def merge(person: Person, said: dict | None, folder: Path) -> dict:
    """The answers by need, each beside what the logs show."""
    said = said if isinstance(said, dict) else {}
    by_n = {str(a.get("n")): a for a in said.get("needs") or [] if isinstance(a, dict)}
    rows = []
    for n, need in enumerate(NEEDS[person.key], 1):
        a = by_n.get(str(n), {})
        rows.append({"what": need.what, "tried": need.tried, "answer": _one_of(a.get("answer"), ANSWERS), "how": str(a.get("how") or ""),
                     "matters": _one_of(a.get("matters"), MATTERS), **seen(folder, need.trace)})
    return {"needs": rows} | {k: said.get(k) for k in ("not_on_the_list", "choose_something_else", "rather_not_see")}


def ask_person(person: Person, session: str, seat: Path, folder: Path, system: Path, model: str, plugins: list[str] | None) -> tuple[dict, float]:
    from playtest.run import as_json
    from playtest.tester import ask, mcp_config

    run = ask(prompt(person), seat, folder / "needs.jsonl", model=model, system=system,
              mcp=mcp_config(folder / "closed.json", folder, 0, folder, "--closed"), turns=3, minutes=5, resume=session, plugins=plugins)
    found = {"not sealed": run.problems} if run.problems else merge(person, as_json(run.text), folder)
    return found, run.cost


def doubt(need: dict) -> str:
    """Where an answer and the logs may disagree."""
    if need["answer"] in ("not found", "didn't look") and (need["pages"] or need["typed"]):
        return "its words were on a screen: check"
    if need["answer"] == "worked" and not need["pages"]:
        return "its words were on no screen: check"
    return ""


def table(results: list[dict]) -> list[str]:
    """The report's table over all people, what matters most first."""
    asked = [(r, n) for r in results for n in (r.get("needs") or {}).get("needs", [])]
    if not asked:
        return []
    order = {a: i for i, a in enumerate((*MATTERS, "no answer"))}, {a: i for i, a in enumerate(("not found", "fell short", "didn't look", "worked", "no answer"))}
    asked.sort(key=lambda x: (order[0][x[1]["matters"]], order[1][x[1]["answer"]], x[1]["what"]))

    def cell(x) -> str:
        return str(x).replace("|", "/").replace("\n", " ")

    out = ["", "## What each of them needs", "", "\"Tried\" means that their story or papers put it to the test. The last column is what the screens "
           "and their typing show: words that stood on a page are a lead, not proof that the page does it.", "",
           "| Need | Who | How asked | Answer | How it went | Matters | In the logs |", "|---|---|---|---|---|---|---|"]
    for r, n in asked:
        log = ", ".join(n["pages"]) or "on no screen"
        log += "; typed" if n["typed"] else ""
        log += f"; **{doubt(n)}**" if doubt(n) else ""
        out.append("| " + " | ".join(map(cell, (n["what"], called(r), "tried" if n["tried"] else "talked about", n["answer"],
                                                n["how"], n["matters"], log))) + " |")
    for r in results:
        said = r.get("needs") or {}
        for key in ("not_on_the_list", "choose_something_else", "rather_not_see"):
            if said.get(key):
                value = said[key]
                out.append(f"- {called(r)}, {key.replace('_', ' ')}: {cell('; '.join(map(str, value)) if isinstance(value, list) else value)}")
    return out


def ask_round(folder: Path, seats: Path, model: str) -> int:
    """Ask the people of a finished round, by resuming the last visit's session, and write the table to `needs.md`."""
    from playtest.tester import probe

    results, plugins = [], None
    for file in sorted(folder.glob("*/result.json")):
        r = json.loads(file.read_text(encoding="utf-8"))
        starts = [e for v in sorted(file.parent.glob("visit-*/session.jsonl")) for e in read_lines(v)
                  if e.get("type") == "system" and e.get("subtype") == "init"]
        if not starts or r["person"] not in NEEDS:
            print(f"{file.parent.name}: no session to go on from", file=sys.stderr)
            continue
        seat = seats / file.parent.name
        seat.mkdir(parents=True, exist_ok=True)
        if plugins is None:
            problems, plugins = probe(seat, folder / "probe", model)
            if problems:
                print("The testers are not sealed:\n- " + "\n- ".join(problems), file=sys.stderr)
                return 1
        r["needs"], cost = ask_person(PEOPLE[r["person"]], starts[-1]["session_id"], seat, file.parent, file.parent / "system.txt", model, plugins)
        r["cost"] = r.get("cost", 0) + cost
        file.write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
        results.append(r)
        print(f"{file.parent.name}: asked", flush=True)
    (folder / "needs.md").write_text("\n".join(["# What they need", *table(results)]) + "\n", encoding="utf-8")
    print(folder / "needs.md")
    return 0
