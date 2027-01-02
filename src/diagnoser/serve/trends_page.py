"""Trends: the page with its charts, the typed home readings, the follow-ups and the microbiome reports."""

from __future__ import annotations

import re
import sqlite3
from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse

from diagnoser import address, body_scans, cultures, events, home_readings, microbiome, score_charts, test_numbers, vital_signs
from diagnoser.errors import UserError
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import _kept_view, build_nav_context
from diagnoser.serve.page_base import (
    _EVENT_ID_RE, _PROFILE_RE, ServeState, _auto_rebuild, _load, _profiles, _render, _resolve_profile, _set_profile_cookie, _text_size, _theme,
)
from diagnoser.serve.source_pages import mappings_model


def models(state: ServeState):
    """What the page shows (`missing.router` shows it too), and whether its set view may be out of date."""
    _mappings_model = mappings_model(state)

    def _set_view_stale(conn: sqlite3.Connection, profile: str) -> bool:
        """Whether the set view says the cache may be out of date (`set_ranges.stale`): also when the decisions
        can't be read to compare."""
        from diagnoser import set_ranges

        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return True
        try:
            return set_ranges.stale(conn, cfg.data_root, [profile])
        except (UserError, OSError, ValueError):
            return True

    def _vitals_model(cfg, conn: sqlite3.Connection | None, profile: str, sign: str, typed: dict | None = None) -> dict:
        """The Vital signs section: the charts, the form (with what was `typed` when it was refused) and the typed readings."""
        root = cfg.data_root if cfg is not None else None
        log, problem = home_readings.Log(), ""
        if root:
            try:
                log = home_readings.load(root, profile)
                problem = events.problem(root, profile)
            except OSError:  # the documents' charts still show
                problem = "the event files couldn't be checked"
        return vital_signs.vital_signs(conn, profile, home_readings.rows(log)) | {
            "log": log, "problem": problem, "can_type": bool(root), "sign": home_readings.form_sign(sign),
            "form": typed or {}, "today": date.today().isoformat(), "signs": home_readings.FORM_SIGNS, "arms": home_readings.ARMS,
            "positions": home_readings.POSITIONS, "device_max": home_readings.DEVICE_MAX, "words": vital_signs.SETTING_WORDS}

    def _not_charted_model(cfg, conn: sqlite3.Connection, profile: str) -> dict:
        """The results on no chart, and the codes one press can confirm for them, as the LOINC map page offers them."""
        from diagnoser import normalize, trends

        try:
            suggested = _mappings_model(cfg)["suggested"] if cfg is not None and cfg.data_root else []
            confirmed = normalize.load_map(cfg.data_root) if cfg is not None and cfg.data_root else {}
        except (UserError, OSError, sqlite3.OperationalError):  # the LOINC map page says what is wrong with the map; an older cache lacks a table
            suggested, confirmed = [], {}
        rows = trends.not_charted(conn, profile, suggested, confirmed)
        used = {r["suggestion"]["key"] for r in rows if r["suggestion"]}
        return {"not_charted": rows, "offers": [s for s in suggested if s["key"] in used]}

    def _trends_model(request: Request | None, profile: str, view: str = "printed", sign: str = "", typed: dict | None = None) -> dict:
        from diagnoser import followups, trends
        from diagnoser.serve import missing

        conn = trends.open_cache(state.ctx.cache_db)
        cfg = _load(state)
        if conn is None:  # the typed readings are in the event files, so they show and can be added without a cache
            tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
            chosen = _resolve_profile(request, tokens, profile)
            return {"cache": False, "profiles": tokens, "profile": chosen, "vitals": _vitals_model(cfg, None, chosen, sign, typed) if chosen else None}
        view = trends.check_view(view)
        try:
            tokens = trends.profiles(conn)
            chosen = _resolve_profile(request, tokens, profile)
            model = {"tests": [], "timeline": [], "follow_ups": []}
            if chosen:
                closed = followups.closed_in_files(cfg.data_root, chosen, conn) if cfg is not None and cfg.data_root else set()
                fus = trends.open_follow_ups(conn, chosen, closed)
                model = {"tests": trends.tests(conn, chosen), "held_rows": trends.held_rows(conn, chosen), "scans": body_scans.body_scans(conn, chosen), "numbers": test_numbers.test_numbers(conn, chosen), "microbiome": microbiome.microbiome(conn, chosen),
                         "scores": score_charts.score_charts(conn, chosen), "cultures": cultures.dated(conn, chosen),
                         "vitals": _vitals_model(cfg, conn, chosen, sign, typed),
                         "timeline": trends.timeline(conn, chosen), "follow_ups": fus,
                         "missing": missing.section(state, cfg, conn, chosen, fus), **_not_charted_model(cfg, conn, chosen)}
                if view == "set":
                    model |= {"set_stale": _set_view_stale(conn, chosen), "set_count": trends.set_range_count(conn, chosen)}
        finally:
            conn.close()
        return {"cache": True, "profiles": tokens, "profile": chosen, "view": view, "not_charted": [], "offers": [], **model}

    return _trends_model, _set_view_stale


def router(state: ServeState) -> APIRouter:
    r = APIRouter()
    _trends_model, _set_view_stale = models(state)

    @r.get("/trends")
    async def trends_page(request: Request, profile: str = "", msg: str = "", view: str = "", reading: str = "", undo: str = ""):
        asked = address.find("sign", reading, home_readings.FORM_SIGNS)
        model = _trends_model(request, profile, view, asked.key if asked else "")
        cfg = _load(state)
        saved = model["vitals"]["log"].readings.get(undo) if msg == "reading_saved" and model.get("vitals") else None
        try:
            pregnant = saved is not None and home_readings.in_pregnancy(cfg.data_root, model["profile"], saved)
        except Exception as exc:  # noqa: BLE001 - the reading is saved, so the page still says so
            state.log(exc)
            pregnant = False
        resp = _render(
            "trends.html",
            mode=state.mode,
            message=MESSAGES.get(msg),
            reading_note=home_readings.IN_PREGNANCY if pregnant else "",
            rebuild_notice=state.pop_rebuild_notice(),
            error=None,
            nav=build_nav_context(state, request, cfg, model.get("profile", "")),
            undo_reading=undo if msg in ("reading_saved", "reading_removed") and _EVENT_ID_RE.fullmatch(undo) else "",
            undo_restores=msg == "reading_removed",
            **model,
        )
        if profile and profile in model.get("profiles", []):
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/trends/{profile}/reading")
    async def reading_save(profile: str, request: Request):
        """A home reading typed on the page: save it, remove it, or bring it back."""
        from diagnoser import trends

        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in [t for t, _ in _profiles(cfg.data_root)]:
            return RedirectResponse("/trends", status_code=303)
        form: dict = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        view, sign = trends.check_view(request.query_params.get("view")), home_readings.form_sign(form.get("sign")).key
        try:
            msg, reading_id = home_readings.act(cfg.data_root, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            model = _trends_model(request, profile, view, sign, form if form.get("action") == "save" else None)
            return _render("trends.html", 422, mode=state.mode, message=None, error=reason, copies=getattr(exc, "copies", 0),
                           asked=form.get("reading_id") if form.get("action") == "restore" else None,
                           nav=build_nav_context(state, request, cfg, model.get("profile", profile)), **model)
        _auto_rebuild(state, cfg)
        undo = f"&undo={reading_id}" if msg != "reading_restored" else ""
        return RedirectResponse(f"/trends?profile={profile}&reading={address.code('sign', sign)}&msg={msg}{undo}{_kept_view('/trends', view)}", status_code=303)

    @r.get("/trends/{profile}/vital/{key}.html")
    async def vital_chart(request: Request, profile: str, key: str):
        """One vital sign in one setting: home, clinic and not stated are three charts."""
        from diagnoser import trends

        cfg = _load(state)
        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(address.PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        typed = home_readings.rows(home_readings.load(cfg.data_root, profile)) if cfg is not None and cfg.data_root else []
        conn = trends.open_cache(state.ctx.cache_db)
        try:
            chart = address.find("vital", key, vital_signs.vital_signs(conn, profile, typed)["charts"])
        finally:
            if conn is not None:
                conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(vital_signs.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @r.post("/trends/{profile}/follow-up")
    async def follow_up_close(profile: str, request: Request):
        from diagnoser import followups, trends

        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        if cfg is None or not cfg.data_root or conn is None or not _PROFILE_RE.fullmatch(profile):
            if conn is not None:
                conn.close()
            return RedirectResponse("/trends", status_code=303)
        form = {k: v for k, v in (await request.form()).multi_items() if isinstance(v, str)}
        view = trends.check_view(request.query_params.get("view"))
        try:
            if profile not in trends.profiles(conn):
                return RedirectResponse("/trends", status_code=303)
            followups.close(cfg.data_root, conn, profile, form, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "the event file couldn't be written; try again"
            conn.close()
            model = _trends_model(request, profile, view)
            return _render(
                "trends.html",
                422,
                mode=state.mode,
                message=None,
                error=reason,
                nav=build_nav_context(state, request, cfg, model.get("profile", profile)),
                **model,
            )
        finally:
            conn.close()
        return RedirectResponse(f"/trends?profile={profile}&msg=fu_closed{_kept_view('/trends', view)}#follow-ups", status_code=303)

    @r.get("/trends/{profile}/scan/{key}.html")
    async def scan_chart(request: Request, profile: str, key: str):
        """One body scan measure at one site: a series per method, never joined."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(address.PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            chart = address.find("scan", key, body_scans.body_scans(conn, profile)["charts"])
        finally:
            conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(body_scans.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @r.get("/trends/{profile}/test/{key}.html")
    async def test_chart(request: Request, profile: str, key: str):
        """One number of a test that isn't a lab's (`measurements.TESTS`): a series per method, never joined."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(test_numbers.CHART_PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            chart = test_numbers.find(conn, profile, key)
        finally:
            conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(test_numbers.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @r.get("/trends/{profile}/score/{key}.html")
    async def score_chart(request: Request, profile: str, key: str):
        """One questionnaire's printed scores out of one maximum."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(score_charts.CHART_PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            chart = score_charts.find(conn, profile, key)
        finally:
            conn.close()
        if chart is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(score_charts.figure(chart), theme=_theme(request), text=_text_size(request), panels=1)
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @r.get("/trends/reports")
    async def microbiome_page(request: Request, profile: str = ""):
        """The gut microbiome reports on a page of their own: one can hold hundreds of values."""
        from diagnoser import trends

        cfg = _load(state)
        conn = trends.open_cache(state.ctx.cache_db)
        chosen, model = "", {"reports": [], "trends": []}
        if conn is not None:
            try:
                chosen = _resolve_profile(request, trends.profiles(conn), profile)
                if chosen:
                    model = microbiome.microbiome(conn, chosen)
            finally:
                conn.close()
        resp = _render("microbiome.html", mode=state.mode, cache=conn is not None, profile=chosen,
                       nav=build_nav_context(state, request, cfg, chosen), **model)
        if profile and profile == chosen:
            _set_profile_cookie(resp, profile)
        return resp

    @r.get("/trends/{profile}/report/{key}.html")
    async def microbiome_chart(request: Request, profile: str, key: str):
        """One microbiome measure from one lab and method: another lab's numbers are never on it."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(microbiome.CHART_PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            trend = microbiome.find(conn, profile, key)
        finally:
            conn.close()
        if trend is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.page_html(microbiome.figure(trend), theme=_theme(request), text=_text_size(request), panels=1,
                                    header_html=trends.notes_header(microbiome.chart_notes(trend)))
            csp = trends.chart_csp(html)
        except ValueError:  # as in `trend_chart`: refused, with the page's own strict policy
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    @r.get("/trends/{profile}/{key}.html")
    async def trend_chart(request: Request, profile: str, key: str, view: str = ""):
        """One test's chart. `view=set` draws the owner's set range, with a switch and the stale banner above it;
        any other `view` is the printed view, the page exactly as it was before the set view existed."""
        from diagnoser import trends

        if not (_PROFILE_RE.fullmatch(profile) and re.fullmatch(address.PATTERN, key)):
            return PlainTextResponse("Not found.", status_code=404)
        view = trends.check_view(view)
        conn = trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return PlainTextResponse("Not found.", status_code=404)
        header = ""
        try:
            loinc = trends.by_address(conn, key)
            rows = trends.series(conn, profile, loinc, view) if loinc else []
            days = [r["day"] for r in rows]
            periods = trends.med_periods(conn, profile, min(days), max(days)) if rows else []
            if rows and view == "set":
                header = trends.view_header(profile, loinc, view, stale=_set_view_stale(conn, profile))
        finally:
            conn.close()
        if not rows:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            html = trends.chart_html(loinc, rows, periods, theme=_theme(request), text=_text_size(request), view=view, header_html=header)
            csp = trends.chart_csp(html)
        except ValueError:
            # The chart failed its script check (trends.script_hashes): refuse it, with the page's own strict policy.
            return PlainTextResponse("This chart can't be shown: it didn't pass the page's script check.", status_code=422)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    return r
