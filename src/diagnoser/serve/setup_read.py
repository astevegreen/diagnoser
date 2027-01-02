"""The New papers page itself, and its button that reads the papers."""

from __future__ import annotations

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from diagnoser import sending, setup_page, transcribe
from diagnoser.errors import UserError
from diagnoser.serve.setup_parts import _parts_message


def read_router(state, render, load, messages: dict[str, tuple[str, str]], _script_props, _run_action, _authors) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _profiles

    router = APIRouter()

    @router.get("/setup/run/extract")
    def setup_extract_preview(request: Request, file_type: str = "all", batch_limit: str = "", text_as_note: str | None = None, msg: str = "",
                              look: str = ""):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        has_key, _ = setup_page._has_gemini_key(state)
        # The batch the go-ahead box is for: all ready files, or the one a refusal sent the owner back with.
        chosen_type = file_type if file_type in setup_page.VALID_EXTRACT_TYPES - {setup_page.SEND_AGAIN} else "all"
        try:
            chosen_limit = setup_page.parse_batch_limit(batch_limit)
        except UserError:
            chosen_limit = None
        if chosen_limit not in setup_page.EXTRACT_BATCH_CHOICES:  # one the select can't show: the box and select both use all
            chosen_limit = None
        chosen_note = text_as_note == "1" if text_as_note is not None else not has_key  # the box's default
        plan = batch = nothing = waits = send_again = again_plan = None
        again_mark = ""
        copies: dict = {"flagged": [], "apart": []}
        authors: dict | None = None
        doubts: dict[str, list[str]] = {}
        again_doubts: dict[str, list[str]] = {}
        try:
            preview = setup_page.preview_extract(cfg)
            doubts = setup_page.whose_doubts(cfg, preview.files)
            copies = setup_page.new_copy_rows(cfg)
            authors = _authors(cfg)
            doc_ids, batch = setup_page.select_extract_candidates(
                cfg, file_type=chosen_type, batch_limit=chosen_limit, text_as_note=chosen_note
            )
            if not has_key and chosen_type == "all" and preview.ready_pdf and not batch.ready_pdf and batch.total_ready:
                # A batch that needs no key, while a PDF waits for one: the page can't offer "All", so it names the kind this batch holds.
                chosen_type = "csv" if batch.ready_csv else "text"
                doc_ids, batch = setup_page.select_extract_candidates(
                    cfg, file_type=chosen_type, batch_limit=chosen_limit, text_as_note=chosen_note
                )
            plan = setup_page.extract_plan(cfg, doc_ids, text_as_note=chosen_note, model=transcribe.DEFAULT_MODEL)
            waits = None if preview.total_ready else setup_page.waits_on_inventory(preview)
            if not (preview.total_ready or authors["undecided"] or authors["to_check"] or waits):
                nothing = setup_page.nothing_waiting(state.ctx, cfg, preview)
            if preview.refused:
                again_ids, send_again = setup_page.select_extract_candidates(cfg, file_type=setup_page.SEND_AGAIN)
                again_plan = setup_page.extract_plan(cfg, again_ids, text_as_note=False, model=transcribe.DEFAULT_MODEL)
                again_mark = setup_page.again_mark(state, cfg, again_ids)
                again_doubts = setup_page.whose_doubts(cfg, send_again.files)
            error = None
            error_fixes: list[setup_page.FixAction] = []
        except UserError as exc:
            preview = send_again = None
            error, error_fixes = setup_page.explain_error(
                state.ctx,
                cfg,
                str(exc),
                action="extract",
                is_fixtures=(state.mode == "fixtures"),
            )
        headers, enhance_sri = _script_props(request, 200)
        return render(
            "setup_extract.html",
            200,
            headers=headers,
            enhance_sri=enhance_sri,
            mode=state.mode,
            cfg=cfg,
            preview=preview,
            new_copies=copies,
            authors=authors,
            batch=batch,
            nothing=nothing,
            waits=waits,
            send_again=send_again,
            again_plan=again_plan,
            again_mark=again_mark,
            look_again=look == "again",
            unusable=setup_page.UNUSABLE,
            folder_names={token: path.name for token, path in cfg.raw_roots.items()},
            names=dict(_profiles(cfg.data_root)),
            doubts=doubts,
            again_doubts=again_doubts,
            no_person=setup_page.NO_PERSON,
            nobodys_folder=setup_page.NOBODYS_FOLDER,
            author_reasons=[setup_page.SENDING_SKIPS[r] for r in sending.WAITING],
            message=_parts_message(request) or messages.get(msg),
            plan=plan,
            chosen_type=chosen_type,
            chosen_limit=chosen_limit,
            chosen_note=chosen_note,
            has_gemini_key=has_key,
            error=error,
            error_fixes=error_fixes,
            nav=build_nav_context(state, request, cfg),
        )

    @router.post("/setup/run/extract")
    def setup_run_extract(
        request: Request,
        text_as_note: str = Form(""),
        file_type: str = Form("all"),
        batch_limit: str = Form(""),
        confirm_pages: str = Form(""),
        shown_pages: str | None = Form(None),
        shown_second_model: str = Form(""),
        shown_files: str | None = Form(None),
        shown_batch: str = Form(""),
        shown_doubts: str = Form(""),
        shown_mark: str = Form(""),
        shown_note: str = Form(""),
    ):
        local_note = text_as_note == "1"

        def _do(s, c):
            limit = setup_page.parse_batch_limit(batch_limit)
            return setup_page.run_extract_action(
                s, c, text_as_note=local_note, file_type=file_type, batch_limit=limit,
                confirm_pages=setup_page.parse_confirm_pages(confirm_pages),
                shown=setup_page.parse_shown(shown_pages, shown_second_model, shown_files, shown_batch, shown_mark, shown_doubts, shown_note),
            )

        return _run_action(request, _do, action="extract")

    return router
