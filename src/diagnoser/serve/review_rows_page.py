"""After a document is saved: bringing it back, opening it again, its rows, and the pictures of a row or a page."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser import verifylock
from diagnoser.errors import UserError
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import _REVIEW_DOC, ServeState, _auto_rebuild, _load, _render


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    @r.post("/review/{profile}/{doc_id}/restore")
    async def review_restore(profile: str, doc_id: str, request: Request):
        from diagnoser import not_mine, review_queue, review_save

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        counts = False
        try:
            if not_mine.is_away(cfg.data_root, profile, doc_id):
                counts = not_mine.put_back(cfg.data_root, profile, doc_id, cfg.machine_id)
            else:
                review_save.restore(cfg.data_root, profile, doc_id, cfg.machine_id)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "the staging file couldn't be updated; try again"
            items = review_queue.queue_items(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            return _render(
                "review_queue.html" if items else "review_done.html",
                422,
                mode=state.mode,
                cfg=cfg,
                items=items,
                progress=review_queue.progress_counts(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)),
                message=None,
                rebuild_notice=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
                dismissed=review_save.dismissed_items(cfg.data_root),
                undo="",
            )
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review/{profile}/{doc_id}{'/rows?msg=put_back' if counts else '?msg=restored'}", status_code=303)

    @r.post("/review/{profile}/{doc_id}/reopen")
    async def review_reopen(profile: str, doc_id: str):
        from diagnoser import review_save

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            review_save.reopen(cfg.data_root, profile, doc_id, cfg.machine_id)
        except UserError as exc:
            if "already open" in str(exc):
                return RedirectResponse(f"/review/{profile}/{doc_id}", status_code=303)
            return RedirectResponse(f"/trends?profile={profile}&msg=noreopen", status_code=303)
        except OSError:
            return RedirectResponse(f"/trends?profile={profile}&msg=noreopen", status_code=303)
        verifylock.hold(cfg.data_root, cfg.machine_id)  # only once the reopen succeeded: a failed one leaves no lock
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reopened", status_code=303)

    @r.get("/review/{profile}/{doc_id}/rows")
    async def review_rows(request: Request, profile: str, doc_id: str, msg: str = ""):
        from diagnoser import rowdrop_page

        cfg = _load(state)
        try:
            model = rowdrop_page.page_model(cfg.data_root, profile, doc_id, auto_read=bool(cfg.auto_read_digital_labs)) if cfg is not None and cfg.data_root else None
        except UserError:
            model = None
        if model is None:
            return RedirectResponse("/trends", status_code=303)
        return _render(
            "review_rows.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, profile),
            **model,
        )

    @r.post("/review/{profile}/{doc_id}/rows")
    async def review_rows_save(profile: str, doc_id: str, request: Request):
        from diagnoser import rowdrop_page

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/trends", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        try:
            if not form.get("row_key"):  # a position alone may be another row by now; `act` compares the name
                raise UserError(rowdrop_page.CHANGED)
            msg = rowdrop_page.act(cfg.data_root, profile, doc_id, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            try:
                model = rowdrop_page.page_model(cfg.data_root, profile, doc_id, auto_read=bool(cfg.auto_read_digital_labs))
            except UserError:
                return RedirectResponse("/trends", status_code=303)
            return _render(
                "review_rows.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        # As every other write to a verified document, and only once the drop succeeded: a failed one leaves no lock.
        verifylock.hold(cfg.data_root, cfg.machine_id)
        return RedirectResponse(f"/review/{profile}/{doc_id}/rows?msg={msg}", status_code=303)

    @r.get("/review/{profile}/{doc_id}/crop/{table}/{index}.png")
    async def review_row_crop(profile: str, doc_id: str, table: str, index: int):
        from diagnoser import review_files, review_pages

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}") or not (review_files.is_staged(cfg.data_root, profile, doc_id) or review_files.verified_path(cfg.data_root, profile, doc_id).is_file()):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            png = review_pages.row_crop_png(cfg, cfg.data_root, profile, doc_id, table, index)
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This crop can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    @r.get("/review/{profile}/{doc_id}/page/{n}.png")
    async def review_page_image(profile: str, doc_id: str, n: int):
        from diagnoser import review_files, review_pages

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}") or not (
            review_files.is_staged(cfg.data_root, profile, doc_id) or review_files.verified_path(cfg.data_root, profile, doc_id).is_file()
        ):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            png = review_pages.page_png(cfg, doc_id, n)
        except UserError as exc:
            return PlainTextResponse(str(exc), status_code=404)
        except Exception as exc:  # a locked file, or a damaged one: MuPDF's errors derive straight from Exception
            state.log(exc)
            return PlainTextResponse("This page can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    return r
