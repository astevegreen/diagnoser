"""The routes of a paper's medicine lines (paper_medicines.py), the step after Verify. `create_app`'s middleware guards
them like every other.

`GET /review/<profile>/<doc_id>/medicines` shows every line beside the list; `.../medicines/<line>?do=<answer>` opens the
answer's form. Its first press (`step=check`) shows what will change, its second (`step=save`) saves it. `.../medicines/<line>/page/<n>.png` is
the line's crop from that page. No name is ever in an address."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser import events, medications, paper_medicines
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.serve import chart_offer, lab_marks

_DOC = re.compile(rf"({PROFILE})/({DOC_ID})")
_WRITE_FAILED = "the computer couldn't save this just now; try again"


def error_prefix(exc: Exception) -> str:
    return "Not finished: " if isinstance(exc, paper_medicines.Unfinished) else "Not saved: "


def path(profile: str, doc_id: str) -> str:
    return f"/review/{profile}/{doc_id}/medicines"


def waits(state, cfg, profile: str, doc_id: str) -> bool:
    """Whether a paper just verified has a medicine line that waits for an answer, or lost one that a change on the list was made
    from. Never raises: the paper is saved by then, and is found again from Medications."""
    try:
        found = paper_medicines.step(state.ctx.cache_db, cfg.data_root, profile, doc_id)
    except Exception as exc:
        state.log(exc)
        return False
    return found is not None and (bool(found.paper.waiting) or any(g.stands for g in found.paper.gone))


def _row(line, page: int) -> tuple:
    return "med_mentions", 0, page, {"name_raw": line.name, "dose_raw": line.dose}


def beside(cfg, profile: str, paper, lines, *, row=_row, base=path, around: int = 1, strict: bool = False) -> dict[str, dict]:
    """line id -> what stands beside it to compare with: `pictures` ({"src", "page"}, the crop where the row is found on
    its page, else the page), or `text` (a note's own numbered lines, with `around` more each side), or neither. `row` gives what to look for on the page
    and `base` the step's address, for the diagnoses (paper_diagnoses.py). `strict`: only pages that are sure to be shown
    (`review_pages.pages_shown`), and a crop only where it can't be of another line (`alone` in `review_pages.found_crop_png`)."""
    from diagnoser import review_pages, review_screen
    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory

    out = {x.id: {"pictures": [], "text": []} for x in lines}
    if paper.images:
        try:
            entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(paper.doc_id)
            folder = cfg.raw_roots.get(entry.root) if entry else None
            if folder is None or locate(folder, entry.path) is None:
                return out
        except (UserError, OSError):  # the page then says that no picture can be shown
            return out
        spots = [(x, n) for x in lines for n in x.pages]
        if strict:
            shown = review_pages.pages_shown(cfg, paper.doc_id, {n for _x, n in spots})
            spots = [(x, n) for x, n in spots if n in shown]
        table = row(lines[0], 1)[0] if lines else ""
        found = review_pages.row_crop_boxes(cfg, paper.doc_id, [(table, i, n, row(x, n)[3]) for i, (x, n) in enumerate(spots)], strict)
        for i, (x, n) in enumerate(spots):
            src = f"{base(profile, x.doc_id)}/{x.id}/page/{n}.png" if (table, i) in found else f"/review/{profile}/{x.doc_id}/page/{n}.png"
            out[x.id]["pictures"].append({"src": src, "page": n, "crop": (table, i) in found})
    elif any(x.places for x in lines):
        text, _why = review_screen.source_lines(cfg, paper.doc_id)
        for x in lines if text else ():
            shown = sorted({n for a, b in x.places for n in range(max(a - around, 1), min(b + around, len(text)) + 1)})
            out[x.id]["text"] = [(n, text[n - 1]) for n in shown]
    return out


def router(state, look_up_names) -> APIRouter:
    """`look_up_names(state, cfg)` starts the look-up of new medicine names, as Medications does after an add."""
    from diagnoser.serve import paper_diagnoses
    from diagnoser.serve.messages import MESSAGES
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _auto_rebuild, _load, _refresh_form, _render, _undo_doc

    r = APIRouter()

    def opened(profile: str, doc_id: str, msg: str = ""):
        """(cfg, the paper's step), or (None, where to go instead, with the message `msg`)."""
        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _DOC.fullmatch(f"{profile}/{doc_id}"):
            return None, RedirectResponse("/review", status_code=303)
        found = paper_medicines.step(state.ctx.cache_db, cfg.data_root, profile, doc_id)
        if found is None:  # no medicine line, or not in the database, or there is no database
            return None, RedirectResponse(f"/medications?profile={profile}{f'&msg={msg}' if msg in MESSAGES else ''}", status_code=303)
        return cfg, found

    def page(request: Request, cfg, profile: str, step, name: str, status: int = 200, **ctx):
        from diagnoser import review_queue

        shown = [ctx["line"]] if "line" in ctx else step.paper.lines
        others = [p for p in step.papers if p.to_answer and p.doc_id != step.paper.doc_id]
        skipped = step.log.files_skipped
        diagnoses = paper_diagnoses.path(profile, step.paper.doc_id) if paper_diagnoses.waits(state, cfg, profile, step.paper.doc_id) else ""
        return _render(
            name, status, mode=state.mode, profile=profile, step=step, paper=step.paper, home=path(profile, step.paper.doc_id),
            queue=len(review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))),
            diagnoses=diagnoses, others=others, others_href=path(profile, others[0].doc_id) if others else "",
            files_said=events.files_said(skipped) if skipped else "", nav=build_nav_context(state, request, cfg, profile),
            beside=beside(cfg, profile, step.paper, shown), where=paper_medicines.where, day=paper_medicines.plain_day, entry_text=paper_medicines.entry_text, **ctx)

    def refusal(exc: Exception | None) -> dict:
        # An OSError's text can hold a path, so it gets a fixed message.
        return {"error": exc and (str(exc) if isinstance(exc, UserError) else _WRITE_FAILED), "error_prefix": exc and error_prefix(exc)}

    def lines(request: Request, cfg, profile: str, step, status: int = 200, message=None, exc: Exception | None = None, ruled: str = "", marked=None, **ctx):
        return page(request, cfg, profile, step, "paper_medicines.html", status, message=message, undo="", ruled=ruled, marked=marked, **refusal(exc), **ctx,
                    rebuild_notice=state.pop_rebuild_notice())

    def form_page(request: Request, cfg, profile: str, step, line, do: str, typed: dict, status: int = 200, exc: Exception | None = None, made=None):
        return page(request, cfg, profile, step, "paper_medicine_form.html", status, line=line, do=do, typed=typed, made=made, **refusal(exc),
                    groups=step.pick(line, do), kinds=medications.KIND_LABELS, frequencies=[k for k in medications.FREQUENCIES if k],
                    not_sure=paper_medicines.NOT_SURE, paper_day=paper_medicines.paper_day(line, step.today))

    @r.get("/review/{profile}/{doc_id}/medicines")
    async def medicines_page(request: Request, profile: str, doc_id: str, msg: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        cfg, step = opened(profile, doc_id, msg)  # what a press saved is said wherever it lands
        if cfg is None:
            return step
        return lines(request, cfg, profile, step, message=MESSAGES.get(msg), ruled=_undo_doc(ruled), marked=lab_marks.after_verify(state, cfg, marks),
                     chart_offer=chart_offer.after_verify(state, cfg, charts, path(profile, doc_id)))

    @r.post("/review/{profile}/{doc_id}/medicines")
    async def medicines_leave(request: Request, profile: str, doc_id: str):
        """Leave the list as it is for every line this page showed as waiting."""
        sent = (await request.form()).get("lines")  # before the list is read: another save can run while this waits
        cfg, step = opened(profile, doc_id, "paper_gone")
        if cfg is None:
            return step
        shown = {(doc_id, x) for x in (sent if isinstance(sent, str) else "").split()}
        try:
            if step.behind:
                raise paper_medicines.Moved(paper_medicines.BEHIND)
            msg = paper_medicines.leave_all(state.ctx.cache_db, cfg.data_root, profile, cfg.machine_id, shown)
        except (UserError, OSError) as exc:
            cfg, step = opened(profile, doc_id, "papers_cut" if isinstance(exc, paper_medicines.Unfinished) else "paper_gone")  # some may be saved
            return step if cfg is None else lines(request, cfg, profile, step, 422, exc=exc)
        if msg != "papers_none":
            _auto_rebuild(state, cfg)
        return RedirectResponse(f"{path(profile, doc_id)}?msg={'paper_left' if msg == 'papers_left' else msg}", status_code=303)

    @r.get("/review/{profile}/{doc_id}/medicines/{line_id}/page/{n}.png")
    async def medicine_crop(profile: str, doc_id: str, line_id: str, n: int):
        from diagnoser import review_pages

        cfg, step = opened(profile, doc_id)
        if cfg is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            line = step.line(line_id)
            if n not in line.pages:
                return PlainTextResponse("Not found.", status_code=404)
            return Response(review_pages.found_crop_png(cfg, doc_id, _row(line, n)), media_type="image/png")
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:  # a locked or damaged file: MuPDF's errors derive straight from Exception
            state.log(exc)
            return PlainTextResponse("This crop can't be shown: its file couldn't be read.", status_code=404)

    @r.get("/review/{profile}/{doc_id}/medicines/{line_id}")
    async def medicine_form(request: Request, profile: str, doc_id: str, line_id: str, do: str = ""):
        cfg, step = opened(profile, doc_id)
        if cfg is None:
            return step
        try:
            line = step.line(line_id)
        except paper_medicines.Moved as exc:
            return lines(request, cfg, profile, step, 404, exc=exc)
        if do not in ("now", "change", "stop", "listed") or not line.again or step.locked:
            return RedirectResponse(path(profile, doc_id), status_code=303)
        return form_page(request, cfg, profile, step, line, do, paper_medicines.first_fill(line, do))

    @r.post("/review/{profile}/{doc_id}/medicines/{line_id}")
    async def medicine_save(request: Request, profile: str, doc_id: str, line_id: str):
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}  # before the list is read, as above
        cfg, step = opened(profile, doc_id, "paper_gone")
        if cfg is None:
            return step
        do = form.get("do", "")
        saving = form.get("step") == "save" or do in paper_medicines.SETTLE_NOTHING
        root = cfg.data_root
        try:
            line = step.line(line_id)
            if do not in paper_medicines.CHOICES:
                raise paper_medicines.Moved("pick one of the answers")
            if form.get("step") == "edit":
                paper_medicines.ready(step, line, form)
                return form_page(request, cfg, profile, step, line, do, medications.shown_again(root, form))
            if not saving:
                paper_medicines.ready(step, line, form)
                made = paper_medicines.plan(root, profile, step, line, form)
                return form_page(request, cfg, profile, step, line, do, form, made=made)
            msg = medications.say_flag(root, profile, lambda: paper_medicines.save(
                state.ctx.cache_db, root, profile, cfg.machine_id, doc_id, line_id, form))
        except paper_medicines.Moved as exc:  # nothing was written
            cfg, step = opened(profile, doc_id, "paper_gone")
            return step if cfg is None else lines(request, cfg, profile, step, 409, exc=exc)
        except paper_medicines.Again as exc:
            return form_page(request, cfg, profile, step, line, do, form, 422, exc=exc, made=exc.made)
        except (UserError, OSError) as exc:
            if do in ("leave", "later"):
                return lines(request, cfg, profile, step, 422, exc=exc)
            return form_page(request, cfg, profile, step, line, do, medications.shown_again(root, form), 422, exc=exc)
        if do in ("now", "change", "stop"):
            _refresh_form(state, cfg)
        _auto_rebuild(state, cfg)
        if do == "now":
            look_up_names(state, cfg)
        return RedirectResponse(f"{path(profile, doc_id)}?msg={msg}", status_code=303)

    return r
