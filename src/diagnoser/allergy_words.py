"""Does this name an allergy? One answer, over the whole of a record and over any text.

Nothing here interprets. `named_in` reads every list of a document's record and returns each place that uses a word of an
allergy or a reaction (`_WORDS`): in its text, or in the title of its section. A denial, a doubt, a relative's or a past
allergy counts all the same, because all it does is show the person the text before they say that they have none
(`allergy_log.py`), and a missed allergy is the worse mistake. Each find is one of two sorts:

- `hard`: the record says so in a place of its own. An allergy row, a medicine marked as an allergy, a condition whose
  label or ICD-10 code is an allergy's, an idea of an allergy that a person raised. It is settled where that row lives;
- a free text, a test result that wasn't negative, or an idea of an allergy that only an AI raised or that was ruled
  out. It is a mention to show them.

The one thing that doesn't count is a whole sentence or field that is nothing but a denial (`only_denials`: "NKA", "Allergies:
NKDA."), because it names no allergy. Each is compared whole with closed patterns, so anything more in it counts ("NKDA except
penicillin"), and so does one that something may go on from ("Allergies: none. Penicillin", or the note beside it: `_on_its_own`).

Left out: a relative's illnesses and which medicines a germ is sensitive to, unless their free text speaks of an allergy,
and a test that was negative. It goes by words, so an allergy told without any of them ("penicillin made me collapse") is
not seen.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass

from diagnoser import ideas, measurements
from diagnoser.records import DOCUMENT_KEYS, RECORD_COLUMNS

# An allergy's own words, in the languages and misspellings that are likely. "Allergan" is a company.
_ALLERGY = re.compile(r"al+[eéè]rg(?!an\b)|al+[eéè]g(?:y|i[ec])|alergj|allrg|anaph[yi]l|anafil|\bnkd?a\b", re.IGNORECASE)
# Words of a reaction that is often, but not always, an allergy's.
_REACTION = re.compile(
    r"sensitiv|sensibilit|intoler|\breact(?:s|ed|ing|ions?)?\b|\badverse|\bhives?\b|\bwelts?\b|urticaria|\brash|\bitch|prurit|angio-?\s?o?edema|bronchospasm|"
    r"\bepi-?\s?pen|auto-?\s?injector|stevens.johnson|serum\s+sickness|"
    r"\b(?:throat|tongue|lips?|face|facial)\s+(?:\w+\s+)?(?:swell|swoll|clos|tight)|\b(?:swollen|swelling\s+(?:of|in)\s+(?:the|my|his|her))\s+(?:throat|tongue|lips?|face)\b", re.IGNORECASE)
_WORDS = re.compile(f"{_ALLERGY.pattern}|{_REACTION.pattern}", re.IGNORECASE)

# The closed list. Each is compared with a whole field, lower case, its spaces single and its end punctuation gone.
_NONE = frozenset({
    "nka", "nka (no known allergies)", "no known allergies (nka)", "no allergies", "no known allergies", "no known allergy", "no allergies known"})
_NONE_UNDER = _NONE | {"none", "none known", "none reported", "none recorded", "no", "nil", "nil known"}  # after a title that asks
_TITLES = frozenset({"allergies", "allergy", "known allergies"})
# What isn't the name of an allergy where one goes. Those that speak of drugs, food or surroundings alone say nothing of the rest.
_NONE_TYPED = _NONE_UNDER | {
    "n/a", "na", "none at all", "nkda", "nkda (no known drug allergies)", "no known drug allergies (nkda)", "no known drug allergies", "no known drug allergy",
    "no drug allergies", "no known medication allergies", "no known medicine allergies", "no known food allergies", "no known environmental allergies",
    "no known drug or food allergies", "no known food or drug allergies"}
# The same for denials that are told in more words, each of them out of a closed list, so that a name never is one: "No known
# allergies except penicillin", "No penicillin" and "No other known allergies" don't match.
_KIND = r"(?:drugs?|medications?|medicines?|medical|foods?|environmental|environment|latex|seasonal|insects?|animals?|contrast|pollens?)"
_KINDS = rf"{_KIND}(?:(?:,? (?:and|or) |, ?| ?/ ?){_KIND})*"
_NOUN = r"(?:allerg(?:y|ies|ens?|ic reactions?)|adrs?|adverse (?:drug )?reactions?)"
_NOUNS = rf"(?:{_KINDS} )?{_NOUN}(?:(?: and | or | ?/ ?)(?:{_KINDS} )?{_NOUN})*"
_KNOWN = r"(?:(?:known|active|current|documented|reported|recorded) )*"
_WHO = r"(?:(?:(?:the )?(?:patient|pt|client)|i) )?"
_TO = rf"(?: to (?:any )?(?:{_KINDS}|anything))?"
_TAIL = (r"(?: (?:known|reported|documented|recorded|noted|listed|identified|on file|on record|at all|known to me|(?:that )?i know of|that i'?m aware of))?"
         r"(?: at this time)?")
_DENIAL = re.compile("|".join((
    rf"{_WHO}(?:(?:has|have|reports?|states?) )?(?:no|nil|zero|without|not any) {_KNOWN}{_NOUNS}{_TO}{_TAIL}",
    rf"{_WHO}den(?:y|ies|ied)(?: any)?(?: {_KNOWN}{_NOUNS})?{_TO}{_TAIL}",
    rf"{_WHO}(?:(?:is|am) )?not (?:known to be )?allergic{_TO}{_TAIL}",
    rf"(?:none|nil|no|nothing|nada|zero|not any){_TAIL}",
    r"not (?:on file|recorded|documented|listed|reported|applicable)",
    rf"no information (?:about|on) {_KNOWN}{_NOUNS}",
    r"nk[dfme]?a|n/?a|-+|sin alergias(?: conocidas)?|ninguna",
)))
_KIND_OF_CODE = re.compile(r"\s*\((?:situation|finding|disorder)\)$")  # SNOMED CT's, after a name
_UNSAID = re.compile(r"\bn[/.]?a\b|\bnot (?:on file|recorded|documented|listed|reported|applicable)\b|\bno information\b|(?:^|[\s:])-+$")  # says nothing, so denies nothing
_LISTED = re.compile(r"[,;:/()\[\]\u2013\u2014\u2022]|\s-|^\W*(?:it|its|this|that|these|those|they|one|but|except|though|although|however|only|also|and|or|other|once|then)\b", re.IGNORECASE)
_DENIAL_MAX = 200  # a denial is short; anything longer is read by the person
_NO_REACTION = frozenset({"no reaction", "no reactions", "no known reaction", "no known reactions", "unknown"})
UNNAMED = "unnamed allergy"
# The titles of a note that can stand next to "Allergies: none" without going on from it. Any other title next to it may.
_ORDINARY = frozenset({
    "assessment", "plan", "assessment and plan", "assessment & plan", "impression", "history of present illness", "past medical history", "past history",
    "past surgical history", "surgical history", "social history", "family history", "physical exam", "physical examination", "examination", "vital signs", "vitals",
    "review of systems", "chief complaint", "reason for visit", "diagnosis", "diagnoses", "problem list", "current medications", "current medicines", "medication list",
    "immunizations", "vaccinations", "labs", "laboratory results", "results", "imaging", "procedures", "follow-up", "follow up", "instructions"})
# And the ones that may go on from it from anywhere in the paper.
_SIBLING = re.compile(r"allerg|intoler|reaction|sensitiv|drug|food|environ|season|insect|latex|animal|contrast|substance|\bother\b|contin|cont'?d|\bcont\b", re.IGNORECASE)

_ALLERGY_CODE = re.compile(r"Z88|Z910|Z87892|T78[0-4]|T805|T886|J30[1-9]|L23|L500|K522|H101", re.IGNORECASE)
_DENIED = re.compile(r"\b(?:non|no|not|nil|none|without|den(?:y|ies|ied))\b", re.IGNORECASE)
_NOT_WORDS = frozenset({  # fields that hold one of a fixed list, a code or a date
    "kind", "context", "basis", "certainty", "setting", "raised_by", "ruled_out_by", "section", "rxcui", "loinc", "icd10", "cvx", "code", "code_system"})
_ASIDE = ("family_history", "susceptibilities")  # a relative's illness; which germs a medicine works on ("sensitive")
_TESTS = ("lab_results", "measurements")
_NEGATIVE = re.compile(r"\W*(?:neg|negative|none|not\s+detected|absent|non-?reactive|no\s+reaction|normal|class\s+0|0+(?:\.0+)?)\W*", re.IGNORECASE)
_NO_FLAG = re.compile(r"\W*(?:n|neg|negative|normal)?\W*", re.IGNORECASE)
_NUMBER = re.compile(r"\W*\d[\d.,]*\s*(?:[a-z\u00b5]{0,5}/\w{1,4}|mm|%)?\W*", re.IGNORECASE)  # a number as printed, with its unit
# Names and methods of ordinary tests that use a word of a reaction.
_ORDINARY_TEST = re.compile(r"\b(?:high|ultra)[-\s]?sensitiv(?:e|ity)\b(?!\s+to\b)|\bpolymerase\s+chain\s+reaction\b|\binsulin\s+sensitivity\b", re.IGNORECASE)
_SENSITIVE = re.compile(r"\w*sensi(?:tiv|bilit)\w*", re.IGNORECASE)
AROUND = 100  # characters shown on each side of a word that was found


@dataclass(frozen=True)
class Found:
    """One place that names an allergy, or may. `text` is the whole of it, never cut."""

    text: str
    table: str
    row: int  # its place in the list now, which `key` leaves out: another row's removal isn't a change to this one
    hard: bool = False
    section: str = ""
    at: tuple = ()  # its page and line
    nth: int = 0  # of the same text in the same place

    def key(self, source: str) -> str:
        """Names this place and its whole text in an event, without quoting it. Any change to either makes another key."""
        return key(source, self.table, self.section, *self.at, self.nth, self.text)


def key(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=False).encode()).hexdigest()[:16]


def _plain(text) -> str:
    return " ".join(text.split()).casefold().strip(" .;,:!") if isinstance(text, str) else ""


def says_none(name) -> bool:
    """Whether the whole of what stands where an allergy's name goes says there is none ("No known allergies"). Anything
    beside the denial makes it no denial: hiding an allergy is worse than printing a denial."""
    said = _plain(name)
    if said in _NONE_TYPED:
        return True
    if not said or len(said) > _DENIAL_MAX:
        return False
    said = _KIND_OF_CODE.sub("", said.replace("\u2019", "'"))
    said = re.sub(r"^(?:known )?allerg(?:y|ies): ?(?=\S)", "", said)
    if re.fullmatch(r"(?:[a-z]\. ?)+[a-z]", said):  # "N.K.A."
        said = re.sub(r"\W", "", said)
    if _is_denial(said):
        return True
    pieces = [p for piece in re.split(r"[()\[\];,/]| - | [\u2013\u2014] |\. ", said) if (p := _plain(piece))]
    return len(pieces) > 1 and all(map(_is_denial, pieces))  # "No known allergies (NKA)"


def _is_denial(said: str) -> bool:
    return said in _NONE_TYPED or any(_DENIAL.fullmatch(s) for s in (said, re.sub(r"(?<=[a-z])[-_](?=[a-z])", " ", said)))


def no_reaction(text) -> bool:
    """Whether what stands where a reaction goes says nothing of one."""
    return not _plain(text) or _plain(text) in _NO_REACTION or says_none(text)


def condition_names(label: str, icd10=None) -> bool:
    """Whether a condition is an allergy recorded among the conditions ("Allergy to penicillin"). Wider than what counts as
    `hard`: "Penicillin allergy without anaphylaxis" is one, though it holds a "without"."""
    said = re.sub(r"\bnon[-\s]?allerg\w*", " ", label, flags=re.IGNORECASE)
    return not says_none(label) and (is_allergy_code(icd10) or _ALLERGY.search(said) is not None)


def is_allergy_code(code) -> bool:
    """Whether an ICD-10 code is an allergy's: its history (Z88, Z91.0, Z87.892), an allergic reaction, hay fever, contact allergy."""
    return isinstance(code, str) and _ALLERGY_CODE.match(re.sub(r"[\s.]", "", code)) is not None


def names(text: str) -> bool:
    """Whether a text uses a word of an allergy or a reaction, whatever it says of it."""
    return _WORDS.search(text) is not None


def only_none(text: str, title: str = "") -> bool:
    """Whether a whole field is exactly one entry of the closed list, on its own or under a title that asks for it."""
    said = _plain(text)
    if not title and ":" in said:
        title, _, said = (p.strip() for p in said.partition(":"))
    if not title or not names(title):
        return said in _NONE
    return _plain(title) in _TITLES and (said in _NONE_UNDER or (":" in said and only_none(said)))


def only_denials(text: str, title: str = "") -> bool:
    """Whether a text that uses such a word does so only in sentences that are nothing but a denial. Under a title that asks for
    allergies every sentence must be one; elsewhere the rest may not go on from a denial, as "Penicillin" does from "NKDA."."""
    if only_none(text, title):
        return True
    asked = bool(title) and names(title)
    if asked and _plain(title) not in _TITLES:
        return False
    said = [(s, line > 0 and n == 0) for line, whole in enumerate(re.sub(r":[^\S\n]*\n", ": ", text).splitlines())
            for n, s in enumerate(filter(str.strip, re.split(r"(?<=[.!])\s", whole)))]  # (a sentence, whether it opens a new line)
    denied = [_denies(s) for s, _new in said]
    if not any(denied) or asked:
        return bool(denied) and all(denied)
    for i, (s, new) in enumerate(said):
        if denied[i]:
            continue
        label = _plain(s.partition(":")[0]) if ":" in s else ""
        if names(s) or _SIBLING.search(label):
            return False
        if label not in _ORDINARY and (i and denied[i - 1] and (new or _goes_on(s))
                                       or i + 1 < len(said) and denied[i + 1] and ":" not in said[i + 1][0] and _goes_on(s)):
            return False
    return True


def _denies(sentence: str) -> bool:
    return says_none(sentence) and not _UNSAID.search(_plain(sentence))


def _goes_on(sentence: str) -> bool:
    """Whether a sentence next to a denial may belong to it: a few words, a list, or one that points back."""
    return len(sentence.split()) < 4 or _LISTED.search(sentence) is not None


def parts(text: str) -> tuple[list[tuple[str, bool]], list[tuple[str, bool]] | None]:
    """A text as (piece, whether it is a word that was found): the words around every such word, so that none is ever cut
    away, with an ellipsis for what is left out, or all of it when no word was found. Then the whole text, when that is more."""
    text = " ".join(text.split())
    hits, windows = [], []
    for m in _WORDS.finditer(text):
        start, end = m.span()
        while end < len(text) and text[end].isalnum():  # "allerg" is found; "allergic" is shown
            end += 1
        if hits and start < hits[-1][1]:
            continue
        hits.append((start, end))
        left = 0 if start <= AROUND else max(text.rfind(" ", 0, start - AROUND), 0)
        right = text.find(" ", end + AROUND)
        right = len(text) if right < 0 else right
        if windows and left <= windows[-1][1]:
            windows[-1][1] = right
        else:
            windows.append([left, right])
    everything = [[0, len(text)]]
    if not hits or windows == everything:
        return _pieces(text, hits, everything), None
    return _pieces(text, hits, windows), _pieces(text, hits, everything)


def _pieces(text: str, hits: list[tuple[int, int]], windows: list[list[int]]) -> list[tuple[str, bool]]:
    out: list[tuple[str, bool]] = []
    n = 0
    for left, right in windows:
        if left:
            out.append(("\u2026", False))
        while n < len(hits) and hits[n][0] < right:
            start, end = hits[n]
            out += [(text[left:start], False), (text[start:end], True)]
            left, n = end, n + 1
        out.append((text[left:right], False))
    if windows[-1][1] < len(text):
        out.append((" \u2026", False))
    return [p for p in out if p[0]]


def _said(row: dict) -> list[str]:
    """The words of one row, a field each."""
    return [v.strip() for k, v in row.items() if isinstance(v, str) and v.strip() and k not in _NOT_WORDS and not k.endswith("_at")]


def _is_control(row: dict, name: str) -> bool:
    """Whether a skin test's row is its histamine or saline control, by its name alone and with no other word in it."""
    words = set(re.findall(r"[^\W\d_]+", name.casefold())) - {"control", "controls"}
    return measurements.is_control(row.get("kind"), name) and words <= measurements.CONTROL_WORDS


def _negative(row: dict, allergy_test: bool) -> bool:
    """Whether a result says no, as printed. One with nothing printed isn't negative, nor is any with a word of its own."""
    shown = [str(row[k]).strip() for k in ("value_text", "value_raw") if str(row.get(k) or "").strip()]
    if not shown or not _NO_FLAG.fullmatch(str(row.get("flag") or "")):
        return False
    if all(map(_NEGATIVE.fullmatch, shown)):
        return True
    if not all(map(_NUMBER.fullmatch, shown)):
        return False
    value, high = row.get("value_num"), row.get("ref_high")
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    return ("<" in (row.get("comparator") or "") or all(s.startswith("<") for s in shown) or number and value == 0
            or allergy_test and number and isinstance(high, (int, float)) and value <= high)


def _result(row: dict) -> bool:
    """Whether a test result may name an allergy: one of an allergy test, or with a word of an allergy or a reaction in its
    name, section or method, that isn't negative; or with such a word anywhere else."""
    name = str(row.get("analyte_raw") or row.get("name") or "")
    about = _ORDINARY_TEST.sub(" ", " | ".join(str(row.get(k) or "") for k in ("analyte_raw", "name", "section", "method")))
    if any(names(v) and not _NEGATIVE.fullmatch(v) for k, v in row.items() if isinstance(v, str) and k not in ("analyte_raw", "name", "section", "method", *_NOT_WORDS)):
        return True
    skin, tested = row.get("kind") == measurements.SKIN, bool(_ALLERGY.search(about) or re.search(r"\bIgE\b", about))
    return (skin or tested or names(about)) and not _is_control(row, name) and not _negative(row, tested and not skin)


def _hard(table: str, row: dict, name: str) -> bool:
    if table == "ideas" and (row.get("raised_by") == ideas.AI or row.get("ruled_out_by") in ideas.RULES_OUT):
        return False  # nobody says they have it, so the person is asked
    if _placed(table, row):
        return not says_none(name)
    # A condition that also says no ("Non-allergic rhinitis") may be right as it stands, so it is asked about, not dropped.
    return table == "conditions" and (is_allergy_code(row.get("icd10")) or (_ALLERGY.search(name) is not None and not _DENIED.search(name) and not says_none(name)))


def _placed(table: str, row: dict) -> bool:
    """Whether the row stands where an allergy's name goes."""
    return table == "allergies" or (table == "med_mentions" and row.get("context") == "allergy") or (table == "ideas" and row.get("kind") == ideas.ALLERGY)


def _on_its_own(notes: list[dict], n: int | None = None, page=None) -> bool:
    """Whether no note may go on from an entry of the closed list: from note `n`, or from a row of another list on `page`,
    whose place among the notes nobody knows. The notes next to it need a title from `_ORDINARY`; any other may not have the
    same title, or one like "Food" or "Continued"."""
    own = _plain(notes[n].get("section")) if n is not None else None
    for i, note in enumerate(notes):
        title = _plain(note.get("section"))
        near = abs(i - n) == 1 if n is not None else page is None or note.get("page") in (None, page)
        if i != n and (title and title == own or _SIBLING.search(title) or near and title not in _ORDINARY):
            return False
    return True


def _in_list(table: str, rows: list[dict], notes: list[dict]) -> Iterator[Found]:
    seen: dict[tuple, int] = {}
    for n, row in enumerate(rows):
        section = str(row.get("section") or "").strip()
        said = _said(row)
        hard = False
        if table in _TESTS:
            if not _result(row):
                continue
            name = str(row.get("analyte_raw") or row.get("name") or "").strip()
            shown = str(row.get("value_raw") or row.get("value_text") or "").strip() or str(row.get("value_num") if row.get("value_num") is not None else "")
            said = list(dict.fromkeys(filter(None, (name, f"{shown} {row.get('unit_raw') or ''}".strip(), *(s for s in said if s not in (shown, row.get("unit_raw")))))))
        elif table in _ASIDE:
            free = [str(row.get("detail") or "")] if table == "family_history" else [_SENSITIVE.sub(" ", s) for s in (*said, section)]
            if not any(map(names, free)):
                continue
        else:
            name = next((row[k] for k in ("substance", "name_raw", "label") if isinstance(row.get(k), str)), "")
            placed = _placed(table, row)
            hard = _hard(table, row, name) and any(row.values())
            if placed and not hard and row.get("rxcui"):
                said.append(f"RxNorm {row['rxcui']}")
            if not placed and not hard and not any(map(names, (section, *said))):
                continue
            if not hard and len(said) == 1 and table in ("notes", "conditions", "allergies", "med_mentions"):
                if only_denials(said[0], "Allergies" if placed else section) and _on_its_own(notes, *((n,) if table == "notes" else (None, row.get("page")))):
                    continue
        text = " \u00b7 ".join(said) or section
        at = (row.get("page"), row.get("line"))
        same = (section, at, text)
        seen[same] = seen.get(same, -1) + 1
        yield Found(text, table, n, hard, section, at, seen[same])


def _strings(value) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def named_in(record: dict) -> list[Found]:
    """What in a document's record names an allergy, or may. Raises ValueError on a list it can't read."""
    out: list[Found] = []
    notes = record.get("notes") or []
    for table, rows in sorted(record.items(), key=lambda kv: kv[0] != "notes"):  # the notes first: the others look at them
        if table in RECORD_COLUMNS:
            if rows is not None and (not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows)):
                raise ValueError(table)
            out += _in_list(table, rows or [], notes)
        elif table not in DOCUMENT_KEYS:  # from a newer version: read as text
            out += [Found(text, table, 0, nth=n) for n, text in enumerate(_strings(rows)) if names(text) or names(table)]
    return out
