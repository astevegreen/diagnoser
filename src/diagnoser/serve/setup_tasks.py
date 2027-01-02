"""The Setup page's background tasks: starting one, its page, its status and cancelling it."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse

from diagnoser import (
    cli, gates, keystore, sent_papers, setup_actions, setup_fixes, setup_papers, setup_reading, setup_reading_test,
    transcribe,
)
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import tasks
from diagnoser.serve.setup_parts import _beside_the_form, _logs_hint, _typed_folder, _wants_json

_TASK_LABELS = {
    "inventory": ("file", "Scan record folders"),
    "extract": ("file", "Read new papers"),
    "import": ("step", "Import inbox & Garmin"),
    "refs": ("step", "Look up medication names"),
    "backup": ("file", "Encrypted backup"),
    "reading-test": ("report", "Reading test"),
}


def tasks_router(state, render, load, _page, _script_props, _to_review) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context

    router = APIRouter()

    @router.post("/setup/tasks/{action}")
    async def setup_start_task(request: Request, action: str):
        wants_json = _wants_json(request)
        if action not in tasks.TASK_ACTIONS:
            if wants_json:
                return JSONResponse({"error": "Unknown task action."}, status_code=404)
            return render("closed.html", 404, nav=build_nav_context(state, request, load(state)), title="Not found", text="Unknown setup task.")

        form = await request.form()
        file_type = str(form.get("file_type") or "all")
        batch_limit_raw = str(form.get("batch_limit") or "")
        text_as_note = str(form.get("text_as_note") or "") == "1" and file_type != setup_papers.SEND_AGAIN
        confirm_pages = setup_reading.parse_confirm_pages(str(form.get("confirm_pages") or ""))
        shown = setup_reading.parse_shown(form.get("shown_pages"), form.get("shown_second_model"), form.get("shown_files"), form.get("shown_batch"),
                                       form.get("shown_mark"), form.get("shown_doubts"), form.get("shown_note"))
        backup_dest = str(form.get("backup_dest") or "")

        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            if wants_json:
                return JSONResponse(
                    {"error": "This computer isn't set up yet. Ask the person who set this up to finish it."},
                    status_code=422,
                )
            return RedirectResponse("/setup?msg=noconfig", status_code=303)

        cleaned_dest = backup_dest.strip()
        extra_labels = {cleaned_dest: "backup destination"} if action == "backup" and len(cleaned_dest) >= 3 else None
        def redact(text):
            return setup_fixes.redact_message(state.ctx, cfg, text, extra_labels=extra_labels)

        sent = _typed_folder(backup_dest) if action == "backup" else None

        def _err(status_code: int, message: str, fixes: list[setup_fixes.FixAction] | None = None):
            if wants_json:
                if sent is not None:  # the page the form is on stays, with the form as it is
                    fixes = _beside_the_form(fixes or [], sent[1], sent[1])
                payload: dict[str, object] = {"error": message}
                if fixes:
                    payload["fixes"] = [{"label": f.label, "href": f.href, "method": f.method} for f in fixes]
                return JSONResponse(payload, status_code=status_code)
            return _page(
                request,
                status_code,
                error=message,
                error_fixes=fixes,
                active_section={"backup": "backup", "reading-test": "auto_read"}.get(action),
                sent=sent,
            )

        if not state.run_lock.acquire(blocking=False):
            return _err(
                409,
                "Another setup task is already running. Wait a moment and try again.",
                setup_fixes.suggest_fixes("already running", action=action, status_code=409),
            )

        limit: int | None = None
        count = 0  # how many files the task will go through, when that is known before it starts
        tr = second = None
        dest_path = None
        try:
            if action == "inventory":
                gates.check_encryption(state.ctx, cfg, what="Scan record folders")
                if not cfg.raw_roots:
                    raise UserError("No record folders are configured in your machine settings yet.")
            elif action == "import":
                gates.check_encryption(state.ctx, cfg, what="Import inbox files")
            elif action == "refs":
                if getattr(state, "mode", "real") == "fixtures":
                    raise UserError(
                        "Demo mode never calls outside services. "
                        "Start Diagnoser normally when you're ready to look up your own medication names."
                    )
                gates.check_encryption(state.ctx, cfg, what="Look up medication names")
            elif action == "extract":
                gates.check_encryption(state.ctx, cfg, what="Read new papers")
                limit = setup_papers.parse_batch_limit(batch_limit_raw)
                doc_ids, preview = setup_papers.select_extract_candidates(
                    cfg, file_type=file_type, batch_limit=limit, text_as_note=bool(text_as_note)
                )
                needs_gemini = preview.ready_pdf > 0 or (preview.ready_text > 0 and not text_as_note)
                if getattr(state, "mode", "real") == "fixtures" and (
                    needs_gemini
                    or not setup_reading.is_fixtures_extract_allowed(file_type, preview, text_as_note=text_as_note)
                ):
                    raise UserError(
                        "Demo mode never calls the live Gemini API or reads your real password vault. "
                        "Start Diagnoser normally when you're ready to extract your own files."
                    )
                tr = cli.make_transcriber() if needs_gemini else None
                if isinstance(tr, transcribe.GeminiTranscriber) and tr._client is None and not keystore.has_gemini_key():
                    raise UserError("no Gemini API key is stored; add one under AI reader key on Setup")
                if file_type == setup_papers.SEND_AGAIN:
                    setup_reading.check_again(state, cfg, doc_ids, shown)
                setup_reading.check_extract_pages(  # refused here, before the task starts, so the page shows it at once
                    cfg, doc_ids, text_as_note=text_as_note, confirmed_pages=confirm_pages,
                    model=transcribe.DEFAULT_MODEL, file_type=file_type, batch_limit=limit, shown=shown,
                    files=preview.files,
                )
                count = len(preview.files)
            elif action == "reading-test":
                if getattr(state, "mode", "real") == "fixtures":
                    raise UserError(
                        "Demo mode never calls the live Gemini API, so the reading test can't run here. "
                        "Start Diagnoser normally when you're ready to run it."
                    )
                gates.check_encryption(state.ctx, cfg, what="Run the reading test")
                tr = cli.make_transcriber()
                if isinstance(tr, transcribe.GeminiTranscriber) and tr._client is None and not keystore.has_gemini_key():
                    raise UserError("The reading test needs an AI reader (Gemini) key. Add your key under AI reader key on Setup.")
                second = cli.make_second_transcriber(cfg)
                shown = form.get("second_model")  # the page says which models it named a cost for
                if shown is not None and shown != transcribe.second_model(cfg):
                    raise UserError("The second model changed since this page was opened, and with it what the test costs. "
                                    "Look at the cost again, then start it.")
            elif action == "backup":
                if getattr(state, "mode", "real") == "fixtures":
                    raise UserError(
                        "Demo mode cannot write an encrypted backup to disk. "
                        "Start Diagnoser normally when you're ready to back up your own records."
                    )
                gates.check_encryption(state.ctx, cfg, what="Run encrypted backup")
                dest_path = setup_actions.validate_backup_dest(state.ctx, cfg, backup_dest)
        except GateRefused as exc:
            state.run_lock.release()
            plain, fixes = setup_fixes.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=403,
                is_fixtures=(state.mode == "fixtures"),
            )
            return _err(403, plain, fixes)
        except setup_reading.NotAllRead as exc:
            state.run_lock.release()
            return _err(422, redact(str(exc)), [exc.fix])
        except UserError as exc:
            state.run_lock.release()
            plain, fixes = setup_fixes.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=422,
                is_fixtures=(state.mode == "fixtures"),
            )
            if isinstance(exc, setup_reading.PagesOverCeiling):
                fixes = [setup_fixes.FixAction("Check this batch's pages", exc.href), *fixes]
            return _err(422, plain, fixes)
        except Exception as exc:
            state.run_lock.release()
            state.log(exc)
            return _err(
                500,
                f"That setup task couldn't finish. For details, look for the newest error file in {_logs_hint(state)}.",
                [setup_fixes.FixAction("Back to Setup", "/setup")],
            )

        unit, label = _TASK_LABELS[action]
        task = tasks.create_task(state, action, unit=unit, label=label, total=count)

        def _worker() -> None:
            papers: list[tuple[int, int]] = []

            def _on_progress(done: int, total: int, read: int = 0) -> None:
                tasks.update_progress(state, task.task_id, done, total, read)

            try:
                if action == "inventory":
                    summary = setup_actions.run_inventory_action(state, cfg, on_progress=_on_progress, cancel=task.cancel_event)
                elif action == "import":
                    summary = setup_actions.run_import_action(state, cfg, on_progress=_on_progress, cancel=task.cancel_event)
                elif action == "refs":
                    summary = setup_actions.run_refs_action(state, cfg, on_progress=_on_progress, cancel=task.cancel_event)
                elif action == "extract":
                    summary = setup_reading.run_extract_action(
                        state,
                        cfg,
                        tr,
                        text_as_note=text_as_note,
                        file_type=file_type,
                        batch_limit=limit,
                        confirm_pages=confirm_pages,
                        shown=shown,
                        on_progress=_on_progress,
                        cancel=task.cancel_event,
                        counted=lambda read, total: papers.append((read, total)),
                    )
                elif action == "reading-test":
                    summary = setup_reading_test.run_reading_test_action(state, cfg, tr, second=second, on_progress=_on_progress, cancel=task.cancel_event)
                else:
                    summary = setup_actions.run_backup_action(
                        state,
                        cfg,
                        str(dest_path),
                        on_progress=_on_progress,
                        cancel=task.cancel_event,
                    )
            except tasks.TaskCancelled as exc:
                msg = str(exc).strip() or "Cancelled."
                tasks.finish_task(state, task.task_id, status="cancelled", summary=redact(msg))
            except GateRefused as exc:
                plain, _fixes = setup_fixes.explain_error(
                    state.ctx,
                    cfg,
                    str(exc),
                    extra_labels=extra_labels,
                    action=action,
                    status_code=403,
                    is_fixtures=(state.mode == "fixtures"),
                )
                tasks.finish_task(state, task.task_id, status="failed", error=plain + sent_papers.after(exc))
            except setup_reading.NotAllRead as exc:
                tasks.finish_task(state, task.task_id, status="failed", error=redact(str(exc)) + sent_papers.after(exc),
                                  next_step=(exc.fix.href, exc.fix.label), papers=(exc.read, exc.total))
            except UserError as exc:
                plain, _fixes = setup_fixes.explain_error(
                    state.ctx,
                    cfg,
                    str(exc),
                    extra_labels=extra_labels,
                    action=action,
                    status_code=422,
                    is_fixtures=(state.mode == "fixtures"),
                )
                tasks.finish_task(state, task.task_id, status="failed", error=plain + sent_papers.after(exc))
            except Exception as exc:
                state.log(exc)
                tasks.finish_task(
                    state,
                    task.task_id,
                    status="failed",
                    error=f"That setup task couldn't finish. For details, look for the newest error file in {_logs_hint(state)}.{sent_papers.after(exc)}",
                )
            else:
                tasks.finish_task(state, task.task_id, status="completed", summary=redact(summary),
                                  next_step=_to_review(cfg) if action == "extract" else None,
                                  papers=papers[-1] if papers else None,
                                  level=setup_actions.backup_level(state.ctx) if action == "backup" else "ok")
            finally:
                state.run_lock.release()

        progress = task.progress_text()
        thread = threading.Thread(target=_worker, name=f"diagnoser-task-{action}", daemon=True)
        try:
            thread.start()
        except Exception:
            tasks.finish_task(state, task.task_id, status="failed", error="Could not start background task.")
            state.run_lock.release()
            raise

        if wants_json:
            return JSONResponse(
                {
                    "task_id": task.task_id,
                    "status_url": f"/setup/tasks/{task.task_id}/status",
                    "cancel_url": f"/setup/tasks/{task.task_id}/cancel",
                    "progress_text": progress,
                },
                status_code=202,
            )
        return RedirectResponse(f"/setup/tasks/{task.task_id}", status_code=303)

    @router.get("/setup/tasks/{task_id}")
    async def setup_task_page(request: Request, task_id: str):
        cfg = load(state)
        def redact(text):
            return setup_fixes.redact_message(state.ctx, cfg, text)
        snap = tasks.snapshot_task(state, task_id, redact)
        if snap is None:
            return render(
                "closed.html",
                404,
                nav=build_nav_context(state, request, cfg),
                title="Task not found",
                text="That setup task wasn't found.",
            )
        headers, enhance_sri = _script_props(request, 200)
        return render(
            "setup_task.html",
            200,
            headers=headers,
            enhance_sri=enhance_sri,
            mode=state.mode,
            task=snap,
            nav=build_nav_context(state, request, cfg),
        )

    @router.get("/setup/tasks/{task_id}/status")
    async def setup_task_status(task_id: str):
        cfg = load(state)
        def redact(text):
            return setup_fixes.redact_message(state.ctx, cfg, text)
        snap = tasks.snapshot_task(state, task_id, redact)
        if snap is None:
            return JSONResponse({"error": "Task not found."}, status_code=404)
        return JSONResponse(snap)

    @router.post("/setup/tasks/{task_id}/cancel")
    async def setup_task_cancel(request: Request, task_id: str):
        wants_json = _wants_json(request)
        task = tasks.cancel_task(state, task_id)
        if task is None:
            if wants_json:
                return JSONResponse({"error": "Task not found."}, status_code=404)
            return render(
                "closed.html",
                404,
                nav=build_nav_context(state, request, load(state)),
                title="Task not found",
                text="That setup task wasn't found.",
            )
        if wants_json:
            return JSONResponse({"ok": True, "status": task.status})
        return RedirectResponse(f"/setup/tasks/{task_id}", status_code=303)

    return router
