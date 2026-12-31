"""Ideas and symptoms: what somebody only thinks, kept apart from what is known (PLAN §5.1, §6.6).

- **`ideas`** holds a cause, a test, a treatment or an allergy that somebody thought of and nobody established, with who
  raised it (`raised_by`) and, when the document says so, who ruled it out. A diagnosis a clinician made is a
  `conditions` row, a test a clinician ordered a `procedures` or `follow_ups` one. No agent reads an idea, and no brief
  prints one: `query` and `context` leave the table out, `doc` gives a count.
- **`symptoms`** holds what the person feels or notices, with its dates and course, one row however often a document
  mentions it. It never holds a cause.
- An allergy that is only suspected stays in `allergies`, marked `certainty: suspected`.

**The checks.** Two read the words beside a row, whoever wrote the document: a condition, or an allergy that isn't marked
as suspected, on a line that says it may not be so (`condition_may_be_unconfirmed`, `allergy_may_be_unconfirmed`). Only
the lines that name it count, so a doubt elsewhere on the page doesn't.

The others turn on who wrote the document, so they are worked out when they are shown (`author_checks`) and follow the
owner's answer on Review: each condition of a document the owner or an AI wrote waits for the owner's word
(`who_diagnosed`); in an AI's, a row an AI's advice could have ended up in is marked (`may_be_an_ai_suggestion`); and
one whose text doesn't show who said what has every row marked (`no_speaker_marks`).
"""

from __future__ import annotations

import re

CAUSE, TEST, TREATMENT, ALLERGY = "cause", "test", "treatment", "allergy"
KINDS = (CAUSE, TEST, TREATMENT, ALLERGY)
CLINICIAN, SELF, AI = "clinician", "self", "ai"
PEOPLE = (CLINICIAN, SELF, AI, "web", "other_person")
RULES_OUT = (CLINICIAN, SELF)  # whose word can go on the Ruled out list; an AI's, a site's or a friend's can't
SUSPECTED = "suspected"
ACTIVE, RESOLVED, UNKNOWN = "active", "resolved", "unknown"
SYMPTOM_STATUSES = (ACTIVE, RESOLVED, UNKNOWN)
IDEA_TEXT = ("label", "detail")  # the columns in the document's own words, any of which may hold anything it says
SYMPTOM_TEXT = ("title", "body_site", "onset", "ended", "course", "triggers", "relief", "treatment_tried", "detail")
LOCAL_NOTES = ("text-note-", "page-note-")  # how a local note's extractor version begins
PERSONAL = (SELF, AI)  # the authors (`records.AUTHORS`) whose documents aren't a clinic's

KIND_LABELS = {CAUSE: "Possible cause", TEST: "Test to ask about", TREATMENT: "Treatment to ask about", ALLERGY: "Possible allergy"}
PEOPLE_LABELS = {CLINICIAN: "A clinician", SELF: "You", AI: "An AI", "web": "A website or a search", "other_person": "Someone else"}
STATUS_LABELS = {ACTIVE: "Still there", RESOLVED: "Gone", UNKNOWN: "Not stated"}

CONDITION_DOUBT, ALLERGY_DOUBT = "condition_may_be_unconfirmed", "allergy_may_be_unconfirmed"
WHO_DIAGNOSED, AI_SUGGESTION, NO_SPEAKERS = "who_diagnosed", "may_be_an_ai_suggestion", "no_speaker_marks"

# What a line says of something nobody has established: whole words only, so "unlikely" isn't "likely" and a blood
# count's "differential" is no doubt. The last ones say where an idea came from. "AI" alone isn't one of them: on a
# heart report it is aortic insufficiency.
_DOUBT = re.compile(
    r"\?|(?<![\w/])(?:possibl[ey]|probabl[ey]|likely|presumed|suspected|suspicion\s+for|concern\s+for|could\s+be|might\s+be|maybe"
    r"|rule\s+out|r/o|differential\s+diagnos[ie]s"
    r"|chat\s?gpt|chat\s?bot|gemini|claude|copilot|perplexity|grok|deepseek|google[ds]?|googling|bing|reddit|webmd)(?![\w/])",
    re.IGNORECASE,
)
_MARKUP = re.compile(r"[*_`#|~>]+")
# A turn of a chat opens with who speaks, alone on its line or before a colon: "You said:", "**User** (10:24): …".
_TURN = r"\s*(?:[-+]\s+)?(?:\[?\d{{1,2}}:\d{{2}}(?::\d{{2}})?(?:\s*[ap]m)?\]?\s*[-–]?\s*)?(?:{})(?:\s+said)?(?:\s*\([^)]{{0,30}}\))?\s*(?::|$)"
_PERSON = re.compile(_TURN.format(r"you|user|me|human|patient|\[redacted\]"), re.IGNORECASE)
_ASSISTANT = re.compile(
    _TURN.format(r"chat\s?gpt(?:[\s-][\w.]+)?|gpt[\w.-]*|assistant|claude|gemini|copilot|perplexity|grok|deepseek|ai|bot|chat\s?bot"), re.IGNORECASE)


def _bare(text: str) -> str:
    return re.sub(r"\W+", "", text.casefold())


def _names(line: str, label: str) -> bool:
    """Whether a line holds a label's words in order, whatever the punctuation: "COVID-19" is on a line with "covid 19"."""
    want, words = _bare(label), [w for w in map(_bare, re.split(r"[\s/,;()]+", line)) if w]
    for i in range(len(words)):
        got = ""
        for w in words[i:]:
            got += w
            if len(got) >= len(want):
                break
        if want and got == want:
            return True
    return False


def in_doubt(label: str | None, lines: list[str], cited: bool = False) -> bool:
    """Whether the lines that name `label` say it may not be so. A label broken over two lines is read on both. With
    `cited`, the lines are a row's own, and all of them count when none names it."""
    plain = [_MARKUP.sub(" ", line) for line in lines]
    near = [line for line in plain if _names(line, label or "")]
    near = near or [pair for a, b in zip(plain, plain[1:], strict=False) if _names(pair := f"{a} {b}", label or "")]
    return any(_DOUBT.search(line) for line in near or (plain if cited else []))


def doubt(table: str, row: dict, lines: list[str], cited: bool = False) -> str | None:
    """The check on a condition or an allergy that its own lines leave in doubt, or None."""
    if table == "conditions":
        return CONDITION_DOUBT if in_doubt(row.get("label"), lines, cited) else None
    if table == "allergies" and row.get("certainty") != SUSPECTED:
        return ALLERGY_DOUBT if in_doubt(row.get("substance"), lines, cited) else None
    return None


def local_note(record: dict) -> bool:
    """A document kept as a local note: its text whole, never read by the AI service nor sorted into rows."""
    return str(record.get("extractor_version") or "").startswith(LOCAL_NOTES)


def shows_speakers(lines: list[str]) -> bool:
    """Whether a chat's text says who speaks: a turn of the person's and one of the assistant's."""
    plain = [_MARKUP.sub(" ", line) for line in lines]
    return any(_PERSON.match(line) for line in plain) and any(_ASSISTANT.match(line) for line in plain)


def turn_of(line: str) -> str | None:
    """"person" or "assistant" when the line opens a turn of a chat, else None."""
    plain = _MARKUP.sub(" ", line)
    return "person" if _PERSON.match(plain) else "assistant" if _ASSISTANT.match(plain) else None


# Where an AI's advice could have ended up when it was sorted wrongly.
_ADVICE = ("follow_ups", "med_mentions", "allergies")


def author_checks(record: dict, author: str | None, speakers: bool | None) -> list[dict]:
    """The checks that follow from who wrote the document, as a staging file keeps the others. `speakers` is what
    `shows_speakers` said when it was read; None, from before that was asked, counts as no."""
    if author not in PERSONAL or local_note(record):
        return []
    tables = {t: [r for r in rows if isinstance(r, dict)] for t, rows in record.items() if isinstance(rows, list)}
    out = [_check("conditions", i, r, WHO_DIAGNOSED) for i, r in enumerate(tables.get("conditions", []))]
    if author != AI:
        return out
    if not speakers:
        return out + [_check(t, i, r, NO_SPEAKERS) for t, rows in tables.items() for i, r in enumerate(rows)]
    planned = [_check("procedures", i, r, AI_SUGGESTION) for i, r in enumerate(tables.get("procedures", [])) if r.get("status") == "planned"]
    return out + planned + [_check(t, i, r, AI_SUGGESTION) for t in _ADVICE for i, r in enumerate(tables.get(t, []))]


def _check(table: str, i: int, row: dict, kind: str) -> dict:
    line = row.get("line")
    return {"table": table, "index": i, "page": row.get("page") or 0, "kind": kind} | ({"line": line} if line else {})


def from_condition(row: dict, author: str | None) -> dict:
    """A condition the owner says nobody diagnosed, as the idea it is. Its code goes: it says which illness, not whose guess.
    Its status and onset stay, in the detail: a "ruled out" there is the document's word, and by whom is the owner's to say."""
    said = [f"{word} {v}" for word, k in (("status:", "status"), ("since", "onset")) if (v := str(row.get(k) or "").strip())]
    return {k: row[k] for k in ("page", "line", "line_end") if row.get(k)} | {
        "kind": CAUSE, "label": row["label"], "raised_by": author if author in PERSONAL else CLINICIAN,
    } | ({"detail": ", ".join(said)} if said else {})
