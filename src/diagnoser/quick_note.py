"""A phone "Quick note" read into a check-in's fields by plain rules: no AI call, no network (`phone_queue.py` shows the draft).

`read` takes the note's text and gives four fields, each None when the rules aren't sure. What isn't placed stays
in the note's text, which the draft shows whole. The owner edits and confirms the draft, so a rule leaves a field
empty rather than guess. The same text and lists always give the same draft.

The note is cut into clauses at commas, stops, new lines, dashes with spaces round them, and "but". A clause with a
question mark gives nothing. Words are compared without case, accents or a plural "s".

- **issue**: one of the person's own active issue titles. Every word of the title that isn't a side or a general word
  ("pain", "after") must be in the note. No issue is drafted when two titles fit equally well, when the note gives
  another side or names a part of the body the title doesn't, when it negates the word ("not the knee"), when it
  leaves out a side while another issue shares the word, or when the title that fits is a closed issue's.
- **severity**: the only number out of ten: "5/10", "5 out of 10", "five out of ten", a whole number from 0 to 10.
  The word before it, whatever comma or stop lies between, must be one of a title's words, a part of the body or a word for
  pain or how bad it is ("sharp", "level"), unless the note opens with the score. The rules can't tell a medicine from
  another word, so "Norco 5/10" and "percocet, 5/10" are left alone, as are "on 5/10", "not 5/10" and "to 5/10". So
  are a second number like it, a range, a date, a unit or an unknown word after it ("5/10 percocet"), and a clause about another day or an appointment.
- **triggers**: the Form's known words (each body system's suggestions and the person's own) that follow "after",
  "from", "with" and the like, unless the clause is negated, says it got better, or says what was taken.
- **treatment**: what follows "took", "tried", "used" or "applied", as written, up to the clause's end or the next
  "after", "for", "because". "took the stairs", "tried to run" and "didn't take" give nothing.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from diagnoser import history_form
from diagnoser.scrub import MASK, fold

_TREATMENT_MAX = 100

_WORD = re.compile(rf"{re.escape(MASK)}|[^\W_]+(?:['’][^\W_]+)*", re.IGNORECASE)
_CUT = re.compile(r"(?:,(?![0-9])|[;!?\n()]|\.(?![0-9])|\s[-–—]+\s|—|\bbut\b)", re.IGNORECASE)
_NUMBERS = ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")
_SLASH = re.compile(r"(?P<n>[0-9]+(?:[.,][0-9]+)?)\s*/\s*(?P<of>[0-9]+(?:[.,][0-9]+)?)(?P<more>\s*/\s*[0-9]+)?")
_SPOKEN = re.compile(rf"\b(?P<n>[0-9]+(?:[.,][0-9]+)?|{'|'.join(_NUMBERS)})\s+(?:out\s+)?of\s+(?:10|ten)\b", re.IGNORECASE)
_FRACTIONS = {("1", "2"), ("1", "3"), ("2", "3"), ("1", "4"), ("3", "4")}  # half a tablet: neither a score nor a date


def _norm(word: str) -> str:
    w = fold(word).casefold().replace("’", "'")
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else {"lower": "low"}.get(w, w)


def _set(words: str) -> frozenset[str]:
    return frozenset(map(_norm, words.split()))


_ARTICLES = _set("a an the my")
_SIDES = _set("left right both bilateral")
_LINK_WORDS = _ARTICLES | _set("in on of and or with at after before when while during from to for by is it")
_PAIN = _set("pain painful ache aches aching achy sore soreness hurt hurts hurting stiff stiffness tight tightness chronic flare flares "
             "flared issue problem trouble")
_BODY = _set("knee hip back neck shoulder elbow wrist hand finger thumb ankle foot feet heel toe leg thigh calf shin arm forearm head "
             "jaw chest stomach belly groin glute hamstring quad tendon eye ear throat rib spine")
_NEGATORS = _set("not no never without nothing none isnt wasnt dont didnt doesnt cant couldnt wont havent hasnt aint nor hardly forgot")
_OTHER_DAY = _set("yesterday last ago earlier was were usually normally previously before previous tomorrow next until since "
                  "goal target hope hoping aim if expect expected would could should")
_WHOLE_NOTE_PAST = _set("yesterday last ago tomorrow")  # these count wherever in the note they stand
_EVENTS = _set("mri xray scan ultrasound appointment appt visit surgery injection procedure date dated dob born follow followup "
               "doctor dr refill prescription rx monday tuesday wednesday thursday friday saturday sunday mon tue tues wed thu thurs fri "
               "january february march april june july august september october november december jan feb mar apr jun jul aug sep sept "
               "oct nov dec")
_UNITS = _set("mg mcg g ml iu unit units tablet tablets tab tabs pill pills cap caps capsule capsules dose doses drop drops puff puffs "
              "rep reps set sets day days night nights week weeks month months time times minute minutes min mins hour hours hr hrs "
              "mile miles km percent session sessions people")
_SCORE_FILLERS = _ARTICLES | _set("about around approximately roughly is it it's its at of now today tonight still just only currently feels "
                                  "feeling felt like rated this morning afternoon evening really pretty very")
_SCORE_WORDS = _PAIN | _BODY | _set("severity level score rating rated intensity bad badly worse better awful mild moderate severe") | frozenset(
    w for s in history_form.SYSTEMS for c in s.character for w in map(_norm, c.split()))
_TRIGGER_WORDS = frozenset(w for s in history_form.SYSTEMS for t in s.triggers for w in map(_norm, t.split()))
_SCORE_NEXT = _set("after with when today now and this from on in at while tonight because due still all again i it is felt feel feels feeling "
                   "took tried used applied swollen swelling no not then or to maybe")
_RANGE_WORDS = _set("to or then now maybe and down up not no later")
_CAME = _set("came come comes coming went go goes going got get getting")
_CUES = _set("after from when while during with by on because due")
_BETTER = _set("better easier helped helps help eased eases ease relief relieved improved fine ok okay good gone settled "
               "skip skipped skipping avoid avoided avoiding")
_TAKING = _set("took tried used applied")
_NOT_ME = _set("he she they we you wife husband son daughter mom dad partner it that this which was were be been being get got to")
_TAKING_UNSURE = _NEGATORS | _set("almost nearly should could would wish")
_TIMED = _set("if before after when until since")  # "after I took ibuprofen": what happened then isn't what was tried for it
_TREATMENT_ENDS = _NEGATORS | _set("after when while during because due before for so then which since until helped helps")
_AND_ENDS = _TAKING | _set("it i that now still then felt feel went is was")
_NOT_TREATMENT = _set("to off it time place part care over up out fall step turn break while age ages day hour minute trip that this them me him her long longer kid kids child children dog nap "
                      "stair stairs walk walking run running drive bus train tumble")


@dataclass(frozen=True)
class Issue:
    issue_id: str
    title: str
    active: bool = True


@dataclass(frozen=True)
class Draft:
    issue_id: str | None = None
    severity: int | None = None
    triggers: str | None = None
    treatment: str | None = None


@dataclass(frozen=True)
class _Word:
    norm: str
    start: int
    end: int


def _words(text: str, start: int = 0, end: int | None = None) -> list[_Word]:
    return [_Word(_norm(m.group()), m.start(), m.end()) for m in _WORD.finditer(text, start, len(text) if end is None else end)]


def _timed(lead: list[str]) -> bool:
    """Whether the words before "took" end in "after", or "after I"."""
    return bool(lead) and (lead[-1] in _TIMED or (len(lead) > 1 and lead[-1] in ("i", "i've", "ive") and lead[-2] in _TIMED))


def _negates(word: str) -> bool:
    return word in _NEGATORS or word.endswith("n't")


def _clauses(text: str) -> list[tuple[int, int]]:
    """The (start, end) of each clause that asks nothing."""
    out, at = [], 0
    for m in _CUT.finditer(text):
        if m.group() != "?":
            out.append((at, m.start()))
        at = m.end()
    return [*out, (at, len(text))]


# ---- issue ----------------------------------------------------------------------------


def _both(sides: set[str]) -> set[str]:
    """Side words as left and right."""
    return {s for w in sides for s in (("left", "right") if w in ("both", "bilateral") else (w,))}


def _title_words(title: str) -> tuple[set[str], set[str], set[str]]:
    """A title's (own words, general pain words, sides)."""
    words = {w.norm for w in _words(title)} - _LINK_WORDS
    return words - _SIDES - _PAIN, words & _PAIN, _both(words & _SIDES)


def _said(words: list[_Word]) -> list[str]:
    """The note's words for matching a title, less the "back" of "came back" and "back to work"."""
    out = []
    for n, w in enumerate(words):
        if w.norm == "back" and ((n and words[n - 1].norm in _CAME)
                                 or (n + 1 < len(words) and words[n + 1].norm in _set("to from home again"))):
            continue
        out.append(w.norm)
    return out


def _issue(text: str, issues: Iterable[Issue]) -> str | None:
    words = _words(text)
    have = set(_said(words))
    sides = _both(have & _SIDES)
    fits: list[tuple[Issue, set[str], set[str], set[str]]] = []  # (issue, own words, all matched words, its sides)
    near: list[tuple[Issue, set[str]]] = []  # the others that share a word: (issue, the shared words)
    for issue in issues:
        own, pain, its = _title_words(issue.title)
        if not own & have:
            continue
        other_side = bool(its and sides - its)
        if own <= have and not other_side:
            fits.append((issue, own, own | (pain & have) | (its & sides), its))
        else:
            near.append((issue, set() if other_side else own & have))
    best = [f for f in fits if all(f is g or f[2] > g[2] for g in fits)]
    if len(best) != 1:
        return None
    issue, own, _matched, its = best[0]
    if any(part >= own for _i, part in near):
        return None  # another title holds the same word and more: "elbow" for "Elbow pain" and "Tennis elbow"
    if its and not sides and len(fits) + len(near) > 1:
        return None
    if not issue.active or (have & _BODY) - own:
        return None
    for start, end in _clauses(text):
        clause = [w.norm for w in _words(text, start, end)]
        if any(w in own and any(map(_negates, clause[max(0, n - 2):n])) for n, w in enumerate(clause)):
            return None
    return issue.issue_id


# ---- severity -------------------------------------------------------------------------


def _scorelike(text: str) -> list[re.Match]:
    """Every "n/m" that could be a score or a date, and every "n out of ten"."""
    def small(m: re.Match) -> bool:  # a blood pressure or a month and year is neither
        return max(float(m[k].replace(",", ".")) for k in ("n", "of")) <= 31

    out = [m for m in _SLASH.finditer(text) if (m["n"], m["of"]) not in _FRACTIONS and (m["more"] or small(m))]
    return out + list(_SPOKEN.finditer(text))


def _is_number(word: str) -> bool:
    return word[0].isdigit() or word in _NUMBERS


def _severity(text: str, issues: Iterable[Issue], medicines: frozenset[str]) -> int | None:
    found = _scorelike(text)
    if len(found) != 1:
        return None
    m = found[0]
    raw = m["n"].casefold()
    n = _NUMBERS.index(raw) if raw in _NUMBERS else int(raw) if re.fullmatch(r"0|[1-9][0-9]?", raw) else None
    spoken = m.re is _SPOKEN
    if n is None or n > 10 or (not spoken and (m["of"] != "10" or m["more"])):
        return None
    rest = text[m.end():]
    if re.search(r"[\w./:$#+<>=≤≥–-]$", text[:m.start()]) or re.match(r"\w|\s*[%:<>→]|\.[0-9]|\s*[-–](?!\s)", rest):
        return None
    clause = next(((s, e) for s, e in _clauses(text) if s <= m.start() and m.end() <= e), None)
    if clause is None:
        return None
    before, after = _words(text, clause[0], m.start()), _words(text, m.end(), clause[1])
    if any(_negates(w.norm) for w in before) or any(w.norm in _OTHER_DAY | _EVENTS for w in [*before, *after]):
        return None
    if re.search(r"\bused to\b", text[slice(*clause)], re.IGNORECASE):
        return None
    if any(w.norm in _WHOLE_NOTE_PAST for w in _words(text)):
        return None
    fine = _SCORE_WORDS | _SIDES | {w for i in issues for w in _title_words(i.title)[0]}
    earlier = [w for w in _words(text, 0, m.start()) if w.norm not in _SCORE_FILLERS]
    lead = [w.norm for w in earlier]
    if lead and (lead[-1] not in fine - _LINK_WORDS - _UNITS - _EVENTS or lead[-1] in medicines or _is_number(lead[-1])):
        return None
    if earlier:  # "no migraine. 5/10": the word before is negated in its own clause
        start = max((s for s, _e in _clauses(text) if s <= earlier[-1].start), default=0)
        if any(_negates(w.norm) for w in _words(text, start, earlier[-1].start)):
            return None
    else:  # the note opens with the score, so what follows decides, whatever comma lies between ("5/10, percocet")
        after = after or _words(text, m.end())
    if after:
        nxt = after[0].norm
        if nxt in _UNITS or nxt in medicines or nxt not in fine | _TRIGGER_WORDS | _SCORE_NEXT | _ARTICLES:
            return None
    for w in _words(text, m.end()):  # "5/10, now 3", "5/10 or 6"
        if w.norm not in _RANGE_WORDS:
            if _is_number(w.norm):
                return None
            break
    return n


# ---- triggers and treatment -----------------------------------------------------------


def _triggers(text: str, known: Iterable[str]) -> str | None:
    phrases = []
    for k in known:
        key = tuple(w.norm for w in _words(k) if w.norm not in _ARTICLES)
        if key and MASK not in k:
            phrases.append((key, k))
    phrases.sort(key=lambda p: -len(p[0]))  # the longest first; `sort` is stable, so the person's own spelling goes first
    out: list[str] = []
    for start, end in _clauses(text):
        words = [w.norm for w in _words(text, start, end) if w.norm not in _ARTICLES]
        words = words[:next((n for n, w in enumerate(words) if w in _TAKING), None)]  # "took ibuprofen after stairs" names no trigger
        cue = next((n for n, w in enumerate(words) if w in _CUES), None)
        if cue is None or any(w in _BETTER or _negates(w) for w in words):
            continue
        n = cue + 1
        while n < len(words):
            hit = next(((key, k) for key, k in phrases if tuple(words[n:n + len(key)]) == key), None)
            if hit and hit[1] not in out:
                out.append(hit[1])
            n += len(hit[0]) if hit else 1
    return ", ".join(out) or None


def _treatment(text: str) -> str | None:
    out: list[str] = []
    for start, end in _clauses(text):
        words = _words(text, start, end)
        for n, w in enumerate(words):
            lead = [p.norm for p in words[:n]]
            if w.norm not in _TAKING or (lead and lead[-1] in _NOT_ME) or _timed(lead):
                continue
            if any(p in _TAKING_UNSURE or _negates(p) for p in lead):
                continue
            stop = n + 1
            while stop < len(words):
                v = words[stop].norm
                if v in _TREATMENT_ENDS or v.endswith("n't") or v in _TAKING:
                    break
                if v == "and" and (stop + 1 == len(words) or words[stop + 1].norm in _AND_ENDS or words[stop + 1].norm in _TREATMENT_ENDS):
                    break
                stop += 1
            thing = words[n + 1:stop]
            if not thing:
                continue
            phrase = " ".join(text[thing[0].start:thing[-1].end].split())
            said = [t.norm for t in thing if t.norm not in _ARTICLES]
            if (not said or said[0] in _NOT_TREATMENT or said[-1] in _NOT_TREATMENT or said[-1] in _BODY or MASK in phrase
                    or len(phrase) > _TREATMENT_MAX or _scorelike(phrase)):
                continue
            if phrase not in out:
                out.append(phrase)
    joined = ", ".join(out)
    return joined if 0 < len(joined) <= _TREATMENT_MAX else None


def read(text: str, issues: Iterable[Issue], known: Iterable[str], medicines: Iterable[str] = ()) -> Draft:
    """The draft of a note: `issues` are the person's own (closed ones too, so a note that could mean one isn't put on
    another), `known` the trigger words the Form offers, the person's own first, and `medicines` the names on their log."""
    issues, known = list(issues), list(known)
    meds = frozenset(w.norm for name in medicines for w in _words(name) if not _is_number(w.norm))
    return Draft(_issue(text, issues), _severity(text, issues, meds), _triggers(text, known), _treatment(text))
