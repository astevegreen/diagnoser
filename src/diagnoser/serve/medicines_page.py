"""The Medications page: the list, its saves, and the opt-in look-up of names after one."""

from __future__ import annotations

import threading

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import gates
from diagnoser.config import MachineConfig
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import paper_meds
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import (
    SCRIPT_CSP, ServeState, _auto_rebuild, _enhance_integrity, _load, _profiles, _refilled, _refresh_form, _render, _resolve_profile, _set_profile_cookie,
)


def _maybe_start_bg_med_lookup(state: ServeState, cfg: MachineConfig) -> threading.Thread | None:
    """Start an opt-in background medication name lookup after save, keeping demo-mode refusal and encryption gate."""
    from diagnoser import rebuild, rxnorm, setup_actions, setup_fixes
    from diagnoser.scrub import sendable

    if not cfg.auto_lookup_med_names:
        return None
    if getattr(state, "mode", "real") == "fixtures":
        return None
    not_looked_up = "Medication names weren't looked up automatically"

    def _say(what: str, why: Exception | str) -> None:
        """The next page that loads says why: nobody is waiting on this lookup to hear it otherwise. An exception's
        text is redacted; anything but a refusal gets a fixed reason, since its text can hold a path."""
        reason = why if isinstance(why, str) else setup_fixes.redact_message(state.ctx, cfg, str(why))
        state.add_rebuild_notice("warn", f"{what} ({reason}).")

    def _failed(n: int) -> None:
        _say("Medication names weren't all looked up automatically",
             f"{n} lookup(s) failed; check the internet connection, then use Look up medication names on Setup")

    try:
        gates.check_encryption(state.ctx, cfg, what="Look up medication names")
    except GateRefused as exc:
        _say(not_looked_up, exc)
        return None
    try:
        if not sendable(cfg.data_root, rxnorm.pending_names(cfg.data_root)):  # one that is never sent would start this at every save
            return None
    except UserError as exc:
        _say(not_looked_up, exc)
        return None
    except OSError as exc:
        state.log(exc)
        _say(not_looked_up, "a file couldn't be read")
        return None
    if not state.run_lock.acquire(blocking=False):
        return None

    def _worker() -> None:
        what = not_looked_up
        try:
            setup_actions.run_refs_action(state, cfg, on_failed=_failed)
            what = "Medication names were looked up, but the database wasn't refreshed"
            gates.check_encryption(state.ctx, cfg, what="Update database")
            rebuild.run_rebuild(state.ctx, cfg)
        except (GateRefused, UserError) as exc:
            _say(what, exc)
        except Exception as exc:
            state.log(exc)
            _say(what, "something went wrong")
        finally:
            state.run_lock.release()

    thread = threading.Thread(target=_worker, name="diagnoser-bg-refs", daemon=True)
    try:
        thread.start()
    except Exception:
        state.run_lock.release()
        return None
    state.bg_refs_thread = thread
    return thread


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    def _medications_model(request: Request | None, cfg, profile: str) -> dict:
        from diagnoser import medications, rxnorm, scrub

        tokens = [t for t, _ in _profiles(cfg.data_root if cfg else None)]
        chosen = _resolve_profile(request, tokens, profile)
        model: dict = {}
        if chosen:
            try:
                model = medications.page_model(cfg.data_root, chosen, cache_db=state.ctx.cache_db)
                model["papers_said"] = [] if model["papers"] else medications.papers_said(cfg, chosen, state.ctx.cache_db)
            except (UserError, OSError) as exc:
                state.log(exc)
                model = {"unread": True}
        names_waiting, kept_back = 0, 0  # to look up, and never sent: Setup's button can't clear those
        if chosen:
            try:
                pending = rxnorm.pending_names(cfg.data_root, chosen)
                names_waiting = len(pending)
                names_waiting = len(scrub.sendable(cfg.data_root, pending))
                kept_back = len(pending) - names_waiting
            except (UserError, OSError):
                pass
        return {"profiles": tokens, "profile": chosen, "names_waiting": names_waiting,
                "names_not_sent": scrub.not_sent(kept_back) if kept_back else "",
                "auto_lookup_med_names": bool(cfg.auto_lookup_med_names), **model}

    @r.get("/medications")
    async def medications_page(request: Request, profile: str = "", msg: str = "", undo: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        model = _medications_model(request, cfg, profile)
        resp = _render(
            "medications.html",
            headers={"Content-Security-Policy": SCRIPT_CSP},
            mode=state.mode,
            message=MESSAGES.get(msg),
            undo_id=undo if msg == "med_stopped" and undo in model.get("undo_stops", {}) else "",
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            enhance_sri=_enhance_integrity(),
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/medications/{profile}/auto-lookup")
    async def medications_auto_lookup(profile: str, request: Request):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/medications", status_code=303)
        raw = await request.form()
        cfg.auto_lookup_med_names = raw.get("auto_lookup_names") == "on"
        state.ctx.save(cfg)
        msg = "auto_lookup_on" if cfg.auto_lookup_med_names else "auto_lookup_off"
        return RedirectResponse(f"/medications?profile={profile}&msg={msg}", status_code=303)

    @r.post("/medications/{profile}")
    async def medications_save(profile: str, request: Request):
        from diagnoser import medications

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/medications", status_code=303)
        raw = await request.form()
        form: dict = {k: v for k, v in raw.items() if isinstance(v, str)}
        for many in ("items", "shown"):
            form[many] = [v for v in raw.getlist(many) if isinstance(v, str)]
        try:
            if form.get("action") == "rename" and form.get("which") == "wrong" and form.get("confirmed") != "yes":
                # the wrong medicine entered: the old and new name side by side, and what changes, before anything is saved
                log = medications.load(cfg.data_root, profile)
                item_id = str(form.get("item_id") or "")
                if item_id not in log.items:
                    raise UserError("that item isn't on this profile's log")
                name = medications._new_name(cfg.data_root, profile, form, log, log.items[item_id])
                return _render("medication_rename.html", headers={"Content-Security-Policy": SCRIPT_CSP}, mode=state.mode,
                               nav=build_nav_context(state, request, cfg, profile), profile=profile,
                               check=medications.rename_check(cfg.data_root, profile, item_id, name))
            msg = medications.act(cfg.data_root, profile, form, cfg.machine_id, cache_db=state.ctx.cache_db)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _medications_model(request, cfg, profile)
            if model.get("unread") and form.get("return_to") == "home":  # back to where it was sent from, which says so too
                state.set_home_notice("fail", f"Not saved: {reason}.", "dash-medications")
                return RedirectResponse(f"/?profile={profile}#dash-medications", status_code=303)
            if form.get("action") == "add":  # keep what was typed: it isn't saved anywhere yet
                model["typed"] = medications.shown_again(cfg.data_root, form)
            resp = _render(
                "medications.html",
                422,
                headers={"Content-Security-Policy": SCRIPT_CSP},
                mode=state.mode,
                message=None,
                error=reason,
                error_prefix=paper_meds.error_prefix(exc),
                enhance_sri=_enhance_integrity(),
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                **model,
            )
            # A refused confirmation shows the list as it is now, to be read again; the add form is filled in by its template.
            # "Leave my list as it is" for several papers has nothing typed to keep.
            sent = {} if form.get("action") in ("confirm", "papers_leave") else form
            return _refilled(resp, cfg.data_root, f"/medications/{profile}", sent, fill=form.get("action") != "add")
        _refresh_form(state, cfg)
        _auto_rebuild(state, cfg)
        if form.get("action") in ("add", "rename", "undo_rename", "reconcile_confirm"):
            _maybe_start_bg_med_lookup(state, cfg)
        if form.get("return_to") == "home":
            return RedirectResponse(f"/?profile={profile}&msg={msg}#dash-medications", status_code=303)
        undo = f"&undo={medications.last_stop(cfg.data_root, profile, str(form.get('item_id')))}" if msg == "med_stopped" else ""
        return RedirectResponse(f"/medications?profile={profile}&msg={msg}{undo}", status_code=303)

    return r
