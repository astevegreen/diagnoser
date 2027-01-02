"""Review: the queue, one document at a time, its saves, what is hidden from AI helpers, and the marks on single rows."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, RedirectResponse

from diagnoser import skipped, verifylock
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import chart_offer
from diagnoser.serve import lab_marks as marks_page
from diagnoser.serve import paper_diagnoses as dx_page
from diagnoser.serve import paper_meds
from diagnoser.serve.messages import _UNDOABLE, MESSAGES
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import _REVIEW_DOC, MAX_FIELDS, ServeState, _auto_rebuild, _closed, _load, _profiles, _render, _undo_doc


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    @r.get("/review")
    async def review_queue_page(request: Request, msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        from diagnoser import (
            note_reading, review_queue,
            review_save,
        )

        cfg = _load(state)
        auto_read = bool(cfg.auto_read_digital_labs) if cfg is not None else False
        items = review_queue.queue_items(cfg.data_root, auto_read=auto_read) if cfg is not None and cfg.data_root else []
        dismissed = review_save.dismissed_items(cfg.data_root) if cfg is not None and cfg.data_root else []
        local_notes = note_reading.verified_notes(cfg.data_root) if cfg is not None and cfg.data_root else []
        sample_rows = review_queue.sample_items(cfg.data_root, auto_read=auto_read, cfg=cfg) if cfg is not None and cfg.data_root else []
        progress = (
            review_queue.progress_counts(cfg.data_root, auto_read=auto_read)
            if cfg is not None and cfg.data_root
            else {"verified": 0, "waiting": 0, "total": 0, "skipped": 0}
        )
        notice = state.pop_rebuild_notice()
        scan_notice = state.pop_home_notice()  # Add new papers, pressed here, found nothing or couldn't look
        nav = build_nav_context(state, request, cfg)
        people = bool(cfg is not None and cfg.data_root and _profiles(cfg.data_root))
        if cfg is not None and cfg.data_root:
            nav["skipped"] = skipped.with_review_files(nav["skipped"], cfg.data_root)
        if items:
            return _render(
                "review_queue.html",
                mode=state.mode,
                cfg=cfg,
                items=items,
                sample_rows=sample_rows,
                progress=progress,
                message=MESSAGES.get(msg),
                rebuild_notice=notice,
                scan_notice=scan_notice,
                people=people,
                error=None,
                nav=nav,
                dismissed=dismissed,
                local_notes=local_notes,
                undo=_undo_doc(undo) if msg in _UNDOABLE else "",
                ruled=_undo_doc(ruled),
                marked=marks_page.after_verify(state, cfg, marks),
                chart_offer=chart_offer.after_verify(state, cfg, charts),
            )
        return _render(
            "review_done.html",
            mode=state.mode,
            cfg=cfg,
            sample_rows=sample_rows,
            progress=progress,
            message=MESSAGES.get(msg),
            rebuild_notice=notice,
            scan_notice=scan_notice,
            people=people,
            error=None,
            nav=nav,
            dismissed=dismissed,
            local_notes=local_notes,
            undo=_undo_doc(undo) if msg in _UNDOABLE else "",
            ruled=_undo_doc(ruled),
            marked=marks_page.after_verify(state, cfg, marks),
            chart_offer=chart_offer.after_verify(state, cfg, charts),
        )

    @r.get("/review/next")
    async def review_next(msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = ""):
        from diagnoser import (
            review_queue,
        )

        cfg = _load(state)
        q = review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)) if cfg is not None and cfg.data_root else []
        suffix = f"?msg={msg}" if msg in MESSAGES else ""
        if suffix and msg in _UNDOABLE and _undo_doc(undo):
            suffix += f"&undo={undo}"
        if suffix and _undo_doc(ruled):
            suffix += f"&ruled={ruled}"
        if suffix and _undo_doc(marks):
            suffix += f"&marks={marks}"
        if suffix and _undo_doc(charts):
            suffix += f"&charts={charts}"
        if q:
            return RedirectResponse(f"/review/{q[0][0]}/{q[0][1]}{suffix}", status_code=303)
        return RedirectResponse(f"/review{suffix}", status_code=303)

    @r.get("/review/{profile}/{doc_id}")
    async def review_doc(request: Request, profile: str, doc_id: str, msg: str = "", undo: str = "", ruled: str = "", marks: str = "", charts: str = "", view: str = ""):
        from diagnoser import (
            review_screen, setup_reading,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        try:
            model = review_screen.screen(cfg.data_root, profile, doc_id, cfg=cfg)
        except UserError:
            return RedirectResponse("/review", status_code=303)
        lock = verifylock.other(cfg.data_root, cfg.machine_id)  # only read: a GET writes nothing, a save or verify takes it
        return _render(
            "review.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            lock=lock,
            reextract=setup_reading.reextract_state(cfg.data_root, profile, doc_id),
            nav=build_nav_context(state, request, cfg, profile),
            undo=_undo_doc(undo) if msg in _UNDOABLE else "",
            ruled=_undo_doc(ruled),
            marked=marks_page.after_verify(state, cfg, marks),
            chart_offer=chart_offer.after_verify(state, cfg, charts, f"/review/{profile}/{doc_id}"),
            show_all=view == "all",
            **model,
        )

    @r.post("/review/{profile}/{doc_id}")
    async def review_save(profile: str, doc_id: str, request: Request):
        from diagnoser import (
            date_settle, review_files, review_form, review_mask, review_queue,
            review_save, review_screen, sending,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form(max_fields=MAX_FIELDS)).multi_items() if isinstance(v, str)}
        form.setdefault("drawn_from", "")  # a form that doesn't say which record it was drawn from is refused too

        def refused(exc: review_files.RecordChanged):
            return _render(
                "review.html", 409, mode=state.mode, message=None, error=str(exc), error_prefix="Not saved: ", lock=None,
                nav=build_nav_context(state, request, cfg, profile), **review_mask.refused_screen(cfg.data_root, profile, doc_id, form),
            )

        action = form.get("action")
        # "Open them all" and "Show doubtful rows only": the draft is saved, and the page comes back with those rows open or folded.
        show_all = action == "draft_all"
        if action != "dismiss":  # that names no row and saves nothing typed
            try:
                review_files.check_page(cfg.data_root, profile, doc_id, form)
            except review_files.RecordChanged as exc:
                return refused(exc)
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            if action == "verify" and form.get("whose") == "other":
                review_form.save_draft(cfg.data_root, profile, doc_id, form)
                return RedirectResponse(f"/review/{profile}/{doc_id}/not-mine", status_code=303)
            if action == "verify":
                ev = review_save.verify(cfg.data_root, profile, doc_id, form, cfg.machine_id, cfg=cfg)
                try:  # the author the owner just confirmed is the one a later send goes by
                    sending.keep_author(cfg.data_root, doc_id, form.get("authored_by"))
                except (UserError, OSError) as exc:
                    state.log(exc)
                _auto_rebuild(state, cfg)
                msg_key = "revised" if ev["revision"] > 1 else "verified"
                if paper_meds.waits(state, cfg, profile, doc_id):  # its medicines beside the list, then the next paper
                    target = f"{paper_meds.path(profile, doc_id)}?msg={'paper_verified' if msg_key == 'verified' else msg_key}"
                elif dx_page.waits(state, cfg, profile, doc_id):  # then the diagnoses it names, beside the person's issues
                    target = f"{dx_page.path(profile, doc_id)}?msg={'dx_verified' if msg_key == 'verified' else msg_key}"
                elif review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)):
                    target = f"/review/next?msg={msg_key}"
                else:
                    target = f"/review?msg={msg_key}"
                if review_screen.ruled_out(cfg.data_root, profile, doc_id):
                    target += f"&ruled={profile}/{doc_id}"
                if marks_page.after_verify(state, cfg, f"{profile}/{doc_id}"):
                    target += f"&marks={profile}/{doc_id}"
                if chart_offer.after_verify(state, cfg, f"{profile}/{doc_id}"):
                    target += f"&charts={profile}/{doc_id}"
                return RedirectResponse(target, status_code=303)
            if action == "dismiss":
                review_save.dismiss(cfg.data_root, profile, doc_id, cfg.machine_id, reason=form.get("reason", ""))
                _auto_rebuild(state, cfg)
                target = "/review/next" if review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)) else "/review"
                return RedirectResponse(f"{target}?msg=dismissed&undo={profile}/{doc_id}", status_code=303)
            if action == "apply_date":
                review_form.apply_candidate_date(cfg.data_root, profile, doc_id, form, form.get("picked_doc_date", ""))
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=date_applied", status_code=303)
            if action and action.startswith("add_line-"):
                table = review_form.add_line(cfg.data_root, profile, doc_id, form, action.removeprefix("add_line-"))
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=line_added#add-{table}", status_code=303)
            if action in ("read_month_first", "read_day_first"):
                order = action.removeprefix("read_")
                if review_form.said_only_the_order(cfg.data_root, profile, doc_id, form) and date_settle.switch(cfg.data_root, profile, doc_id, order, cfg):
                    _auto_rebuild(state, cfg)
                    waiting = review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
                    if (profile, doc_id) in waiting:  # some of its rows still need a person
                        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=order_auto_read_part", status_code=303)
                    return RedirectResponse(f"/review{'/next' if waiting else ''}?msg=order_auto_read", status_code=303)
                review_form.apply_date_order(cfg.data_root, profile, doc_id, form, order)
                return RedirectResponse(f"/review/{profile}/{doc_id}?msg=order_applied", status_code=303)
            review_form.save_draft(cfg.data_root, profile, doc_id, form)
            if (term := form.get("term", "").strip()) and action in ("draft", "draft_all", "draft_doubtful"):
                # Enter in "Text to mask" presses the review form's Save draft: keep the text there, and mask nothing yet.
                return _render(
                    "review.html", 200, mode=state.mode, lock=None, mask_term=term, mask_field=form.get("field", ""), show_all=show_all,
                    message=("ok", "Draft saved. Nothing is masked yet: press Mask this everywhere to add the text in its box to the privacy list."),
                    nav=build_nav_context(state, request, cfg, profile), **review_screen.screen(cfg.data_root, profile, doc_id, cfg=cfg),
                )
        except review_files.RecordChanged as exc:
            return refused(exc)
        except (UserError, OSError) as exc:
            # Keep what was typed, and show the screen again with the reason (rendered here, never put in a URL).
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            try:
                try:
                    review_form.save_draft(cfg.data_root, profile, doc_id, form)
                    model = review_screen.screen(cfg.data_root, profile, doc_id, cfg=cfg)
                except OSError:
                    reason += ". The draft couldn't be saved: what you typed is only in the fields below, so keep this page open until a save works"
                    model = review_screen.screen(cfg.data_root, profile, doc_id, typed=form, cfg=cfg)
            except review_files.RecordChanged as exc2:
                return refused(exc2)
            except UserError:
                reason += ". The staging file couldn't be read: what you typed is only in the fields below, so keep this page open until a save works"
                model = review_screen.fallback_screen(profile, doc_id, form)
            return _render(
                "review.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                lock=None,
                show_all=show_all,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        if action in ("draft_all", "draft_doubtful"):
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=draft{'&view=all' if show_all else ''}#rows-shown", status_code=303)
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=draft", status_code=303)

    @r.post("/review/{profile}/{doc_id}/reextract")
    async def review_reextract(profile: str, doc_id: str, request: Request):
        from diagnoser import (
            review_screen, setup_reading,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        error, status = None, 422
        if not state.run_lock.acquire(blocking=False):
            error, status = "Another task is already running. Wait a moment and try again.", 409
        else:
            try:
                setup_reading.run_reextract_action(state, cfg, profile, doc_id)
            except GateRefused as exc:
                error, status = str(exc), 403
            except UserError as exc:
                error = str(exc)
            except Exception as exc:
                state.log(exc)
                error, status = "The re-extract couldn't finish; look for the newest error file in the logs folder.", 500
            finally:
                state.run_lock.release()
        if error is None:
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reextracted", status_code=303)
        try:
            model = review_screen.screen(cfg.data_root, profile, doc_id, cfg=cfg)
        except UserError:
            return RedirectResponse("/review", status_code=303)
        return _render(
            "review.html", status, mode=state.mode, message=None, error=error, error_prefix="Not re-extracted: ", lock=None,
            nav=build_nav_context(state, request, cfg, profile), **model,
        )

    @r.post("/review/{profile}/{doc_id}/mask")
    async def review_mask(profile: str, doc_id: str, request: Request):
        from diagnoser import (
            review_files, review_form, review_mask, review_screen,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form(max_fields=MAX_FIELDS)).multi_items() if isinstance(v, str)}
        form.setdefault("drawn_from", "")
        term = form.get("term", "")
        field = form.get("field", "")
        rows_sent = form.get("action") == "mask"  # the review form's button: what was typed in the rows comes with it
        try:
            review_files.check_page(cfg.data_root, profile, doc_id, form)
        except review_files.RecordChanged as exc:
            return _render(
                "review.html", 409, mode=state.mode, message=None, error_prefix="Not masked: ", lock=None, mask_term=term, mask_field=field,
                error=f"{exc}. Nothing was masked either: open the document as it is now, then type the text to mask again"
                if rows_sent else
                "This document changed since you opened this page, so nothing was written. It is shown below as it is now, "
                "with your text still in the box: press Mask this everywhere again. Fields you had changed and not saved aren't "
                "shown; your browser's Back button may still have them",
                nav=build_nav_context(state, request, cfg, profile),
                **(review_mask.refused_screen(cfg.data_root, profile, doc_id, form) if rows_sent else review_screen.screen(cfg.data_root, profile, doc_id, cfg=cfg)),
            )
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            if rows_sent:  # kept as a draft first, so the masking below reaches what was typed by the same rules as the rest
                try:
                    review_form.save_draft(cfg.data_root, profile, doc_id, form)
                except OSError as exc:  # nothing is masked yet, so what was typed can be shown again as it was
                    state.log(exc)
                    return _render(
                        "review.html", 422, mode=state.mode, message=None, lock=None, error_prefix="Not masked: ",
                        error="a file couldn't be written; what you typed is only in the fields below, so keep this page open and try again",
                        nav=build_nav_context(state, request, cfg, profile), **review_screen.screen(cfg.data_root, profile, doc_id, typed=form, cfg=cfg),
                    )
            res = review_mask.mask_and_rescrub(cfg.data_root, profile, term, field, cfg.machine_id)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            verified_updated = getattr(exc, "verified_updated", 0)
            if verified_updated > 0:
                _auto_rebuild(state, cfg)
                rebuild_notice = state.pop_rebuild_notice()
            else:
                rebuild_notice = None
            reason = str(exc) if isinstance(exc, UserError) else "the privacy list or a record couldn't be updated; try again"
            try:
                model = review_screen.screen(cfg.data_root, profile, doc_id, cfg=cfg)
            except UserError:
                return _closed(request, 422, "Not updated", reason)
            return _render(
                "review.html",
                422,
                mode=state.mode,
                message=None,
                rebuild_notice=rebuild_notice,
                error=reason,
                lock=None,
                nav=build_nav_context(state, request, cfg, profile),
                **model,
            )
        n = res["staged_updated"] + res["verified_updated"]
        counts_msg = f"Now hidden in {n} paper{'' if n == 1 else 's'} Diagnoser had already read." if n else "No paper that Diagnoser had already read needed a change."
        if res["verified_updated"] > 0:
            _auto_rebuild(state, cfg)
            rb = state.pop_rebuild_notice()
            if rb and rb[0] == "warn":
                state.set_rebuild_notice("warn", f"{counts_msg} {rb[1]}")
            else:
                state.set_rebuild_notice("ok", counts_msg)
        else:
            state.set_rebuild_notice("ok", counts_msg)
        if note := review_mask.emptied_note(res["emptied"]):
            state.add_rebuild_notice("warn", note)
        return RedirectResponse(f"/review/{profile}/{doc_id}?msg=masked_saved", status_code=303)

    @r.get("/review/{profile}/{doc_id}/ai-view")
    async def review_ai_view(request: Request, profile: str, doc_id: str):
        from diagnoser import (
            review_preview,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            model = review_preview.ai_preview(cfg.data_root, state.ctx.cache_db, profile, doc_id)
        except FileNotFoundError:
            return PlainTextResponse("Not found.", status_code=404)
        return _render(
            "review_ai.html",
            mode=state.mode,
            nav=build_nav_context(state, request, cfg, profile),
            **model,
        )

    @r.post("/review/{profile}/{doc_id}/dismiss")
    async def review_dismiss(profile: str, doc_id: str, request: Request):
        from diagnoser import (
            review_queue, review_save,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or not _REVIEW_DOC.fullmatch(f"{profile}/{doc_id}"):
            return RedirectResponse("/review", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            review_save.dismiss(cfg.data_root, profile, doc_id, cfg.machine_id, reason=form.get("reason", ""))
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "the staging file couldn't be updated; try again"
            items = review_queue.queue_items(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            progress = review_queue.progress_counts(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
            tpl = "review_queue.html" if items else "review_done.html"
            return _render(
                tpl,
                422,
                mode=state.mode,
                cfg=cfg,
                items=items,
                progress=progress,
                message=None,
                rebuild_notice=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, profile),
            )
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/review?msg=dismissed&undo={profile}/{doc_id}", status_code=303)

    @r.post("/trust/{profile}/confirm-row")
    async def trust_confirm_row(profile: str, request: Request):
        import re as _re
        from diagnoser import (
            layout, review_rulings,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/review", status_code=303)
        form = await request.form()
        doc_id = str(form.get("doc_id") or "")
        if not _re.fullmatch(layout.DOC_ID, doc_id):
            return _closed(request, 422, "Not confirmed", "Invalid document id.")
        table = str(form.get("table") or "")
        rk = str(form.get("row_key") or "")
        source = str(form.get("source") or "sample")
        return_to = str(form.get("return_to") or "review")
        try:
            review_rulings.confirm_row(cfg.data_root, profile, doc_id, table, rk, cfg.machine_id, source=source)
        except (UserError, OSError) as exc:
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _closed(request, 422, "Not confirmed", f"{reason}.")
        _auto_rebuild(state, cfg)
        if return_to == "briefs":
            return RedirectResponse(f"/briefs?profile={profile}&msg=row_confirmed#confirm-brief-rows", status_code=303)
        return RedirectResponse("/review?msg=row_confirmed", status_code=303)

    @r.post("/trust/{profile}/reject-row")
    async def trust_reject_row(profile: str, request: Request):
        import re as _re
        from diagnoser import (
            layout, review_rulings,
            verifylock,
        )

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/review", status_code=303)
        form = await request.form()
        doc_id = str(form.get("doc_id") or "")
        if not _re.fullmatch(layout.DOC_ID, doc_id):
            return _closed(request, 422, "Not saved", "Invalid document id.")
        table = str(form.get("table") or "")
        rk = str(form.get("row_key") or "")
        reason_in = str(form.get("reason") or "")
        return_to = str(form.get("return_to") or "review")
        try:
            event = review_rulings.reject_row(cfg.data_root, profile, doc_id, table, rk, cfg.machine_id, reason=reason_in)
        except (UserError, OSError) as exc:
            if "already open" in str(exc):
                return RedirectResponse(f"/review/{profile}/{doc_id}", status_code=303)
            if isinstance(exc, OSError):
                state.log(exc)
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _closed(request, 422, "Not saved", f"{reason}.")
        if event["kind"] == "document_reopened":  # a document a person verified: the value is put right there
            verifylock.hold(cfg.data_root, cfg.machine_id)
            return RedirectResponse(f"/review/{profile}/{doc_id}?msg=reopened", status_code=303)
        _auto_rebuild(state, cfg)
        if return_to == "briefs":
            return RedirectResponse(f"/briefs?profile={profile}&msg=row_rejected#confirm-brief-rows", status_code=303)
        return RedirectResponse("/review?msg=row_rejected", status_code=303)

    return r
