"""Drafted safety rules: red flags, drug and lab signals, and the flare check, for the owner to accept on `/safety` (owner, 21 Dec 2026).

**Every draft is medical and inactive.** An agent wrote them in Dec 2026 from the published pages each one cites; the
owner accepts, declines or withdraws each for one person (`safety_rules`). Accepting copies the whole rule into an
event, so an edit here never changes one in force: the page says the draft changed (`draft_hash`).

**Where the sources leave a choice, the draft doesn't make it.** A `Choice` puts the options side by side, each with its
own source, and accepting needs one picked. No option is marked as the usual or suggested one, except in the flare check:
the owner asked for help choosing there (10 Dec 2026), so an option may say why it is recommended. A choice that can't be
offered this way is in `docs/follow-ups.md`, and its rule isn't here.

**Nothing here is a quotation.** Every text is a paraphrase, checked against the source pages on 21 Dec 2026
(`READ_NOTE`); a source with a gap of its own says so in `mark`. A message never sounds less urgent than a source its
rule cites: where sources differ on urgency or scope, each side is an option with its own source. What a message says
that no source does is named in `ours`, and the page shows it beside the message.

A `Clause` is one trigger: the boxes of `safety_rules.SIGNS`, sometimes with a medicine in the log, and the message it
shows. A `FlareSpec` is the two checks of severity scores that `flare` works out; its options carry the numbers in `sets`.
`resolve` turns a draft and the owner's picks into the rule to store.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from diagnoser import flare, normalize, safety_rules
from diagnoser.errors import UserError
from diagnoser.safety_rules import FLAG, FLARE, SIGNAL

READ_NOTE = ("The messages were checked against their source pages on 21 December 2026. They are paraphrases, not quotations, and where the "
             "wording is the drafter's own the page says so beside the message. A few pages could only be read through a tool that summarises; "
             "those are marked. Open a source to check it before you accept.")
_URL = re.compile(r"https?://\S+")
NUMBER = "number"  # in `Option.sets`: the number the owner types


@dataclass(frozen=True)
class Source:
    body: str
    document: str
    year: int
    url: str
    says: str = ""  # what it supports, paraphrased
    mark: str = ""  # what is unverified or weak about it

    def __post_init__(self) -> None:
        if not (self.body.strip() and self.document.strip() and self.year > 1900 and _URL.fullmatch(self.url)):
            raise ValueError("a source needs its body, document, year and http(s) address")


@dataclass(frozen=True)
class Number:
    """A number only the owner gives; no default is offered."""

    label: str
    unit: str  # "weeks" | "months" | "mcg" | "days" | "points"
    most: int


@dataclass(frozen=True)
class Option:
    option_id: str
    label: str
    note: str = ""  # what stands behind it, or against it
    sources: tuple[Source, ...] = ()
    text: str = ""  # what it puts in a message, where the message has `{<choice id>}`
    number: Number | None = None
    ours: str = ""  # what in `text` is the drafter's wording and no source's
    recommended: str = ""  # why it is the recommended one (the flare check only)
    sets: tuple[tuple[str, Any], ...] = ()  # the flare check's numbers it stands for; `NUMBER` takes the owner's


@dataclass(frozen=True)
class Choice:
    choice_id: str
    question: str
    options: tuple[Option, ...]
    only: tuple[str, tuple[str, ...]] | None = None  # asked only when that choice has one of those options


@dataclass(frozen=True)
class Clause:
    clause_id: str
    when: str  # the trigger in plain words
    message: str
    signs: tuple[str, ...]
    also: tuple[str, ...] = ()
    unless: tuple[str, ...] = ()
    on: str = "checkin"
    drugs: tuple[str, ...] = ()
    window: str = ""  # the choice that sets how long after the medicine it still fires
    only: tuple[str, tuple[str, ...]] | None = None  # in the rule only when that choice has one of those options
    ours: str = ""  # what in `message` is the drafter's wording and no source's


@dataclass(frozen=True)
class SignalSpec:
    ingredients: tuple[str, ...]
    rxcuis: tuple[str, ...]
    effect: str
    loincs: tuple[str, ...] = ()
    dose: str = ""  # the choice that sets a dose limit
    ours: str = ""


@dataclass(frozen=True)
class FlareSpec:
    """The two checks: what each does, what in it is a technical choice, and which choices belong to the second."""

    unusual: str
    change: str
    unusual_ours: str
    change_ours: str
    floor: int  # the least rise in points the first check takes
    unusual_sources: tuple[Source, ...]
    change_sources: tuple[Source, ...]
    change_choices: tuple[str, ...]


@dataclass(frozen=True)
class Draft:
    draft_id: str
    title: str
    condition: str
    sources: tuple[Source, ...]
    limits: tuple[str, ...]  # what it can miss or raise for nothing
    clauses: tuple[Clause, ...] = ()
    signal: SignalSpec | None = None
    choices: tuple[Choice, ...] = field(default=())
    flare: FlareSpec | None = None

    @property
    def kind(self) -> str:
        return FLARE if self.flare else SIGNAL if self.signal else FLAG

    def __post_init__(self) -> None:
        if [bool(self.clauses), bool(self.signal), bool(self.flare)].count(True) != 1:
            raise ValueError("a draft is a red flag with triggers, a signal or a flare check, and only one of them")
        if not (self.title.strip() and self.condition.strip() and self.sources):
            raise ValueError("a draft needs a title, its condition and a source")
        options = {c.choice_id: {o.option_id for o in c.options} for c in self.choices}
        texts = [c.message for c in self.clauses] + ([self.signal.effect] if self.signal else [])
        gates = [x.only for x in (*self.choices, *self.clauses) if x.only]
        names = {n for t in texts for n in re.findall(r"\{(\w+)\}", t)} | {c.window for c in self.clauses if c.window}
        if self.signal and self.signal.dose:
            names.add(self.signal.dose)
        if names - set(options) or any(not set(ids) <= options.get(cid, set()) for cid, ids in gates):
            raise ValueError("a draft names a choice or an option it doesn't have")
        if any(not t.strip() for t in texts):
            raise ValueError("a draft needs its message")
        if any(set((*c.signs, *c.also, *c.unless)) - set(safety_rules.SIGNS) or not c.signs for c in self.clauses):
            raise ValueError("a trigger reads the check-in's own boxes")
        if self.signal and not all(normalize.loinc_ok(x) for x in self.signal.loincs):
            raise ValueError("a signal's tests are LOINC codes")


_ADDED = {"flare": None, "recommended": "", "sets": ()}  # fields newer than some accepted rules


def _hashed(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _hashed(v) for k, v in x.items() if k not in _ADDED or v != _ADDED[k]}
    return [_hashed(v) for v in x] if isinstance(x, (list, tuple)) else x


def draft_hash(draft: Draft) -> str:
    """A short hash of every field of the draft. A field added later counts only where it is filled in, or every rule
    accepted before it would read as changed."""
    body = json.dumps(_hashed(dataclasses.asdict(draft)), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _applies(only: tuple[str, tuple[str, ...]] | None, picks: Mapping[str, str]) -> bool:
    return only is None or picks.get(only[0]) in only[1]


def _filled(text: str, picks: Mapping[str, Option]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: picks[m.group(1)].text, text)


def _ours(own: str, text: str, picks: Mapping[str, Option]) -> str:
    """What the drafter worded in a message: its own note, then those of the picked parts in it."""
    return " ".join(x for x in (own, *(picks[n].ours for n in re.findall(r"\{(\w+)\}", text) if n in picks)) if x)


def _flare(draft: Draft, chosen: Mapping[str, Option], used: Mapping[str, int]) -> dict | None:
    """The two checks to store: the numbers of the picks, and the texts and sources the Issues page shows with each."""
    f = draft.flare
    if f is None:
        return None
    out: dict[str, Any] = {k: None for k in flare.SPEC_KEYS} | {"floor": f.floor}
    for k, o in chosen.items():
        out |= {name: used[k] if value == NUMBER else value for name, value in o.sets}
    for check, text, ours, sources in ((flare.UNUSUAL, f.unusual, f.unusual_ours, f.unusual_sources),
                                       (flare.CHANGE, f.change, f.change_ours, f.change_sources)):
        mine = {k: o for k, o in chosen.items() if (k in f.change_choices) == (check == flare.CHANGE)}
        cited = list(dict.fromkeys((*sources, *(s for o in mine.values() for s in o.sources))))
        ours = " ".join(x for x in (ours, *(o.ours for o in mine.values())) if x)
        out[check] = {"text": text, "ours": ours, "picked": [_picked(k, o, used) for k, o in mine.items()], "sources": [_stored(s) for s in cited]}
    return out


def _picked(k: str, o: Option, used: Mapping[str, int]) -> str:
    return o.label + (f": {used[k]} {o.number.unit}" if o.number else "")


def _stored(s: Source) -> dict:
    return {"body": s.body, "document": s.document, "year": s.year, "url": s.url, "mark": s.mark}


def resolve(draft: Draft, picks: Mapping[str, str], numbers: Mapping[str, int], earlier: bool) -> dict:
    """The rule to store for a draft and the owner's picks. A choice left open, or a number not given, is refused: the
    page never fills one in. Picks of a choice that doesn't apply are left out."""
    chosen: dict[str, Option] = {}
    used: dict[str, int] = {}
    for c in draft.choices:
        if not _applies(c.only, {k: o.option_id for k, o in chosen.items()}):
            continue
        option = next((o for o in c.options if o.option_id == picks.get(c.choice_id)), None)
        if option is None:
            raise UserError(f"pick one answer to “{c.question}”")
        chosen[c.choice_id] = option
        if option.number:
            n = numbers.get(c.choice_id)
            if not isinstance(n, int) or isinstance(n, bool) or not 1 <= n <= option.number.most:
                raise UserError(f"give a whole number from 1 to {option.number.most} for “{option.label}”")
            used[c.choice_id] = n
    ids = {k: o.option_id for k, o in chosen.items()}

    def window(c: Clause) -> dict | None:
        o = chosen.get(c.window)
        return {"n": used[c.window], "unit": o.number.unit} if o and o.number else None

    sources = list(draft.sources)
    for o in chosen.values():
        sources += [s for s in o.sources if s not in sources]
    s = draft.signal
    return {
        "rule_id": draft.draft_id, "draft_hash": draft_hash(draft), "rule_kind": draft.kind, "title": draft.title,
        "condition": draft.condition, "picks": ids,
        "picked": [_picked(k, o, used) for k, o in chosen.items()],
        "numbers": used, "earlier": earlier,
        "clauses": [{
            "clause_id": c.clause_id, "on": c.on, "signs": list(c.signs), "also": list(c.also), "unless": list(c.unless),
            "drugs": list(c.drugs), "window": window(c), "message": _filled(c.message, chosen),
            "ours": _ours(c.ours, c.message, chosen),
        } for c in draft.clauses if _applies(c.only, ids)],
        "signal": None if s is None else {
            "ingredients": list(s.ingredients), "rxcuis": list(s.rxcuis), "loincs": list(s.loincs),
            "effect": _filled(s.effect, chosen), "ours": _ours(s.ours, s.effect, chosen), "above_mcg": used.get(s.dose) if s.dose else None,
        },
        "flare": _flare(draft, chosen, used),
        "sources": [_stored(x) for x in sources],
    }


def shown_messages(draft: Draft, choice: Choice | None = None, option: Option | None = None) -> list[dict]:
    """The messages the page shows, each `{"when", "message", "ours"}`, word for word. Without a choice: those no pick changes.
    With one of its options: those the option adds or words; a part another choice words lists its texts in brackets."""
    parts = [(c.when, c.message, c.only, c.ours) for c in draft.clauses]
    if draft.signal:
        parts.append(("", draft.signal.effect, None, draft.signal.ours))
    if draft.flare:
        parts += [("first check", draft.flare.unusual, None, draft.flare.unusual_ours),
                  ("second check", draft.flare.change, None, draft.flare.change_ours)]
    by_id = {c.choice_id: c for c in draft.choices}
    out = []
    for when, text, only, own in parts:
        names = set(re.findall(r"\{(\w+)\}", text))
        if choice is None:
            if names or only:
                continue
        elif option is None or not (choice.choice_id in names or (only and only[0] == choice.choice_id and option.option_id in only[1])):
            continue

        def fill(m: re.Match) -> str:
            if choice is not None and option is not None and m.group(1) == choice.choice_id:
                return option.text
            return "[" + " / ".join(o.text for o in by_id[m.group(1)].options) + "]"

        picked = {choice.choice_id: option} if choice and option else {}
        out.append({"when": when, "message": re.sub(r"\{(\w+)\}", fill, text), "ours": _ours(own, text, picked)})
    return out


# ---- the sources ----------------------------------------------------------------------------------------------------

_NO_DATE = "The page shows no date; the year is when it was read."
_UNDATED = "Its date wasn't noted; the year is when it was read."
_BY_TOOL = "Read only through a tool that summarises, so its wording isn't confirmed."
_OVERDUE = "Past its own review date, but still online."

_AAOS = Source("AAOS OrthoInfo", "Achilles Tendon Rupture (Tear)", 2026,
               "https://www.orthoinfo.org/bodypart/foot-ankle/achilles-tendon-rupture-tear/",
               "A popping noise, severe heel pain, swelling and being unable to rise on the toes; repair does better soon after the injury.",
               _NO_DATE + " It gives no explicit urgency.")
_MEDLINE_ACHILLES = Source("MedlinePlus", "Achilles tendon rupture - aftercare", 2026,
                           "https://medlineplus.gov/ency/patientinstructions/000546.htm",
                           "A snap, crack or pop, sharp pain, trouble standing on the toes, bruising.")
_HARVARD = Source("Harvard Health", "Ruptured Achilles Tendon", 2026,
                  "https://www.harvardhealth.org/diseases-and-conditions/ruptured-achilles-tendon",
                  "A suspected rupture needs medical help immediately.", _NO_DATE)
_LOTHIAN = Source("NHS Lothian RefHelp", "Achilles tendon problems", 2026, "https://apps.nhslothian.scot/refhelp/achilles-tendon-problems/",
                  "Suspected ruptures go to the orthopaedic team on the day. A referral guide for clinicians, not patients.", _UNDATED)
_AYRSHIRE = Source("NHS Ayrshire and Arran RefHelp", "Achilles tendon rupture", 2026,
                   "https://www.rightdecisions.scot.nhs.uk/refhelp-nhs-ayrshire-and-arran/orthopaedicsmsk/foot-and-ankle/achilles-tendon-rupture/",
                   "An urgent clinic or emergency department referral. For clinicians, not patients.", _UNDATED)
_CDC_CLOT = Source("CDC", "About Venous Thromboembolism (Blood Clots)", 2025, "https://www.cdc.gov/blood-clots/about/index.html",
                   "Swelling, pain, warmth and redness: see a doctor as soon as possible. Signs of a clot in the lung, such as "
                   "breathlessness or chest pain: immediate help.", _BY_TOOL)
_CIPRO = Source("US label (DailyMed)", "Ciprofloxacin tablets, Coupler (made by Rising)", 2025,
                "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=2fff7a38-2c4e-d343-e063-6294a90aca3c",
                "The boxed warning names tendon inflammation and rupture. The warnings section (5.2) says the Achilles most often, from hours or "
                "days after starting to several months after finishing; more risk over 60, with corticosteroids and after a kidney, heart or lung "
                "transplant, though it also happens without a risk factor; and to avoid the drug with a history of tendon disorders. The "
                "Medication Guide says people with a history of tendon problems shouldn't use it, and to stop and get medical help right away at "
                "the first sign. Section 17 tells patients to contact their healthcare provider, stop and rest.")
_LEVO = Source("US label (DailyMed)", "Levofloxacin tablets, RemedyRepack", 2024,
               "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=9f944b63-9b60-437a-ba57-d14d7976bc32",
               "The same tendon text as ciprofloxacin's.")
_NHS_CIPRO = Source("NHS", "Ciprofloxacin", 2026, "https://www.nhs.uk/medicines/ciprofloxacin/",
                    "Tendon damage can start within the first 48 hours; serious side effects go to NHS 111.")
_AHA_CHEST = Source("American Heart Association", "Warning Signs of a Heart Attack", 2024,
                    "https://www.heart.org/en/health-topics/heart-attack/warning-signs-of-a-heart-attack",
                    "Discomfort in the center of the chest that lasts more than a few minutes, or goes away and comes back; the arms, back, neck, "
                    "jaw or stomach; breathlessness, cold sweat, nausea, lightheadedness. Call 911 even if unsure.", _BY_TOOL)
_MEDLINE_CHEST = Source("MedlinePlus", "Chest pain", 2026, "https://medlineplus.gov/ency/article/003079.htm",
                        "911 for sudden crushing or squeezing pain, pain that spreads, or pain with nausea, dizziness, sweating, a racing heart or "
                        "breathlessness, and for known angina that gets worse or comes at rest; a provider for severe pain that doesn't go away or "
                        "pain that lasts days.")
_NHS_CHEST = Source("NHS", "Chest pain", 2023, "https://www.nhs.uk/symptoms/chest-pain/",
                    "Emergency services for sudden pain that doesn't go away, spreads, or comes with sweating, sickness, lightheadedness or "
                    "breathlessness; a GP if it comes and goes.", _OVERDUE)
_CDC_STROKE = Source("CDC", "Signs and Symptoms of Stroke", 2026, "https://www.cdc.gov/stroke/signs-symptoms/index.html",
                     "Sudden numbness or weakness of the face, an arm or a leg, confusion or trouble speaking, trouble seeing, trouble "
                     "walking or with balance, or a severe headache. Call 911 right away.", _BY_TOOL)
_AHA_STROKE = Source("American Heart Association", "Heart Attack, Stroke and Cardiac Arrest Symptoms", 2026,
                     "https://www.heart.org/en/about-us/heart-attack-and-stroke-symptoms",
                     "Call 911 even if the symptoms go away.", _NO_DATE + " " + _BY_TOOL)
_MEDLINE_NUMB = Source("MedlinePlus", "Numbness and tingling", 2025, "https://medlineplus.gov/ency/article/003206.htm",
                       "A hospital or 911, sudden or not, for weakness along with numbness or tingling, for numbness just after a head, neck or "
                       "back injury, and with loss of bladder or bowel control, confusion, loss of consciousness, slurred speech, a vision change "
                       "or trouble walking; a provider for unexplained numbness.")
_NHS_BACK = Source("NHS", "Back pain", 2026, "https://www.nhs.uk/conditions/back-pain/",
                   "Emergency services for back pain with a bladder or bowel change, numbness around the genitals or anus, or symptoms in both legs.")
_MEDLINE_URINE = Source("MedlinePlus", "Urinary incontinence", 2024, "https://medlineplus.gov/ency/article/003142.htm",
                        "911 or an emergency room for sudden loss of urine control with weakness, numbness, trouble speaking or walking, vision "
                        "loss, confusion or loss of bowel control.")
_AAOS_CAUDA = Source("AAOS OrthoInfo", "Cauda Equina Syndrome", 2026, "https://www.orthoinfo.org/bodypart/back/cauda-equina-syndrome/",
                     "See a doctor immediately; it is a surgical emergency. Covers saddle numbness and bladder or bowel trouble.", _UNDATED)
_BSR = Source("BSR, BHPR, BOA, RCGP and BSAC", "Guideline for management of the hot swollen joint in adults (Rheumatology 45:1039)", 2006,
              "https://academic.oup.com/rheumatology/article/45/8/1039/1785061",
              "A hot, swollen, tender joint that is new and moves less is treated as an infection until shown otherwise, even without fever; "
              "refer to hospital, without a word on how fast.",
              "From 2006. A replacement was expected in the first half of 2026; two searches found none, which isn't proof. " + _BY_TOOL)
_MATHEWS = Source("Mathews et al.", "Systematic review of septic arthritis in adults", 2007, "https://pmc.ncbi.nlm.nih.gov/articles/PMC1856038",
                  "Fever isn't a reliable sign; seek specialist advice at the earliest opportunity.", "Its authors call the evidence base weak.")
_NHS_JOINT = Source("NHS", "Septic arthritis", 2026, "https://www.nhs.uk/conditions/septic-arthritis/",
                    "Needs checking straight away: an urgent GP appointment or NHS 111. Not everyone has a fever.")
_NHS_JOINT_PAIN = Source("NHS", "Joint pain", 2026, "https://www.nhs.uk/symptoms/joint-pain/",
                         "An urgent GP appointment or NHS 111 for joint pain with hot, swollen skin; an emergency department if you can't walk or "
                         "put weight on it.")
_CLEVELAND = Source("Cleveland Clinic", "Septic arthritis", 2026, "https://my.clevelandclinic.org/health/diseases/22418-septic-arthritis",
                    "See a provider as soon as possible, or right away.", _BY_TOOL)
_MEDLINE_JOINT = Source("MedlinePlus", "Septic arthritis", 2025, "https://medlineplus.gov/ency/article/000430.htm",
                        "Fever, swelling and intense joint pain; contact your provider, without a word on how fast.")
_PATIENT = Source("Patient.info (professional)", "Hot Swollen Joints", 2023,
                  "https://patient.info/doctor/history-examination/hot-swollen-joints",
                  "Immediate hospital referral if infection can't be ruled out. General symptoms in fewer than half. For clinicians, not patients.")
_ATORVA_US = Source("US label (DailyMed)", "Atorvastatin tablets, Bryant Ranch Prepack", 2024,
                    "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=b8fa04f5-0d56-49ca-bb01-f0dd3b472164",
                    "A warning for muscle injury. In trials muscle pain was reported by 3.5% on any dose (3.6% at 10 mg, 5.9% at 20 mg, 8.4% at "
                    "40 mg, 2.7% at 80 mg) and 3.1% on placebo. Tendon rupture is only in the list of reports after marketing, whose frequency "
                    "can't be estimated.")
_LIPITOR = Source("FDA", "Lipitor label", 2024, "https://www.accessdata.fda.gov/drugsatfda_docs/label/2024/020702s081lbl.pdf",
                  "The same muscle warning and the same entry for tendon rupture.")
_ATORVA_UK = Source("UK SmPC (emc)", "Atorvastatin", 2026, "https://www.medicines.org.uk/emc/product/15739/smpc",
                    "Tendon trouble, sometimes with a rupture, is listed as rare (1 in 10,000 to 1 in 1,000).")
_MJA = Source("Medical Journal of Australia", "Statins and tendinopathy: a systematic review", 2016,
              "https://www.mja.com.au/journal/2016/204/3/statins-and-tendinopathy-systematic-review",
              "No link with rupture overall: rupture was the outcome in three of the four studies, rotator cuff disease in the fourth. It "
              "also reports strong evidence that simvastatin lowers the risk of tendon trouble.")
_SWEDEN = Source("Scientific Reports", "Statin treatment increases the clinical risk of tendinopathy through matrix metalloproteinase release – "
                 "a cohort study design combined with an experimental study", 2019, "https://pmc.ncbi.nlm.nih.gov/articles/PMC6884518",
                 "More trigger finger in current users of both sexes, and more shoulder tendon trouble in men; no significant difference for "
                 "women's shoulders or for the Achilles, where cases were few.")
_FDA_BIOTIN = Source("FDA", "Biotin Interference with Troponin Lab Tests", 2022,
                     "https://www.fda.gov/medical-devices/in-vitro-diagnostics/biotin-interference-troponin-lab-tests-assays-subject-biotin-interference",
                     "Reports of falsely low troponin results; the page lists the devices affected.")
_FDA_BIOTIN_2020 = Source("FDA", "Guidance on testing for biotin interference", 2020,
                          "https://collections.nlm.nih.gov/txt/nlm:nlmuid-9918231297106676-pdf",
                          "Which way a result moves depends on the test's design. 30 mcg a day gives a blood level under 1 ng/mL; doses up to "
                          "300 mg a day give more than 1,000 ng/mL.")
_ATA = Source("American Thyroid Association", "Clinical Thyroidology for the Public, vol. 11 issue 12", 2018,
              "https://www.thyroid.org/patient-thyroid-information/ct-for-patients/december-2018/vol-11-issue-12-p-3-4/",
              "On affected tests TSH reads falsely low and T4 and T3 falsely high; stop biotin at least 2 days before thyroid tests.")
_JES = Source("Journal of the Endocrine Society", "Suspected Testosterone-Producing Tumor in a Patient Taking Biotin Supplements", 2018,
              "https://pmc.ncbi.nlm.nih.gov/articles/PMC6007242",
              "The effect varies by manufacturer; TSH still read falsely low two weeks after stopping 5,000 mcg a day.", "One case.")
_PLM = Source("Practical Laboratory Medicine", "Biotin interference in routine clinical immunoassays", 2025,
              "https://pmc.ncbi.nlm.nih.gov/articles/PMC12099460",
              "Newer Roche reagents tolerate 1,000 to 3,000 ng/mL, depending on the test; Abbott's tests weren't affected.")

# The flare check's, from the source check of 21 Dec 2026. A study is named by what it looked at, not by its title.
_ABSTRACT = "Only the abstract was read."
_GOSSEC = Source("Gossec et al.", "Study: 121 experts rating written cases of axial spondyloarthritis", 2016,
                 "https://doi.org/10.1136/annrheumdis-2015-208593",
                 "Pain up by 2 points and now 4 or more, else up by 3, caught 97% of the cases the experts called a flare and was right about 56% of "
                 "the others. Up by 2 and now 4 or more, alone: 99% and 30%.",
                 "Doctors judged written cases, not patients. Its authors call it preliminary.")
_DOUGADOS = Source("Dougados et al.", "Study: axial spondyloarthritis, anti-inflammatory medicine stopped until symptoms came back", 2017,
                   "https://pubmed.ncbi.nlm.nih.gov/27749225/",
                   "A rise of 2 points, or of 30%, marked worsening for most items. Pain rose by 2.0, fatigue by 2.0 and morning stiffness by 1.5.",
                   _ABSTRACT + " One disease, and a level that a quarter of the changes passed, not a smallest important change.")
_HUI = Source("Hui et al.", "Study: 796 people with advanced cancer, two visits about 3 weeks apart", 2015,
              "https://pmc.ncbi.nlm.nih.gov/articles/PMC4595042/",
              "A rise of 1 point fitted the patients' own “worse” for pain, fatigue and sleep. Its other methods gave 0.8 to 2.3.",
              "Read through a tool that summarises.")
_CHILDS = Source("Childs et al.", "Study: low back pain in physical therapy", 2005, "https://doi.org/10.1097/01.brs.0000164099.92112.29",
                 "Measurement error is 2 points on a 0 to 10 pain score.", _ABSTRACT)
_WILLIAMS = Source("Williams et al.", "Study: low back pain scored again after 20 minutes and 24 hours", 2025,
                   "https://doi.org/10.1016/j.jpain.2025.105528",
                   "A repeated score moves by 1.6 to 2.8 points with no real change.", _ABSTRACT)
_MOLTO = Source("Molto et al.", "Study: worsening in axial spondyloarthritis on a combined score", 2018,
                "https://doi.org/10.1136/annrheumdis-2017-212178", "A later group set worsening on a combined score, not on pain alone.", _ABSTRACT)
_NIST_CHART = Source("NIST", "Engineering Statistics Handbook, individuals control charts", 2026,
                     "https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc322.htm",
                     "The limit is the mean plus 3 times the average step between neighbours, divided by 1.128.", _UNDATED)
_NIST_MAD = Source("NIST", "Engineering Statistics Handbook, detection of outliers", 2026,
                   "https://www.itl.nist.gov/div898/handbook/eda/section3/eda35h.htm",
                   "A modified z-score, 0.6745 times the distance from the median over the median absolute deviation, is flagged above 3.5.", _UNDATED)
_NHSR = Source("NHSRplotthedots", "R package guide: number of points required", 2026,
               "https://cloud.r-project.org/web/packages/NHSRplotthedots/vignettes/number-of-points-required.html",
               "Experts disagree: 5 or 6 points for rough limits, 12 to lock limits, 20 to 30 in one guide.",
               _UNDATED + " " + _BY_TOOL + " It quotes books that weren't opened.")
_COSKUN = Source("Coskun et al.", "Paper: ranges from a person's own past lab results", 2022, "https://doi.org/10.1515/cclm-2021-1066",
                 "Five earlier results are enough for a personal range.", _ABSTRACT + " It is about lab tests in a steady state, not symptom scores.")

# ---- shared parts -----------------------------------------------------------------------------------------------------

_FQ = ("ciprofloxacin", "levofloxacin", "moxifloxacin", "ofloxacin", "delafloxacin", "gemifloxacin", "norfloxacin")
_FQ_BRANDS = ("Cipro", "Levaquin", "Avelox", "Baxdela")
_CHEST_FEATURES = ("chest_crushing", "chest_spread", "chest_with", "chest_sudden")
_SUDDEN = ("sudden_numb", "sudden_speech", "sudden_vision", "sudden_balance", "sudden_headache")
_BROAD_CHEST = ("You ticked chest pain. Call 911 now if it is sudden, crushing or squeezing, doesn't go away, spreads to the arm, back, neck, jaw or "
                "stomach, comes with breathlessness, sweating, nausea, lightheadedness or a racing heart, or is known angina that gets worse or "
                "comes at rest. {returns} Contact a clinician about any other chest pain.")
_JOINT = ("This can mean an infection in the joint, which needs urgent treatment. {%s} Go to an emergency room if you can't walk or put weight on "
          "it.")
_US_ROOM = "“Emergency room” stands in for the British source's “A&E”."
_NERVE_911 = ("Call 911 or go to a hospital if it began just after a head, neck or back injury, if it came on suddenly, or if you also have confusion, "
              "loss of consciousness, slurred speech, a vision change, trouble walking, or loss of bladder or bowel control.")


def _how_soon() -> tuple[Option, ...]:
    return (
        Option("urgent", "An urgent appointment", "The NHS's action for patients. It also says a joint infection needs checking straight away.",
               (_NHS_JOINT, _NHS_JOINT_PAIN), "Get an urgent doctor's appointment.",
               ours="The NHS says an urgent GP appointment or its 111 line; “doctor's” is the general word for it."),
        Option("now", "Right away", "Immediate hospital referral, in a guide for clinicians; a US clinic's page says as soon as possible or right away.",
               (_PATIENT, _CLEVELAND), "Get medical care right away."),
    )


# ---- the drafts ---------------------------------------------------------------------------------------------------------

DRAFTS: tuple[Draft, ...] = (
    Draft(
        "sr-achilles", "Possible Achilles tendon rupture",
        "A check-in with either Achilles box ticked: a pop or snap at the back of the heel or in the calf, or pain there and not being able to "
        "push off or rise onto the toes.",
        (_AAOS, _MEDLINE_ACHILLES),
        ("Can fire for nothing: an old rupture, or a click that has always been there, ticked as new.",
         "Can miss: a rupture entered as a new issue without a check-in, or a partial tear with neither sign."),
        (Clause("rupture", "either box ticked",
                "You ticked a pop at the back of the heel or calf, or trouble pushing off or rising onto your toes. That can fit an Achilles tendon "
                "rupture. It is a possibility, not a diagnosis. Get medical help {soon}.",
                ("achilles_pop", "achilles_push"), ours="“A possibility, not a diagnosis” is the drafter's wording."),),
        choices=(Choice("soon", "How soon should it say to get help?", (
            Option("today", "The same day", "Two Scottish NHS guides for clinicians: one sends a suspected rupture to the orthopaedic team on the "
                   "day, the other to an urgent clinic or emergency department.", (_LOTHIAN, _AYRSHIRE), "today",
                   ours="“Today” turns a referral guide for clinicians into words for a patient."),
            Option("now", "Immediately", "Harvard Health's action for a suspected rupture.", (_HARVARD,), "right away"),
        )),),
    ),
    Draft(
        "sr-calf-clot", "Swollen, warm calf or leg (possible blood clot)",
        "A check-in with the box for a calf or leg that is swollen and also warm or red.",
        (_CDC_CLOT,),
        ("Can fire for nothing: a muscle strain or a skin infection.",
         "Can miss: a clot with pain only, or swelling without warmth or redness."),
        (Clause("clot", "the box ticked",
                "Swelling with warmth or redness in the calf or leg can be a sign of a blood clot. See a doctor as soon as possible. Get immediate "
                "help for trouble breathing or chest pain.", ("calf_swollen",)),),
    ),
    Draft(
        "sr-fq-tendon", "New tendon trouble around a fluoroquinolone antibiotic",
        "A check-in with a new tendon or Achilles box ticked, while the medication log has a fluoroquinolone (" + ", ".join(_FQ) + ", or the "
        "brands " + ", ".join(_FQ_BRANDS) + ") taken on that day or ended within the time you pick.",
        (_CIPRO, _LEVO, _NHS_CIPRO),
        ("Can fire for nothing: pain from an injury; eye or ear drops with the same ingredient, though the labels read are for tablets; a course "
         "never marked as stopped, or one whose stop date isn't known.",
         "Can miss: an antibiotic that isn't in the log, is under another brand name, or is logged only after the check-in."),
        (Clause("tendon", "a tendon or Achilles box ticked, with the antibiotic in the log",
                "You ticked new tendon trouble, and the medication log has a fluoroquinolone antibiotic around that time. This type of antibiotic "
                "carries a boxed warning for tendon inflammation and rupture. {action}",
                ("tendon_new", "achilles_pop", "achilles_push"), drugs=(*_FQ, *_FQ_BRANDS), window="window"),),
        choices=(
            Choice("window", "How long after the antibiotic should it still count?", (
                Option("during", "Only on days the log says it was being taken",
                       "The labels describe ruptures after the course too, so this leaves those out.", (_CIPRO,)),
                Option("weeks", "While taking it, and a number of weeks after it ended",
                       "The labels give no number of weeks. The number is yours.", (_CIPRO,), number=Number("Weeks after", "weeks", 99)),
                Option("months", "While taking it, and a number of months after it ended",
                       "The labels say up to several months after finishing, without a number. The number is yours.", (_CIPRO, _LEVO),
                       number=Number("Months after", "months", 24)),
            )),
            Choice("action", "What should it tell you to do?", (
                Option("prescriber", "Contact the prescriber right away",
                       "The label's patient advice (section 17) says to contact the healthcare provider, and also to stop and rest, which this leaves "
                       "out. Its Medication Guide says medical help right away. This project's plan says “today”, which is slower than the label, "
                       "so that wording isn't offered.", (_CIPRO,), "Contact the prescriber right away.",
                       ours="Naming the prescriber together with “right away” joins two parts of the label."),
                Option("help", "Get medical help right away, without a word on stopping",
                       "The label's urgency. It leaves out that the label also says to stop.", (_CIPRO,),
                       "Get medical help right away, and tell the prescriber."),
                Option("label", "Also report what the label says about stopping",
                       "The label's whole instruction, paraphrased. This project's plan rules out advice to stop or start a medicine, so picking this "
                       "makes an exception to it.", (_CIPRO, _LEVO),
                       "Get medical help right away, and tell the prescriber. The drug's label tells patients to stop taking it and get medical help "
                       "right away at the first sign of tendon pain, swelling or inflammation."),
            )),
        ),
    ),
    Draft(
        "sr-fq-start", "Starting a fluoroquinolone with a tendon problem already open",
        "Starting a fluoroquinolone (the same names as above) in the medication log, while an open issue has a check-in with a tendon or Achilles "
        "box ticked.",
        (_CIPRO, _LEVO),
        ("Can fire for nothing: an old course entered late, or tendon trouble that has since healed while its issue stayed open.",
         "Can miss: a tendon problem whose check-ins never had a tendon box ticked."),
        (Clause("start", "the antibiotic is started in the log",
                "You logged the start of a fluoroquinolone antibiotic, and this open issue has a check-in with tendon trouble ticked. The labels say "
                "people with a history of tendon problems should not use this type of antibiotic. {ask}",
                ("tendon_new", "achilles_pop", "achilles_push"), on="regimen", drugs=(*_FQ, *_FQ_BRANDS)),),
        choices=(Choice("ask", "When should it say to ask the prescriber?", (
            Option("dose", "Before the next dose", "The labels advise against the drug here but give no time for asking.", (_CIPRO, _LEVO),
                   "Ask your prescriber about it before the next dose.", ours="“Before the next dose” is the drafter's wording, not the label's."),
            Option("now", "Right away", "The labels advise against the drug here but give no time for asking.", (_CIPRO, _LEVO),
                   "Ask your prescriber about it right away.", ours="“Right away” here is the drafter's wording, not the label's."),
        )),),
    ),
    Draft(
        "sr-chest-pain", "Chest pain",
        "A check-in with a chest pain box ticked. Which boxes count is your pick below.",
        (_MEDLINE_CHEST, _NHS_CHEST),
        ("Can fire for nothing: a sore chest wall after exercise, or reflux.",
         "Can miss: a heart attack without chest pain, such as jaw pain or breathlessness alone.",
         "A check-in may be read hours after it is written: this is no emergency alarm."),
        (Clause("any", "any chest box ticked", _BROAD_CHEST, ("chest_pain", *_CHEST_FEATURES), only=("scope", ("any",))),
         Clause("features", "a chest box with a warning feature ticked",
                "What you ticked matches warning signs of a heart attack. Call 911 now.",
                _CHEST_FEATURES, only=("scope", ("features", "both")),
                ours="Pain at rest is a warning sign in the source only for known angina; the box is wider."),
         Clause("plain", "chest pain ticked, and no box with a warning feature", _BROAD_CHEST, ("chest_pain",), unless=_CHEST_FEATURES,
                only=("scope", ("both",)))),
        choices=(Choice("scope", "Which chest pain should raise a banner?", (
            Option("any", "Any chest pain", "One banner for all of it. It lists the features that need 911 now.", (_MEDLINE_CHEST, _NHS_CHEST)),
            Option("features", "Only chest pain with a warning feature",
                   "Crushing or squeezing, spreading, sudden or at rest, or with breathlessness, sweating, nausea or dizziness. Chest pain ticked "
                   "alone raises nothing.", (_MEDLINE_CHEST, _NHS_CHEST)),
            Option("both", "Both, with two banners", "The heart attack banner when a feature is ticked, the wider one when none is.",
                   (_MEDLINE_CHEST, _NHS_CHEST)),
        )),
            Choice("returns", "What should it say about pain that goes away and comes back?", (
                Option("call", "Call 911", "The American Heart Association counts chest discomfort that returns as a warning sign.", (_AHA_CHEST,),
                       "Call 911 too if it lasts more than a few minutes, or goes away and comes back."),
                Option("clinician", "Contact a clinician", "The NHS sends pain that comes and goes to a GP. The American Heart Association says 911 for "
                       "the same pain.", (_NHS_CHEST,), "If it comes and goes without any of these, contact a clinician."),
            ), only=("scope", ("any", "both"))),
        ),
    ),
    Draft(
        "sr-neuro", "New numbness, weakness or other nerve signs",
        "A check-in with one of the sudden nerve boxes ticked, or the box for new loss of bladder or bowel control, or for new numbness around the "
        "genitals or anus. Whether new numbness, tingling or weakness that isn't sudden also counts is your pick below.",
        (_CDC_STROKE, _AHA_STROKE, _NHS_BACK, _MEDLINE_URINE, _AAOS_CAUDA),
        ("Can fire for nothing: a migraine aura, or an arm that went numb from its position.",
         "Can miss: a deficit found only on examination. Back pain with symptoms in both legs has no box of its own."),
        (Clause("stroke", "a sudden nerve box ticked",
                "Sudden numbness or weakness, confusion, trouble speaking, seeing or walking, loss of balance or a severe headache can be signs of a "
                "stroke. Call 911 right away, even if the symptoms have gone.", _SUDDEN),
         Clause("spine", "new loss of bladder or bowel control, or numbness around the genitals or anus, ticked",
                "You ticked new loss of bladder or bowel control, or new numbness around the genitals or anus. This can be a surgical emergency of the "
                "nerves at the base of the spine: see a doctor immediately. Call 911 or go to an emergency room now if you also have back pain, "
                "symptoms in both legs, weakness, numbness, trouble speaking or walking, vision loss or confusion, or if you have lost control of both bladder and bowel.", ("bladder_bowel", "saddle_numb"),
                ours="It joins three sources. None of them sends loss of bladder or bowel control on its own to 911, and “911” stands in for the "
                     "British source's “999”."),
         Clause("numb_weak", "new weakness ticked together with new numbness or tingling, and none of the boxes above",
                "You ticked new weakness together with numbness or tingling. Call 911 or go to a hospital, even if it didn't come on suddenly.",
                ("numb_new",), also=("weak_new",), unless=(*_SUDDEN, "bladder_bowel", "saddle_numb"), only=("scope", ("softer",))),
         Clause("numb", "new numbness or tingling ticked, without weakness or any box above",
                "You ticked new numbness or tingling. " + _NERVE_911 + " The same goes for weakness along with it. Otherwise contact your clinician "
                "about it.", ("numb_new",), unless=(*_SUDDEN, "bladder_bowel", "saddle_numb", "weak_new"), only=("scope", ("softer",))),
         Clause("weak", "new weakness ticked, without numbness or any box above",
                "You ticked new weakness. " + _NERVE_911 + " The same goes for numbness or tingling along with it. Otherwise contact your clinician "
                "about it.", ("weak_new",), unless=(*_SUDDEN, "bladder_bowel", "saddle_numb", "numb_new"), only=("scope", ("softer",)),
                ours="The source speaks of weakness along with numbness. No opened source says how soon to act on weakness alone that isn't sudden.")),
        choices=(Choice("scope", "Should new numbness, tingling or weakness that isn't sudden also raise a banner?", (
            Option("urgent", "No: only the sudden signs, loss of bladder or bowel control, and numbness around the genitals or anus",
                   "The two banners above. Weakness along with numbness that came on slowly then raises nothing, though MedlinePlus sends it to a "
                   "hospital or 911.", (_CDC_STROKE, _NHS_BACK)),
            Option("softer", "Yes: a banner for these too", "The two banners above, and one more: a hospital or 911 for weakness along with numbness or "
                   "tingling, a clinician for either alone unless a warning sign comes with it.", (_MEDLINE_NUMB, _CDC_STROKE)),
        )),),
    ),
    Draft(
        "sr-hot-joint", "Hot, swollen joint (possible joint infection)",
        "A check-in with the box for a joint that is hot, or swollen and also warm or red. Whether a fever must be ticked too is your pick below.",
        (_MATHEWS, _NHS_JOINT, _NHS_JOINT_PAIN),
        ("Can fire for nothing: gout, an arthritis flare, bursitis, a recent injury or operation.",
         "Can miss: an infected hip or shoulder, which often shows little on the surface; a fever ticked only in another check-in."),
        (Clause("fever", "the joint box and the fever box ticked", "You ticked a hot joint and a fever. " + _JOINT % "soon_fever",
                ("joint_hot",), also=("fever",), ours=_US_ROOM),
         Clause("nofever", "the joint box ticked, and no fever box",
                "You ticked a hot joint. " + _JOINT % "soon_nofever" + " A joint infection can happen without a fever.",
                ("joint_hot",), unless=("fever",), only=("scope", ("any",)), ours=_US_ROOM)),
        choices=(
            Choice("scope", "Does it need a fever?", (
                Option("fever", "Yes: only a hot joint with a fever", "The wording of this project's own plan. The sources don't support requiring a "
                       "fever: many people with an infected joint have none.", (_MEDLINE_JOINT,)),
                Option("any", "No: with or without a fever", "The 2006 guideline's scope. You set how soon for each case below; the same answer twice "
                       "gives one urgency for both.", (_BSR, _NHS_JOINT)),
            )),
            Choice("soon_fever", "With a fever ticked, how soon?", _how_soon()),
            Choice("soon_nofever", "With no fever ticked, how soon?", _how_soon(),
                   only=("scope", ("any",))),
        ),
    ),
    Draft(
        "sr-signal-fq-tendon", "Fluoroquinolones and tendons",
        "A medicine in the log with a fluoroquinolone as an ingredient (" + ", ".join(_FQ) + ").",
        (_CIPRO, _LEVO),
        ("It can't tell a tablet from eye or ear drops, and it doesn't know about age, corticosteroids or the months after stopping.",),
        signal=SignalSpec(_FQ, ("2551", "82122", "139462", "7623", "1927663", "138099", "7517"),
                          "The label has a boxed warning for tendon inflammation and rupture. Its warnings section says it is most often the "
                          "Achilles, from hours or days after starting to several months after finishing, and that risk is higher over age 60, with "
                          "corticosteroids, and after a kidney, heart or lung transplant."),
    ),
    Draft(
        "sr-signal-statin-muscle", "Statins and muscle pain",
        "A medicine in the log with a statin as an ingredient. It also marks that medicine on the creatine kinase chart.",
        (_ATORVA_US, _LIPITOR),
        ("In the label's trials almost as many people had muscle pain on placebo (3.1%) as on the drug at any dose (3.5%). That average hides the "
         "doses: 3.6% at 10 mg, 5.9% at 20 mg, 8.4% at 40 mg and 2.7% at 80 mg.",
         "The labels read are atorvastatin's; the other statins are included because the research groups them.",
         "It doesn't know the dose, interacting medicines or age.",
         "Whether the lab code it marks is still active in LOINC wasn't confirmed."),
        signal=SignalSpec(("atorvastatin", "rosuvastatin", "simvastatin", "pravastatin", "lovastatin", "fluvastatin", "pitavastatin"),
                          ("83367", "301542", "36567", "42463", "6472", "41127", "861634"),
                          "Atorvastatin's label warns of muscle injury: report unexplained muscle pain, tenderness or weakness promptly, particularly "
                          "with malaise or fever.", ("2157-6",),
                          ours="Only atorvastatin labels were read; showing this for the other statins is the drafter's step."),
    ),
    Draft(
        "sr-signal-statin-tendon", "Statins and tendon trouble (disputed)",
        "A medicine in the log with a statin as an ingredient. This one is separate from the muscle signal: accept either, both or neither.",
        (_ATORVA_US, _ATORVA_UK, _MJA, _SWEDEN),
        ("The link is weak and disputed: the studies read disagree.",),
        signal=SignalSpec(("atorvastatin", "rosuvastatin", "simvastatin", "pravastatin", "lovastatin", "fluvastatin", "pitavastatin"),
                          ("83367", "301542", "36567", "42463", "6472", "41127", "861634"),
                          "Disputed. The US atorvastatin label lists tendon rupture among reports after marketing, with no known frequency. The UK one "
                          "lists tendon trouble, sometimes with a rupture, as rare. Studies disagree on whether statins cause it.",
                          ours="“Disputed” is the drafter's word. Only atorvastatin labels were read, not those of the other statins."),
    ),
    Draft(
        "sr-signal-biotin", "Biotin and lab tests",
        "A product in the log with biotin as an ingredient. It marks the product on the charts of TSH, T4, T3 and troponin.",
        (_FDA_BIOTIN, _ATA, _JES, _PLM),
        ("Whether the lab codes it marks are still active in LOINC wasn't confirmed.",
         "Whether one result was affected can't be known without the lab's method; many newer tests resist biotin.",
         "It doesn't know when the last dose was. A multivitamin only counts when biotin is entered as one of its ingredients.",
         "Some less common codes for free T4 and troponin aren't on its list, so those charts aren't marked.",
         "Ferritin, vitamin D, B12, folate, insulin and PTH are left out: no opened source covers them."),
        signal=SignalSpec(("biotin",), ("1588",),
                          "Biotin supplements can make some lab tests read falsely high or low, depending on the lab's method. On affected methods "
                          "TSH reads low and T4 and T3 read high; troponin can read falsely low. Tell the lab and your clinician that you take "
                          "biotin.{pause}",
                          ("3016-3", "11580-8", "11579-0", "3024-7", "3026-2", "3053-6", "3051-0", "6598-7", "67151-1", "10839-9", "89579-7"), dose="dose",
                          ours="“Tell the lab and your clinician” is the drafter's wording; no page that was read says it."),
        choices=(
            Choice("dose", "Which dose counts?", (
                Option("any", "Any dose", "A 30 mcg multivitamin counts the same as a high-dose tablet.", (_FDA_BIOTIN,)),
                Option("above", "Only above a daily dose you set",
                       "The FDA links the size of the dose to the blood level but sets no cut-off, so the number is yours. A dose the log doesn't "
                       "give, or a product with several ingredients, still counts.", (_FDA_BIOTIN_2020,),
                       number=Number("Micrograms a day (1 mg is 1,000)", "mcg", 1_000_000)),
            )),
            Choice("pause", "Should it mention pausing biotin before thyroid tests?", (
                Option("no", "No", "This project's plan rules out advice to stop or start.", (_FDA_BIOTIN,)),
                Option("yes", "Yes, as the thyroid association's advice", "This is advice to stop for a while, so picking it makes an exception to "
                       "the plan. In one case report TSH still read falsely low two weeks after stopping, so 2 days may not be enough.", (_ATA, _JES),
                       " The American Thyroid Association's public summary says to stop biotin at least 2 days before thyroid tests."),
            )),
        ),
    ),
    Draft(
        "sr-flare", "Flare check on the severity scores",
        "The newest day with a severity score, for each issue on its own. Two checks are shown side by side and never joined into one answer: is the "
        "score unusual for this person, and is the rise as large as a published worsening figure. Check-ins made before you accept count too.",
        (_NIST_CHART, _GOSSEC, _CHILDS, _MOLTO),
        ("It reads the severity score alone, and speaks only about scores. It doesn't say why a score rose or what to do.",
         "The published rises are from pain, fatigue or stiffness ratings in other illnesses. No good figure was found for numbness, breathlessness "
         "or tendon pain on a 0 to 10 scale. Other studies of worsening gave averages from 0.3 to 1.9 points.",
         "Some definitions of a flare aren't a rise in a score, so they aren't offered: a gout rule counts signs such as a swollen or warm joint and "
         "pain above 3 at rest, and one for low back pain rests on the person's own word.",
         "One later study group set worsening on a combined score. A search summary, not confirmed in the paper, says all its members opposed a "
         "cut-off on pain alone.",
         "Can miss: a rise when the earlier check-ins were already made in a bad spell, since the usual level is then too high. Nothing in the scores "
         "shows this.",
         "Can mark for nothing: the control chart assumes that each score is independent of the last. Scores made day after day may not be, which can make the limit too tight; that was seen only in a search summary, not in an opened source. Nothing was found on uneven gaps "
         "between check-ins, so the gaps are ignored.",
         "Can keep marking: when the scores settle at a new, higher level for good, the first check goes on calling them unusual, because days above "
         "the limit stay out of the baseline.",
         "No source that was read says when a flare is over, so the page only says when a check was last met.",
         "The change in a score is compared with the person's usual score. The studies compared two visits, weeks apart."),
        choices=(
            Choice("method", "First check: how is the usual range worked out?", (
                Option("chart", "A control chart: the average, plus 3 times the usual step from one check-in to the next",
                       "It widens when the scores jump about. A single odd day in the baseline moves it a little.", (_NIST_CHART,),
                       recommended="its limit is published, and guides say how few points it can start with.",
                       sets=(("method", flare.CHART), ("cut", 3))),
                Option("median", "The middle score, plus 3.5 times the usual distance from it",
                       "A few odd days in the baseline hardly move it, but on whole numbers it jumps between very tight and very wide. No source "
                       "gives a least number of points for it.", (_NIST_MAD,), sets=(("method", flare.MEDIAN), ("cut", 3.5))),
            )),
            Choice("minimum", "Both checks: how many earlier days with a score does it need?", (
                Option("five", "5", "Rough limits. Until then the page says there aren't enough check-ins yet.", (_NHSR, _COSKUN),
                       recommended="check-ins are few and far between, and the page always says how many days it used.", sets=(("minimum", 5),)),
                Option("twelve", "12", "The point at which one health service tool fixes its limits. Steadier, and silent for longer.", (_NHSR,),
                       sets=(("minimum", 12),)),
                Option("twenty", "20", "The low end of the strictest guide. It may never be reached for an issue with few check-ins.", (_NHSR,),
                       sets=(("minimum", 20),)),
            )),
            Choice("reach", "Both checks: how far back do the earlier check-ins count?", (
                Option("all", "All earlier check-ins of the issue", "No source gives a time span, so this is a technical choice, not a published "
                       "figure. Scores from years ago count as much as last month's.", (_NIST_CHART,),
                       recommended="it needs no number that nobody has published.", sets=(("reach_days", None),)),
                Option("days", "Only those of the last days, a number you set", "No source gives a number of days, so it is yours. Too few check-ins in "
                       "that time, and the page says there aren't enough.", (_NIST_CHART,), number=Number("Days back", "days", 3650),
                       ours="The number of days is yours; no source gives one.",
                       sets=(("reach_days", NUMBER),)),
            )),
            Choice("size", "Second check: how large a rise is important?", (
                Option("combined", "2 points if the score is now 4 or more, else 3 points",
                       "Made to tell a flare from a pain score, but by doctors reading written cases, and called preliminary.", (_GOSSEC,),
                       recommended="it is the only rule found that calls a flare from a rise in a pain score alone, and a rise from 1 to 3 doesn't set it off.",
                       sets=(("points", 2), ("now", 4), ("else_points", 3))),
                Option("two", "2 points", "As large as the error of a single pain score. It also marks a rise from 0 to 2.", (_DOUGADOS, _CHILDS),
                       sets=(("points", 2),)),
                Option("one", "1 point", "It fitted patients' own “worse” in cancer care, but a repeated score can move more than that with no real "
                       "change.", (_HUI, _WILLIAMS), sets=(("points", 1),)),
                Option("percent", "30%, and at least a number of points you set",
                       "A percentage alone breaks down near zero: 1 to 2 is 100%. No source gives the least number of points, so it is yours. Most of "
                       "the research on percentages is about relief, not worsening.", (_DOUGADOS,), number=Number("At least", "points", 9),
                       ours="The least number of points is yours; no source gives one. At low scores it decides the answer, not the 30%.",
                       sets=(("percent", 30), ("points", NUMBER))),
            )),
        ),
        flare=FlareSpec(
            "Compares the day's score with a limit worked out from this issue's own earlier scores. A score above the limit is unusual for this person.",
            "Compares the rise from the person's usual score with a published worsening figure. A rise that large is an important change in the score.",
            "The least rise of 2 points is borrowed from the error of a single pain score (Childs). Using the highest score of a day, leaving earlier "
            "days above the limit out of the baseline, ignoring the gaps between days, and looking only at rises are choices too.",
            "The usual score is the middle score of the same baseline as the first check. The studies compared two visits instead.",
            2, (_CHILDS,), (_MOLTO,), ("size",),
        ),
    ),
)
