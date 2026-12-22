"""Drafted safety rules: red flags, and drug and lab signals, for the owner to accept on `/safety` (owner, 21 Dec 2026).

**Every draft is medical and inactive.** An agent wrote them in Dec 2026 from the published pages each one cites; the
owner accepts, declines or withdraws each for one person (`safety_rules`). Accepting copies the whole rule into an
event, so an edit here never changes one in force: the page says the draft changed (`draft_hash`).

**Where the sources leave a choice, the draft doesn't make it.** A `Choice` puts the options side by side, each with its
own source, and accepting needs one picked. No option is marked as the usual or suggested one. A choice that can't be
offered this way is in `docs/follow-ups.md`, and its rule isn't here.

**Nothing here is a quotation.** The pages were read through a tool that summarises, so every text is a paraphrase
(`READ_NOTE`); a source with a gap of its own says so in `mark`.

A `Clause` is one trigger: the boxes of `safety_rules.SIGNS`, sometimes with a medicine in the log, and the message it
shows. `resolve` turns a draft and the owner's picks into the rule to store.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from diagnoser import normalize, safety_rules
from diagnoser.errors import UserError
from diagnoser.safety_rules import FLAG, SIGNAL

READ_NOTE = ("The sources were read in December 2026 through a tool that summarises web pages. The messages are the drafter's own "
             "wording, not quotations; open a source to check it before you accept.")
_URL = re.compile(r"https?://\S+")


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
    unit: str  # "weeks" | "months" | "mcg"
    most: int


@dataclass(frozen=True)
class Option:
    option_id: str
    label: str
    note: str = ""  # what stands behind it, or against it
    sources: tuple[Source, ...] = ()
    text: str = ""  # what it puts in a message, where the message has `{<choice id>}`
    number: Number | None = None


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


@dataclass(frozen=True)
class SignalSpec:
    ingredients: tuple[str, ...]
    rxcuis: tuple[str, ...]
    effect: str
    loincs: tuple[str, ...] = ()
    dose: str = ""  # the choice that sets a dose limit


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

    @property
    def kind(self) -> str:
        return SIGNAL if self.signal else FLAG

    def __post_init__(self) -> None:
        if bool(self.clauses) == bool(self.signal):
            raise ValueError("a draft is a red flag with triggers or a signal, not both")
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


def draft_hash(draft: Draft) -> str:
    """A short hash of every field of the draft."""
    body = json.dumps(dataclasses.asdict(draft), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def _applies(only: tuple[str, tuple[str, ...]] | None, picks: Mapping[str, str]) -> bool:
    return only is None or picks.get(only[0]) in only[1]


def _filled(text: str, picks: Mapping[str, Option]) -> str:
    return re.sub(r"\{(\w+)\}", lambda m: picks[m.group(1)].text, text)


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
        "picked": [o.label + (f": {used[k]} {o.number.unit}" if o.number else "") for k, o in chosen.items()],
        "numbers": used, "earlier": earlier,
        "clauses": [{
            "clause_id": c.clause_id, "on": c.on, "signs": list(c.signs), "also": list(c.also), "unless": list(c.unless),
            "drugs": list(c.drugs), "window": window(c), "message": _filled(c.message, chosen),
        } for c in draft.clauses if _applies(c.only, ids)],
        "signal": None if s is None else {
            "ingredients": list(s.ingredients), "rxcuis": list(s.rxcuis), "loincs": list(s.loincs),
            "effect": _filled(s.effect, chosen), "above_mcg": used.get(s.dose) if s.dose else None,
        },
        "sources": [{"body": x.body, "document": x.document, "year": x.year, "url": x.url} for x in sources],
    }


def shown_messages(draft: Draft, choice: Choice | None = None, option: Option | None = None) -> list[dict]:
    """The messages the page shows, each `{"when", "message"}`, word for word. Without a choice: those no pick changes.
    With one of its options: those the option adds or words; a part another choice words lists its texts in brackets."""
    parts = [(c.when, c.message, c.only) for c in draft.clauses]
    if draft.signal:
        parts.append(("", draft.signal.effect, None))
    by_id = {c.choice_id: c for c in draft.choices}
    out = []
    for when, text, only in parts:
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

        out.append({"when": when, "message": re.sub(r"\{(\w+)\}", fill, text)})
    return out


# ---- the sources ----------------------------------------------------------------------------------------------------

_NO_DATE = "The page shows no date; the year is when it was read."

_AAOS = Source("AAOS OrthoInfo", "Achilles Tendon Rupture (Tear)", 2026,
               "https://www.orthoinfo.org/en/diseases--conditions/achilles-tendon-rupture-tear",
               "A popping noise, severe heel pain, swelling and being unable to rise on the toes; repair does better soon after the injury.",
               _NO_DATE + " It gives no explicit urgency.")
_MEDLINE_ACHILLES = Source("MedlinePlus", "Achilles tendon rupture - aftercare", 2026,
                           "https://medlineplus.gov/ency/patientinstructions/000546.htm",
                           "A snap, crack or pop, sharp pain, trouble standing on the toes, bruising.")
_HARVARD = Source("Harvard Health", "Ruptured Achilles Tendon", 2026,
                  "https://www.harvardhealth.org/diseases-and-conditions/ruptured-achilles-tendon",
                  "A suspected rupture needs medical help immediately.", _NO_DATE)
_NHS_TENDON = Source("NHS", "Tendonitis", 2023, "https://www.nhs.uk/conditions/tendonitis/",
                     "A possible rupture goes to NHS 111, the UK's urgent advice line: a weaker action than Harvard Health's.")
_CDC_CLOT = Source("CDC", "About Venous Thromboembolism (Blood Clots)", 2025, "https://www.cdc.gov/blood-clots/about/index.html",
                   "Swelling, pain, warmth and redness: see a doctor as soon as possible. Signs of a clot in the lung, such as "
                   "breathlessness or chest pain: immediate help.")
_CIPRO = Source("US label (DailyMed)", "Ciprofloxacin tablets, Rising", 2025,
                "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=2fff7a38-2c4e-d343-e063-6294a90aca3c",
                "A boxed warning for tendon inflammation and rupture, the Achilles most often, from hours or days after starting to several "
                "months after finishing. Risk is higher over 60, with corticosteroids and after some transplants; an earlier tendon "
                "disorder is another factor. The Medication Guide says to stop and get medical help right away at the first sign.")
_LEVO = Source("US label (DailyMed)", "Levofloxacin tablets, NuCare", 2019,
               "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=05d179f5-b200-8597-e063-6394a90a10cc",
               "The same warning and timing as ciprofloxacin's.")
_NHS_CIPRO = Source("NHS", "Ciprofloxacin", 2026, "https://www.nhs.uk/medicines/ciprofloxacin/",
                    "Tendon damage can start within the first 48 hours; serious side effects go to NHS 111.")
_AHA_CHEST = Source("American Heart Association", "Warning Signs of a Heart Attack", 2024,
                    "https://www.heart.org/en/health-topics/heart-attack/warning-signs-of-a-heart-attack",
                    "Discomfort in the center of the chest that lasts more than a few minutes or comes back; the arm, back, neck, jaw or "
                    "stomach; breathlessness, cold sweat, nausea. Call 911.")
_MEDLINE_CHEST = Source("MedlinePlus", "Chest pain", 2026, "https://medlineplus.gov/ency/article/003079.htm",
                        "911 for sudden crushing or squeezing pain, pain that spreads, or pain with nausea, sweating, a racing heart or "
                        "breathlessness, and for angina that changes or comes at rest; otherwise a provider for some lasting pain.")
_NHS_CHEST = Source("NHS", "Chest pain", 2023, "https://www.nhs.uk/symptoms/chest-pain/",
                    "Emergency services for sudden pain that doesn't go away, spreads, or comes with sweating, sickness or breathlessness; "
                    "a GP if it comes and goes.")
_CDC_STROKE = Source("CDC", "Signs and Symptoms of Stroke", 2026, "https://www.cdc.gov/stroke/signs-symptoms/index.html",
                     "Sudden numbness or weakness of the face, an arm or a leg, confusion or trouble speaking, trouble seeing, trouble "
                     "walking or with balance, or a severe headache. Call 911 right away.")
_AHA_STROKE = Source("American Heart Association", "Heart Attack, Stroke and Cardiac Arrest Symptoms", 2026,
                     "https://www.heart.org/en/about-us/heart-attack-and-stroke-symptoms",
                     "Call 911 even if the symptoms go away.")
_MEDLINE_NUMB = Source("MedlinePlus", "Numbness and tingling", 2025, "https://medlineplus.gov/ency/article/003206.htm",
                       "911 or an emergency room for numbness with weakness, after a head, neck or back injury, with loss of bladder or bowel "
                       "control, confusion, slurred speech, a vision change or trouble walking; a provider for unexplained numbness.")
_BSR = Source("BSR, BHPR, BOA, RCGP and BSAC", "Guideline for management of the hot swollen joint in adults (Rheumatology 45:1039)", 2006,
              "https://academic.oup.com/rheumatology/article/45/8/1039/1785061",
              "A hot, swollen, tender joint that is new and moves less is treated as an infection until shown otherwise, even without fever; "
              "refer to hospital.",
              "From 2006. A replacement was expected in the first half of 2026; none was found.")
_MATHEWS = Source("Mathews et al.", "Systematic review of septic arthritis in adults", 2007, "https://pmc.ncbi.nlm.nih.gov/articles/PMC1856038",
                  "Fever is an unreliable sign.", "Its authors call the evidence base weak.")
_NHS_JOINT = Source("NHS", "Septic arthritis", 2026, "https://www.nhs.uk/conditions/septic-arthritis/",
                    "An urgent GP appointment or NHS 111 for sudden severe pain in one joint, swelling, a color change, or joint pain while "
                    "unwell; not everyone has a fever.")
_MEDLINE_JOINT = Source("MedlinePlus", "Septic arthritis", 2025, "https://medlineplus.gov/ency/article/000430.htm",
                        "Fever, swelling and intense joint pain; contact your provider.")
_PATIENT = Source("Patient.info (professional)", "Hot Swollen Joints", 2023, "https://patient.info/doctor/hot-swollen-joints",
                  "Fever and other general symptoms in fewer than half; immediate hospital referral if infection can't be ruled out.")
_ATORVA_US = Source("US label (DailyMed)", "Atorvastatin tablets", 2024,
                    "https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=b8fa04f5-0d56-49ca-bb01-f0dd3b472164",
                    "A warning for muscle injury. In trials muscle pain was reported by 3.5% on the drug and 3.1% on placebo. Tendon rupture "
                    "is only in the list of reports after marketing.")
_LIPITOR = Source("FDA", "Lipitor label", 2024, "https://www.accessdata.fda.gov/drugsatfda_docs/label/2024/020702s081lbl.pdf",
                  "The same muscle warning and the same entry for tendon rupture.", "Checked by text search only.")
_ATORVA_UK = Source("UK SmPC (emc)", "Atorvastatin", 2026, "https://www.medicines.org.uk/emc/product/15739/smpc",
                    "Tendon trouble, sometimes with a rupture, is listed as rare (1 in 10,000 to 1 in 1,000).")
_MJA = Source("Medical Journal of Australia", "Statins and tendinopathy: a systematic review", 2016,
              "https://www.mja.com.au/journal/2016/204/3/statins-and-tendinopathy-systematic-review",
              "No overall link with rupture in four studies.")
_SWEDEN = Source("Scientific Reports", "Swedish cohort of statin users and tendon disorders", 2019,
                 "https://pmc.ncbi.nlm.nih.gov/articles/PMC6884518",
                 "More trigger finger in current users, and more shoulder tendon trouble in men; no significant difference for the Achilles.",
                 "The title here describes the study; it isn't the paper's own.")
_FDA_BIOTIN = Source("FDA", "Biotin Interference with Troponin Lab Tests", 2022,
                     "https://www.fda.gov/medical-devices/in-vitro-diagnostics/biotin-interference-troponin-lab-tests-assays-subject-biotin-interference",
                     "Biotin can interfere with certain lab tests; the page lists the troponin devices it affects.")
_FDA_BIOTIN_2020 = Source("FDA", "Guidance on testing for biotin interference", 2020,
                          "https://collections.nlm.nih.gov/txt/nlm:nlmuid-9918231297106676-pdf",
                          "Which way a result moves depends on the test's design. 30 mcg a day gives a blood level under 1 ng/mL; doses up to "
                          "300 mg a day give more than 1,000 ng/mL.")
_ATA = Source("American Thyroid Association", "Clinical Thyroidology for the Public, vol. 11 issue 12", 2018,
              "https://www.thyroid.org/patient-thyroid-information/ct-for-patients/december-2018/vol-11-issue-12-p-3-4/",
              "On affected tests TSH reads falsely low and T4 and T3 falsely high; stop biotin at least 2 days before thyroid tests.")
_JES = Source("Journal of the Endocrine Society", "Case report on biotin and thyroid tests", 2018, "https://pmc.ncbi.nlm.nih.gov/articles/PMC6007242",
              "The effect varies by manufacturer; on TSH it lasted about two weeks at 5 mg a day.", "One case.")
_PLM = Source("Practical Laboratory Medicine", "Laboratory study of biotin interference", 2025, "https://pmc.ncbi.nlm.nih.gov/articles/PMC12099460",
              "Newer reagents from one maker tolerate far higher levels, and another maker's platform wasn't affected.",
              "The title here describes the study; it isn't the paper's own.")

# ---- shared parts -----------------------------------------------------------------------------------------------------

_FQ = ("ciprofloxacin", "levofloxacin", "moxifloxacin", "ofloxacin", "delafloxacin", "gemifloxacin", "norfloxacin")
_FQ_BRANDS = ("Cipro", "Levaquin", "Avelox", "Baxdela")
_CHEST_FEATURES = ("chest_crushing", "chest_spread", "chest_with", "chest_sudden")
_SUDDEN = ("sudden_numb", "sudden_speech", "sudden_vision", "sudden_balance", "sudden_headache")
_BROAD_CHEST = ("You ticked chest pain. Call 911 now if it is happening now and is new, lasts more than a few minutes or comes back, spreads to "
                "the arm, back, neck or jaw, or comes with breathlessness, sweating, nausea or lightheadedness. Otherwise contact a clinician "
                "about it.")
_JOINT = ("This can mean an infection in the joint, which needs urgent treatment. Get medical care ")
_SOON = "The sources say urgent GP, contact a provider, or immediate hospital referral; none fixes one word for everyone."


def _today_or_now(note: str, now: tuple[Source, ...] = (), today: tuple[Source, ...] = ()) -> tuple[Option, ...]:
    return (Option("today", "“today”", note, today, "today"), Option("now", "“right away”", note, now, "right away"))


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
                ("achilles_pop", "achilles_push")),),
        choices=(Choice("soon", "How soon should it say to get help?", (
            Option("today", "The same day", "The wording of this project's own plan. No source that was opened says “same day”; the NHS page "
                   "sends a possible rupture to its urgent advice line.", (_NHS_TENDON,), "today"),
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
                Option("prescriber", "Contact the prescriber today",
                       "The wording of this project's own plan. It is softer than the label, which says to get medical help right away.", (_CIPRO,),
                       "Contact the prescriber today."),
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
                "You logged the start of a fluoroquinolone antibiotic, and this open issue has a check-in with tendon trouble ticked. An earlier "
                "tendon problem is a risk factor on this drug's label. Ask your prescriber about it today.",
                ("tendon_new", "achilles_pop", "achilles_push"), on="regimen", drugs=(*_FQ, *_FQ_BRANDS)),),
    ),
    Draft(
        "sr-chest-pain", "Chest pain",
        "A check-in with a chest pain box ticked. Which boxes count is your pick below.",
        (_AHA_CHEST, _MEDLINE_CHEST, _NHS_CHEST),
        ("Can fire for nothing: a sore chest wall after exercise, or reflux.",
         "Can miss: a heart attack without chest pain, such as jaw pain or breathlessness alone.",
         "A check-in may be read hours after it is written: this is no emergency alarm."),
        (Clause("any", "any chest box ticked", _BROAD_CHEST, ("chest_pain", *_CHEST_FEATURES), only=("scope", ("any",))),
         Clause("features", "a chest box with a warning feature ticked",
                "What you ticked matches warning signs of a heart attack. Call 911 now if you have these symptoms.",
                _CHEST_FEATURES, only=("scope", ("features", "both"))),
         Clause("plain", "chest pain ticked, and no box with a warning feature", _BROAD_CHEST, ("chest_pain",), unless=_CHEST_FEATURES,
                only=("scope", ("both",)))),
        choices=(Choice("scope", "Which chest pain should raise a banner?", (
            Option("any", "Any chest pain", "One banner for all of it. It lists the features that need 911 now.", (_AHA_CHEST, _MEDLINE_CHEST)),
            Option("features", "Only chest pain with a warning feature",
                   "Crushing or squeezing, spreading, sudden or at rest, or with breathlessness, sweating, nausea or dizziness. Chest pain ticked "
                   "alone raises nothing.", (_MEDLINE_CHEST, _NHS_CHEST)),
            Option("both", "Both, with two banners", "The heart attack banner when a feature is ticked, the wider one when none is.",
                   (_MEDLINE_CHEST, _NHS_CHEST)),
        )),),
    ),
    Draft(
        "sr-neuro", "New numbness, weakness or other nerve signs",
        "A check-in with one of the sudden nerve boxes ticked, or the box for new loss of bladder or bowel control. Whether new numbness that isn't "
        "sudden also counts is your pick below.",
        (_CDC_STROKE, _AHA_STROKE, _MEDLINE_NUMB),
        ("Can fire for nothing: a migraine aura, or an arm that went numb from its position.",
         "Can miss: a deficit found only on examination; numbness in the groin or saddle area alone, which has no box because no opened source "
         "covers it."),
        (Clause("stroke", "a sudden nerve box ticked",
                "Sudden numbness or weakness, confusion, trouble speaking, seeing or walking, loss of balance or a severe headache can be signs of a "
                "stroke. Call 911 right away, even if the symptoms have gone.", _SUDDEN),
         Clause("spine", "new loss of bladder or bowel control ticked",
                "You ticked new loss of bladder or bowel control. With numbness, tingling or weakness, or after a back injury, it needs emergency "
                "care: call 911 or go to an emergency room now.", ("bladder_bowel",)),
         Clause("new", "new numbness, tingling or weakness ticked, and none of the boxes above",
                "You ticked new numbness, tingling or weakness. Contact your clinician about it. Call 911 if it came on suddenly, is on one side, or "
                "comes with trouble speaking, seeing or walking, or loss of bladder or bowel control.",
                ("numb_new",), unless=(*_SUDDEN, "bladder_bowel"), only=("scope", ("softer",)))),
        choices=(Choice("scope", "Should new numbness that isn't sudden also raise a banner?", (
            Option("urgent", "No: only the sudden signs and loss of bladder or bowel control", "The two banners above, both to 911.",
                   (_CDC_STROKE, _MEDLINE_NUMB)),
            Option("softer", "Yes: a softer banner for any new numbness, tingling or weakness", "The two banners above, and a third.",
                   (_MEDLINE_NUMB,)),
        )),),
    ),
    Draft(
        "sr-hot-joint", "Hot, swollen joint (possible joint infection)",
        "A check-in with the box for a joint that is hot, or swollen and also warm or red. Whether a fever must be ticked too is your pick below.",
        (_BSR, _MATHEWS, _NHS_JOINT, _MEDLINE_JOINT, _PATIENT),
        ("Can fire for nothing: gout, an arthritis flare, bursitis, a recent injury or operation.",
         "Can miss: an infected hip or shoulder, which often shows little on the surface; a fever ticked only in another check-in."),
        (Clause("fever", "the joint box and the fever box ticked", "You ticked a hot joint and a fever. " + _JOINT + "{soon_fever}.",
                ("joint_hot",), also=("fever",)),
         Clause("nofever", "the joint box ticked, and no fever box",
                "You ticked a hot joint. " + _JOINT + "{soon_nofever}. A joint infection can happen without a fever.",
                ("joint_hot",), unless=("fever",), only=("scope", ("any",)))),
        choices=(
            Choice("scope", "Does it need a fever?", (
                Option("fever", "Yes: only a hot joint with a fever", "The wording of this project's own plan. The sources don't support requiring a "
                       "fever: many people with an infected joint have none.", (_MEDLINE_JOINT,)),
                Option("any", "No: with or without a fever", "The 2006 guideline's scope. You set how soon for each case below; the same answer twice "
                       "gives one urgency for both.", (_BSR, _NHS_JOINT, _PATIENT)),
            )),
            Choice("soon_fever", "With a fever ticked, how soon?", _today_or_now(_SOON, (_BSR, _PATIENT), (_NHS_JOINT, _MEDLINE_JOINT))),
            Choice("soon_nofever", "With no fever ticked, how soon?", _today_or_now(_SOON, (_BSR, _PATIENT), (_NHS_JOINT,)),
                   only=("scope", ("any",))),
        ),
    ),
    Draft(
        "sr-signal-fq-tendon", "Fluoroquinolones and tendons",
        "A medicine in the log with a fluoroquinolone as an ingredient (" + ", ".join(_FQ) + ").",
        (_CIPRO, _LEVO),
        ("It can't tell a tablet from eye or ear drops, and it doesn't know about age, corticosteroids or the months after stopping.",),
        signal=SignalSpec(_FQ, ("2551", "82122", "139462", "7623", "1927663", "138099", "7517"),
                          "Label boxed warning: tendon inflammation and rupture, most often the Achilles, from hours after starting to several months "
                          "after finishing. Risk is higher over age 60, with corticosteroids, and after some organ transplants."),
    ),
    Draft(
        "sr-signal-statin-muscle", "Statins and muscle pain",
        "A medicine in the log with a statin as an ingredient. It also marks that medicine on the creatine kinase chart.",
        (_ATORVA_US, _LIPITOR),
        ("In the label's trials almost as many people had muscle pain on placebo (3.1%) as on the drug (3.5%).",
         "The labels read are atorvastatin's; the other statins are included because the research groups them.",
         "It doesn't know the dose, interacting medicines or age."),
        signal=SignalSpec(("atorvastatin", "rosuvastatin", "simvastatin", "pravastatin", "lovastatin", "fluvastatin", "pitavastatin"),
                          ("83367", "301542", "36567", "42463", "6472", "41127", "861634"),
                          "The label warns of muscle injury: report unexplained muscle pain, tenderness or weakness promptly, particularly with "
                          "malaise or fever.", ("2157-6",)),
    ),
    Draft(
        "sr-signal-statin-tendon", "Statins and tendon trouble (disputed)",
        "A medicine in the log with a statin as an ingredient. This one is separate from the muscle signal: accept either, both or neither.",
        (_ATORVA_US, _ATORVA_UK, _MJA, _SWEDEN),
        ("The link is weak and disputed: the studies read disagree.",),
        signal=SignalSpec(("atorvastatin", "rosuvastatin", "simvastatin", "pravastatin", "lovastatin", "fluvastatin", "pitavastatin"),
                          ("83367", "301542", "36567", "42463", "6472", "41127", "861634"),
                          "Disputed: tendon problems are listed as rare reports, and studies disagree on whether statins cause them."),
    ),
    Draft(
        "sr-signal-biotin", "Biotin and lab tests",
        "A product in the log with biotin as an ingredient. It marks the product on the charts of TSH, T4, T3 and troponin.",
        (_FDA_BIOTIN, _ATA, _JES, _PLM),
        ("Whether one result was affected can't be known without the lab's method; many newer tests resist biotin.",
         "It doesn't know when the last dose was. A multivitamin only counts when biotin is entered as one of its ingredients.",
         "Ferritin, vitamin D, B12, folate, insulin and PTH are left out: no opened source covers them."),
        signal=SignalSpec(("biotin",), ("1588",),
                          "Biotin supplements can make some lab tests read falsely high or low, depending on the lab's method. On affected methods "
                          "TSH reads low and T4 and T3 read high; troponin can read falsely low. Tell the lab and your clinician that you take "
                          "biotin.{pause}",
                          ("3016-3", "3024-7", "3026-2", "3053-6", "3051-0", "6598-7", "67151-1", "10839-9", "89579-7"), dose="dose"),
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
                       "the plan.", (_ATA,),
                       " The American Thyroid Association's public summary says to stop biotin at least 2 days before thyroid tests."),
            )),
        ),
    ),
)
