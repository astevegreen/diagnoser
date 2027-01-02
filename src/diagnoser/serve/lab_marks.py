"""The lab's own marks (lab_marks.py) after Verify, on Home and on their list.

`GET /lab-marks?profile=` lists every paper with such a mark; Home shows the newest few. `POST /lab-marks/<profile>` takes papers off
Home (`action=seen`) or puts them back (`back` for one paper, `undo` for a press). `create_app`'s middleware guards both."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import lab_marks
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE

PATH = "/lab-marks"
_DOC = re.compile(rf"({PROFILE})/({DOC_ID})")
_WRITE_FAILED = "the computer couldn't save this just now; try again"


def _auto(cfg) -> bool:
    return bool(cfg.auto_read_digital_labs)


def after_verify(state, cfg, raw: str) -> dict | None:
    """What the page after Verify says of the paper just checked, `profile/doc_id`; None when the lab marked nothing. The paper is
    saved by then, so this never raises, and Home says it too."""
    m = _DOC.fullmatch(raw or "")
    if m is None or cfg is None or not cfg.data_root:
        return None
    try:
        paper = lab_marks.paper(cfg.data_root, m.group(1), m.group(2), auto_read=_auto(cfg))
    except Exception as exc:
        state.log(exc)
        return None
    return paper and {"paper": paper, "href": results(m.group(1), paper.doc_id), "profile": m.group(1)}


def results(profile: str, doc_id: str) -> str:
    return f"/review/{profile}/{doc_id}/rows"


def home(state, cfg, profile: str, undo: str = "") -> dict | None:
    """Home's block: the newest papers, how many more there are, and the Undo of a press; None when there is nothing to say."""
    if cfg is None or not cfg.data_root or not profile:
        return None
    try:
        marks = lab_marks.load(cfg.data_root, profile, auto_read=_auto(cfg))
        gone = lab_marks.undoable(cfg.data_root, profile, undo, marks) if undo else []
    except Exception as exc:  # Home still opens, and says this part couldn't be read
        state.log(exc)
        return {"papers": [], "more": 0, "unread": True, "undo": ""}
    if not marks.waiting and not marks.unread and not gone:
        return None
    few = marks.waiting[: lab_marks.ON_HOME]
    return {"papers": few, "more": len(marks.waiting) - len(few), "unread": marks.unread, "undo": undo if gone else ""}


def router(state) -> APIRouter:
    from diagnoser.serve.messages import MESSAGES
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import (
        _load, _PROFILE_RE, _profiles, _render, _resolve_profile, _set_profile_cookie, MAX_FIELDS,
    )

    r = APIRouter()

    def page(request: Request, cfg, profile: str, status: int = 200, message=None, error: str | None = None, undo: str = ""):
        marks = lab_marks.load(cfg.data_root, profile, auto_read=_auto(cfg))
        gone = bool(undo) and bool(lab_marks.undoable(cfg.data_root, profile, undo, marks))
        return _render("lab_marks.html", status, mode=state.mode, profile=profile, marks=marks, message=message, error=error,
                       undo=undo if gone else "", nav=build_nav_context(state, request, cfg, profile))

    @r.get(PATH)
    async def marks_page(request: Request, profile: str = "", msg: str = "", undo: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        tokens = [t for t, _name in _profiles(cfg.data_root)]
        active = _resolve_profile(request, tokens, profile)
        if not active:
            return RedirectResponse("/", status_code=303)
        resp = page(request, cfg, active, message=MESSAGES.get(msg), undo=undo)
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @r.post(PATH + "/{profile}")
    async def marks_save(request: Request, profile: str):
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _PROFILE_RE.fullmatch(profile):
            return RedirectResponse("/", status_code=303)
        root, action = cfg.data_root, form.get("action")
        back = f"/?profile={profile}" if form.get("from") == "home" else f"{PATH}?profile={profile}"
        said = [v for v in form.getlist("paper") if isinstance(v, str)]
        try:
            if action == "seen":
                event_id = lab_marks.see(root, profile, cfg.machine_id, said, auto_read=_auto(cfg))
                return RedirectResponse(f"{back}&msg=marks_seen&undo={event_id}#lab-marks", status_code=303)
            if action == "undo":
                said = lab_marks.undoable(root, profile, str(form.get("press") or ""), lab_marks.load(root, profile, auto_read=_auto(cfg)))
            lab_marks.put_back(root, profile, cfg.machine_id, said, auto_read=_auto(cfg))
        except (UserError, OSError) as exc:  # an OSError's text can hold a path
            return page(request, cfg, profile, 409, error=str(exc) if isinstance(exc, UserError) else _WRITE_FAILED)
        return RedirectResponse(f"{back}&msg=marks_back#lab-marks", status_code=303)

    return r
