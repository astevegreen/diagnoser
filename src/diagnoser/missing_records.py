"""Reports the records mention but don't hold (owner, 21 Dec 2026): "Mentioned, not found here" on the Trends page.

Three kinds of gap, each with the line that mentions it, its document and date:

- `referral`: a referral to a specialty (`SPECIALTIES`) with no later visit note from it;
- `study`: an imaging study, another test or a dated lab test that a line refers to as done, with no such report;
- `follow_up`: an open follow-up past its due date that the scanner (`followups.suggest`) finds no answer to.

**Plain matching, no AI call**, and precision first: a line counts only when it speaks of the thing as done (a
comparison, a result, "prior", or a date), and a negated, conditional, planned or family mention never lists. So the
list misses some gaps, and an empty one never says the records are complete. The words are "mentioned, not found
here": nothing here says that care was missed.

It reads the text the cache holds: follow-ups, imaging impressions, and notes, a document kept as a local note
among them. Such a note has only its text, so a report inside one is recognised by its first lines alone.

**The owner's marks** (`MARKED` events: have it, asked for it, not needed, or `open` to undo one) are written by the
page only and read from the event files, so one shows at once and a rebuild changes nothing. A follow-up is named by
its row key, which follows a correction (`rowkey.py`). A mention is named by what it asks for (`subject`), never by its
place in the text, because note rows have no row key: a new revision keeps the mark while the line still names the
same thing. Changing the names in `STUDIES`, `SPECIALTIES` or `REGIONS` therefore loses marks. Older code ignores the
kind: `rebuild` loads it as any other event and nothing else reads it.

**A request** (`draft`) holds a name, a birth date and a facility. It is made for one page view and returned, never
stored or logged. No command shows a request or writes a mark.
"""

from __future__ import annotations

import calendar
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date, timedelta
from functools import cached_property, lru_cache
from pathlib import Path

from diagnoser import body_scans, events, followups, panels, rowkey, semen, test_numbers
from diagnoser.date_order import DAY_FIRST
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID

MARKED = "missing_record_marked"
HAVE, ASKED, NOT_NEEDED, OPEN = "have", "asked", "not_needed", "open"
STATUSES = (HAVE, ASKED, NOT_NEEDED, OPEN)
REFERRAL, STUDY, FOLLOW_UP = "referral", "study", "follow_up"
GAPS = (REFERRAL, STUDY, FOLLOW_UP)
MAX_LINE = 300
BLANK = "____________"
NOTE_VERSION = ("text-note-", "page-note-")

# ---- vocabulary ---------------------------------------------------------------------------------------------------

_GUT = r"(?:gut|stool|fa?ecal|intestinal|gastrointestinal|gi)"
_MICROBIOME = (  # a test is named, or the stool it was done on: "the gut microbiome" alone is only talked about
    rf"(?i:(?:{_GUT}[ -]|(?<!vaginal )(?<!oral )(?<!skin )(?<!scalp )(?<!nasal )(?<!urinary )(?<!salivary )(?<!saliva )(?<!seminal ))"
    r"micro(?:biome|biota) (?:dna )?(?:tests?|testing|analys[ei]s|reports?|sequencing|profil(?:es?|ing)|panels?|screens?|screening)"
    r"|(?:stool|fa?ecal)[ -]microbiome(?! (?:transplant\w*|transfer|therap\w+)))"
)
# key -> (label, pattern). The two-letter codes count only in capitals, as in `followups.CAPITALS_ONLY`.
STUDIES: dict[str, tuple[str, str]] = {
    "pet": ("PET scan", r"PET(?:[ /-]?CT)?\b|(?i:pet[ /-]ct|pet scans?)"),
    "mri": ("MRI", r"(?i:mris?|magnetic resonance(?: imaging| angiogra\w+)?)|MR[AI]?(?! ?[A-Z][a-z])"),
    "ct": ("CT", r"CTA?s?(?:[ -](?:angiogra\w+|scans?))?(?! ?\d{5})|(?i:ct scans?|cat scans?|computed tomography)"),
    "xray": ("X-ray", r"(?i:x[ -]?rays?|radiographs?)|XRs?"),
    "ultrasound": ("ultrasound", r"(?i:ultrasounds?|sonograms?|sonography)(?![ -](?:guided|guidance|therapy|gel))|US(?![ -]guided)"),
    "mammogram": ("mammogram", r"(?i:mammograms?|mammography)"),
    "dexa": ("bone density scan", r"(?i:dexa|dxa|bone density(?: scans?| tests?)?|densitometry)"),
    "bone_scan": ("bone scan", r"(?i:bone scans?|bone scintigraphy)"),
    "echo": ("echocardiogram", r"(?i:echocardiogra(?:ms?|phy))|TTE|TEE"),
    "angiogram": ("angiogram", r"(?i:angiogra(?:ms?|phy))"),
    "ecg": ("ECG", r"(?i:e[ck]gs?|electrocardiograms?)"),
    "holter": ("heart monitor", r"(?i:holter(?: monitor)?|event monitor)"),
    "stress_test": ("stress test", r"(?i:(?:cardiac |exercise |nuclear )?stress tests?|treadmill test)"),
    "eeg": ("EEG", r"(?i:eegs?|electroencephalogra(?:ms?|phy))"),
    "emg": ("EMG or nerve conduction study", r"(?i:emgs?|electromyogra(?:ms?|phy)|nerve conduction stud(?:y|ies))"),
    "sleep_study": ("sleep study", r"(?i:sleep stud(?:y|ies)|polysomnogra(?:ms?|phy))"),
    "lung_function": ("lung function test", r"(?i:spirometry|(?:pulmonary|lung) function tests?)"),
    # The less common tests. A bare "breath test" isn't listed (it may be the urea one, a lab result), nor "ENG" (a nerve test's name as well),
    # nor a "head impulse test", which is done by hand at a visit.
    "skin_prick": ("allergy skin test", r"(?i:(?:skin[ -])?prick test(?:s|ing)?|skin[ -]prick(?:s|ing)?|allergy skin test(?:s|ing)?|intradermal (?:allergy |skin )?test(?:s|ing)?)"),
    "patch_test": ("patch test", r"(?i:patch test(?:s|ing)?)"),
    "urodynamics": ("urodynamics", r"(?i:(?:video[ -]?)?urodynamics?(?: (?:stud(?:y|ies)|test(?:s|ing)?))?|cystometrograms?|cystometry)"),
    "uroflow": ("urine flow test", r"(?i:uroflow(?:metry)?(?: (?:stud(?:y|ies)|test(?:s|ing)?))?)"),
    "esophageal_manometry": ("esophageal manometry", r"(?i:o?esophageal (?:(?:high[ -]resolution|motility) )?(?:manometry|motility stud(?:y|ies)))"),
    "anorectal_manometry": ("anorectal manometry", r"(?i:anorectal manometry)"),
    "ph_study": ("reflux (pH) test", r"(?i:(?:esophageal |ambulatory )?ph(?:[ -]impedance)?[ -](?:monitoring|stud(?:y|ies)|probe(?: stud(?:y|ies))?|testing))"),
    "gastric_emptying": ("gastric emptying study", r"(?i:gastric emptying (?:breath )?(?:scans?|stud(?:y|ies)|tests?|scintigraphy))"),
    "transit_study": ("gut transit study", r"(?i:(?:colon(?:ic)?|whole[ -]gut|small[ -]bowel) transit (?:scans?|stud(?:y|ies)|tests?|scintigraphy)|sitz ?markers? (?:stud(?:y|ies)|tests?))"),
    "breath_test": ("hydrogen or methane breath test", r"(?i:(?:(?:hydrogen|methane|lactulose|glucose|lactose|fructose|sibo)(?:[ /-]| and ))+breath test(?:s|ing)?)"),
    "vng": ("VNG or caloric test", r"(?i:vngs?|(?:video|electro)nystagmogra(?:ms?|phy)|caloric test(?:s|ing)?)"),
    "vhit": ("video head impulse test", r"(?i:vhit|video head[ -]impulse(?: test(?:s|ing)?)?)"),
    "vemp": ("VEMP test", r"(?i:(?:cervical |ocular )?(?:[co]?vemps?|vestibular[ -]evoked myogenic potentials?)(?: test(?:s|ing)?)?)"),
    "rotary_chair": ("rotary chair test", r"(?i:rota(?:ry|tional)[ -]chair(?: test(?:s|ing)?)?)"),
    "posturography": ("posturography", r"(?i:(?:computeri[sz]ed )?(?:dynamic )?posturography)"),
    "colonoscopy": ("colonoscopy", r"(?i:colonoscop(?:y|ies)|sigmoidoscopy)"),
    "endoscopy": ("endoscopy", r"(?i:endoscop(?:y|ies)|egd|gastroscopy)"),
    "biopsy": ("biopsy", r"(?i:biops(?:y|ies))"),
    "semen_analysis": ("semen analysis", r"(?i:(?:semen|sperm|seminal fluid) analys[ei]s|spermiograms?|seminograms?)"),
    "microbiome": ("gut microbiome report", _MICROBIOME),
}
_STUDY = re.compile("|".join(rf"(?P<{k}>(?<![^\W_])(?:{p})(?![^\W_]))" for k, (_label, p) in STUDIES.items()))
# A modality column holds a code alone more often than words.
_CODES = {"mr": "mri", "mri": "mri", "mra": "mri", "ct": "ct", "cta": "ct", "us": "ultrasound", "xr": "xray", "cr": "xray", "dx": "xray", "dr": "xray",
          "pt": "pet", "pet": "pet", "mg": "mammogram", "dxa": "dexa", "ecg": "ecg", "ekg": "ecg", "echo": "echo"}

SPECIALTIES: dict[str, str] = {
    "cardiology": r"cardiolog(?:y|ists?)", "dermatology": r"dermatolog(?:y|ists?)", "endocrinology": r"endocrinolog(?:y|ists?)",
    "gastroenterology": r"gastroenterolog(?:y|ists?)", "neurology": r"neurolog(?:y|ists?)", "neurosurgery": r"neurosurg(?:ery|eons?)",
    "orthopedics": r"ortho(?:pa?edics?|pa?edic surge(?:ry|ons?))?", "physical therapy": r"physical therap(?:y|ists?)|physiotherap(?:y|ists?)",
    "occupational therapy": r"occupational therap(?:y|ists?)", "speech therapy": r"speech(?:[ -]language)? (?:therap(?:y|ists?)|patholog(?:y|ists?))",
    "rheumatology": r"rheumatolog(?:y|ists?)", "urology": r"urolog(?:y|ists?)", "nephrology": r"nephrolog(?:y|ists?)",
    "hematology": r"ha?ematolog(?:y|ists?)", "oncology": r"oncolog(?:y|ists?)", "pulmonology": r"pulmon(?:olog(?:y|ists?)|ary medicine)",
    "ophthalmology": r"ophthalmolog(?:y|ists?)", "optometry": r"optometr(?:y|ists?)", "podiatry": r"podiatr(?:y|ists?)",
    "psychiatry": r"psychiatr(?:y|ists?)", "psychology": r"psycholog(?:y|ists?)", "gynecology": r"(?:ob[ /-]?gyn|gyna?ecolog(?:y|ists?))",
    "ear, nose and throat": r"otolaryngolog(?:y|ists?)|otorhinolaryngolog(?:y|ists?)|(?-i:ENT)|ear,? nose,? and throat",
    "allergy": r"allergists?|allergy(?: (?:clinic|specialist|and immunology))?|immunolog(?:y|ists?)", "pain clinic": r"pain (?:clinic|management|medicine|specialist)",
    "sports medicine": r"sports medicine", "physiatry": r"physiatr(?:y|ists?)|physical medicine and rehabilitation", "vascular surgery": r"vascular surge(?:ry|ons?)",
    "general surgery": r"general surge(?:ry|ons?)", "plastic surgery": r"plastic surge(?:ry|ons?)", "sleep medicine": r"sleep (?:medicine|clinic|specialist)",
    "genetics": r"genetic(?:s| counsel(?:l)?(?:ing|ors?))", "infectious disease": r"infectious diseases?", "nutrition": r"dietit?cians?|dietitians?|nutritionists?",
    "audiology": r"audiolog(?:y|ists?)",
}
_SPECIALTY = re.compile("|".join(rf"(?P<s{i}>(?<![^\W_])(?:{p})(?![^\W_]))" for i, p in enumerate(SPECIALTIES.values())), re.IGNORECASE)
_SPECIALTY_NAMES = list(SPECIALTIES)

REGIONS = {
    "knee": "knee", "knees": "knee", "hip": "hip", "hips": "hip", "shoulder": "shoulder", "shoulders": "shoulder", "ankle": "ankle", "ankles": "ankle",
    "foot": "foot", "feet": "foot", "heel": "foot", "toe": "foot", "wrist": "wrist", "hand": "hand", "hands": "hand", "finger": "hand", "elbow": "elbow",
    "arm": "arm", "leg": "leg", "thigh": "leg", "calf": "leg", "spine": "spine", "spinal": "spine", "back": "spine", "lumbar": "lumbar",
    "lumbosacral": "lumbar", "cervical": "cervical", "thoracic": "thoracic", "neck": "neck", "brain": "head", "head": "head", "cranial": "head",
    "sinus": "sinus", "sinuses": "sinus", "face": "face", "jaw": "jaw", "chest": "chest", "thorax": "chest", "lung": "chest", "lungs": "chest", "rib": "chest",
    "ribs": "chest", "abdomen": "abdomen", "abdominal": "abdomen", "belly": "abdomen", "liver": "liver", "gallbladder": "gallbladder",
    "pancreas": "pancreas", "kidney": "kidney", "kidneys": "kidney", "renal": "kidney", "bladder": "bladder", "pelvis": "pelvis", "pelvic": "pelvis",
    "uterus": "pelvis", "ovary": "pelvis", "prostate": "prostate", "breast": "breast", "breasts": "breast", "thyroid": "thyroid", "heart": "heart", "cardiac": "heart",
    "carotid": "carotid", "skin": "skin", "colon": "colon",
}
_SEGMENTS = {"lumbar", "cervical", "thoracic"}
_SIDES = {"left": "left", "right": "right", "lt": "left", "rt": "right", "bilateral": "both", "both": "both"}
_REASONS = {"for", "to", "due", "given", "because", "with", "regarding", "re", "as", "at", "by", "during"}  # what follows is why, not where
# A report of the first covers the others; one of `_NEARBY` may, so it is offered.
_COVERS = {
    "spine": {"lumbar", "cervical", "thoracic"}, "lumbar": {"spine"}, "cervical": {"neck"}, "neck": {"thyroid", "carotid"},
    "abdomen": {"liver", "gallbladder", "pancreas", "kidney", "colon"}, "pelvis": {"bladder", "prostate"},
}
_NEARBY = [{"leg", "knee", "ankle", "foot", "hip"}, {"arm", "shoulder", "elbow", "wrist", "hand"}, {"pelvis", "hip"}, {"abdomen", "pelvis", "kidney", "bladder", "colon"},
           {"chest", "thoracic", "breast", "heart"}, {"head", "neck", "sinus", "face", "jaw"}, {"neck", "cervical"}, {"spine", "cervical", "thoracic"}]
_VAGUE = {"neck", "spine", "leg", "arm", "pelvis", "abdomen", "chest", "head"}  # `_NEARBY` holds only when one side names the wider part
_NOT_A_REGION = {"the", "a", "an", "prior", "previous", "same", "this", "that", "choice", "patient", "his", "her", "their", "my", "your", "date", "last", "note", "left", "right", "was", "were", "is", "has", "had"}

_NEGATORS = {"no", "not", "never", "without", "denies", "denied", "declined", "declines", "refused", "cannot", "none", "neither", "nor", "lack", "lacks"}
_PLANNED = {"consider", "considering", "considered", "recommend", "recommends", "recommended", "recommending", "recommendation", "advise", "advised", "suggest", "suggested",
            "will", "would", "could", "might", "may", "should", "shall", "need", "needs", "needed", "require", "requires", "required", "awaiting", "await", "waiting", "pending", "obtain",
            "get", "next", "due", "discuss", "discussed", "future", "upcoming", "if", "unless", "whether", "until", "cancelled", "canceled", "declined", "refused",
            "rule", "depending", "plan", "plans", "proceed", "appointment", "authorization", "eligible", "book", "arrange", "annual", "yearly", "want", "wants", "possible"}
_ORDERED = {"order", "ordered", "ordering", "orders", "schedule", "scheduled", "scheduling", "request", "requested", "planned", "repeat", "repeated", "booked"}  # a result after it settles it
_PRIOR = {"prior", "previous", "earlier", "last", "recent", "outside", "initial", "original", "former", "past", "preceding", "latest"}
_RESULT = {"showed", "shows", "showing", "demonstrated", "demonstrates", "revealed", "reveals", "confirmed", "found", "reported", "reviewed", "normal", "unremarkable", "negative",
           "positive", "performed", "done", "obtained", "completed", "identified", "noted", "demonstrating", "revealing", "read"}
_LINKS = {"on", "since", "from", "per"}  # "no tear on the MRI", "unchanged since the CT"
_AWAITED = {"after", "before", "once", "when", "till", "following", "upon"}
_STOPS = {"since", "after", "before", "until", "started", "because", "versus", "vs", "then"}
_SEEN = {"seen", "evaluated", "assessed", "examined", "saw", "attended", "visited", "met", "completed"}
_SEEN_WORD = re.compile("|".join(sorted(_SEEN)), re.IGNORECASE)  # a quick look first
_FAMILY = re.compile(
    r"(?<!\w)(?:mother|father|mom|mum|dad|sister|brother|siblings?|parents?|grand(?:mother|father|parents?|ma|pa|son|daughter)|aunt|uncle|cousin|niece|nephew|daughter|son|wife|"
    r"husband|spouse|partner|maternal|paternal|relatives?(?! to)|family (?:medical )?(?:history|hx)|fhx?|family members?)(?!\w)", re.IGNORECASE)
_MONTHS = {m.lower(): n for n, m in enumerate(calendar.month_name) if m} | {m.lower(): n for n, m in enumerate(calendar.month_abbr) if m} | {"sept": 9}
_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_YEAR = r"(?:19|20)\d{2}"
_DATE = re.compile(
    rf"(?<![\w/.-])(?:(?P<iso>(?P<y1>{_YEAR})-(?P<m1>\d{{2}})(?:-(?P<d1>\d{{2}}))?)"
    rf"|(?P<m2>\d{{1,2}})[/-](?P<d2>\d{{1,2}})[/-](?P<y2>{_YEAR}|\d{{2}})"
    rf"|(?P<m3>\d{{1,2}})/(?P<y3>{_YEAR})"
    rf"|(?P<mon4>{_MONTH})\.? (?P<d4>\d{{1,2}})(?:st|nd|rd|th)?,? (?P<y4>{_YEAR})"
    rf"|(?P<d5>\d{{1,2}})(?:st|nd|rd|th)? (?:of )?(?P<mon5>{_MONTH})\.?,? (?P<y5>{_YEAR})"
    rf"|(?P<mon6>{_MONTH})\.?,? (?:of )?(?P<y6>{_YEAR})"
    rf"|(?P<y7>{_YEAR})"
    rf"|(?<=of )(?P<mon8>{_MONTH})|(?<=from )(?P<mon9>{_MONTH})|(?<=dated )(?P<mon10>{_MONTH})|(?<=in )(?P<mon11>{_MONTH})|(?<=last )(?P<mon12>{_MONTH})"
    rf")(?![\w/]|-\d|\.\d)")
_TOKEN = re.compile(r"[^\W_]+(?:'[a-z]+)?|[,:;()]")
_SENTENCE_END = re.compile(
    r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bSt)(?<!\bvs)(?<!\bNo)(?<!\bapprox)(?<!\bJan)(?<!\bFeb)(?<!\bMar)(?<!\bApr)(?<!\bJun)(?<!\bJul)(?<!\bAug)(?<!\bSep)"
    r"(?<!\bSept)(?<!\bOct)(?<!\bNov)(?<!\bDec)[.!?]\s+(?=[\"'(\[]?[A-Z0-9])|;\s*|\n+")
_LABEL = re.compile(r"\s*(?:#{1,6}\s*|[-*]\s+)?\**([A-Z][A-Za-z /&-]{2,45}?)\**\s*(?::\**|$)")
_MARKS = re.compile(r"^\s*(?:#|[-*+|>]\s?|\d+[.)]\s)")


# ---- reading the text ---------------------------------------------------------------------------------------------


@dataclass
class Sentence:
    text: str
    row: dict  # its place: page, or line and line_end
    family: bool = False
    plan: bool = False

    @cached_property
    def studies(self) -> list[tuple[str, int, int, str]]:
        return [(m.lastgroup, m.start(), m.end(), m.group()) for m in _STUDY.finditer(self.text)]


def _paragraphs(text: str) -> str:
    """The text with wrapped lines joined by a space, so a sentence broken across two lines is one; same length, so a
    position still counts its lines."""
    lines = text.split("\n")
    out = lines[0]
    for before, now in zip(lines, lines[1:]):
        wraps = before.strip() and now.strip() and not _MARKS.match(now) and not before.lstrip().startswith(("#", "|")) \
            and before.rstrip()[-1] not in ".:;!?" and not (_heading(before) and not now.lstrip()[0].islower()) and not re.match(r"\s*[A-Z][A-Za-z /&-]{2,45}:", now)
        out += (" " if wraps else "\n") + now
    return out


def _heading(line: str) -> bool:
    m = _LABEL.fullmatch(line.rstrip()) if line.strip() else None
    return bool(m) and (line.lstrip().startswith("#") or line.rstrip(" *").endswith(":") or len(line.split()) <= 4)


def _sentences(text: str, row: dict, section: str | None = None) -> Iterator[Sentence]:
    """The text's sentences, each with its place and whether a heading puts it under family history or a plan."""
    text = (text or "").replace("\u2019", "'").replace("\r", "")
    joined = _paragraphs(text)
    whole = section or ""
    family, plan, heading_only = bool(_FAMILY.search(whole)), bool(_PLAN.search(whole)), True
    base_family, base_plan = family, plan
    line, many = row.get("line"), "\n" in text
    pos = 0
    for part in joined.split("\n"):
        start, pos = pos, pos + len(part) + 1
        if not part.strip():
            if not heading_only:  # "Family history: ..." on one line covers that paragraph only
                family, plan, heading_only = base_family, base_plan, True
            continue
        if label := _LABEL.match(part):
            words = label.group(1)
            alone = _heading(part)
            if alone or part[label.end() - 1:label.end()] in (":", "*"):
                family, plan, heading_only = bool(_FAMILY.search(words)), bool(_PLAN.search(words)), alone
        at = 0
        for m in [*_SENTENCE_END.finditer(part), None]:
            piece = part[at:m.start() if m else len(part)]
            if piece.strip():
                place = dict(row)
                if line is not None and many:
                    first = line + text.count("\n", 0, start + at + len(piece) - len(piece.lstrip()))
                    place |= {"line": first, "line_end": line + text.count("\n", 0, start + at + len(piece.rstrip()))}
                yield Sentence(" ".join(piece.split()), place, family, plan)
            at = m.end() if m else 0


@lru_cache(maxsize=4096)
def _split(text: str, place: tuple, section: str) -> tuple[Sentence, ...]:
    """A text's sentences, kept in memory by the text itself: the page searches on every load, and a changed text is
    another key, so nothing here can be out of date."""
    return tuple(_sentences(text, dict(place), section))


_PLAN = re.compile(r"\b(?:plan|recommendations?|orders?|to do|next steps?|follow[ -]?up|instructions?)\b", re.IGNORECASE)


def _tokens(text: str) -> list[tuple[str, int, int]]:
    return [(m.group().lower() if m.group() != "May" else "May", m.start(), m.end()) for m in _TOKEN.finditer(text)]


def _negates(token: str) -> bool:
    return token in _NEGATORS or token.endswith("n't")


# ---- dates ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class When:
    text: str  # as printed
    start: date | None = None
    end: date | None = None
    key: str = ""  # YYYY, YYYY-MM or YYYY-MM-DD; --MM with no year
    at: int = 0
    stop: int = 0

    @property
    def year_known(self) -> bool:
        return bool(self.key) and not self.key.startswith("--")


def _span(value: str | None) -> tuple[date, date] | None:
    """The first and last day of a date known to the day, month or year."""
    v = (value or "").strip()[:10]
    first = followups._day(v)
    if first is None:
        return None
    if len(v) == 4:
        return first, date(first.year, 12, 31)
    if len(v) == 7:
        return first, date(first.year, first.month, calendar.monthrange(first.year, first.month)[1])
    return first, first


def _dates(text: str, doc_date: str | None, day_first: bool = False) -> list[When]:
    """The dates a text gives; `day_first` is how its document prints them (date_order.py)."""
    out = []
    for m in _DATE.finditer(text):
        g = {k: v for k, v in m.groupdict().items() if v}
        year = next((v for k, v in g.items() if k[0] == "y"), None)
        day = next((v for k, v in g.items() if re.fullmatch(r"d\d+", k)), None)
        name = next((v for k, v in g.items() if k.startswith("mon")), None)
        month = _MONTHS[name.lower()] if name else next((int(v) for k, v in g.items() if re.fullmatch(r"m\d+", k)), None)
        if year and len(year) == 2:
            year = f"20{year}"
        if "d2" in g and month and (month > 12 >= int(day) or (day_first and int(day) <= 12)):  # else month first
            month, day = int(day), str(month)
        key = "-".join([year or "-", *([f"{month:02d}"] if month else []), *([f"{int(day):02d}"] if day else [])])
        span = _span(key) if year else None
        if year and span is None:
            continue
        if not year:
            own = _span(doc_date)
            if own:  # the latest such month up to the document's own date
                y = own[1].year - (month > own[1].month)
                span = _span(f"{y}-{month:02d}")
        out.append(When(m.group(), *(span or (None, None)), key, m.start(), m.end()))
    return out


# ---- mentions ------------------------------------------------------------------------------------------------------


@dataclass
class Said:
    """How a sentence speaks of the thing between two positions: the words on either side of it."""
    negated: bool = False
    planned: bool = False
    ordered: bool = False
    compared: bool = False
    header: bool = False
    awaited: bool = False  # "once the MRI is done", "follow up after MRI"
    definite: bool = False  # "the prior", "since the"
    prior: bool = False
    result: bool = False
    absent: bool = False  # "was not available"
    when: When | None = None
    near: list[str] = field(default_factory=list)  # the words that say which part of the body

    def done(self) -> bool:
        """It exists, by what the sentence says, and isn't ruled out, only planned or only spoken of in general."""
        if self.negated:
            return False
        compared = self.compared and (self.header or self.definite or self.prior or self.when is not None)
        if (self.planned or (self.ordered and not self.result)) and not compared:
            return False
        if self.compared and not compared:
            return False
        if self.awaited and not (compared or (self.when is not None and self.when.year_known)):
            return False
        return compared or self.definite or self.prior or self.result or self.absent or self.when is not None


def _read(text: str, start: int, end: int, dates: list[When], others: list[tuple[int, int]]) -> Said:
    """What the words around text[start:end] say of it; `others` are the other studies' positions, where it stops."""
    said, toks = Said(), _tokens(text)
    left = max((b for a, b in others if b <= start), default=0)
    right = min((a for a, b in others if a >= end), default=len(text))
    first = next((i for i, t in enumerate(toks) if t[1] >= start), len(toks))
    after = next((i for i, t in enumerate(toks) if t[1] >= end), len(toks))
    dated = {i for i, t in enumerate(toks) for d in dates if d.at <= t[1] < d.stop}
    if toks and any(t[0] in ("if", "unless", "whether") for t in toks[:first]):
        said.planned = True
    the, beside = False, True
    for n, i in enumerate(range(first - 1, max(-1, first - 11), -1)):
        t, before = toks[i][0], toks[i - 1][0] if i else ""
        if i in dated:
            continue
        if t in (",", ")", "("):
            if any(0 <= toks[i][1] - b <= 1 for _a, b in others) or before in ("or", "nor"):
                continue  # "no X-ray, CT or MRI"
            break
        if t == ":":
            said.header = said.compared = before.startswith("compar")
            said.planned |= before in _PLANNED | {"recommendations", "orders"}
            said.negated |= said.compared and i > 1 and _negates(toks[i - 2][0])
            break
        if t.startswith("compar") or t == "relative":
            said.compared, said.definite = True, said.definite or the
            earlier = toks[i - 2][0] if before in ("be", "been", "for", "previously") and i > 1 else before
            said.negated |= _negates(earlier)
            break
        if t == "the":
            the = True
        if t in _RESULT and t not in ("done", "normal", "negative", "positive"):
            break
        if t in _LINKS:
            said.planned |= before == "depending"
            said.definite |= n < 4 and before not in ("based", "depending")
            break
        if t in _AWAITED and toks[i][1] >= left:
            said.awaited = True
            break
        if t in ("in", "by", "than", "versus", "vs", "and", "so", "but") and toks[i][1] >= left and t != "and":
            break
        if _negates(t):
            said.negated = True
            break
        said.planned |= t in _PLANNED
        said.ordered |= t in _ORDERED
        said.prior |= n < 4 and t in _PRIOR
        beside = beside and n < 4 and toks[i][1] >= left and (t in REGIONS or t in _SIDES or t == "and")
        if beside:  # "left knee MRI", never the "back" of "back pain, MRI"
            said.near.append(t)
    here = [d for d in dates if d.at >= end and d.stop <= right]
    words, part = 0, True
    for i in range(after, len(toks)):
        t, at, _stop = toks[i]
        if at >= right or words > 16:
            break
        words += 1
        in_date = next((d for d in here if d.at <= at < d.stop), None)
        if in_date is not None:
            said.when = said.when or in_date
            continue
        following = toks[i + 1][0] if i + 1 < len(toks) else ""
        if t == ",":
            if said.when or said.compared or said.prior or said.definite:
                said.planned |= any(x[0] in ("pending", "cancelled", "canceled") for x in toks[i + 1:i + 3])
                break
            continue
        if t in ("(", ")", ":"):
            continue
        if t in _STOPS or t.startswith("compar"):
            break
        if t == "no" and (toks[i - 1][0] != ":" or following in ("longer", "need", "contrast")):  # "MRI: no fracture" is a result; "no contrast" and "no longer needed" aren't
            said.negated |= following in ("longer", "need")
            break
        if t == "no" or t in _RESULT:
            said.result = True
            break
        if t in ("unavailable", "missing"):
            said.absent = True
            break
        if _negates(t) and t != "without":
            rest = [x[0] for x in toks[i + 1:i + 5]]
            said.absent = any(x in ("available", "provided", "file", "received", "sent", "included", "located", "attached") for x in rest)
            said.negated |= not said.absent
            break
        if t in _PLANNED or (t == "to" and following == "be"):
            said.planned = True
            break
        said.ordered |= t in _ORDERED
        part = part and t not in _REASONS
        if not part:
            continue
        said.near.append(t)
        if t == "of" and i + 1 not in dated:
            said.near.append("of ")  # marks the word after as the part, for one that REGIONS doesn't list
    if said.when is None:
        close = [d for d in dates if left <= d.at and d.stop <= start and len(_tokens(text[d.stop:start])) <= 4]
        said.when = close[-1] if close else None
    return said


_SHARED_CODES = {"US", "XR", "XRs", "MR"}  # also the country, extended release and mitral regurgitation


def _part_beside(text: str, start: int, end: int) -> bool:
    """Whether a body part stands right beside the code: "XR left knee", "MR of the brain", "chest XR"."""
    before = [t for t, _a, _b in _tokens(text[:start])]
    after = [t for t, _a, _b in _tokens(text[end:]) if t not in ("of", "the") and t not in _SIDES]
    return bool(before and before[-1] in REGIONS) or bool(after and after[0] in REGIONS)


def _regions(words: Iterable[str]) -> tuple[frozenset[str], str]:
    words = list(words)
    found = {REGIONS[w] for w in words if w in REGIONS}
    if not found and "of " in words:
        rest = [w for w in words[words.index("of ") + 1:] if w not in ("the", "left", "right", "his", "her", "my")]
        if rest and rest[0].isalpha() and rest[0] not in _NOT_A_REGION and rest[0] not in _MONTHS and rest[0] != "of ":
            found = {rest[0]}
    sides = {_SIDES[w] for w in words if w in _SIDES}
    return frozenset(found), sides.pop() if len(sides) == 1 else ""


def _region_names(regions: frozenset[str]) -> list[str]:
    """For the title: "cervical spine", not "cervical and spine"."""
    return sorted(f"{r} spine" if r in _SEGMENTS else r for r in regions if not (r == "spine" and regions & _SEGMENTS))


def _same_region(a: frozenset[str], a_side: str, b: frozenset[str], b_side: str) -> bool | None:
    """Whether a report's region `b` fits the mention's `a`; None when it isn't sure, so the report is only offered."""
    if a_side and b_side and "both" not in (a_side, b_side) and a_side != b_side:
        return False
    if not a:
        return True
    if not b:
        return None
    if a & _SEGMENTS and b & _SEGMENTS and not a & b & _SEGMENTS:
        return False
    if "spine" in a and not a & _SEGMENTS and b & _SEGMENTS and "lumbar" not in b:  # "back" is seldom the neck's part of it
        return None
    if a & b or any(a & _COVERS.get(r, set()) for r in b):
        return True
    if (a | b) - set(REGIONS.values()):  # a word this list doesn't know rules nothing out
        return None
    if any(b & _COVERS.get(r, set()) for r in a) or any(a & near and b & near and (a | b) & near & _VAGUE for near in _NEARBY):
        return None
    return False


# ---- what the records hold ----------------------------------------------------------------------------------------

LATE_REPORT = timedelta(days=14)  # a report is often dated some days after the study it reports
NOT_A_VISIT = ("lab_", "imaging_", "body_scan", "microbiome_")  # document types that report a test, never a visit
SEMEN_REPORT = ("semen_analysis", frozenset(), "")
MICROBIOME_REPORT = ("microbiome", frozenset(), "")
LETTERS = ("visit_note", "clinic_note", "letter", "referral", "personal_note")
PROCEDURE_STUDIES = ("colonoscopy", "endoscopy", "biopsy")  # those a `procedures` row can be the report of
LATE_PROCEDURE = timedelta(days=3)


@dataclass
class Doc:
    doc_id: str
    doc_type: str
    doc_date: str
    facility: str
    clinician: str
    local_note: bool
    day_first: bool
    texts: list[tuple[str, str, dict]] = field(default_factory=list)  # (section, text, place)
    studies: list[tuple[str, frozenset[str], str]] = field(default_factory=list)  # (study, regions, side), from its rows (a semen analysis from its results)
    likely: list[tuple[str, frozenset[str], str]] = field(default_factory=list)  # the same, that its rows suggest but don't say
    titles: list[tuple[str, frozenset[str], str]] = field(default_factory=list)  # the same, from its first lines
    labs: list[tuple[str | None, str, str | None, str]] = field(default_factory=list)  # (code, name, specimen, day)
    # (study, regions, side, day as printed, whether it is a report): the biopsies and scopes done that its rows hold
    procedures: list[tuple[str, frozenset[str], str, str, bool]] = field(default_factory=list)
    sampled: str = ""  # the latest sample day of its gut microbiome values: sequencing can take weeks, so the report is dated later

    def ref(self) -> dict:
        return {"doc_id": self.doc_id, "doc_type": self.doc_type, "doc_date": self.doc_date}

    @cached_property
    def specialties(self) -> list[frozenset[str]]:
        """Those each of `texts` names."""
        return [_named_specialties(f"{section}\n{text}") for section, text, _place in self.texts]

    @cached_property
    def sentences(self) -> list[Sentence]:
        return [s for section, text, place in self.texts for s in _split(text, tuple(place.items()), section)]


def _place(row) -> dict:
    return {k: row[k] for k in ("page", "line", "line_end") if row[k] is not None}


def _head(text: str) -> list[str]:
    """The short lines among a note's first five: its title, never a sentence of its body."""
    lines = [x.strip() for x in text.split("\n") if x.strip()][:5]
    return [x for x in lines if len(x.split()) <= 12 and not x.endswith(".")] if len(lines) > 1 else []


def _load(conn: sqlite3.Connection, profile: str) -> dict[str, Doc]:
    docs = {r["doc_id"]: Doc(r["doc_id"], r["doc_type"] or "", r["doc_date"] or "", r["facility"] or "", r["clinician"] or "",
                             (r["extractor_version"] or "").startswith(NOTE_VERSION), r["date_order"] == DAY_FIRST)
            for r in conn.execute(
                "SELECT d.* FROM documents d JOIN profiles p USING (profile_id) "
                "WHERE p.token = ? AND d.status = 'verified' "
                "AND NOT (d.verified_at IS NULL AND (d.auto_read_rows > 0 OR d.held_rows > 0)) "
                "ORDER BY d.doc_id",
                (profile,),
            )}
    own = (
        "JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) "
        "WHERE p.token = ? AND d.status = 'verified' "
        "AND NOT (d.verified_at IS NULL AND (d.auto_read_rows > 0 OR d.held_rows > 0))"
    )
    for r in conn.execute(f"SELECT i.* FROM imaging_studies i {own} ORDER BY i.doc_id, i.id", (profile,)):
        d = docs[r["doc_id"]]
        kind = _CODES.get(followups._words(r["modality"]).strip())
        kinds = {kind} if kind else {m.lastgroup for m in _STUDY.finditer(r["modality"] or "")}
        words = [t for t, _a, _b in _tokens(r["region"] or "")]
        regions, side = _regions(words)
        regions = regions or frozenset(w for w in words if w.isalpha() and w not in _SIDES and w not in _NOT_A_REGION)
        d.studies += [(k, regions, side) for k in sorted(kinds)]
        d.texts += [("", r[c], _place(r)) for c in ("impression", "incidental") if isinstance(r[c], str) and r[c].strip()]
    for d in docs.values():
        if d.doc_type == "microbiome_report":
            d.studies.append(MICROBIOME_REPORT)
    for doc_id, kind, name, site, method, day, section in _measured(conn, own, profile):
        if kind == "microbiome":
            d = docs[doc_id]
            d.sampled = max(d.sampled, (day or "")[:10])
            if MICROBIOME_REPORT not in d.studies:
                d.studies.append(MICROBIOME_REPORT)
            continue
        if tested := test_numbers.study(kind, name, method, section):
            d, (test, said) = docs[doc_id], tested
            row = (test, frozenset(), "")
            # A letter quotes a test's number and isn't its report: at most offered, never taken as found.
            into = d.studies if said and d.doc_type not in LETTERS else d.likely
            if row not in into:
                into.append(row)
            continue
        if body_scans.study(kind, name, method) != "DXA":
            continue
        d = docs[doc_id]
        regions, side = _regions(t for t, _a, _b in _tokens(site or ""))
        # A body composition DXA isn't a bone density scan, but "DXA" in a letter may mean it: offered, never taken as found.
        into = d.studies if body_scans.is_bone_density(kind, name) else d.likely
        if ("dexa", regions, side) not in into:
            into.append(("dexa", regions, side))
    for r in _procedures(conn, own, profile):
        d = docs[r["doc_id"]]
        regions, side = _regions(t for t, _a, _b in _tokens(" ".join(r[c] or "" for c in ("side", "site", "name", "specimen"))))
        told = any(r[c] for c in ("findings", "diagnosis", "specimen"))
        # A surgical history or a letter names what was done and isn't its report: at most offered, never taken as found.
        if d.doc_type in LETTERS and not told:
            continue
        for kind in sorted({m.lastgroup for c in ("name", "specimen") for m in _STUDY.finditer(r[c] or "")} & set(PROCEDURE_STUDIES)):
            d.procedures.append((kind, regions, side, r["done_at"] or "", told and d.doc_type not in LETTERS))
    for r in conn.execute(f"SELECT n.* FROM notes n {own} ORDER BY n.doc_id, n.rowid", (profile,)):
        d = docs[r["doc_id"]]
        d.texts.append((r["section"] or "", r["text"], _place(r)))
        for line in _head(r["text"]) if len(d.texts) == 1 else []:
            regions, side = _regions(t for t, _a, _b in _tokens(line))
            d.titles += [(m.lastgroup, regions, side) for m in _STUDY.finditer(line)]
    for r in conn.execute(f"SELECT r.doc_id, r.loinc, r.analyte_raw, r.specimen, r.collected_at FROM lab_results r {own} ORDER BY r.doc_id, r.id", (profile,)):
        d = docs[r["doc_id"]]
        d.labs.append((r["loinc"], r["analyte_raw"], r["specimen"], (r["collected_at"] or d.doc_date or "")[:10]))
        if semen.is_analysis(r["loinc"], r["analyte_raw"], r["specimen"]) and SEMEN_REPORT not in d.studies:
            d.studies.append(SEMEN_REPORT)
    for r in _cultures(conn, own, profile):  # a line that says "urine culture" means this, as when a culture was a lab result
        d = docs[r["doc_id"]]
        name = r["test"] or (f"{r['specimen']} culture" if r["specimen"] else "")
        if name:
            d.labs.append((None, name, r["specimen"], (r["collected_at"] or d.doc_date or "")[:10]))
    return docs


def _cultures(conn: sqlite3.Connection, own: str, profile: str) -> list:
    """What was cultured; none in a cache from before the table."""
    try:
        return conn.execute(f"SELECT DISTINCT r.doc_id, r.test, r.specimen, r.collected_at FROM cultures r {own} ORDER BY 1, 2, 3, 4", (profile,)).fetchall()
    except sqlite3.OperationalError:
        return []


def _measured(conn: sqlite3.Connection, own: str, profile: str) -> list:
    """The measurements that may be a study of their own; none in a cache from before the table."""
    try:
        return conn.execute(f"SELECT m.doc_id, m.kind, m.name, m.site, m.method, m.measured_at, m.section FROM measurements m {own} ORDER BY m.doc_id, m.id", (profile,)).fetchall()
    except sqlite3.OperationalError:
        return []


def _procedures(conn: sqlite3.Connection, own: str, profile: str) -> list:
    """The procedures that were done; never a planned, refused or cancelled one. None in a cache from before the table."""
    try:
        return conn.execute(f"SELECT r.* FROM procedures r {own} AND r.status = 'done' ORDER BY r.doc_id, r.id", (profile,)).fetchall()
    except sqlite3.OperationalError:
        return []


def _in_span(when: When | None, day: str, late: timedelta = LATE_REPORT) -> bool | None:
    """Whether a report of that day can be of the date mentioned; None when either isn't known."""
    held = _span(day)
    if when is None or when.start is None or held is None:
        return None
    return held[0] <= when.end + late and held[1] >= when.start


# ---- the gaps -----------------------------------------------------------------------------------------------------


@dataclass
class Gap:
    kind: str
    title: str
    subject: str  # what it asks for; "" for a follow-up, which its row key names
    mentions: list[dict]
    maybe: list[dict] = field(default_factory=list)  # held documents that may be it, for the owner to look at
    when: str = ""  # the date as printed, "" when the line gives none
    when_partial: bool = False  # a month with no year
    since: str = ""  # a referral's: visits after this day
    row_key: str = ""
    row_id: int | None = None
    mark: str = OPEN
    marked_on: str = ""
    named_in: set[str] = field(default_factory=set, repr=False)  # the documents of `mentions`

    @property
    def everywhere(self) -> bool:
        """A study dated to a month, or to a year with its body part, is the same study in every document; anything
        else belongs to its own document."""
        what, _at, when = self.subject.partition("@")
        if self.kind != STUDY or not when or when.startswith("--"):
            return False
        return len(when) > 4 or bool(what.partition("/")[2].strip("/"))

    @property
    def key(self) -> str:
        """The gap's name in the page's forms. A form posts it back whole; it is compared, never read."""
        return "|".join([self.kind, "" if self.everywhere else self.mentions[0]["doc_id"], self.row_key or self.subject or f"row {self.row_id}"])


def _clip(text: str, start: int = 0) -> str:
    """At most `MAX_LINE` characters of the line, around what it mentions."""
    if len(text) <= MAX_LINE:
        return text
    a = max(0, min(start - MAX_LINE // 3, len(text) - MAX_LINE))
    return ("… " if a else "") + text[a:a + MAX_LINE].strip() + (" …" if a + MAX_LINE < len(text) else "")


def _mention(doc: Doc, s: Sentence, start: int = 0) -> dict:
    return doc.ref() | {"facility": doc.facility, "line": _clip(s.text, start), "place": s.row}


def _specialties(text: str) -> list[tuple[str, int, int]]:
    return [(_SPECIALTY_NAMES[int(m.lastgroup[1:])], m.start(), m.end()) for m in _SPECIALTY.finditer(text or "")]


@lru_cache(maxsize=4096)
def _named_specialties(text: str) -> frozenset[str]:
    return frozenset(n for n, _a, _b in _specialties(text))


_REFER = re.compile(r"\brefer(?:red|ring|rals?|s)?\b", re.IGNORECASE)
_NOT_A_REFERRAL = re.compile(r"\s+(?:clinic )?(?:notes?|reports?|letters?|records?|results?|sections?|guidelines?|consult note)\b", re.IGNORECASE)
_PAST = re.compile(r"\b(?:previously|formerly|years? ago|in the past|(?:was|been|were) (?:already )?(?:seen|evaluated)|completed|cancelled|canceled|offered|discussed)\b", re.IGNORECASE)
_MAYBE_REFERRED = {"consider", "considering", "considered", "may", "might", "could", "would", "if", "unless", "whether", "possible", "until", "cannot", "should"}


def _referred(s: Sentence, doc_type: str = "") -> list[tuple[str, int]]:
    """(specialty, position) for each one the sentence refers the patient to."""
    if s.family or _FAMILY.search(s.text) or _PAST.search(s.text):
        return []
    verbs = list(_REFER.finditer(s.text))
    named = _specialties(s.text) if verbs or doc_type == "referral" else []
    out = []
    for name, a, b in named:
        if _NOT_A_REFERRAL.match(s.text, b):
            continue
        for v in verbs:
            if v.end() <= a:
                between = [t for t, _x, _y in _tokens(s.text[v.end():a])]
                if not any(t in ("to", "for", "with", ":") for t in between) or len(between) > 9 or "from" in between or "by" in between or {"us", "me", "our"} & set(between):
                    continue
            elif len(_tokens(s.text[b:v.start()])) > 1 or v.group().lower() not in ("referral", "referrals"):
                continue
            before = [t for t, _x, _y in _tokens(s.text[:min(v.start(), a)])]
            clause = before[-5:]
            for n in range(len(clause) - 1, -1, -1):
                if clause[n] in (",", ":", "so", "and", "but", "then", "therefore", "after", "with", "despite"):
                    clause = clause[n + 1:]
                    break
            tail = [t for t, _x, _y in _tokens(s.text[max(b, v.end()):])][:8]
            if any(_negates(t) for t in clause) or _MAYBE_REFERRED & set(before) or {"if", "unless", "needed", "declined", "refused", "not"} & set(tail):
                continue
            out.append((name, a))
            break
        else:
            if doc_type == "referral" and re.search(r"(?:^|\b)(?:to|attention|attn|dear|department)\b:?[^,.]{0,20}$", s.text[:a], re.IGNORECASE):
                out.append((name, a))
    return out


def _visit(doc: Doc, specialty: str) -> bool | None:
    """Whether the document is a visit to the specialty: True by its facility, clinician, title or a line that says the
    person was seen; None when it only names the specialty."""
    if doc.doc_type.startswith(NOT_A_VISIT) or doc.doc_type == "referral":
        return False
    if any(n == specialty for text in (doc.facility, doc.clinician, doc.doc_type.replace("_", " ")) for n, _a, _b in _specialties(text)):
        return True
    named = False
    for i, (_section, text, _place) in enumerate(doc.texts):
        if specialty not in doc.specialties[i]:
            continue
        named = True
        if i == 0 and any(n == specialty for line in _head(text) for n, _a, _b in _specialties(line)
                          if not (_PLANNED | _ORDERED) & {t for t, _x, _y in _tokens(line)} and not _REFER.search(line)):
            return True
    for s in doc.sentences if named else []:
        if not _SEEN_WORD.search(s.text):
            continue
        for n, a, b in _specialties(s.text):
            if n != specialty:
                continue
            near = {t for t, _x, _y in _tokens(s.text[max(0, a - 40):b + 40])}
            every = {t for t, _x, _y in _tokens(s.text)}
            if near & _SEEN and not s.family and not _FAMILY.search(s.text) \
                    and not every & _PLANNED and not any(_negates(t) for t in every) and "to be" not in s.text.lower():
                return True
    return None if named else False


class _Finder:
    def __init__(self, conn: sqlite3.Connection, profile: str, follow_ups: list[dict], today: date):
        self.conn, self.profile, self.today = conn, profile, today
        self.docs = _load(conn, profile)
        self.follow_ups = follow_ups
        self.accepted = panels.from_cache(conn)
        self._later: dict[str, list[dict]] = {}
        self._visits: dict[tuple[str, str], bool | None] = {}
        self._results: dict[tuple, bool] = {}
        self.gaps: dict[tuple, Gap] = {}
        # A test's printed names, the longest first, and the accepted panels' names.
        self.panels = {panels.words(n).strip(): p for p in self.accepted for n in p["names"]}
        names = {panels.words(n).strip() for d in self.docs.values() for _c, n, _s, _day in d.labs}
        names = {n for n in names if len(n) >= followups.MIN_TEST_NAME and not n.isdigit()} | set(self.panels)
        parts = [r"[^\w\n]+".join(map(re.escape, n.split())) for n in sorted(names, key=lambda n: (-len(n), n))]
        blood = r"blood ?work|blood tests?|lab(?:oratory)? (?:results?|tests?|work)|labs"
        self.lab_names = re.compile(rf"(?<![^\W_])(?:{'|'.join([*parts, blood])})(?![^\W_])", re.IGNORECASE)
        self.blood = re.compile(blood, re.IGNORECASE)

    def later(self, doc_id: str) -> list[dict]:
        if doc_id not in self._later:
            self._later[doc_id] = [d for d in followups.later_documents(self.conn, self.profile, doc_id) if d["doc_id"] in self.docs]
        return self._later[doc_id]

    def visit(self, doc_id: str, specialty: str) -> bool | None:
        if (doc_id, specialty) not in self._visits:
            self._visits[doc_id, specialty] = _visit(self.docs[doc_id], specialty)
        return self._visits[doc_id, specialty]

    def add(self, gap: Gap) -> None:
        at = (gap.kind, "" if gap.everywhere else gap.mentions[0]["doc_id"], gap.row_key or gap.subject or gap.row_id)
        held = self.gaps.setdefault(at, gap)
        if held is not gap:
            if gap.mentions[0]["doc_id"] in held.named_in:  # one line per document: notes repeat themselves
                return
            held.mentions += gap.mentions
            held.maybe += [m for m in gap.maybe if m not in held.maybe]
        held.named_in.add(gap.mentions[0]["doc_id"])

    # -- referrals

    def referral(self, doc: Doc, s: Sentence) -> bool:
        """Lists each referral in the sentence with no later visit; whether it names any."""
        named = _referred(s, doc.doc_type)
        for specialty, at in named:
            if self.visit(doc.doc_id, specialty):  # the visit note itself says who referred
                continue
            if (REFERRAL, doc.doc_id, specialty) in self.gaps:
                continue
            visits = [(d, self.visit(d["doc_id"], specialty)) for d in self.later(doc.doc_id)]
            if any(v for _d, v in visits):
                continue
            self.add(Gap(REFERRAL, f"Visit note from {specialty}", specialty, [_mention(doc, s, at)], [d for d, v in visits if v is None], since=doc.doc_date))
        return bool(named)

    # -- imaging and other tests

    def study(self, doc: Doc, s: Sentence) -> bool:
        spans = s.studies
        if not spans or s.family or _FAMILY.search(s.text):
            return bool(spans)
        dates = _dates(s.text, doc.doc_date, doc.day_first)
        for kind, a, b, code in spans:
            if code.isupper() and len(code) <= 3 and not any(c.islower() for c in s.text) and code.lower() in followups.CAPITALS_ONLY:
                continue
            said = _read(s.text, a, b, dates, [(x, y) for _k, x, y, _c in spans if (x, y) != (a, b)])
            if not said.done() or (s.plan and not (said.compared or said.result or said.absent)):
                continue
            regions, side = _regions(said.near)
            if code in _SHARED_CODES and not _part_beside(s.text, a, b):
                continue
            if self._future(said.when, doc):
                continue
            reported = doc.studies + doc.titles + [(k, r, x) for k, r, x, _day, report in doc.procedures if report]
            own = {k for k, _r, _s in reported}
            if kind in own and not (said.compared or said.prior) and (said.when is None or _in_span(said.when, doc.doc_date) is not False):
                continue  # the report speaks of its own study
            match = regions, side
            if kind in own and not regions:  # an impression compares with a study of its own region
                match = next((r, x) for k, r, x in reported if k == kind)
            found, maybe = self._held(doc, kind, match, said)
            if found:
                continue
            label = STUDIES[kind][0]
            title = ", ".join(x for x in (label, " ".join(x for x in (side if side != "both" else "both sides,", " and ".join(_region_names(regions))) if x)) if x)
            when = said.when
            self.add(Gap(STUDY, title, f"{kind}/{'+'.join(sorted(regions))}/{side}@{when.key if when else ''}", [_mention(doc, s, a)], maybe,
                         when=when.text if when else "", when_partial=bool(when) and not when.year_known))
        return True

    def _future(self, when: When | None, doc: Doc) -> bool:
        own = _span(doc.doc_date)
        return bool(when and when.start and when.start > (own[1] if own else self.today))

    def _held(self, doc: Doc, kind: str, region: tuple[frozenset[str], str], said: Said) -> tuple[bool, list[dict]]:
        """(a report of the study is here, the documents that may be it)."""
        maybe = []
        own = _span(doc.doc_date)
        for d in self.docs.values():
            itself = d.doc_id == doc.doc_id
            for studies, sure in ((d.studies, True), (d.likely, False), (d.titles, d.doc_type not in LETTERS)):
                for k, r, side in studies:
                    if k != kind or (fits := _same_region(*region, r, side)) is False:
                        continue
                    if said.when is not None and said.when.start is not None:
                        dated = _in_span(said.when, d.doc_date)
                        if not dated and k == "microbiome" and d.sampled:
                            dated = _in_span(said.when, d.sampled)
                    elif itself:  # "the prior MRI" isn't this one
                        dated = False
                    else:  # no date to go by: any earlier one may be the one meant
                        held = _span(d.doc_date)
                        dated = None if held is None or own is None else held[0] <= own[1]
                    if dated is False:
                        continue
                    if dated and fits and sure:
                        return True, []
                    if not itself and d.ref() not in maybe:
                        maybe.append(d.ref())
            for k, r, side, day, report in d.procedures:
                if k != kind or (fits := _same_region(*region, r, side)) is False:
                    continue
                if said.when is not None and said.when.start is not None:
                    dated = _in_span(said.when, day, LATE_PROCEDURE)
                    held = _span(day)
                    if dated and (held[0] < said.when.start or held[1] > said.when.end + LATE_PROCEDURE):
                        dated = None  # "2019" may be the one of May 2019, and may not
                elif itself:
                    dated = False
                else:
                    held = _span(day)
                    dated = None if held is None or own is None else held[0] <= own[1]
                if dated is False:
                    continue
                if dated and fits and report:
                    return True, []
                if not itself and d.ref() not in maybe:
                    maybe.append(d.ref())
        return False, maybe

    # -- lab tests

    def lab(self, doc: Doc, s: Sentence) -> bool:
        """A lab test counts only with a date: a note gives values without one all the time."""
        found = list(self.lab_names.finditer(s.text))
        if not found or s.family or s.plan or _FAMILY.search(s.text) or _MEDICINE.search(s.text):
            return bool(found)
        dates = _dates(s.text, doc.doc_date, doc.day_first)
        spans = [(m.start(), m.end()) for m in found]
        for m in found if dates else []:
            said = _read(s.text, *m.span(), dates, [x for x in spans if x != m.span()])
            when = said.when
            if when is None or when.start is None or not said.done() or self._future(when, doc) or not _is_year(s.text, when):
                continue
            rest = s.text[:when.at] + " " + s.text[when.stop:]
            if not (said.compared or said.prior or said.result or _MEASURED.search(rest)):
                continue
            name = panels.words(m.group()).strip()
            at = name, when.start, when.end
            if at not in self._results:
                self._results[at] = self._result_held(name, when, bool(self.blood.fullmatch(m.group())))
            if self._results[at]:
                continue
            title = "Blood tests" if self.blood.fullmatch(m.group()) else f"{m.group()} result"
            self.add(Gap(STUDY, title, f"lab:{'blood tests' if title == 'Blood tests' else name}@{when.key}", [_mention(doc, s, m.start())], when=when.text,
                         when_partial=not when.year_known))
        return True

    def _result_held(self, name: str, when: When, any_test: bool) -> bool:
        rows = [r for d in self.docs.values() for r in d.labs]
        codes = {c for c, n, _s, _d in rows if c and panels.words(n).strip() == name}
        panel = self.panels.get(name)
        return any(
            (any_test or (panel is not None and panels.test_of(panel, c, n, spec) is not None) or (c in codes if c else panels.words(n).strip() == name))
            and _in_span(when, day, timedelta(days=3))
            for c, n, spec, day in rows)

    # -- all of it

    def run(self) -> list[Gap]:
        open_rows = {(f["doc_id"], f["row"]) for f in self.follow_ups}
        done: dict[str, set[str]] = defaultdict(set)  # a document's referrals the owner closed as follow-ups
        ids = {}
        rows = self.conn.execute(
            """
            SELECT f.*, ROW_NUMBER() OVER (PARTITION BY f.doc_id ORDER BY f.id) - 1 AS row
            FROM follow_ups f JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id) WHERE p.token = ? ORDER BY f.doc_id, f.id
            """, (self.profile,)).fetchall()
        for r in rows:
            ids[r["doc_id"], r["row"]] = r
            if (r["doc_id"], r["row"]) not in open_rows:
                done[r["doc_id"]] |= {n for n, _a, _b in _specialties(r["text"])}
        for f in self.follow_ups:
            r, doc = ids.get((f["doc_id"], f["row"])), self.docs.get(f["doc_id"])
            if r is not None and doc is not None:
                self._follow_up(doc, f, r)
        for doc in self.docs.values():
            for s in doc.sentences:
                if not (done[doc.doc_id] and done[doc.doc_id] & {n for n, _a, _b in _specialties(s.text)}):
                    self.referral(doc, s)
                self.study(doc, s)
                self.lab(doc, s)
        order = {k: n for n, k in enumerate((FOLLOW_UP, STUDY, REFERRAL))}
        return sorted(self.gaps.values(), key=lambda g: (order[g.kind], g.mentions[0]["doc_date"] or "9999", g.mentions[0]["doc_id"], g.subject))

    def _follow_up(self, doc: Doc, f: dict, row) -> None:
        due = _span(f["due_by"])
        ahead = due is not None and due[1] >= self.today
        sentences = list(_sentences(f["text"], _place(row), "plan"))  # it asks for something: a study in it isn't one done
        referred = studied = False
        for s in sentences:
            if not ahead:
                referred |= self.referral(doc, s)
            studied |= self.study(doc, s) | bool(self.lab_names.search(s.text)) | bool(panels.named(s.text, self.accepted))
        if due is None or ahead or (referred and not studied):  # a referral is settled by a visit note, above
            return
        words = {t for t, _a, _b in _tokens(f["text"])}
        if words & {"if", "unless", "prn"} or "as needed" in f["text"].lower() or _FAMILY.search(f["text"]) or _tokens(f["text"])[:1] and _negates(_tokens(f["text"])[0][0]):
            return
        if any(x["score"] for x in f.get("suggested") or []):
            return
        only = {k for s in sentences for k, _a, _b, _c in s.studies} == {"microbiome"} and not self.lab_names.search(f["text"]) and not panels.named(f["text"], self.accepted)
        if only and any(MICROBIOME_REPORT in self.docs[d["doc_id"]].studies for d in self.later(doc.doc_id)):
            return  # the scanner matches lab results and imaging, not a microbiome report
        maybe = [{k: x[k] for k in ("doc_id", "doc_type", "doc_date")} for x in f.get("suggested") or []]
        if not studied:  # it asks for a visit or a call, which the scanner can't match: the next letters and notes may answer it
            maybe = [d for d in self.later(doc.doc_id) if not (d["doc_type"] or "").startswith(NOT_A_VISIT)][:followups.MAX_SUGGESTIONS]
        s = Sentence(" ".join(f["text"].split()), _place(row))
        self.add(Gap(FOLLOW_UP, "An answer to a follow-up", "", [_mention(doc, s)], maybe, when=f["due_by"], row_key=f.get("row_key") or "", row_id=row["id"]))


def _is_year(text: str, when: When) -> bool:
    """A bare number from 1900 to 2099 can be the value itself: "Ferritin was 2000 ng/mL"."""
    return not when.text.isdigit() or bool(re.search(r"(?:\b(?:in|from|of|since|during|early|late|mid)|\()[ -]*$", text[:when.at], re.IGNORECASE))


_MEDICINE = re.compile(r"\b(?:start(?:ed|ing)?|stopp(?:ed|ing)|tak(?:e|es|en|ing)|took|supplement\w*|tablets?|capsules?|doses?|daily|prescribed|iu|refill\w*)\b", re.IGNORECASE)
_MEASURED = re.compile(r"\b(?:was|were|level|levels|results?|normal|abnormal|elevated|high|low|drawn|checked|measured|tested|showed)\b|\d", re.IGNORECASE)


def find(conn: sqlite3.Connection, profile: str, follow_ups: list[dict], today: date | None = None) -> list[Gap]:
    """The person's gaps, unmarked. `follow_ups` are the open ones as the Trends page lists them (`trends.open_follow_ups`)."""
    return _Finder(conn, profile, follow_ups, today or date.today()).run()


def coverage(conn: sqlite3.Connection, profile: str) -> dict[str, int]:
    """What the search can't see well: documents not read in yet, and those kept as a note's text alone."""
    row = conn.execute(
        """
        SELECT COALESCE(SUM((d.status IN ('inventoried', 'staged') AND d.source_kind IS NOT NULL)
                            OR (d.status = 'verified' AND d.verified_at IS NULL AND d.held_rows > 0 AND d.auto_read_rows = 0)), 0) AS unread,
               COALESCE(SUM(d.status = 'verified' AND NOT (d.verified_at IS NULL AND (d.auto_read_rows > 0 OR d.held_rows > 0)) AND (d.extractor_version LIKE 'text-note-%' OR d.extractor_version LIKE 'page-note-%')), 0) AS notes,
               COALESCE(SUM(d.status = 'verified' AND NOT (d.verified_at IS NULL AND (d.auto_read_rows > 0 OR d.held_rows > 0))), 0) AS documents
        FROM documents d JOIN profiles p USING (profile_id) WHERE p.token = ?
        """, (profile,)).fetchone()
    return {k: row[k] for k in ("unread", "notes", "documents")}


# ---- the owner's marks --------------------------------------------------------------------------------------------


def _target(ev: dict) -> bool:
    """Whether the event names a gap and a status, as `mark` writes them."""
    kind, doc_id = ev.get("gap"), ev.get("doc_id")
    if kind not in GAPS or ev.get("status") not in STATUSES or not isinstance(doc_id, str) or not re.fullmatch(DOC_ID, doc_id):
        return False
    return isinstance(ev.get("row_key" if kind == FOLLOW_UP else "subject"), str)


def apply_marks(root: Path, conn: sqlite3.Connection, profile: str, gaps: list[Gap]) -> list[Gap]:
    """Each gap with the owner's last word on it, from the event files."""
    evs = [ev for _who, ev in events.read(root, (MARKED,), profile) if _target(ev)]
    rows = pid = None
    if any(ev["gap"] == FOLLOW_UP for ev in evs) and rowkey.by_position(conn, "follow_ups"):
        rows = rowkey.Resolver(conn, "follow_ups")
        pid = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (profile,)).fetchone()[0]
    by_row = {g.row_id: g for g in gaps if g.kind == FOLLOW_UP}
    by_subject = {(g.kind, "" if g.everywhere else g.mentions[0]["doc_id"], g.subject): g for g in gaps if g.kind != FOLLOW_UP}
    for ev in evs:
        if ev["gap"] == FOLLOW_UP:
            g = by_row.get(rows.row_id(ev, pid)) if rows else None
        else:
            g = by_subject.get((ev["gap"], "", ev["subject"])) or by_subject.get((ev["gap"], ev["doc_id"], ev["subject"]))
        if g is not None:
            g.mark, g.marked_on = ev["status"], str(ev.get("ts") or "")
    return gaps


def pick(gaps: list[Gap], key: str) -> Gap:
    """The gap a form names, among those the page would list now."""
    for g in gaps:
        if key and g.key == key:
            return g
    raise UserError("that item isn't one the page lists now")


def mark(root: Path, profile: str, machine: str, gap: Gap, status: str, now: str | None = None) -> dict:
    """Append the owner's mark on a gap. Only the page calls it."""
    if status not in STATUSES or status == gap.mark:
        raise UserError("choose have it, asked for it or not needed")
    if gap.kind == FOLLOW_UP and not gap.row_key:
        raise UserError(rowkey.STALE)
    event = events.new(MARKED, now, gap=gap.kind, doc_id=gap.mentions[0]["doc_id"], subject=gap.subject or None, row_key=gap.row_key or None, status=status)
    events.append(root, profile, machine, event)
    return event


# ---- the request --------------------------------------------------------------------------------------------------


def draft(gap: Gap, who: dict[str, str], doc_label: str) -> dict[str, str]:
    """A letter and a shorter portal message asking for the gap. What isn't known is a blank line to fill in: the
    place that did the study is never in the record, so only the document that mentions it is named."""
    m = gap.mentions[0]
    dated = f"{gap.when} (year: {BLANK})" if gap.when_partial else gap.when or BLANK
    if gap.kind == REFERRAL:
        what, span = f"the visit notes from {gap.subject}", f"Dates: from {gap.since or BLANK} to {BLANK}"
    elif gap.kind == STUDY:
        what, span = f"the report of this test: {gap.title}", f"Date of the test: {dated}"
    else:
        what, span = f"the results or notes for this follow-up: \"{m['line']}\"", f"Dates: from {m['doc_date'] or BLANK} to {BLANK} (it was due by {gap.when})"
    named = f"It is mentioned in this document: {doc_label}, from {m['facility'] or BLANK}."
    letter = "\n".join([
        f"To: {BLANK}", f"Date: {BLANK}", "", "Subject: Request for a copy of my records", "", "Hello,", "", f"Please send me a copy of {what}.", span,
        f"Where it was done: {BLANK}", named, "", f"Name: {who.get('name') or BLANK}", f"Date of birth: {who.get('birth_date') or BLANK}",
        f"Please send it to: {BLANK}", "", "Thank you,", who.get("name") or BLANK])
    message = "\n".join([f"Hello, please send me a copy of {what}.", span, f"Where it was done: {BLANK}", named, "Thank you,", who.get("name") or BLANK])
    return {"letter": letter, "message": message}
