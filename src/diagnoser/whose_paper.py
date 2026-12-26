"""Whose name and birth date a paper prints, against this person's and the rest of the household's. All on this computer.

A paper can land in the wrong records: post for a sister, a parent's result in the same folder. `checks.check_wrong_person`
knows only the names listed for this household, so a relative who isn't one of its people passed without a word. This looks
at what the paper prints beside "Patient", "Name" and "Date of birth" instead, and says when that isn't this person.

It is built to stay quiet, since a notice on every paper is a notice nobody reads:

- Only the patient's own label counts, or a line with nothing but a name near the top. A doctor's, a lab's, a contact's or
  a relative's name is no reason.
- Initials, middle names, short forms ("Bob"), accents, titles and "SURNAME, First" are the same name. A first name of
  theirs with another surname is taken for a married one. A birth date that is theirs settles a name that isn't listed.
- Without a full name on the privacy list, only the birth date is compared.

What it keeps holds no name and no date: the reasons, the profile tokens it fits, and a mark (`key`) by which the same
printed name is known again after "Yes, it's mine".
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from diagnoser import scrub

FIRST_NAME = "first_name"  # the person's surname with another first name
OTHER_NAME = "other_name"  # another name altogether
BIRTH_DATE = "birth_date"  # another birth date
REASONS = (FIRST_NAME, OTHER_NAME, BIRTH_DATE)
FIELD = "paper_name"  # in the staging file
CHECKED = "name_looked_at"  # there too: the page was compared with the person, whatever came of it
TOP_LINES = 14  # where a line that is only a name is taken for the patient's

_TITLES = frozenset("mr mrs ms miss mx master sir madam herr frau hr fr mme mlle monsieur madame sr sra srta sig signora signor dhr mevr mw jr sen iii ii".split())
_PARTICLES = frozenset("van von der den de del della di da dos du la le ten ter zu zum of al el bin ibn".split())
_NOT_NAMES = frozenset("""
    date dob born birth birthday birthdate geb geburtsdatum geboren sex gender geschlecht male female mann frau unisex adult child age alter years yrs
    collected collection received reported report reference ref ordered ordering requested requesting doctor dr physician provider clinician gp arzt
    mrn id no nr nhs number phone tel telephone mobile fax email address adresse street account acct insurance insurer versicherung plan policy
    lab laboratory labor sample specimen probe page seite of ward room bed unit status visit encounter admission admitted discharge discharged
    information info leaflet portal copy details detail summary history instructions education name first last middle surname given family
    medical health healthcare care clinic clinics hospital hospitals centre center practice pharmacy department dept office group services service trust
    reports report denies states complains feels says presents seen has was is wishes consent test tests result results unknown none not na anonymous
    signature signed statement notes note comments comment appointment letter medication medications medicines allergies allergy diagnosis language race
    ethnicity marital occupation location facility site class type time am pm fasting nonfasting patient patients patientin patienten client member self
    road avenue lane drive square valley park house building floor suite road north south east west university college institute school city county state
""".split())
_LABEL = re.compile(
    r"\b(?:(?P<named>(?:patient|pat|pt|client)(?:en|in|s)?['’]?s?[ .]*(?:full[ ]|last[ ]|legal[ ])?names?|names?[ ](?:of|des|der)[ ](?:the[ ])?patient(?:en|in)?s?|nom[ ]du[ ]patient)"
    r"|(?P<who>patient(?:in|e)?|pat\.|pt\.?|paciente|paziente|client))(?![\w'’])\s*(?P<colon>[:：|]|\s-\s)?",
    re.IGNORECASE)
_PLAIN_LABEL = re.compile(r"^\W*(?:(?:full\s)?name|re|regarding|betreff|betr\.?|concerning)\s*[:：|]\s*", re.IGNORECASE)
_BORN = re.compile(
    r"(?<!\w)(?:date\s+of\s+birth|birth\s*date|birthday|d\.?\s?o\.?\s?b\.?(?!\w)|geburtsdatum|geb\.(?:\s*(?:am|datum))?|geboren(?:\s+am)?|n[ée]e?\s+le|date\s+de\s+naissance|"
    r"fecha\s+de\s+nacimiento|data\s+di\s+nascita|data\s+de\s+nascimento|geboortedatum|(?P<born>born)(?:\s+on)?(?=\s*[:\d]))", re.IGNORECASE)
# Words before a label, or on a line, that make it somebody else's.
_RELATIVE = re.compile(
    r"\b(?:bab(?:y|ies)|child(?:ren)?|infant|newborn|twin|boy|girl|son|daughter|mother|father|mum|mom|dad|parent|guardian|spouse|wife|husband|partner|sister|brother|sibling|"
    r"guarantor|subscriber|insured|policy\s*holder|policyholder|donor|carer|caregiver|next\s+of\s+kin|emergency|contact|relative|relation|kind|mutter|vater|ehe\w+|versicherte\w*)\b",
    re.IGNORECASE)
_STAFF = re.compile(
    r"\b(?:drs?|prof(?:essor)?|doctor|physician|surgeon|consultant|m\.?d|d\.?o|ph\.?d|r\.?n|n\.?p|p\.?a|frcp|mrcp|mbbs|facp|gp|provider|clinician|nurse|practitioner|director|"
    r"pharmacist|technician|ordered|ordering|requested|referr\w+|referring|attending|signed|reviewed|verified|authori[sz]ed|dictated|sincerely|regards|cc|copy|arzt|ärztin|"
    r"clinic|hospital|centre|center|lab(?:s|oratory)?|labor|practice|praxis|pharmacy|medical|llc|inc|ltd|gmbh)\b",
    re.IGNORECASE)
_WORD = re.compile(r"[^\W\d_](?:[^\W\d_]|['’.\-](?=[^\W\d_]))*\.?")
_DAY = re.compile(
    r"(?<!\d)(?:(?P<y>\d{4})[-/.](?P<m>\d{1,2})[-/.](?P<d>\d{1,2})|(?P<a>\d{1,2})\s?[-/.]\s?(?P<b>\d{1,2})\s?[-/.]\s?(?P<yy>\d{4}|\d{2})"
    r"|(?P<d1>\d{1,2})(?:st|nd|rd|th|\.)?[\s\-./]*(?P<mon1>[^\W\d_]{3,10})\.?,?[\s\-./]*(?P<y1>\d{4}|\d{2})"
    r"|(?P<mon2>[^\W\d_]{3,10})\.?\s*(?P<d2>\d{1,2})(?:st|nd|rd|th)?,?\s+(?P<y2>\d{4}))(?!\d)")
_MONTHS = {name: i for i, names in enumerate((
    "jan ene gen januar janv", "feb fev fév febr", "mar mär mrz mrt maa", "apr abr avr", "may mai mei mag", "jun juin giu", "jul juil lug", "aug ago aoû aou",
    "sep set", "oct okt out ott", "nov", "dec dez déc dic"), start=1) for name in names.split()}
_SHORT = [frozenset(s.split()) for s in (
    "william bill will billy willy liam", "robert bob rob bobby robbie bert", "richard dick rick rich ricky", "elizabeth elisabeth liz beth betty lizzie eliza elsie libby lisa",
    "margaret margarethe marguerite peggy maggie meg greta gretchen marge", "john jack johnny jon johannes hans", "edward ted ed eddie ned", "james jim jimmy jamie", "michael mike mick mickey",
    "katherine catherine kathryn katharina kate kathy cathy katie kitty karen", "anthony tony", "charles charlie chuck karl", "henry harry hank heinrich", "mary molly polly maria marie",
    "sarah sally sara", "ann anne anna annie nancy hannah", "patricia pat patty tricia trish", "patrick pat paddy", "theodore ted theo", "joseph joe josef sepp", "thomas tom tommy",
    "stephen steven steve stefan", "dorothy dot dolly", "alexander alex sandy sascha xander", "alexandra alex sandra sandy", "eleanor nell ellie nora", "helen nell ellen helena",
    "andrew andy drew andreas", "lawrence larry laurence", "gerald gerry jerry", "deborah debbie deb debra", "susan sue suzie susanne", "rebecca becky", "victoria vicky tori",
    "francis frank", "frances fran francesca", "abigail gail abby", "christine christina tina chris", "albert bert al", "herbert bert herb", "geoffrey jeffrey jeff geoff",
    "philip phillip phil", "matthew matt matthias", "jennifer jenny jen", "jessica jess", "penelope penny", "veronica ronnie", "ronald ron ronnie", "antonia toni")]


@dataclass(frozen=True)
class Person:
    """What is known of one of the household. `names`: the full names listed, folded, each as its words; `loose`: single
    names, which could be a first name or a surname."""

    names: tuple[tuple[str, ...], ...] = ()
    loose: frozenset[str] = frozenset()
    born: date | None = None
    birth_year: int | None = None

    @property
    def surnames(self) -> frozenset[str]:
        return frozenset(p for n in self.names for p in _parts(n[-1]))

    @property
    def given(self) -> frozenset[str]:
        return frozenset(p for n in self.names for w in n[:-1] for p in _parts(w))


@dataclass(frozen=True)
class Found:
    """What a paper prints about whose it is."""

    why: tuple[str, ...] = ()
    like: tuple[str, ...] = ()  # the others in this household it fits, as profile tokens
    own: bool = False  # the patient's name on it is this person's, in full
    key: str = ""

    def staged(self) -> dict | None:
        """The block kept in the staging file, or None when there is nothing to ask."""
        return {"why": list(self.why), "like": list(self.like), "key": self.key} if self.why else None


@dataclass
class _Named:
    tokens: list[str] = field(default_factory=list)  # folded words, in the order printed
    surname_first: bool = False
    sure: bool = False  # behind a patient label with a colon, so a name of nobody here counts too
    shown: str = ""  # as printed


def _fold(text: str) -> str:
    return scrub.fold(text).casefold()


def _parts(word: str) -> list[str]:
    """A double name counts as a whole and by its halves."""
    return [word, *(p for p in word.split("-") if len(p) > 1)] if "-" in word else [word]


def _name_words(raw: str) -> tuple[str, ...]:
    """The words of a listed name, surname last."""
    head, comma, tail = raw.partition(",")
    if comma and tail.strip():
        raw = f"{tail} {head}"
    words = [w.strip(".'’") for w in _fold(raw).replace("’", "'").split()]
    return tuple(w for w in words if w and w not in _TITLES and w not in _PARTICLES and re.search(r"[^\W\d_]", w))


def people(root: Path) -> dict[str, Person]:
    """Everybody of this household: the names on the privacy list and in the profile, and the birth date."""
    try:
        listed = scrub.load_identities(root / "private" / "identities.json").get("profiles") or {}
    except Exception:  # noqa: BLE001 - whoever reads a paper has already refused to go on without it
        listed = {}
    try:
        profiles = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles") or {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError):
        profiles = {}
    out = {}
    for token in sorted({*listed, *profiles}):
        info = profiles.get(token) if isinstance(profiles.get(token), dict) else {}
        raw = [*((listed.get(token) or {}).get("names") or []), str(info.get("display_name") or "")]
        words = [w for w in map(_name_words, raw) if w]
        try:
            born = date.fromisoformat(str(info.get("birth_date") or ""))
        except ValueError:
            born = None
        year = info.get("birth_year")
        out[token] = Person(
            names=tuple(dict.fromkeys(w for w in words if len(w) > 1)),
            loose=frozenset(w[0] for w in words if len(w) == 1),
            born=born, birth_year=born.year if born else year if isinstance(year, int) and not isinstance(year, bool) else None)
    return out


# ---- the names -----------------------------------------------------------------


def _close(a: str, b: str) -> bool:
    """One letter read wrongly, as a scan does."""
    if abs(len(a) - len(b)) > 1 or min(len(a), len(b)) < 5:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b, strict=True)) <= 1
    short, long = sorted((a, b), key=len)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _same_first(printed: str, own: str, scan: bool) -> bool:
    if printed == own or (scan and _close(printed, own)):
        return True
    short, long = sorted((printed, own), key=len)
    if len(short) >= 3 and long.startswith(short) and (len(long) - len(short) >= 2 or long == f"{short}h"):
        return True  # "Alex" and "Alexander", but not "Paul" and "Paula"
    return any(printed in s and own in s for s in _SHORT)


def _same_last(printed: str, own: str, scan: bool) -> bool:
    return printed == own or (scan and _close(printed, own)) or (len(printed) >= 6 and own.startswith(printed))


def _fits(name: _Named, person: Person, scan: bool) -> tuple[bool, bool, bool]:
    """(first name, only an initial of it, surname): what of a printed name is this person's."""
    words = [p for t in name.tokens for p in _parts(t)]
    last = any(_same_last(w, s, scan) for w in words for s in person.surnames)
    firsts = [w for w in words if not any(_same_last(w, s, scan) for s in person.surnames) or w in person.given]
    full = any(_same_first(w, g, scan) for w in firsts if len(w) > 1 for g in person.given | person.loose)
    initial = not full and any(len(w) == 1 and g.startswith(w) for w in firsts for g in person.given | person.loose)
    return full, initial, last


def _exactly(name: _Named, person: Person) -> bool:
    return any(set(name.tokens) == set(n) for n in person.names)


def _value(text: str) -> _Named:
    """The name at the start of a text, up to the next label, number or ordinary word."""
    text = text.replace("*", " ").replace("_", " ").strip(" \t:|-–—")
    cut = re.search(r"[\d;|()\[\]\t]|\s{3,}", text)
    text = text[:cut.start()] if cut else text
    head, colon, _ = text.partition(":")
    words = list(_WORD.finditer(head))
    if colon and words:  # the word before a colon is the next label
        words.pop()
    out = _Named()
    for m in words:
        gap = head[(words[words.index(m) - 1].end() if words.index(m) else 0):m.start()]
        raw = m.group().strip(".")
        word = _fold(raw).replace("’", "'")
        if word in _NOT_NAMES or re.search(r"[^\s,.*'\"]", gap) or (raw[0].islower() and word not in _PARTICLES):
            break
        if "," in gap:
            if len(out.tokens) not in (1, 2) or out.surname_first:
                break
            out.surname_first = True
        if word in _TITLES or word in _PARTICLES:
            continue
        out.tokens.append(word)
        out.shown = " ".join(head[words[0].start():m.end()].split())
        if len(out.tokens) == 5:
            break
    return out


def _somebody_elses(lines: list[str], i: int) -> bool:
    """Whether line `i` stands in a block about another person, such as one headed "Emergency contact"."""
    if _LABEL.search(lines[i]):
        return False
    for line in reversed(lines[max(0, i - 4):i]):
        if _LABEL.search(line):
            return False
        if len(line) <= 60 and not line.rstrip().endswith(".") and _RELATIVE.search(line):
            return True
    return False


def _labelled(lines: list[str]) -> list[_Named]:
    """The names printed as the patient's."""
    out = []
    for i, line in enumerate(lines):
        below = lines[i + 1] if i + 1 < len(lines) else ""
        for m in _LABEL.finditer(line):
            if _RELATIVE.search(line[:m.start()]):
                continue
            rest = line[m.end():]
            name = _value(rest)
            colon = bool(m["colon"])
            if not name.tokens and (colon or m["named"] or not rest.strip()) and not re.search(r"\w", rest.split("  ")[0] if colon else ""):
                name = _value(below)  # the label heads a column, or stands on a line of its own
                if ":" in below:
                    name = _Named()
            if name.tokens:
                name.sure = colon or bool(m["named"])
                out.append(name)
        if m := _PLAIN_LABEL.match(line):
            rest = line[m.end():]
            if not _STAFF.search(rest) and not _RELATIVE.search(line) and not _somebody_elses(lines, i) and (name := _value(rest if rest.strip() else below)).tokens:
                out.append(name)
    return out


def _alone(lines: list[str]) -> list[_Named]:
    """Lines near the top that are nothing but a name, as an address or a letter's heading has them."""
    out = []
    for line in [s for s in lines if s.strip()][:TOP_LINES]:
        if _STAFF.search(line) or _RELATIVE.search(line) or re.search(r"[\d:;|()@/]", line):
            continue
        words = _WORD.findall(line)
        name = _value(line)
        real = [w for w in words if _fold(w.strip(".")) not in _TITLES | _PARTICLES]
        if 2 <= len(name.tokens) <= 4 and len(name.tokens) == len(real):
            out.append(name)
    return out


# ---- the birth dates -------------------------------------------------------------


def _days(text: str, *, first: bool = True) -> list[set[date]]:
    """Each date in a text, as every day it can be read as."""
    out = []
    for m in _DAY.finditer(text):
        if m["y"]:
            ways = [(m["y"], int(m["m"]), int(m["d"]))]
        elif m["a"]:
            ways = [(m["yy"], int(m["b"]), int(m["a"])), (m["yy"], int(m["a"]), int(m["b"]))]
        else:
            word = _fold(m["mon1"] or m["mon2"])
            month = next((n for name, n in _MONTHS.items() if word.startswith(_fold(name))), None)
            ways = [(m["y1"] or m["y2"], month, int(m["d1"] or m["d2"]))] if month else []
        read = set()
        for year, month, day in ways:
            for full in ([int(year)] if len(year) == 4 else [1900 + int(year), 2000 + int(year)]):
                try:
                    read.add(date(full, month, day))
                except ValueError:
                    continue
        if read:
            out.append(read)
            if first:
                break
    return out


def _births(lines: list[str]) -> list[set[date]]:
    """The dates printed as the patient's birth date, each as every day it can be read as."""
    out = []
    for i, line in enumerate(lines):
        for m in _BORN.finditer(line):
            before = line[:m.start()]
            if _RELATIVE.search(before) or (m["born"] and not re.search(r"^\W*$|\bpatient", before, re.IGNORECASE)):
                continue
            if _somebody_elses(lines, i):
                continue
            rest = line[m.end():]
            if close := _days(rest[:40]):
                out += close
            elif i + 1 < len(lines) and not _BORN.search(lines[i + 1]):
                below = _days(lines[i + 1], first=False)
                if len(below) == 1:
                    out += below
    return out


def _is(day: set[date], person: Person) -> bool:
    return person.born in day if person.born else any(d.year == person.birth_year for d in day)


def _nearly(day: set[date], person: Person) -> bool:
    """One digit read wrongly."""
    return person.born is not None and any(sum(a != b for a, b in zip(d.isoformat(), person.born.isoformat(), strict=True)) <= 1 for d in day)


# ---- the check ----------------------------------------------------------------------


def _mark(profile: str, names: list[_Named], births: list[set[date]]) -> str:
    said = json.dumps([profile, sorted({" ".join(sorted(n.tokens)) for n in names}), sorted({min(b).isoformat() for b in births})])
    digits = hashlib.sha256(said.encode()).hexdigest()[:20]
    return "".join(chr(ord("g") + int(c, 16)) for c in digits)  # letters only: no run of digits an identifier could be in


def look(lines: Iterable[str], profile: str, known: dict[str, Person], *, scan: bool = False) -> Found:
    """What a paper of `profile`'s says about whose it is. `lines`: the paper's text as printed, row by row."""
    me = known.get(profile)
    if me is None:
        return Found()
    text = [str(line) for line in lines]
    others = {t: p for t, p in known.items() if t != profile}
    births = _births(text)
    dated = bool(births) and (me.born is not None or me.birth_year is not None)
    born_ok = dated and any(_is(b, me) for b in births)
    labelled = _labelled(text)
    names = labelled or ([n for n in _alone(text) if me.names and any(
        _same_last(w, s, scan) for w in ([n.tokens[0]] if n.surname_first else [n.tokens[0], n.tokens[-1]]) for s in me.surnames)] if me.names else [])

    def others_name(name: _Named) -> list[str]:
        return [t for t, p in others.items() if (f := _fits(name, p, scan))[0] and f[2]]

    own, weak, wrong = False, False, []
    for name in names:
        first, initial, last = _fits(name, me, scan)
        theirs = [t for t in others_name(name) if _exactly(name, others[t]) and not _exactly(name, me)]
        if theirs:  # "May Quill" is the sister on the list, whatever this person's middle name is
            wrong.append((FIRST_NAME if last else OTHER_NAME, name))
        elif first:
            own = own or last or bool(me.loose)
            weak = True
        elif initial and last:
            weak = True
        elif not me.names:
            continue
        elif last and len(name.tokens) > 1:
            wrong.append((FIRST_NAME, name))
        elif not last and ((name.sure and len(name.tokens) > 1) or others_name(name)):
            wrong.append((OTHER_NAME, name))
    why: list[str] = []
    if wrong and not own and not weak:
        like = {t for _, n in wrong for t in others_name(n)}
        first = any(k == FIRST_NAME for k, _ in wrong)
        beside = first and any(n.sure for _, n in wrong)  # it says "Patient:", so their own name elsewhere may be a contact's
        if like or not (born_ok or (not beside and _printed_in_full(text, me, scan))):
            why.append(FIRST_NAME if first else OTHER_NAME)
    else:
        like = set()
    if dated and not born_ok and not (scan and not why and any(_nearly(b, me) for b in births)):
        why.append(BIRTH_DATE)
        like |= {t for t, p in others.items() if p.born and any(_is(b, p) for b in births)}
    if not why:
        return Found(own=own)
    return Found(why=tuple(why), like=tuple(sorted(like)), own=False, key=_mark(profile, names, births))


def printed(lines: Iterable[str], known: dict[str, Person], *, scan: bool = False) -> tuple[str, tuple[str, ...]]:
    """(the patient's name as a paper prints it, whom of the household it fits), to stand beside the question whose it is.
    ("", ()) without one. A name with nothing but itself on the line counts only when it fits somebody here."""
    text = [str(line) for line in lines]

    def fits(name: _Named) -> tuple[str, ...]:
        found = {t: (_exactly(name, p), *_fits(name, p, scan)) for t, p in known.items()}
        exact = tuple(t for t, f in found.items() if f[0])
        return exact or tuple(t for t, (_, first, initial, last) in found.items() if last and (first or initial))

    labelled = [n for n in _labelled(text) if len(n.tokens) > 1]
    for name in sorted(labelled, key=lambda n: not n.sure):
        if like := fits(name):
            return name.shown, like
    if sure := [n for n in labelled if n.sure]:
        return sure[0].shown, ()
    return next(((n.shown, like) for n in _alone(text) if (like := fits(n))), ("", ()))


def _printed_in_full(lines: list[str], me: Person, scan: bool) -> bool:
    """Whether the person's own first name and surname stand together anywhere on the paper."""
    for line in lines:
        words = [_fold(w).strip(".") for w in _WORD.findall(line)]
        for i, w in enumerate(words):
            if any(_same_last(w, s, scan) for s in me.surnames) and any(
                    near in me.given for near in [*words[max(0, i - 2):i], *words[i + 1:i + 3]]):
                return True
    return False


# ---- the question on Review ------------------------------------------------------------


MINE = "mine"
SAY_FIRST = "this paper may be somebody else's. Look at the name printed on it, then pick one of the two answers at the top of this page"


def question(staging: dict) -> dict | None:
    """What a waiting paper still has to be asked about whose it is: {why, like, key}, or None."""
    block = staging.get(FIELD) if isinstance(staging.get(FIELD), dict) else {}
    listed = [t for t in staging.get("wrong_person") or [] if isinstance(t, str)]
    if block.get("said") or not (block.get("why") or listed):
        return None
    if not block.get("why") and staging.get("status") == "reopened":  # checked by a person before anybody was asked
        return None
    return {"why": [w for w in block.get("why") or [] if w in REASONS], "like": sorted({*(block.get("like") or []), *listed}), "key": block.get("key") or ""}


def known(root: Path, profile: str, key: str) -> bool:
    """Whether the same printed name and birth date were already said to be this person's, on another of their papers."""
    if not key:
        return False
    for path in sorted((root / "staging" / profile).glob("*.json")):
        try:
            raw = path.read_bytes()
            block = json.loads(raw).get(FIELD) if key.encode() in raw else None
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(block, dict) and block.get("key") == key and block.get("said") == MINE:
            return True
    return False


def asks(root: Path, profile: str, staging: dict) -> dict | None:
    """`question`, unless the answer is known from another paper. A name that fits another of the household is asked about
    every time."""
    found = question(staging)
    return None if found and not found["like"] and known(root, profile, found["key"]) else found


def answered(staging: dict) -> dict:
    """The staging block once a person said that the paper is theirs."""
    block = staging.get(FIELD) if isinstance(staging.get(FIELD), dict) else {"why": [], "like": [], "key": ""}
    return block | {"said": MINE}


def words(found: dict, me: str, names: dict[str, str]) -> list[str]:
    """What the paper prints, in plain words. No name on the paper is repeated: it is there to be looked at."""
    like = [names.get(t, t) for t in found["like"]]
    out = []
    if FIRST_NAME in found["why"]:
        out.append(f"The name on this paper has the same surname as {me}, but another first name.")
    elif OTHER_NAME in found["why"]:
        out.append(f"The name on this paper isn't {me}'s.")
    elif like and BIRTH_DATE not in found["why"]:
        out.append(f"This paper has {' and '.join(like)}'s name on it, and not {me}'s.")
        like = []
    if BIRTH_DATE in found["why"]:
        out.append(f"The birth date on it is not the one saved here for {me}." if out else f"The birth date on this paper is not the one saved here for {me}.")
    if like:
        out.append(f"It could be {' or '.join(like)}'s.")
    return out
