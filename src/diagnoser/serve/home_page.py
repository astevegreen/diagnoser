"""Home: the page itself, Add new papers, and the quick note."""

from __future__ import annotations

import re
import secrets

from fastapi import APIRouter, Form, Request
from fastapi.responses import RedirectResponse

from diagnoser import gates
from diagnoser.config import ConfigError
from diagnoser.errors import GateRefused, UserError
from diagnoser.layout import check_layout
from diagnoser.serve import lab_marks as marks_page
from diagnoser.serve import tour as _tour
from diagnoser.serve import upkeep
from diagnoser.serve.inventory_page import inventory_model
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import ServeState, _auto_rebuild, _has_checkin, _load, _profiles, _render, _resolve_profile, _set_profile_cookie


def page_model(state: ServeState) -> dict:
    ctx = state.ctx
    try:
        cfg, cfg_error = ctx.load(), None
    except ConfigError as exc:
        cfg, cfg_error = None, str(exc)
    model: dict = {
        "mode": state.mode, "cfg": cfg, "cfg_error": cfg_error, "enc": None, "layout": None, "profiles": [], "inv": None,
        "review_waiting": 0, "setup": None,
    }
    if cfg is not None:
        model["enc"] = gates.encryption_status(ctx, cfg)
        if cfg.data_root:
            model["layout"] = check_layout(cfg.data_root)
            model["profiles"] = _profiles(cfg.data_root)
            model["inv"] = inventory_model(cfg, listings=False)
            from diagnoser import review_queue, setup_checklist

            try:
                model["review_waiting"] = len(review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs)))
                model["setup"] = setup_checklist.build_checklist(state, cfg)
            except (UserError, OSError):
                pass  # Home's first block (loose_ends.py) names what couldn't be checked
    return model


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    def _render_home(
        request: Request,
        msg: str = "",
        profile: str = "",
        *,
        status: int = 200,
        home_note: dict | None = None,
        home_note_error: str | None = None,
        home_note_typed: dict | None = None,
        undo: str = "",
    ):
        from diagnoser import genome
        from diagnoser.serve import dashboard, loose_ends

        model = page_model(state)
        cfg = model.get("cfg")
        tokens = [t for t, _ in model["profiles"]]
        active = _resolve_profile(request, tokens, profile)
        try:
            samples = genome.samples(cfg.data_root) if cfg is not None and cfg.data_root else {}
        except (OSError, ValueError, AttributeError):
            samples = {}
        dash = dashboard.build_model(state, cfg, active, inv=model.get("inv"))
        loose = None
        if cfg is not None and not model.get("cfg_error"):
            enc = model.get("enc")
            blocked = not cfg.agent_settings.settled or bool(enc and cfg.portable and not enc.ok)
            loose = loose_ends.build(state, cfg, active, upkeep.reading(state, cfg, fresh=True), blocked)
        of_a_note = msg in ("checkin_logged", "note_issue_started")
        saved_here = of_a_note and cfg is not None and bool(cfg.data_root) and _has_checkin(cfg.data_root, active, undo)
        resp = _render(
            "index.html",
            status,
            message=MESSAGES.get(msg) if saved_here or not of_a_note else None,
            home_notice=state.pop_home_notice(),
            rebuild_notice=state.pop_rebuild_notice(),
            msg_key=msg,
            genome_samples=samples,
            dash=dash,
            loose=loose,
            marks=marks_page.home(state, cfg, active, undo if msg == "marks_seen" else "") if not model.get("cfg_error") else None,
            home_note=home_note,
            home_note_error=home_note_error,
            home_note_typed=home_note_typed,
            undo_checkin=undo if msg == "checkin_logged" and saved_here else "",
            tour_offer=_tour.offer(state, request, active),
            active_profile=active,
            nav=build_nav_context(state, request, cfg, active),
            **model,
        )
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @r.get("/")
    async def index(request: Request, msg: str = "", profile: str = "", undo: str = ""):
        return _render_home(request, msg=msg, profile=profile, undo=undo)

    @r.post("/home/scan-papers")
    def home_scan_papers(back: str = Form("")):
        """Add new papers, on Home and Review: look in the papers folders, then on to the page that shows what was found."""
        from diagnoser import inventory, setup_actions, setup_fixes, setup_papers, setup_waiting

        here = "/review" if back == "review" else "/"

        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        if not state.run_lock.acquire(blocking=False):
            state.set_home_notice("warn", "Another setup task is already running. Wait a moment and try again.")
            return RedirectResponse(here, status_code=303)
        try:
            setup_actions.run_inventory_action(state, cfg)
            preview = setup_papers.preview_extract(cfg)
            inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
            owners = inventory.root_owners(cfg.data_root)
            waiting_author = setup_waiting.waiting_for_owner(cfg.data_root, inv)
            if preview.total_ready > 0 or preview.unmapped_csv > 0 or waiting_author > 0 or preview.refused:
                return RedirectResponse("/setup/run/extract", status_code=303)
            if inventory.unowned_folders(inv, owners):
                return RedirectResponse("/inventory#whose-folder", status_code=303)
            if inventory.needs_profile(inv, owners):
                return RedirectResponse("/inventory#assign", status_code=303)
            if inventory.undecided_pictures(inv):  # a photo of a paper is read only once the owner says it is one
                return RedirectResponse("/inventory#pictures", status_code=303)
            state.set_home_notice(*setup_waiting.nothing_new(state.ctx, cfg, preview))
            return RedirectResponse(here, status_code=303)
        except GateRefused as exc:
            plain, _ = setup_fixes.explain_error(
                state.ctx, cfg, str(exc), action="inventory", status_code=403, is_fixtures=(state.mode == "fixtures"),
            )
            state.set_home_notice("fail", plain)
            return RedirectResponse(here, status_code=303)
        except UserError as exc:
            plain, _ = setup_fixes.explain_error(
                state.ctx, cfg, str(exc), action="inventory", status_code=422, is_fixtures=(state.mode == "fixtures"),
            )
            state.set_home_notice("warn", plain)
            return RedirectResponse(here, status_code=303)
        except Exception as exc:
            state.log(exc)
            state.set_home_notice("fail", "Couldn't check your folders for new papers. Try again from Setup.")
            return RedirectResponse(here, status_code=303)
        finally:
            state.run_lock.release()

    @r.post("/home/quick-note/{profile}")
    async def home_quick_note(profile: str, request: Request):
        from diagnoser import issues, phone_queue, safety_rules

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/", status_code=303)
        form = {k: v for k, v in (await request.form()).items() if isinstance(v, str)}
        action = form.get("action")

        def draft(text: str, form_id: str) -> dict | None:
            """The note read into a check-in's fields; None when the files it is read against can't be read."""
            try:
                return phone_queue.draft_quick_note(cfg.data_root, profile, text) | {"form_id": form_id}
            except (UserError, OSError):
                return None

        if action == "draft":
            text = " ".join((form.get("note") or "").split())
            if not text:
                return _render_home(request, profile=profile, status=422, home_note_error="Type a quick note first")
            draft_model = draft(text, secrets.token_hex(8))
            if draft_model is None:
                return _render_home(
                    request,
                    profile=profile,
                    status=422,
                    home_note_error="your files couldn't be read; your note is still below, so try again",
                    home_note_typed={"notes": text},
                )
            return _render_home(request, profile=profile, status=200, home_note=draft_model)
        if action == "confirm":
            form_id = form.get("form_id") or ""
            try:
                book = issues.load(cfg.data_root, profile)
                issue_id = str(form.get("issue_id") or "")
                if issue_id == "new":
                    saved = issues.note_on_a_new_issue(cfg.data_root, profile, form, cfg.machine_id,
                                                       form_id if re.fullmatch(r"[0-9a-f]{16}", form_id) else secrets.token_hex(8))
                    _auto_rebuild(state, cfg)
                    return RedirectResponse(f"/?profile={profile}&msg=note_issue_started&undo={saved}#home-quick-note", status_code=303)
                if (profile, issue_id) not in book.issues:
                    raise UserError("pick the issue this note is about")
                sent = {"form_id": form_id} if re.fullmatch(r"[0-9a-f]{16}", form_id) else {}
                checkin = issues.checkin_event(cfg.data_root, issue_id, form, None, **sent)
                checkin_id = issues.already_logged(cfg.data_root, profile, book, checkin)
                if checkin_id is None:
                    issues._write(cfg.data_root, book, profile, cfg.machine_id, [], checkin)
                    checkin_id = checkin["id"]
            except (UserError, OSError) as exc:
                reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be read or written; try again"
                return _render_home(
                    request,
                    profile=profile,
                    status=422,
                    home_note=draft(form.get("notes") or "", form_id),
                    home_note_error=reason,
                    # `ticked`: the warning-sign boxes' own words, for when there is no draft to show them ticked in
                    home_note_typed=form | {"ticked": safety_rules.labels(k for k in safety_rules.SIGNS if form.get(safety_rules.SIGN_FIELD + k))},
                )
            _auto_rebuild(state, cfg)
            return RedirectResponse(f"/?profile={profile}&msg=checkin_logged&undo={checkin_id}#home-quick-note", status_code=303)
        return RedirectResponse(f"/?profile={profile}#home-quick-note", status_code=303)

    return r
