"""The routes of the Safety rules page (`/safety`; owner, 21 Dec 2026).

The owner accepts a drafted red flag, signal or flare check for each person, with one answer picked wherever the sources leave a
choice, declines one, or withdraws one in force. These routes are the only callers of `safety_rules`' writers: no CLI
command writes a decision, and no agent does. Nothing on the page is preselected. Every form names its draft by id and
hash, so what is accepted is what the page showed. `create_app`'s middleware guards the routes like every other (Host,
Origin, session).
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import address, flare, medications, safety_drafts
from diagnoser import safety_rules as sf
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.serve.range_facts import _people
from diagnoser.serve.ranges import _WRITE_FAILED, _profile, _text, _ticked

MESSAGES = {
    "rule_accepted": ("ok", "Accepted. The rule is in force for the people you ticked."),
    "rule_declined": ("ok", "Declined. The rule stays off for the people you ticked."),
    "rule_withdrawn": ("ok", "Withdrawn. The rule shows nothing new; a banner it already raised stays until you acknowledge it."),
}
_EARLIER = {"all": True, "new": False}


def _status(draft: safety_drafts.Draft, d: sf.Decisions) -> tuple[str, str]:
    """(badge level, text) for one person's answer to one draft."""
    now = safety_drafts.draft_hash(draft)
    if held := d.rules.get(draft.draft_id):
        day = day_words(local_day(held["accepted_at"]))
        return ("ok", f"in force since {day}") if held["draft_hash"] == now else ("warn", f"in force since {day}; the draft has changed since")
    if no := d.declined.get(draft.draft_id):
        return ("calm", f"declined {day_words(local_day(no['at']))}") if no["draft_hash"] == now else ("warn", f"declined {day_words(local_day(no['at']))}; the draft has changed since")
    if draft.draft_id in d.withdrawn:
        return "calm", f"withdrawn {day_words(local_day(d.withdrawn[draft.draft_id]))}"
    return "calm", "not accepted"


def _matches(root: Path, token: str, rule: dict) -> list[str]:
    """The names of the person's logged items that an accepted signal matches now."""
    log = medications.load(root, token)
    items = [{"item_id": i["item_id"], "ingredients": i["rxcui_ingredients"] or [{"name": i["name_entered"], "rxcui": None}],
              "periods": [p for p in log.effective() if p["item_id"] == i["item_id"]]} for i in log.items.values() if i["profile"] == token]
    return sorted(log.items[h["item_id"]]["name_entered"] for h in sf.signal_hits(items, [rule]))


def _rule_view(root: Path, token: str, r: dict, drafts: dict[str, safety_drafts.Draft]) -> dict:
    draft = drafts.get(r["rule_id"])
    return r | {
        "day": local_day(r["accepted_at"]), "draft_gone": draft is None,
        "draft_moved": draft is not None and safety_drafts.draft_hash(draft) != r["draft_hash"],
        "messages": [{"message": c["message"], "ours": c.get("ours", "")} for c in r["clauses"]] if r["rule_kind"] == sf.FLAG
        else [{"message": r["flare"][k]["text"], "ours": r["flare"][k]["ours"]} for k in (flare.UNUSUAL, flare.CHANGE)] if r["rule_kind"] == sf.FLARE
        else [{"message": r["signal"]["effect"], "ours": r["signal"].get("ours", "")}],
        "matches": _matches(root, token, r) if r["rule_kind"] == sf.SIGNAL else None,
    }


def _draft_view(draft: safety_drafts.Draft, people: list[dict], decided: dict[str, sf.Decisions]) -> dict:
    options = {(c.choice_id, o.option_id): o.label for c in draft.choices for o in c.options}
    return {
        "id": draft.draft_id, "hash": safety_drafts.draft_hash(draft), "title": draft.title, "condition": draft.condition,
        "sources": draft.sources, "limits": draft.limits, "kind": draft.kind, "flag": draft.kind == sf.FLAG, "messages": safety_drafts.shown_messages(draft),
        "choices": [{
            "id": c.choice_id, "question": c.question,
            "only": " or ".join(f"“{options[(c.only[0], o)]}”" for o in c.only[1]) if c.only else "",
            "options": [{"id": o.option_id, "label": o.label, "note": o.note, "recommended": o.recommended, "sources": o.sources, "number": o.number,
                         "messages": safety_drafts.shown_messages(draft, c, o)} for o in c.options],
        } for c in draft.choices],
        "people": [p | {"status": _status(draft, decided[p["token"]]), "in_force": draft.draft_id in decided[p["token"]].rules} for p in people],
    }


def page_model(cfg) -> dict:
    root = cfg.data_root
    people = _people(root)
    drafts = {d.draft_id: d for d in safety_drafts.DRAFTS}
    decided: dict[str, sf.Decisions] = {}
    unreadable = False
    for p in people:
        try:
            decided[p["token"]] = sf.decisions_now(root, p["token"])
        except (UserError, OSError, ValueError):  # a file that doesn't fit; its text can hold a path
            decided[p["token"]], unreadable = sf.Decisions(), True
        unreadable = unreadable or bool(decided[p["token"]].skipped)
    views = [_draft_view(d, people, decided) for d in safety_drafts.DRAFTS]
    return {
        "people": [p | {"rules": [_rule_view(root, p["token"], r, drafts) for _i, r in sorted(decided[p["token"]].rules.items())]} for p in people],
        "groups": [(heading, anchor, [v for v in views if v["kind"] == kind]) for heading, anchor, kind in (
            ("Red flags", "flags", sf.FLAG), ("Drug and lab signals", "signals", sf.SIGNAL), ("Flare check", "flare", sf.FLARE))],
        "read_note": safety_drafts.READ_NOTE, "unreadable": unreadable,
    }


# ---- reading what the forms post ----------------------------------------------------------------------------------


def _draft(form) -> safety_drafts.Draft:
    draft = next((d for d in safety_drafts.DRAFTS if d.draft_id == _text(form, "draft_id")), None)
    if draft is None:
        raise UserError("that draft isn't in the table")
    if _text(form, "draft_hash") != safety_drafts.draft_hash(draft):
        raise UserError("the draft changed after this page was opened; read it again, then decide")
    return draft


def _resolved(form, draft: safety_drafts.Draft) -> dict:
    """The rule the form accepts: its picks, the numbers typed for them, and which entries it reads."""
    picks = {c.choice_id: _text(form, f"pick:{c.choice_id}") for c in draft.choices}
    numbers = {}
    for c in draft.choices:
        raw = _text(form, f"number:{c.choice_id}:{picks[c.choice_id]}")
        if re.fullmatch(r"[0-9]{1,7}", raw):
            numbers[c.choice_id] = int(raw)
    earlier = False
    if draft.kind == sf.FLAG:
        if _text(form, "earlier") not in _EARLIER:
            raise UserError("say whether the rule also reads the entries made before today, or only new ones")
        earlier = _EARLIER[_text(form, "earlier")]
    return safety_drafts.resolve(draft, picks, numbers, earlier)


# ---- the routes ------------------------------------------------------------------------------------------------------


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _auto_rebuild, _load, _render

    r = APIRouter()

    def page(request: Request, cfg, status: int = 200, message=None, error=None):
        return _render(
            "safety.html",
            status,
            mode=state.mode,
            message=message,
            error=error,
            rebuild_notice=state.pop_rebuild_notice() if status == 200 else None,
            nav=build_nav_context(state, request, cfg),
            **page_model(cfg),
        )

    @r.get("/safety")
    async def safety_page(request: Request, msg: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        return page(request, cfg, message=MESSAGES.get(msg))

    async def act(request: Request, action):
        """Run one owner decision; refuse it whole (422, nothing written) or refresh the cache and go back."""
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/safety", status_code=303)
        form = await request.form()
        tokens = [p["token"] for p in _people(cfg.data_root)]
        try:
            msg, anchor = action(cfg, form, tokens)
        except (UserError, OSError) as exc:
            return page(request, cfg, 422, error=str(exc) if isinstance(exc, UserError) else _WRITE_FAILED)
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/safety?msg={msg}#{anchor}", status_code=303)

    def write_each(picked, write) -> None:
        done: list[str] = []
        for t in picked:
            try:
                write(t)
            except OSError:
                if not done:
                    raise
                raise UserError(  # a write failed part way: say who was saved, never the error's text
                    f"saved for {', '.join(done)} only: the event file couldn't be written for the rest; try again for them"
                ) from None
            done.append(t)

    def accept(cfg, form, tokens):
        draft = _draft(form)
        picked, rule = _ticked(form, tokens), _resolved(form, draft)
        write_each(picked, lambda t: sf.accept(cfg.data_root, t, cfg.machine_id, rule))
        return "rule_accepted", f"draft-{address.code('rule', draft.draft_id)}"

    def decline(cfg, form, tokens):
        draft, picked = _draft(form), _ticked(form, tokens)
        for t in picked:  # every person is checked before any is written, so a refusal writes nothing
            if draft.draft_id in sf.decisions_now(cfg.data_root, t).rules:
                raise UserError(f"that rule is in force for {t}; withdraw it first")
        write_each(picked, lambda t: sf.decline(cfg.data_root, t, cfg.machine_id, draft.draft_id, safety_drafts.draft_hash(draft)))
        return "rule_declined", f"draft-{address.code('rule', draft.draft_id)}"

    def withdraw(cfg, form, tokens):
        t = _profile(form, tokens)
        sf.withdraw(cfg.data_root, t, cfg.machine_id, _text(form, "rule_id"))
        return "rule_withdrawn", f"in-force-{t}"

    @r.post("/safety/accept")
    async def safety_accept(request: Request):
        return await act(request, accept)

    @r.post("/safety/decline")
    async def safety_decline(request: Request):
        return await act(request, decline)

    @r.post("/safety/withdraw")
    async def safety_withdraw(request: Request):
        return await act(request, withdraw)

    return r
