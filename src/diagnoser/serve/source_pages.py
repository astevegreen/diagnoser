"""Where results come from and what they are called: the duplicates, the source map and the LOINC map."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser.errors import UserError
from diagnoser.serve import chart_offer
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import _kept_view, build_nav_context
from diagnoser.serve.page_base import _PROFILE_RE, ServeState, _auto_rebuild, _load, _profiles, _render, _resolve_profile, _set_profile_cookie, _undo_doc


def mappings_model(state: ServeState):
    """What the LOINC map page shows; Trends offers its suggested codes too."""
    def _mappings_model(cfg):
        from diagnoser import mappings, trends

        conn = trends.open_cache(state.ctx.cache_db)
        if conn is not None:
            conn.row_factory = None
        try:
            return mappings.page_model(cfg.data_root, conn)
        finally:
            if conn is not None:
                conn.close()

    return _mappings_model


def router(state: ServeState) -> APIRouter:
    r = APIRouter()
    _mappings_model = mappings_model(state)

    def _duplicates_model(request: Request | None, profile: str) -> dict:
        from diagnoser import dedup, trends

        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return {"cache": False}
        try:
            tokens = trends.profiles(conn)
            chosen = _resolve_profile(request, tokens, profile)
            model = dedup.page_model(conn, chosen) if chosen else {"groups": [], "near": []}
        finally:
            conn.close()
        return {"cache": True, "profiles": tokens, "profile": chosen, **model}

    @r.get("/duplicates")
    async def duplicates_page(request: Request, profile: str = "", msg: str = ""):
        model = _duplicates_model(request, profile)
        cfg = _load(state)
        resp = _render(
            "duplicates.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/duplicates/{profile}")
    async def duplicates_save(profile: str, request: Request):
        from diagnoser import dedup, trends

        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        if cfg is None or not cfg.data_root or conn is None or not _PROFILE_RE.fullmatch(profile):
            if conn is not None:
                conn.close()
            return RedirectResponse("/duplicates", status_code=303)
        form = await request.form()
        others = [v for v in form.getlist("b") if isinstance(v, str)]
        try:
            if profile not in trends.profiles(conn):
                return RedirectResponse("/duplicates", status_code=303)
            dedup.override(cfg.data_root, conn, profile, str(form.get("decision") or ""), str(form.get("a") or ""), others, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _duplicates_model(request, profile)
            return _render(
                "duplicates.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                **model,
            )
        finally:
            conn.close()
        return RedirectResponse(f"/duplicates?profile={profile}&msg=dedup", status_code=303)

    def _sources_model(cfg) -> dict:
        from diagnoser import biometrics, sources, trends, wearables

        root = cfg.data_root
        proposals = []
        for p in sources.pending_proposals(root):
            try:
                daily = wearables.preview(root, sources._tables_from_data(p["profile"], p["source"], p["spec"]))
            except UserError as exc:
                daily = {"error": str(exc)}
            proposals.append(p | {"preview": sources.preview_proposal(cfg, p["profile"], p["source"], p["spec"]), "daily": daily})
        picks = []
        conn = trends.open_cache(state.ctx.cache_db)
        try:
            for token in trends.profiles(conn) if conn is not None else []:
                picks.extend({"profile": token} | m for m in biometrics.sources_by_metric(conn, token))
        finally:
            if conn is not None:
                conn.close()
        return {
            "proposals": proposals,
            "confirmed": sources.load_all_tables(root),
            "inbox_labs": sources.inbox_lab_tables(root),
            "wearable_inbox": wearables.inbox_status(root),
            "picks": picks,
        }

    def _sources_render(request: Request, cfg, status: int = 200, message=None, error=None):
        return _render(
            "sources.html",
            status,
            mode=state.mode,
            message=message,
            error=error,
            model=_sources_model(cfg) if cfg is not None and cfg.data_root else None,
            rebuild_notice=state.pop_rebuild_notice(),
            nav=build_nav_context(state, request, cfg),
        )

    @r.get("/sources")
    async def sources_page(request: Request, msg: str = ""):
        return _sources_render(request, _load(state), message=MESSAGES.get(msg))

    @r.post("/sources")
    async def sources_save(request: Request):
        from diagnoser import sources

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/sources", status_code=303)
        form = await request.form()
        profile, source, action = (str(form.get(k) or "") for k in ("profile", "source", "action"))
        try:
            res = sources.confirm_proposal(cfg.data_root, profile, source, action, cfg.machine_id)
            return RedirectResponse(f"/sources?msg=source_{res}", status_code=303)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _sources_render(request, cfg, 422, error=reason)

    @r.post("/sources/assign")
    async def sources_assign(request: Request):
        from diagnoser import wearables

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/sources", status_code=303)
        form = await request.form()
        sha, choice = (str(form.get(k) or "") for k in ("file", "choice"))
        try:
            res = wearables.assign(cfg.data_root, sha, choice)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be read or written; try again"
            return _sources_render(request, cfg, 422, error=reason)
        return RedirectResponse(f"/sources?msg=wearable_{res}#wearable-inbox", status_code=303)

    def _held_sources(profile: str, metric: str) -> set[str]:
        from diagnoser import biometrics, trends

        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return set()
        try:
            return {s for m in biometrics.sources_by_metric(conn, profile) if m["metric"] == metric for s in m["sources"]}
        finally:
            conn.close()

    @r.post("/sources/pick")
    async def sources_pick(request: Request):
        from diagnoser import biometrics

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/sources", status_code=303)
        form = await request.form()
        profile, metric, source = (str(form.get(k) or "") for k in ("profile", "metric", "source"))
        try:
            if source and source not in _held_sources(profile, metric):
                raise UserError("that source holds no values for this metric (as of the last rebuild)")
            biometrics.pick(cfg.data_root, profile, metric, source, cfg.machine_id)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _sources_render(request, cfg, 422, error=reason)
        _auto_rebuild(state, cfg)
        return RedirectResponse("/sources?msg=source_picked#picks", status_code=303)

    @r.get("/mappings")
    async def mappings_page(request: Request, msg: str = ""):
        cfg = _load(state)
        model = _mappings_model(cfg) if cfg is not None and cfg.data_root else None
        return _render(
            "mappings.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            error=None,
            model=model,
            rebuild_notice=state.pop_rebuild_notice(),
            nav=build_nav_context(state, request, cfg),
        )

    @r.post("/mappings")
    async def mappings_save(request: Request):
        from diagnoser import mappings

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/mappings", status_code=303)
        form = await request.form()
        key, code, action = (str(form.get(k) or "") for k in ("key", "loinc", "action"))
        try:
            if action == "confirm":
                mappings.confirm(cfg.data_root, key, code, mappings.listed(_mappings_model(cfg)))
                # A warning only: the entry is saved either way, and the page names the rows. A failure to read
                # the cache here mustn't report the saved entry as not saved.
                try:
                    warned = bool(mappings.warnings(_mappings_model(cfg), key))
                except (UserError, OSError, sqlite3.Error):
                    warned = False
                return RedirectResponse("/mappings?msg=mapped_warn#confirmed" if warned else "/mappings?msg=mapped", status_code=303)
            if action == "confirm_suggested":
                picks = [v for v in form.getlist("pick") if isinstance(v, str)]
                whole = mappings.accept_suggested(cfg.data_root, picks, _mappings_model(cfg))
                _auto_rebuild(state, cfg)
                if then := chart_offer.then(str(form.get("then") or "")):  # asked right after Verify
                    said = "".join(f"&{k}={v}" for k in ("ruled", "marks") if (v := _undo_doc(str(form.get(k) or ""))))  # that page's other notes on the paper
                    return RedirectResponse(f"{then}?msg={'charted_all' if whole else 'charted_rest'}{said}", status_code=303)
                back = str(form.get("back") or "")  # pressed on Trends, for this person
                if back in [t for t, _ in _profiles(cfg.data_root)]:
                    return RedirectResponse(f"/trends?profile={back}&msg={'charted_all' if whole else 'charted_some'}{_kept_view('/trends', str(form.get('view') or ''))}#tests", status_code=303)
                return RedirectResponse(f"/mappings?msg={'mapped_all' if whole else 'mapped_some'}", status_code=303)
            if action == "remove":
                done = mappings.remove(cfg.data_root, key, str(form.get("saved") or ""), cfg.machine_id)
                return RedirectResponse(f"/mappings?msg={'unmapped' if done else 'unchanged'}#confirmed", status_code=303)
            if action == "reject":
                done = mappings.reject(cfg.data_root, key, cfg.machine_id)
                return RedirectResponse(f"/mappings?msg={'rejected' if done else 'unchanged'}", status_code=303)
            if action == "undo_auto":
                done = mappings.undo_auto(cfg.data_root, key, code, cfg.machine_id)
                return RedirectResponse(f"/mappings?msg={'auto_undone' if done else 'unchanged'}", status_code=303)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return _render(
                "mappings.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                model=_mappings_model(cfg),
                nav=build_nav_context(state, request, cfg),
            )
        return RedirectResponse("/mappings", status_code=303)

    return r
