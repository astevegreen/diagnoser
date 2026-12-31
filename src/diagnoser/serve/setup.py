"""Thin FastAPI router for the guided Setup page (`/setup`) and its pipeline actions."""

from __future__ import annotations

import re
import threading
from dataclasses import replace
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from markupsafe import Markup

from diagnoser import backup, cli, date_settle, extract, gates, inventory, keystore, long_texts, review, sending, sent_papers, setup_page, transcribe
from diagnoser.errors import GateRefused, UserError
from diagnoser.layout import DOC_ID
from diagnoser.records import AUTHORS
from diagnoser.serve import banner_links, refill, tasks

_TASK_LABELS = {
    "inventory": ("file", "Scan record folders"),
    "extract": ("file", "Read new papers"),
    "import": ("step", "Import inbox & Garmin"),
    "refs": ("step", "Look up medication names"),
    "backup": ("file", "Encrypted backup"),
    "reading-test": ("report", "Reading test"),
}


_AUTHOR_FIELD = re.compile(rf"author-({DOC_ID})")
_KEEP_FIELD = re.compile(rf"keep-({DOC_ID})")
_MARK_FIELD = re.compile(rf"mark-({DOC_ID})")
_SENDING_MSG = {inventory.SEND: "sending_send", inventory.KEEP_NOTE: "sending_note", inventory.LEAVE_OUT: "sending_leave"}


def _parts_message(request: Request) -> tuple[str, str] | None:
    """What was saved for the parts of a long text, from the address the answer led to; None for any other file's."""
    choice = {v: k for k, v in _SENDING_MSG.items()}.get(request.query_params.get("msg", ""))
    said, left = (int(v) if re.fullmatch(r"\d{1,6}", v := request.query_params.get(k, ""), re.ASCII) else None for k in ("parts", "left"))
    if choice is None or not said:
        return None
    one = said == 1
    text = f"Saved for {said} part(s) of that text. " + {
        inventory.SEND: f"{'It is' if one else 'They are'} sent as you saw {'it' if one else 'them'}, the next time you read papers.",
        inventory.KEEP_NOTE: f"{'It stays' if one else 'They stay'} on this computer: the next time you read papers, Diagnoser keeps {'it as a local note' if one else 'them as local notes'}.",
        inventory.LEAVE_OUT: f"{'It is' if one else 'They are'} left out, and nothing reads {'it' if one else 'them'}.",
    }[choice]
    if left is not None:
        text += f" {left} part(s) are still to look at." if left else " No part of it is left to look at."
    return "ok", text


def _logs_hint(state) -> str:
    return f"the demo log folder ({state.ctx.logs_dir})" if state.mode == "fixtures" else ("." + "local/logs")


_KEY_SAVED = ("gemini_key_saved", "gemini_key_demo")


def _beside_the_form(fixes: list[setup_page.FixAction], anchor: str, to: str = f"#{refill.HERE}") -> list[setup_page.FixAction]:
    """The buttons beside a refusal that leaves its form filled in: the one to the form's section goes to the form on this
    page, and none opens Setup afresh, which would empty it."""
    return [replace(f, href=to) if f.href == f"/setup{anchor}" else f for f in fixes if f.href != "/setup"]


def _typed_folder(backup_dest: str) -> tuple[str, str, dict] | None:
    """The backup form as it was sent; None when its box was empty, as there is nothing to keep."""
    return ("/setup/run/backup", "#backup", {"backup_dest": backup_dest}) if (backup_dest or "").strip() else None


def _wants_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "").lower()


def setup_router(state, render, load, messages: dict[str, tuple[str, str]]) -> APIRouter:
    from diagnoser.serve.app import MAX_FIELDS, SCRIPT_CSP, _SCRIPT_PAGE_PATH, _enhance_integrity, _profiles, build_nav_context

    router = APIRouter()

    def _script_props(request: Request, status: int) -> tuple[dict[str, str] | None, str | None]:
        if status in (200, 422) and _SCRIPT_PAGE_PATH.fullmatch(request.url.path) is not None:
            return {"Content-Security-Policy": SCRIPT_CSP}, _enhance_integrity()
        return None, None

    def _page(
        request: Request,
        status: int = 200,
        msg: str = "",
        error: str | None = None,
        notice: tuple[str, str] | None = None,
        *,
        error_fixes: list[setup_page.FixAction] | None = None,
        notice_fixes: list[setup_page.FixAction] | None = None,
        active_section: str | None = None,
        typed: tuple[str, dict[str, str]] | None = None,
        emptying: tuple[str, dict[str, str], dict[str, int]] | None = None,
        sent: tuple[str, str, dict] | None = None,
    ):
        """`sent` is a refused form to show filled in again: its address, its section's anchor, and what it held."""
        if sent is not None:
            error_fixes = _beside_the_form(error_fixes or [], sent[1])
            # A link in the reason itself would open Setup afresh too: it goes to the section on this page.
            error = Markup(re.sub(rf'href="/setup(?:{sent[1]})?"', f'href="{sent[1]}"', banner_links.linked(error)))
        inferred_section = active_section or (setup_page.section_from_fixes(error_fixes) if error_fixes else None)
        model = setup_page.page_model(state, active_section=inferred_section)
        if typed is not None:
            setup_page.keep_typed(model["identities_forms"], *typed)
        if emptying is not None:
            setup_page.ask_to_empty(model["identities_forms"], *emptying)
        banner = notice if notice is not None else messages.get(msg)
        computed_notice_fixes = (
            notice_fixes
            if notice_fixes is not None
            else (setup_page.suggest_notice_fixes(notice[1]) if notice is not None else [])
        )
        headers, enhance_sri = _script_props(request, status)
        resp = render(
            "setup.html",
            status,
            headers=headers,
            enhance_sri=enhance_sri,
            message=banner,
            notice_fixes=computed_notice_fixes,
            error=error,
            error_fixes=error_fixes or [],
            papers_after_key=msg in _KEY_SAVED and model["has_gemini_key"] and bool(model["profiles"]),
            nav=build_nav_context(state, request, model.get("cfg")),
            **model,
        )
        return resp if sent is None else refill.answer(resp, sent[0], sent[2])

    def _run_action(
        request: Request,
        action_fn,
        *,
        action: str = "",
        extra_labels: dict[str, str] | None = None,
        active_section: str | None = None,
        sent: tuple[str, str, dict] | None = None,
    ):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if not state.run_lock.acquire(blocking=False):
            return _page(
                request,
                409,
                error="Another setup task is already running. Wait a moment and try again.",
                error_fixes=setup_page.suggest_fixes("already running", action=action, status_code=409),
                active_section=active_section,
                sent=sent,
            )
        try:
            summary = action_fn(state, cfg)
        except GateRefused as exc:
            plain, fixes = setup_page.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=403,
                is_fixtures=(state.mode == "fixtures"),
            )
            return _page(request, 403, error=plain + sent_papers.after(exc), error_fixes=fixes, active_section=active_section, sent=sent)
        except setup_page.NotAllRead as exc:
            return _page(request, 422, error=setup_page.redact_message(state.ctx, cfg, str(exc), extra_labels=extra_labels) + sent_papers.after(exc),
                         error_fixes=[exc.fix], active_section=active_section)
        except UserError as exc:
            plain, fixes = setup_page.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=422,
                is_fixtures=(state.mode == "fixtures"),
            )
            if isinstance(exc, setup_page.PagesOverCeiling):
                fixes = [setup_page.FixAction("Check this batch's pages", exc.href), *fixes]
            return _page(request, 422, error=plain + sent_papers.after(exc), error_fixes=fixes, active_section=active_section, sent=sent)
        except Exception as exc:
            state.log(exc)
            return _page(
                request,
                500,
                error=f"That setup task couldn't finish. For details, look for the newest error file in {_logs_hint(state)}.{sent_papers.after(exc)}",
                error_fixes=[setup_page.FixAction("Back to Setup", "/setup")],
                active_section=active_section,
                sent=sent,
            )
        finally:
            state.run_lock.release()
        level = setup_page.backup_level(state.ctx) if action == "backup" else "ok"
        state.set_setup_notice(level, setup_page.redact_message(state.ctx, cfg, summary, extra_labels=extra_labels))
        return RedirectResponse("/setup", status_code=303)

    @router.get("/setup")
    async def setup_get(request: Request, msg: str = ""):
        notice = state.pop_setup_notice()
        # After adding a person, open the privacy list so their names go in next.
        section = "identities" if msg == "profile_added" else None
        return _page(request, msg=msg, notice=notice, active_section=section)

    @router.post("/setup/identities")
    async def setup_identities(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        form = {k: v for k, v in raw.items() if isinstance(v, str)}
        profile = form.get("profile", "")
        try:
            removed = setup_page.save_identities(cfg.data_root, profile, form)
        except setup_page.EmptiesFields as exc:
            return _page(request, 422, error=str(exc), active_section="identities",
                         error_fixes=[setup_page.FixAction("Keep the saved list", "/setup#identities")],
                         emptying=(profile, form, exc.counts))
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_page.explain_error(state.ctx, cfg, str(exc), action="identities")
            else:
                reason = "The privacy list couldn't be saved; try again."
                fixes = [setup_page.FixAction("Open Privacy list", "/setup#identities")]
            # What was typed goes back in this answer only: never in a URL or a log.
            return _page(request, 422, error=reason, error_fixes=fixes, active_section="identities",
                         typed=(profile, form))
        if removed:
            # The count goes in the one-time notice, so it is never in the URL.
            state.set_setup_notice("ok", f"Privacy list saved. {removed} {'entry' if removed == 1 else 'entries'} removed.")
        return RedirectResponse("/setup?msg=identities_saved#identities", status_code=303)

    @router.post("/setup/profiles")
    async def setup_profiles(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        form = {k: v for k, v in raw.items() if isinstance(v, str)}
        profile = form.get("profile", "")
        doubted = review.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
        try:
            read: list[str] = []
            ranges_inputs_changed = setup_page.save_profile(cfg.data_root, profile, form, cfg, read)
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_page.explain_error(state.ctx, cfg, str(exc), action="profiles")
            else:
                reason = "What you entered about this person couldn't be saved; try again."
                fixes = [setup_page.FixAction("Open About each person", "/setup#profiles")]
            return refill.answer(_page(request, 422, error=reason, error_fixes=fixes, active_section="profiles"), "/setup/profiles", form)
        notes = []
        if read:
            many = len(read) != 1
            notes.append(f"{len(read)} report{'s' if many else ''} that waited only for the order of {'their' if many else 'its'} dates {'were' if many else 'was'} read automatically")
        now_doubted = review.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
        if note := review.doubts_note(doubted, now_doubted):
            notes.append(note)
        if notes:
            state.set_setup_notice("warn" if note else "ok", f"{'. '.join(notes)}.")
        if notes or now_doubted != doubted:  # which values count has changed
            await _refresh_database(cfg, ". ".join(notes) or "Saved")
        msg = "setup_profile_saved_ranges" if ranges_inputs_changed else "setup_profile_saved"
        return RedirectResponse(f"/setup?msg={msg}#profiles", status_code=303)

    @router.post("/setup/profiles/add")
    async def setup_profiles_add(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        form: dict[str, object] = {
            k: [v for v in raw.getlist(k) if isinstance(v, str)] for k in ("raw_roots", "logged_by")
        }
        for k in ("display_name", "birth_date", "sex", "date_order", "emails"):
            v = raw.get(k)
            form[k] = v if isinstance(v, str) else ""
        try:
            setup_page.add_profile(cfg.data_root, cfg, form)
        except setup_page.ProfileAddedError as exc:
            state.log(exc.__cause__ or exc)
            return _page(request, 422, error=str(exc), active_section="identities")
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_page.explain_error(state.ctx, cfg, str(exc), action="profiles")
            else:
                state.log(exc)
                reason = "The new person couldn't be saved; try again."
                fixes = [setup_page.FixAction("Open About each person", "/setup#add-person")]
            return refill.answer(_page(request, 422, error=reason, error_fixes=fixes, active_section="profiles"), "/setup/profiles/add", form)
        return RedirectResponse("/setup?msg=profile_added#identities", status_code=303)

    @router.post("/setup/gemini-key")
    async def setup_gemini_key(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        key = str(raw.get("gemini_key") or "")
        try:
            msg_code = setup_page.save_gemini_key(state, key)
        except UserError as exc:
            reason, fixes = setup_page.explain_error(state.ctx, cfg, str(exc), action="gemini_key")
            return _page(request, 422, error=reason, error_fixes=fixes, active_section="gemini_key")
        except Exception as exc:
            state.log(exc)
            return _page(
                request,
                422,
                error="The key couldn't be saved to the system password vault; try again.",
                error_fixes=[setup_page.FixAction("Check AI reader key", "/setup#gemini-key")],
                active_section="gemini_key",
            )
        return RedirectResponse(f"/setup?msg={msg_code}", status_code=303)  # its top: the message, and the way on

    @router.post("/setup/excludes")
    async def setup_excludes(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        folder_values = [v for v in raw.getlist("exclude_folder") if isinstance(v, str)]
        custom_text = str(raw.get("custom_excludes") or "")
        try:
            setup_page.save_excludes(state.ctx, cfg, folder_values, custom_text)
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_page.explain_error(state.ctx, cfg, str(exc), action="excludes")
            else:
                reason = "Exclusions couldn't be saved; try again."
                fixes = [setup_page.FixAction("Check Skip folders & patterns", "/setup#excludes")]
            return _page(request, 422, error=reason, error_fixes=fixes, active_section="excludes",
                         sent=("/setup/excludes", "#excludes", {"exclude_folder": folder_values, "custom_excludes": custom_text}))
        return RedirectResponse("/setup?msg=excludes_saved#excludes", status_code=303)

    async def _refresh_database(cfg, saved: str) -> None:
        """Update the database after a save here that changes which values count. The save stands when that can't run: a notice says so."""
        import sqlite3
        from starlette.concurrency import run_in_threadpool
        from diagnoser import rebuild

        if not state.run_lock.acquire(blocking=False):
            state.set_setup_notice("warn", f"{saved}, but another task is running. Press Update database on Setup when it finishes.")
            return
        try:
            gates.check_encryption(state.ctx, cfg, what="Update database")
            await run_in_threadpool(rebuild.run_rebuild, state.ctx, cfg)
        except (UserError, GateRefused, OSError, sqlite3.DatabaseError) as exc:
            if isinstance(exc, (OSError, sqlite3.DatabaseError)):
                state.log(exc)
            state.set_setup_notice(
                "warn", f"{saved}, but the database couldn't be updated yet: {setup_page.redact_message(state.ctx, cfg, str(exc))}",
            )
        finally:
            state.run_lock.release()

    @router.post("/setup/auto-read/allow")
    async def setup_auto_read_allow(request: Request):
        """The owner lets a lab and model that a wrong value stopped be read automatically again."""
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        ids = [v for v in (await request.form()).getlist("stop") if isinstance(v, str)]
        try:
            msg = review.allow_again(cfg.data_root, ids, cfg.machine_id)
        except OSError as exc:
            state.log(exc)
            return _page(request, 500, error="Not saved: a file couldn't be written. Try again.", active_section="auto_read")
        if msg != "lab_not_stopped":
            await _refresh_database(cfg, "Saved")
        return RedirectResponse(f"/setup?msg={msg}#auto-read", status_code=303)

    @router.post("/setup/auto-read")
    async def setup_auto_read(request: Request):
        cfg = load(state)
        if cfg is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        enabled = raw.get("auto_read_digital_labs") == "on"
        if "second_model" in raw and raw.get("second_model") != cfg.second_model:  # a kept name never stands in the way of the switch
            try:
                cfg.second_model = setup_page.parse_second_model(str(raw.get("second_model") or ""))
            except UserError as exc:
                return _page(request, 422, error=str(exc), active_section="auto_read")
        cfg.auto_read_digital_labs = enabled
        state.ctx.save(cfg)
        if cfg.data_root is not None:
            if enabled:  # what waited only because it was off is decided on again, with no model asked
                try:
                    date_settle.decide_again(cfg.data_root, cfg)
                except OSError as exc:
                    state.log(exc)
            await _refresh_database(cfg, "Setting saved")
        msg_code = "auto_read_off"
        if enabled:
            usable = cfg.data_root is not None and setup_page._load_qualified_models(cfg.data_root)
            msg_code = "auto_read_on" if usable else "auto_read_no_model"
            if usable and transcribe.second_model(cfg) and not extract.pair_ready(cfg, transcribe.DEFAULT_MODEL):
                msg_code = "auto_read_second_untested"
        return RedirectResponse(f"/setup?msg={msg_code}#auto-read", status_code=303)

    @router.post("/setup/run/inventory")
    def setup_run_inventory(request: Request):
        return _run_action(request, setup_page.run_inventory_action, action="inventory")

    @router.post("/setup/run/import")
    def setup_run_import(request: Request):
        return _run_action(request, setup_page.run_import_action, action="import")

    @router.post("/setup/run/refs")
    def setup_run_refs(request: Request):
        return _run_action(request, setup_page.run_refs_action, action="refs")

    @router.post("/setup/run/rebuild")
    def setup_run_rebuild(request: Request):
        return _run_action(request, setup_page.run_rebuild_action, action="rebuild")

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

    @router.post("/setup/run/backup")
    def setup_run_backup(request: Request, backup_dest: str = Form("")):
        cleaned = (backup_dest or "").strip()
        extra_labels = {cleaned: "backup destination"} if len(cleaned) >= 3 else None
        return _run_action(
            request,
            lambda s, c: setup_page.run_backup_action(s, c, backup_dest),
            action="backup",
            extra_labels=extra_labels,
            active_section="backup",
            sent=_typed_folder(backup_dest),
        )

    @router.post("/setup/backup/folder")
    def setup_backup_folder(request: Request, backup_dest: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        cleaned = (backup_dest or "").strip()
        try:
            notice = setup_page.choose_backup_folder(state, cfg, backup_dest)
        except UserError as exc:
            reason, fixes = setup_page.explain_error(
                state.ctx, cfg, str(exc),
                extra_labels={cleaned: "backup destination"} if len(cleaned) >= 3 else None, action="backup",
            )
            return _page(request, 422, error=reason, error_fixes=fixes, active_section="backup", sent=_typed_folder(backup_dest))
        return _page(request, 200, notice=notice, active_section="backup")

    @router.post("/setup/backup/confirm-key")
    def setup_backup_confirm_key(request: Request, fingerprint: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        try:
            text = backup.confirm_shared_key(state.ctx, fingerprint)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "The key couldn't be saved, so nothing was changed. Try again."
            return _page(request, 422, error=reason, active_section="backup")
        return _page(request, 200, notice=("ok", text), active_section="backup")

    @router.get("/setup/backup/folder")
    @router.get("/setup/backup/confirm-key")
    def setup_backup_reload():
        """A reload or profile switch after one of the forms above lands back on the card."""
        return RedirectResponse("/setup#backup", status_code=303)

    def _authors(cfg) -> dict:
        """The New papers page's files and what the owner said of each, one row for a long text."""
        return long_texts.by_file(setup_page.authors_model(cfg), inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json"))

    def _for_whole_files(root: Path, choices: dict[str, str]) -> dict[str, str]:
        """An answer for a long text's row goes for every part that the row stood for."""
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        out = dict(choices)
        for doc_id, author in choices.items():
            e = inv.entries.get(doc_id)
            if e is not None and e.part:
                read = extract.is_staged(root, doc_id)
                out |= {p.doc_id: author for p in inv.parts_of(doc_id) if p.author == e.author and extract.is_staged(root, p.doc_id) == read}
        return out

    def _next_check(cfg, choice: str, doc_id: str, said: int = 0) -> RedirectResponse:
        """On to the next file that waits for the owner's look, the same long text's next parts first. `said` is how many
        of its parts were answered for just now."""
        saved = f"?msg={_SENDING_MSG[choice]}"
        if said:
            saved += f"&parts={said}"
            try:
                left = len(_waiting(cfg, _parts(cfg, doc_id)[1])[0])
            except (UserError, OSError):  # the parts page says why
                left = None
            if left is not None:
                saved += f"&left={left}"
            if left != 0:
                return RedirectResponse(f"/setup/run/extract/check/{doc_id}/all{saved}", status_code=303)
        waiting = [r for r in _authors(cfg)["personal"] if r["state"] in ("check", "changed") and (r["doc_id"] != doc_id or r.get("parts"))]
        if not waiting:
            return RedirectResponse(f"/setup/run/extract{saved}", status_code=303)  # its top: what is ready, and the button
        return RedirectResponse(f"/setup/run/extract/check/{waiting[0]['doc_id']}{'/all' if waiting[0].get('parts') else ''}"
                                f"{saved}", status_code=303)

    @router.post("/setup/run/extract/authors")
    async def setup_authors(request: Request):
        """Who wrote each file, for one folder at a time. Only this page and Review record it."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        folder = form.get("folder") if form.get("folder") in AUTHORS else None
        root_token = str(form.get("root_token") or "")
        folder_name = str(form.get("folder_name") or "")
        remember = form.get("remember_folder") == "1"
        choices: dict[str, str] = {}
        for key, value in form.multi_items():
            m = _AUTHOR_FIELD.fullmatch(key)
            if m and (author := value if value in AUTHORS else folder):
                choices[m.group(1)] = author
        choices = _for_whole_files(cfg.data_root, choices)
        keep = [m.group(1) for k, v in form.multi_items() if v == "1" and (m := _KEEP_FIELD.fullmatch(k))]
        kept = changed = 0
        try:
            kept = sending.keep_here(cfg.data_root, keep, True) if keep else 0  # first, so that nothing is ever ready to send in between
            changed = sending.set_authors(cfg.data_root, choices)
            if folder in AUTHORS and remember and root_token and folder_name:
                changed += sending.set_folder_author(cfg.data_root, root_token, folder_name, folder, apply_undecided=False)
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/setup/run/extract?msg=authors_failed#authors", status_code=303)
        left = _authors(cfg)
        at = "#authors" if left["undecided"] or left["to_check"] else ""  # else the page's top: what is ready, and the button
        return RedirectResponse(f"/setup/run/extract?msg={'authors_kept' if kept and changed else 'paper_kept' if kept else 'authors_saved' if changed else 'unchanged'}{at}", status_code=303)

    @router.post("/setup/run/extract/folder-authors")
    async def setup_folder_authors(request: Request):
        """Update or clear saved default authors for folders."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        choices: dict[tuple[str, str], str | None] = {}
        for key, value in form.multi_items():
            if not key.startswith("fa-") or not isinstance(value, str):
                continue
            rest = key[3:]
            if "\x1f" not in rest:
                continue
            r_tok, folder_name = rest.split("\x1f", 1)
            choices[(r_tok, folder_name)] = value if value in AUTHORS else None
        try:
            changed = sending.set_folder_authors(cfg.data_root, choices)
        except (UserError, OSError) as exc:
            state.log(exc)
            changed = 0
        return RedirectResponse(f"/setup/run/extract?msg={'folder_authors_saved' if changed else 'unchanged'}#folder-defaults", status_code=303)

    @router.get("/setup/run/extract/folder-authors")
    def setup_folder_authors_reload():
        return RedirectResponse("/setup/run/extract#folder-defaults", status_code=303)

    @router.get("/setup/run/extract/authors")
    def setup_authors_reload():
        return RedirectResponse("/setup/run/extract#authors", status_code=303)

    def _check_page(request: Request, cfg, doc_id: str, status: int = 200, error: str | None = None, msg: str = ""):
        """What one personal document would send, exactly, with the owner's three choices."""
        out = entry = None
        try:
            entry, path = setup_page.personal_file(cfg, doc_id)
            out = sending.outgoing(path, entry, setup_page.personal_masker(cfg.data_root))
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "the file couldn't be opened; close it in other programs and try again"
            error = setup_page.redact_message(state.ctx, cfg, reason)
        except Exception as exc:  # a damaged PDF or picture
            state.log(exc)
            error = "the file couldn't be read, so there is nothing to show. Leave it out, or replace it and press Scan record folders on Setup"
        return render(
            "setup_sending.html", status, mode=state.mode, cfg=cfg, doc_id=doc_id, entry=entry, out=out, error=error,
            filename=entry.name if entry else doc_id, place=long_texts.where(entry), labels=setup_page.AUTHOR_LABELS,
            message=_parts_message(request) or messages.get(msg),
            nav=build_nav_context(state, request, cfg),
        )

    @router.get("/setup/run/extract/check/{doc_id}")
    def setup_check(request: Request, doc_id: str, msg: str = ""):
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id):
            return RedirectResponse("/setup/run/extract", status_code=303)
        return _check_page(request, cfg, doc_id, msg=msg)

    @router.get("/setup/run/extract/check/{doc_id}/page/{n}.jpg")
    def setup_check_picture(doc_id: str, n: int):
        """A page that goes as its picture: the same JPEG `extract` sends, made in memory."""
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            entry, path = setup_page.personal_file(cfg, doc_id)
            picture = setup_page.page_picture(path, entry, n)
        except UserError as exc:
            return PlainTextResponse(setup_page.redact_message(state.ctx, cfg, f"This picture can't be shown: {exc}."), status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This picture can't be shown: its file couldn't be read.", status_code=404)
        return Response(picture, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @router.post("/setup/run/extract/check/{doc_id}")
    def setup_check_decide(request: Request, doc_id: str, choice: str = Form(""), mark: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id) or choice not in _SENDING_MSG:
            return RedirectResponse("/setup/run/extract", status_code=303)
        try:
            entry, path = setup_page.personal_file(cfg, doc_id)
            if choice == inventory.SEND:
                if sending.outgoing(path, entry, setup_page.personal_masker(cfg.data_root)).mark != mark:
                    return _check_page(request, cfg, doc_id, 409, "What would be sent changed since you opened this page, so nothing was "
                                                                  "approved. Look at it again below")
            sending.decide(cfg.data_root, doc_id, choice, mark if choice == inventory.SEND else None)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "your choice couldn't be saved; try again"
            return _check_page(request, cfg, doc_id, 422, setup_page.redact_message(state.ctx, cfg, reason))
        except Exception as exc:  # a damaged PDF or picture, which the page then says
            state.log(exc)
            return _check_page(request, cfg, doc_id, 422)
        return _next_check(cfg, choice, doc_id, 1 if entry.part else 0)

    def _parts(cfg, doc_id: str) -> tuple[inventory.Entry | None, list[inventory.Entry], list[tuple[int, str]]]:
        """The long text that `doc_id` is a part of; its parts that are looked through together, in order: the ones still
        to be read with that part's author; and how many it has besides, with why each is not among them."""
        inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
        e = inv.entries.get(doc_id)
        if e is None or e.part is None or e.author not in inventory.PERSONAL:
            return None, [], []
        unread = {u.doc_id for staged in (False, True) for u in setup_page.unread_documents(cfg.data_root, inv, staged)}
        whole, all_parts = inv.whole_of(doc_id), inv.parts_of(doc_id)
        parts = [p for p in all_parts if p.author == e.author and p.doc_id in unread]
        if whole is None:
            return None, [], []
        read = sum(any((cfg.data_root / "verified").glob(f"*/{p.doc_id}.json")) for p in all_parts)
        others = sum(p.author != e.author and p.doc_id in unread for p in all_parts)
        rest = len(whole.parts) - len(parts) - read - others
        apart = [(read, "you have checked on Review"), (others, "with another author, or none yet"), (rest, "the same as another part, or not found")]
        return whole, parts, [(n, why) for n, why in apart if n > 0]

    def _waiting(cfg, parts: list[inventory.Entry]) -> tuple[list[inventory.Entry], dict[str, Path]]:
        """The parts that wait for the owner's look, and where each of `parts` is read: one shared with an older export
        is read there."""
        masker = setup_page.personal_masker(cfg.data_root)
        paths = {p.doc_id: setup_page.personal_file(cfg, p.doc_id)[1] for p in parts}
        return [p for p in parts if sending.undecided(p) != sending.LEFT_OUT and not p.kept_as_note
                and sending.blocked(p, paths[p.doc_id], masker) is not None], paths

    def _check_parts(request: Request, cfg, doc_id: str, status: int = 200, error: str | None = None, msg: str = ""):
        """What a long text's next parts would send, exactly: the ones that wait for the owner, or all once none does."""
        whole, parts, apart = _parts(cfg, doc_id)
        if whole is None or not parts:
            return RedirectResponse("/setup/run/extract", status_code=303)
        masker = setup_page.personal_masker(cfg.data_root)
        shown, waiting = [], []
        places = {p.doc_id: long_texts.where(p, whole) for p in parts}  # in the text that was opened, whichever a part is read from
        try:
            waiting, paths = _waiting(cfg, parts)
            shown = [{"entry": p, "out": sending.outgoing(paths[p.doc_id], p, masker), "place": places[p.doc_id]}
                     for p in (waiting or parts)[:long_texts.SHOWN_TOGETHER]]
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "the file couldn't be opened; close it in other programs and try again"
            error = setup_page.redact_message(state.ctx, cfg, reason)
        return render(
            "setup_sending_parts.html", status, mode=state.mode, cfg=cfg, doc_id=doc_id, parts=parts, shown=shown, waiting=len(waiting),
            places=places, total=len(whole.parts), apart=apart, shared=sum(p.file_sha256 != whole.sha256 for p in parts),
            error=error, filename=Path(whole.path).name, author=setup_page.AUTHOR_LABELS[parts[0].author],
            estimate=extract.estimate(len(shown)), message=_parts_message(request) or messages.get(msg), nav=build_nav_context(state, request, cfg),
        )

    @router.get("/setup/run/extract/check/{doc_id}/all")
    def setup_check_parts(request: Request, doc_id: str, msg: str = ""):
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id):
            return RedirectResponse("/setup/run/extract", status_code=303)
        return _check_parts(request, cfg, doc_id, msg=msg)

    @router.post("/setup/run/extract/check/{doc_id}/all")
    async def setup_check_parts_decide(request: Request, doc_id: str):
        """One answer for the parts shown together. Each is approved by the mark of what this page showed of it, and one
        that would send anything else now stops them all. A note and a part left out need no look, so those answers go for
        every part that waits."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg, choice = load(state), str(form.get("choice") or "")
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id) or choice not in _SENDING_MSG:
            return RedirectResponse("/setup/run/extract", status_code=303)
        marks = {m.group(1): str(v) for k, v in form.multi_items() if (m := _MARK_FIELD.fullmatch(k))}
        try:
            parts = {p.doc_id: p for p in _parts(cfg, doc_id)[1]}
            if choice == inventory.SEND:
                masker = setup_page.personal_masker(cfg.data_root)
                if not marks or any(
                        d not in parts or sending.outgoing(setup_page.personal_file(cfg, d)[1], parts[d], masker).mark != mark for d, mark in marks.items()):
                    return _check_parts(request, cfg, doc_id, 409, "What would be sent changed since you opened this page, so nothing was "
                                                                   "approved. Look at it again below")
                sending.decide_each(cfg.data_root, marks, choice)
                said = len(marks)
            else:
                waiting = [d for d, p in parts.items() if p.sending is None or d in marks] or list(parts)
                sending.decide_each(cfg.data_root, dict.fromkeys(waiting), choice)
                said = len(waiting)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "your choice couldn't be saved; try again"
            return _check_parts(request, cfg, doc_id, 422, setup_page.redact_message(state.ctx, cfg, reason))
        return _next_check(cfg, choice, doc_id, said)

    @router.post("/setup/run/extract/new-copy")
    def setup_new_copy(doc_id: str = Form(""), choice: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if choice in ("apart", "flag"):
            try:
                inventory.set_kept_apart(cfg.data_root, doc_id, choice == "apart")
            except (UserError, OSError) as exc:
                state.log(exc)  # the page then shows the file as it still is
        return RedirectResponse("/setup/run/extract#new-copies", status_code=303)

    @router.get("/setup/run/extract/new-copy")
    def setup_new_copy_reload():
        return RedirectResponse("/setup/run/extract#new-copies", status_code=303)

    @router.post("/setup/run/extract/keep")
    def setup_keep_here(doc_id: str = Form(""), choice: str = Form("")):
        """Keep one paper on this computer, whoever wrote it, or take that back. For a long text, all of it."""
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if choice not in ("keep", "back") or not re.fullmatch(DOC_ID, doc_id):
            return RedirectResponse("/setup/run/extract", status_code=303)
        try:
            changed = sending.keep_here(cfg.data_root, [doc_id], choice == "keep")
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/setup/run/extract?msg=keep_failed", status_code=303)
        said = ("paper_kept" if choice == "keep" else "paper_not_kept") if changed else "unchanged"
        return RedirectResponse(f"/setup/run/extract?msg={said}", status_code=303)

    @router.get("/setup/run/extract/keep")
    def setup_keep_here_reload():
        return RedirectResponse("/setup/run/extract", status_code=303)

    def _to_review(cfg) -> tuple[str, str] | None:
        """Where a finished run sends the owner: the first paper to check, when one waits."""
        try:
            waiting = review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
        except (UserError, OSError):
            return None
        return ("/review/next", "Next: check what was read") if waiting else None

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
        text_as_note = str(form.get("text_as_note") or "") == "1" and file_type != setup_page.SEND_AGAIN
        confirm_pages = setup_page.parse_confirm_pages(str(form.get("confirm_pages") or ""))
        shown = setup_page.parse_shown(form.get("shown_pages"), form.get("shown_second_model"), form.get("shown_files"), form.get("shown_batch"),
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
            return setup_page.redact_message(state.ctx, cfg, text, extra_labels=extra_labels)

        sent = _typed_folder(backup_dest) if action == "backup" else None

        def _err(status_code: int, message: str, fixes: list[setup_page.FixAction] | None = None):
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
                setup_page.suggest_fixes("already running", action=action, status_code=409),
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
                limit = setup_page.parse_batch_limit(batch_limit_raw)
                doc_ids, preview = setup_page.select_extract_candidates(
                    cfg, file_type=file_type, batch_limit=limit, text_as_note=bool(text_as_note)
                )
                needs_gemini = preview.ready_pdf > 0 or (preview.ready_text > 0 and not text_as_note)
                if getattr(state, "mode", "real") == "fixtures" and (
                    needs_gemini
                    or not setup_page.is_fixtures_extract_allowed(file_type, preview, text_as_note=text_as_note)
                ):
                    raise UserError(
                        "Demo mode never calls the live Gemini API or reads your real password vault. "
                        "Start Diagnoser normally when you're ready to extract your own files."
                    )
                tr = cli.make_transcriber() if needs_gemini else None
                if isinstance(tr, transcribe.GeminiTranscriber) and tr._client is None and not keystore.has_gemini_key():
                    raise UserError("no Gemini API key is stored; add one under AI reader key on Setup")
                if file_type == setup_page.SEND_AGAIN:
                    setup_page.check_again(state, cfg, doc_ids, shown)
                setup_page.check_extract_pages(  # refused here, before the task starts, so the page shows it at once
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
                dest_path = setup_page.validate_backup_dest(state.ctx, cfg, backup_dest)
        except GateRefused as exc:
            state.run_lock.release()
            plain, fixes = setup_page.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=403,
                is_fixtures=(state.mode == "fixtures"),
            )
            return _err(403, plain, fixes)
        except setup_page.NotAllRead as exc:
            state.run_lock.release()
            return _err(422, redact(str(exc)), [exc.fix])
        except UserError as exc:
            state.run_lock.release()
            plain, fixes = setup_page.explain_error(
                state.ctx,
                cfg,
                str(exc),
                extra_labels=extra_labels,
                action=action,
                status_code=422,
                is_fixtures=(state.mode == "fixtures"),
            )
            if isinstance(exc, setup_page.PagesOverCeiling):
                fixes = [setup_page.FixAction("Check this batch's pages", exc.href), *fixes]
            return _err(422, plain, fixes)
        except Exception as exc:
            state.run_lock.release()
            state.log(exc)
            return _err(
                500,
                f"That setup task couldn't finish. For details, look for the newest error file in {_logs_hint(state)}.",
                [setup_page.FixAction("Back to Setup", "/setup")],
            )

        unit, label = _TASK_LABELS[action]
        task = tasks.create_task(state, action, unit=unit, label=label, total=count)

        def _worker() -> None:
            papers: list[tuple[int, int]] = []

            def _on_progress(done: int, total: int, read: int = 0) -> None:
                tasks.update_progress(state, task.task_id, done, total, read)

            try:
                if action == "inventory":
                    summary = setup_page.run_inventory_action(state, cfg, on_progress=_on_progress, cancel=task.cancel_event)
                elif action == "import":
                    summary = setup_page.run_import_action(state, cfg, on_progress=_on_progress, cancel=task.cancel_event)
                elif action == "refs":
                    summary = setup_page.run_refs_action(state, cfg, on_progress=_on_progress, cancel=task.cancel_event)
                elif action == "extract":
                    summary = setup_page.run_extract_action(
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
                    summary = setup_page.run_reading_test_action(state, cfg, tr, second=second, on_progress=_on_progress, cancel=task.cancel_event)
                else:
                    summary = setup_page.run_backup_action(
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
                plain, _fixes = setup_page.explain_error(
                    state.ctx,
                    cfg,
                    str(exc),
                    extra_labels=extra_labels,
                    action=action,
                    status_code=403,
                    is_fixtures=(state.mode == "fixtures"),
                )
                tasks.finish_task(state, task.task_id, status="failed", error=plain + sent_papers.after(exc))
            except setup_page.NotAllRead as exc:
                tasks.finish_task(state, task.task_id, status="failed", error=redact(str(exc)) + sent_papers.after(exc),
                                  next_step=(exc.fix.href, exc.fix.label), papers=(exc.read, exc.total))
            except UserError as exc:
                plain, _fixes = setup_page.explain_error(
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
                                  level=setup_page.backup_level(state.ctx) if action == "backup" else "ok")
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
            return setup_page.redact_message(state.ctx, cfg, text)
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
            return setup_page.redact_message(state.ctx, cfg, text)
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
