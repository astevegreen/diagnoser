"""The Setup page's saved forms: the privacy list, each person, the AI reader key, skipped folders and automatic reading."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import (
    date_settle, extract, gates, review_rulings, review_trust, setup_add_person, setup_fixes, setup_page,
    setup_people, setup_reading_test, transcribe,
)
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import refill


def forms_router(state, load, _page) -> APIRouter:
    router = APIRouter()

    @router.post("/setup/identities")
    async def setup_identities(request: Request):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        raw = await request.form()
        form = {k: v for k, v in raw.items() if isinstance(v, str)}
        profile = form.get("profile", "")
        try:
            removed = setup_people.save_identities(cfg.data_root, profile, form)
        except setup_people.EmptiesFields as exc:
            return _page(request, 422, error=str(exc), active_section="identities",
                         error_fixes=[setup_fixes.FixAction("Keep the saved list", "/setup#identities")],
                         emptying=(profile, form, exc.counts))
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_fixes.explain_error(state.ctx, cfg, str(exc), action="identities")
            else:
                reason = "The privacy list couldn't be saved; try again."
                fixes = [setup_fixes.FixAction("Open Privacy list", "/setup#identities")]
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
        doubted = review_trust.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
        try:
            read: list[str] = []
            ranges_inputs_changed = setup_people.save_profile(cfg.data_root, profile, form, cfg, read)
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_fixes.explain_error(state.ctx, cfg, str(exc), action="profiles")
            else:
                reason = "What you entered about this person couldn't be saved; try again."
                fixes = [setup_fixes.FixAction("Open About each person", "/setup#profiles")]
            return refill.answer(_page(request, 422, error=reason, error_fixes=fixes, active_section="profiles"), "/setup/profiles", form)
        notes = []
        if read:
            many = len(read) != 1
            notes.append(f"{len(read)} report{'s' if many else ''} that waited only for the order of {'their' if many else 'its'} dates {'were' if many else 'was'} read automatically")
        now_doubted = review_trust.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
        if note := review_trust.doubts_note(doubted, now_doubted):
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
            setup_add_person.add_profile(cfg.data_root, cfg, form)
        except setup_add_person.ProfileAddedError as exc:
            state.log(exc.__cause__ or exc)
            return _page(request, 422, error=str(exc), active_section="identities")
        except (UserError, OSError) as exc:
            if isinstance(exc, UserError):
                reason, fixes = setup_fixes.explain_error(state.ctx, cfg, str(exc), action="profiles")
            else:
                state.log(exc)
                reason = "The new person couldn't be saved; try again."
                fixes = [setup_fixes.FixAction("Open About each person", "/setup#add-person")]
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
            reason, fixes = setup_fixes.explain_error(state.ctx, cfg, str(exc), action="gemini_key")
            return _page(request, 422, error=reason, error_fixes=fixes, active_section="gemini_key")
        except Exception as exc:
            state.log(exc)
            return _page(
                request,
                422,
                error="The key couldn't be saved to the system password vault; try again.",
                error_fixes=[setup_fixes.FixAction("Check AI reader key", "/setup#gemini-key")],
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
                reason, fixes = setup_fixes.explain_error(state.ctx, cfg, str(exc), action="excludes")
            else:
                reason = "Exclusions couldn't be saved; try again."
                fixes = [setup_fixes.FixAction("Check Skip folders & patterns", "/setup#excludes")]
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
                "warn", f"{saved}, but the database couldn't be updated yet: {setup_fixes.redact_message(state.ctx, cfg, str(exc))}",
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
            msg = review_rulings.allow_again(cfg.data_root, ids, cfg.machine_id)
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
                cfg.second_model = setup_reading_test.parse_second_model(str(raw.get("second_model") or ""))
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
            usable = cfg.data_root is not None and setup_reading_test._load_qualified_models(cfg.data_root)
            msg_code = "auto_read_on" if usable else "auto_read_no_model"
            if usable and transcribe.second_model(cfg) and not extract.pair_ready(cfg, transcribe.DEFAULT_MODEL):
                msg_code = "auto_read_second_untested"
        return RedirectResponse(f"/setup?msg={msg_code}#auto-read", status_code=303)

    return router
