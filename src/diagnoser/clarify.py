"""`diagnoser clarify <issue_id> <file|->`: an agent asks the owner clarifying questions about one issue (owner, 10 Dec 2026).

A layperson describes a symptom in the words they have, and leaves out what nobody asked about. When the
evidence fits two or more possibilities that a question the owner can answer would tell apart, the
differential asks that question here instead of guessing, or of dropping the possibility the records can't
yet back.

The input is one JSON object:

    {"context_hash": "<from `diagnoser context`>",
     "questions": [{"question": "...?", "why": "what the answer would tell apart",
                    "term": "the clinical word, optional",
                    "choices": ["optional", "answers"]}]}

1 to `history_form.ASK_MAX` questions. A question without `choices` is answered yes / no; "not sure" is
always added. Checked, and refused rather than changed:

- the hash must be the bundle's as `context` gives it now, so the agent read the issue's history first, and
  the gates (`context`'s) are passed;
- each question is whole (ends with "?") and says `why`; no text holds an identifier (a name, an ID, a phone,
  an address or a birth date), as `brief questions` refuses one;
- no question repeats one the bundle's `history` shows answered, open or declined;
- the issue has no question still waiting: the owner answers or sets aside one ask before the next.

It writes one `clarify_proposed` event (`issues.ASKED`) and changes nothing else. The Issues page shows the
questions on the issue; the owner's answers are `issue_answered` events, and after `rebuild` the next
`context` lists them under `history`, citable as `issue_answers/<id>`.
"""

from __future__ import annotations

import secrets
from pathlib import Path

from diagnoser import events, history_form, issues, literature
from diagnoser.agent_scrub import for_agents
from diagnoser.errors import UserError

KEYS = {"context_hash", "questions"}


def _asked_before(bundle: dict) -> set[str]:
    """The casefolded questions the bundle's history shows answered, open or declined."""
    h = bundle.get("history") or {}
    texts = [a.get("question") for a in h.get("answers", [])]
    texts += [q.get("question") for q in (*h.get("open_questions", []), *h.get("declined", []))]
    return {" ".join(str(t).split()).casefold() for t in texts if t}


def propose(cache_db: Path, root: Path, issue_id: str, data: dict, machine: str, profile: str | None = None,
            today: str | None = None) -> tuple[str, str, int]:
    """Check the questions and write them as one ask: (profile, ask_id, how many). Raises UserError naming a question by its number."""
    if not isinstance(data, dict) or set(data) - KEYS:
        raise UserError("the questions weren't saved: give one JSON object with `context_hash` and `questions` only")
    token, bundle = literature.context_for(cache_db, root, issue_id, data.get("context_hash"), profile, today)
    try:
        questions = history_form.check_asked(data.get("questions"))
    except ValueError as exc:
        raise UserError(f"the questions weren't saved: {exc}") from None
    if (bundle.get("history") or {}).get("open_questions"):
        raise UserError("the questions weren't saved: the owner hasn't answered the questions already waiting on this issue; "
                        "carry on without them, and say so")
    scrub = for_agents(root)
    before = _asked_before(bundle)
    for q in questions:
        texts = [q["question"], q["why"], q.get("term") or "", *q["choices"]]
        if any(scrub(t) != t for t in texts if t):
            raise UserError(f"the questions weren't saved: question {q['n']} holds an identifier (a name, an ID, a phone, an address "
                            "or a birth date); write it without")
        if q["question"].casefold() in before:
            raise UserError(f"the questions weren't saved: question {q['n']} was asked before; its answer, or that it was set aside, "
                            "is in the context's `history`")
    ask_id = f"ask-{secrets.token_hex(8)}"
    ev = events.new(issues.ASKED, ask_id=ask_id, issue_id=issue_id, by="agent", context_hash=bundle["context_hash"], questions=questions)
    book = issues.load(root, token)
    try:
        book.check(token, ev)
    except issues.Skip as exc:
        raise UserError(f"the questions weren't saved: {exc}") from None
    from diagnoser.medications import _stamps

    ev["ts"] = _stamps(root, token, 1, issues.REPLAY_KINDS)[0]
    events.append(root, token, machine, ev)
    return token, ask_id, len(questions)
