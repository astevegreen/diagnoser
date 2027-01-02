"""The routes of the diagnoses a checked letter names (paper_diagnoses.py), the step after its medicines. `create_app`'s middleware
guards them like every other.

`GET /review/<profile>/<doc_id>/diagnoses` shows every line beside the picture it was read from. `.../diagnoses/<line>?do=add` opens the
form that adds it, and `?do=listed` the issues to pick from; the other answers are one press, each with an Undo. No name is ever in an address."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser import events, issues, medications, paper_diagnoses
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.serve import chart_offer, lab_marks, paper_meds

_DOC = re.compile(rf"({PROFILE})/({DOC_ID})")
_WRITE_FAILED = "the computer couldn't save this just now; try again"
_UNSEEN = "the paper can't be shown just now, so nothing can be added from it"
_AROUND = 8  # a note's lines each side, as far as the heading of a short list, such as "Family history"


def path(profile: str, doc_id: str) -> str:
    return f"/review/{profile}/{doc_id}/diagnoses"


def waits(state, cfg, profile: str, doc_id: str) -> bool:
    """Whether a paper just checked has a diagnosis that waits for an answer, or lost one that an issue was added from. Never
    raises: the paper is saved by then, and is found again from Issues."""
    try:
        found = paper_diagnoses.step(cfg.data_root, profile, doc_id)
    except Exception as exc:
        state.log(exc)
        return False
    return found is not None and bool(found.paper.waiting or found.paper.gone)


def _row(line, page: int) -> tuple:
    return paper_diagnoses.TABLE, 0, page, {"label": line.label}


def beside(cfg, profile: str, paper, lines) -> dict[str, dict]:
    """`paper_meds.beside` for diagnoses: the whole page where more than one line has the same words, so a picture never shows
    another line, and no picture of a page that can't be opened, since a line can be added only while it is in sight."""
    return paper_meds.beside(cfg, profile, paper, lines, row=_row, base=path, around=_AROUND, strict=True)


def router(state) -> APIRouter:
    from diagnoser.serve.messages import MESSAGES
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _auto_rebuild, _load, _render, _undo_doc

    r = APIRouter()

    def opened(profile: str, doc_id: str, msg: str = ""):
        """(cfg, the paper's step), or (None, where to go instead, with the message `msg`)."""
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _DOC.fullmatch(f"{profile}/{doc_id}"):
            return None, RedirectResponse("/review", status_code=303)
        found = paper_diagnoses.step(cfg.data_root, profile, doc_id)
        if found is None:
            return None, RedirectResponse(f"/issues?profile={profile}{f'&msg={msg}' if msg in MESSAGES else ''}", status_code=303)
        return cfg, found

    def page(request: Request, cfg, profile: str, step, name: str, status: int = 200, exc: Exception | None = None, **ctx):
        from diagnoser import review_queue

        others = [p for p in step.papers if p.waiting and p.doc_id != step.paper.doc_id]
        return _render(
            name, status, mode=state.mode, profile=profile, step=step, paper=step.paper, home=path(profile, step.paper.doc_id),
            queue=len(review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))),
            others=others, others_href=path(profile, others[0].doc_id) if others else "", locked=bool(step.files_skipped),
            files_said=events.files_said(step.files_skipped) if step.files_skipped else "", nav=build_nav_context(state, request, cfg, profile),
            # An OSError's text can hold a path, so it gets a fixed message.
            error=exc and (str(exc) if isinstance(exc, UserError) else _WRITE_FAILED),
            beside=beside(cfg, profile, step.paper, [ctx["line"]] if "line" in ctx else step.paper.lines), day=paper_diagnoses.plain_day, to_review=paper_diagnoses.TO_REVIEW, **ctx)

    def lines(request: Request, cfg, profile: str, step, status: int = 200, exc: Exception | None = None, **ctx):
        return page(request, cfg, profile, step, "paper_diagnoses.html", status, exc, rebuild_notice=state.pop_rebuild_notice(), **ctx)

    def seen(cfg, profile: str, step, line) -> bool:
        """Whether the printed line can be put beside the form: a "no" or a "rule out" must be in sight before anything is added."""
        it = beside(cfg, profile, step.paper, [line])[line.id]
        return bool(it["pictures"] or it["text"])

    @r.get("/review/{profile}/{doc_id}/diagnoses")
    async def diagnoses_page(request: Request, profile: str, doc_id: str, msg: str = "", ruled: str = "", marks: str = "", charts: str = "", undo: str = ""):
        cfg, step = opened(profile, doc_id, msg)
        if cfg is None:
            return step
        back = next((x for x in step.paper.lines if x.id == undo and x.state in (paper_diagnoses.LISTED, paper_diagnoses.LEAVE)), None)
        return lines(request, cfg, profile, step, message=MESSAGES.get(msg), ruled=_undo_doc(ruled), marked=lab_marks.after_verify(state, cfg, marks),
                     chart_offer=chart_offer.after_verify(state, cfg, charts, path(profile, doc_id)),
                     take_back=back)

    @r.post("/review/{profile}/{doc_id}/diagnoses")
    async def diagnoses_leave(request: Request, profile: str, doc_id: str):
        """Leave the issues as they are for every line this page showed as waiting."""
        sent = (await request.form()).get("lines")
        cfg, step = opened(profile, doc_id, "dx_gone")
        if cfg is None:
            return step
        try:
            msg = paper_diagnoses.leave_all(cfg.data_root, profile, cfg.machine_id, doc_id, set((sent if isinstance(sent, str) else "").split()))
        except (UserError, OSError) as exc:
            cfg, step = opened(profile, doc_id, "dx_gone")
            return step if cfg is None else lines(request, cfg, profile, step, 422, exc)
        return RedirectResponse(f"{path(profile, doc_id)}?msg={msg}", status_code=303)

    @r.get("/review/{profile}/{doc_id}/diagnoses/{line_id}/page/{n}.png")
    async def diagnosis_crop(profile: str, doc_id: str, line_id: str, n: int):
        from diagnoser import review_pages

        cfg, step = opened(profile, doc_id)
        if cfg is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            line = step.line(line_id)
            if n not in line.pages:
                return PlainTextResponse("Not found.", status_code=404)
            return Response(review_pages.found_crop_png(cfg, doc_id, _row(line, n), alone=True), media_type="image/png")
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:  # a locked or damaged file: MuPDF's errors derive straight from Exception
            state.log(exc)
            return PlainTextResponse("This crop can't be shown: its file couldn't be read.", status_code=404)

    def form_page(request: Request, cfg, profile: str, step, line, do: str, typed: dict, status: int = 200, exc: Exception | None = None):
        return page(request, cfg, profile, step, "paper_diagnosis_form.html", status, exc, line=line, do=do, typed=typed, groups=step.pick(line),
                    text_max=issues.TEXT_MAX)

    @r.get("/review/{profile}/{doc_id}/diagnoses/{line_id}")
    async def diagnosis_form(request: Request, profile: str, doc_id: str, line_id: str, do: str = ""):
        cfg, step = opened(profile, doc_id)
        if cfg is None:
            return step
        try:
            line = step.line(line_id)
        except paper_diagnoses.Moved as exc:
            return lines(request, cfg, profile, step, 404, exc)
        if do not in ("add", "listed") or line.state == "add" or (line.same and do == "add") or step.files_skipped:
            return RedirectResponse(path(profile, doc_id), status_code=303)
        if do == "add" and not seen(cfg, profile, step, line):
            return lines(request, cfg, profile, step, 409, UserError(_UNSEEN))
        return form_page(request, cfg, profile, step, line, do, paper_diagnoses.first_fill(step.paper, line))

    @r.post("/review/{profile}/{doc_id}/diagnoses/{line_id}")
    async def diagnosis_save(request: Request, profile: str, doc_id: str, line_id: str):
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        cfg, step = opened(profile, doc_id, "dx_gone")
        if cfg is None:
            return step
        do = form.get("do", "")
        try:
            line = step.line(line_id)
            if do == "add" and not seen(cfg, profile, step, line):
                raise paper_diagnoses.Moved(_UNSEEN)
            msg = paper_diagnoses.answer(cfg.data_root, profile, cfg.machine_id, doc_id, line_id, form)
        except paper_diagnoses.Moved as exc:  # nothing was written
            cfg, step = opened(profile, doc_id, "dx_gone")
            return step if cfg is None else lines(request, cfg, profile, step, 409, exc)
        except (UserError, OSError) as exc:
            if do != "add":
                return lines(request, cfg, profile, step, 422, exc)
            typed = medications.shown_again(cfg.data_root, form)
            typed |= {k: typed.get(f"{k}_partial") or typed.get(k, "") for k in ("onset", "ended")}  # each day has two boxes
            return form_page(request, cfg, profile, step, line, do, typed, 422, exc)
        if do == "add":
            _auto_rebuild(state, cfg)
        undo = f"&undo={line_id}" if msg in ("dx_listed", "dx_left") else ""
        return RedirectResponse(f"{path(profile, doc_id)}?msg={msg}{undo}", status_code=303)

    return r
