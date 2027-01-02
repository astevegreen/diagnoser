"""The Briefs page (PLAN §4.5): a profile's rendered briefs, newest first, and one of them page by page.

The page previews today's brief in the browser (`/briefs/<profile>/preview`), with
a box per section to leave it out and, as the owner's words for its verdicts are
in (`brief.set_view_ready`), a choice of the labs' ranges (`view`: as printed, or
the owner's set range); Save as PDF renders it as
`uv run diagnoser brief render` does (Edge, then the cited pages appended), saved
in `exports/<profile>/<yyyy-mm-dd>-brief/`. The preview is the brief's own page,
served under `PREVIEW_CSP`: it has inline styles, and one script of ours (the Print
button) checked by its hash. A brief's pages are
drawn as images from its `brief.pdf`, so the page shows exactly what was
printed and the strict policy stays as it is (`brief.html` has inline styles,
which that policy refuses). Allergies are added and taken off here (`allergy_log`);
"Any allergies?" is asked here too, below everything that may name one, and never
on the preview. Each positive skin test (`skin_tests.py`) is asked about here too: add it to the
allergy list, keep it as a test result only, or not sure yet, each with its Undo. Of the questions saved on an earlier
day this page and the preview ask "Still want to ask these?"
(`brief_agent.answer_earlier`), and Save as PDF waits for the answers. The PDF itself opens from a link. The name and
date of birth are on it, as on every page of the owner's own here.
"""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import date
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool

from diagnoser import allergy_log, brief, brief_agent, diaries, gates, older_imports, papers_left
from diagnoser.errors import GateRefused, UserError
from diagnoser.layout import DATE, PROFILE

DPI = 130
_FOLDER = re.compile(rf"({DATE})-{brief.KIND}")
_HERE = Path(__file__).resolve().parent
PREVIEW_PATH = re.compile(rf"/briefs/{PROFILE}/preview")
PREVIEW_CSP = (
    "default-src 'none'; script-src 'self'; style-src 'unsafe-inline'; img-src 'self'; form-action 'self'; "
    "frame-ancestors 'none'; base-uri 'none'"
)


@lru_cache(maxsize=1)
def preview_js() -> tuple[bytes, str]:
    body = (_HERE / "static" / "brief-preview.js").read_bytes()
    return body, f"sha256-{base64.b64encode(hashlib.sha256(body).digest()).decode('ascii')}"


def hidden_from(form_values: dict[str, list[str]]) -> tuple[str, ...]:
    """The sections to leave out: the preview's toggles send the ticked ones as `show` (with `picked`), Save as PDF sends `hide`."""
    if form_values.get("picked"):
        shown = set(form_values.get("show", []))
        return brief.hidden_sections(n for n in (*brief.SECTIONS, brief.DIARIES) if n not in shown)
    return brief.hidden_sections(form_values.get("hide", []))


def days(root: Path, profile: str) -> list[str]:
    """The days with a rendered brief, newest first. A folder without a PDF (drafted questions only) doesn't count."""
    if not re.fullmatch(PROFILE, profile):
        return []
    try:
        found = [m[1] for d in (root / "exports" / profile).iterdir() if (m := _FOLDER.fullmatch(d.name)) and (d / brief.PDF).is_file()]
    except OSError:
        return []
    return sorted(found, reverse=True)


def pdf_path(root: Path, profile: str, day: str) -> Path | None:
    """A brief's PDF, for a token and a day that are in the list; nothing else reaches the disk."""
    return brief.export_dir(root, profile, day) / brief.PDF if day in days(root, profile) else None


def _allergies_unchecked(root: Path, profile: str, day: str) -> bool:
    """Whether a saved brief lists an older import's allergies as they were before they were compared with its file."""
    try:
        return older_imports.saved_before(root, profile, brief_agent.saved(root, profile, day))
    except UserError:
        return False


def _taken_back(root: Path, profile: str, day: str):
    """What the saved brief printed that was taken back since it was saved (`not_mine.since_brief`), for its page only."""
    from datetime import datetime, timezone

    from diagnoser import brief, not_mine

    try:
        data = brief_agent.saved(root, profile, day)
        at = (brief.export_dir(root, profile, day) / brief.INPUT).stat().st_mtime
    except (UserError, OSError):
        return not_mine.Since()
    return not_mine.since_brief(root, profile, data, datetime.fromtimestamp(at, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"))


def file_name(profile: str, day: str) -> str:
    """What a downloaded brief is called."""
    return f"{profile}-{day}-brief.pdf"


def page_count(path: Path) -> int | None:
    """How many pages the PDF has; None when it can't be read (a Drive placeholder, or a broken file)."""
    from diagnoser.pdflib import pymupdf

    try:
        with pymupdf.open("pdf", path.read_bytes()) as doc:
            return doc.page_count
    except Exception:  # a damaged PDF raises MuPDF errors that derive straight from Exception
        return None


def holds(root: Path, profile: str, day: str, pages: int | None) -> str:
    """What a saved brief's PDF holds, in words: the summary's pages, then the copied ones. A brief saved before `render`
    kept how many are the summary's says so without the number."""
    if not pages:
        return ""
    try:
        own = brief_agent.saved(root, profile, day).get("brief_pages")
    except UserError:
        own = None
    if pages == 1:
        return "1 page: the summary"
    if type(own) is not int or not 1 <= own <= pages:
        return f"{pages} pages: the summary first, then copies of any pages it cites from your papers"
    copies, summary = pages - own, f"{own} page{'' if own == 1 else 's'} of summary"
    if not copies:
        return summary
    return f"{pages} pages: {summary}, then {copies} page{'' if copies == 1 else 's'} copied from your papers"


def page_png(path: Path, n: int) -> bytes | None:
    from diagnoser.pdflib import pymupdf

    try:
        with pymupdf.open("pdf", path.read_bytes()) as doc:
            return doc[n - 1].get_pixmap(dpi=DPI).tobytes("png") if 1 <= n <= doc.page_count else None
    except Exception:  # a damaged PDF raises MuPDF errors that derive straight from Exception
        return None


def router(state) -> APIRouter:
    from diagnoser.serve.messages import MESSAGES
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import (
        _auto_rebuild, _load, _profiles, _render, _resolve_profile, _set_profile_cookie,
    )

    r = APIRouter()

    def root() -> Path | None:
        cfg = _load(state)
        return cfg.data_root if cfg is not None and cfg.data_root else None

    def missing() -> PlainTextResponse:
        return PlainTextResponse("Not found.", status_code=404)

    def _brief_confirm_rows(base: Path | None, profile: str, said) -> list[dict]:
        import json as _json
        from diagnoser import review_pages, rowkey as _rk, trends as _trends

        if base is None or not profile:
            return []
        try:
            made = brief.current(base, state.ctx.cache_db, profile, stale_ok=True, said=said)
        except (UserError, OSError):
            return []
        pending = (made.get("sections", {}).get("labs") or {}).get("needs_confirmation") or []
        if not pending:
            return []
        conn = _trends.open_cache(state.ctx.cache_db)
        if conn is None:
            return []
        try:
            rk_map = {
                int(rid): key
                for rid, key in conn.execute(
                    """
                    SELECT rk.row_id, rk.key
                    FROM row_keys rk
                    JOIN lab_results l ON l.id = rk.row_id
                    JOIN documents d ON d.doc_id = l.doc_id
                    JOIN profiles p USING (profile_id)
                    WHERE rk.tbl = 'lab_results' AND p.token = ?
                    """,
                    (profile,),
                )
            }
        finally:
            conn.close()
        cfg = _load(state)
        prints_cache: dict[str, list[str]] = {}
        rows_cache: dict[str, list[dict]] = {}
        out: list[dict] = []
        for item in pending:
            doc_id = item["doc_id"]
            rk = rk_map.get(item["row_id"])
            if not rk:
                continue
            if doc_id not in prints_cache:
                vp = base / "verified" / profile / f"{doc_id}.json"
                try:
                    rec = _json.loads(vp.read_text(encoding="utf-8"))
                    prints_cache[doc_id] = _rk.keys(rec, "lab_results")
                    rows_cache[doc_id] = rec.get("lab_results") or []
                except (OSError, ValueError):
                    prints_cache[doc_id] = []
            keys = prints_cache[doc_id]
            file_idx = keys.index(rk) if rk in keys else None
            crops = review_pages.crop_urls(cfg, profile, doc_id, [("lab_results", file_idx, rows_cache[doc_id][file_idx])]) if file_idx is not None else {}
            out.append(item | {"row_key": rk, "crop_url": crops.get(("lab_results", file_idx))})
        return out

    def _kept(base: Path, profile: str) -> dict:
        return diaries.for_brief(base, profile, date.today().isoformat())

    def _questions(base: Path | None, profile: str) -> dict:
        """The owner's own questions for the box, the AI draft listed under it, and the earlier ones to keep or remove."""
        if not base or not profile:
            return {"questions_text": "", "ai_draft": None, "earlier": [], "questions_unread": None}
        made = brief_agent.for_page(base, profile, date.today().isoformat())
        return {"questions_text": "\n".join(made["own"]), "ai_draft": made["draft"], "earlier": made["waiting"],
                "questions_unread": made["unread"]}

    def _allergies(base: Path | None, profile: str) -> dict:
        """Where the person's allergies stand, and the ones their documents record, as the cache has them. Worked out once for
        a page, which hands it to the brief: it reads every document."""
        if not base or not profile:
            return {"allergy": None, "paper_allergies": [], "instead": ""}
        now, papers = brief.allergies_now(base, state.ctx.cache_db, profile)
        return {"allergy": now, "paper_allergies": papers, "instead": brief.MAY_BE_ONE if now.maybe else f"{brief.NOT_RECORDED}."}

    def _skin(base: Path, profile: str) -> tuple[list[dict], list[str]]:
        """The positive skin tests and the names on the documents' allergy list, as the cache has them now."""
        from diagnoser.trends import open_cache

        conn = open_cache(state.ctx.cache_db)
        if conn is None:
            return [], []
        try:
            return brief.skin_now(conn, profile, older_imports.load(base, profile))
        finally:
            conn.close()

    def _page(request: Request, cfg, profile: str, status: int = 200, message=None, error: str | None = None, **typed):
        base = cfg.data_root if cfg is not None and cfg.data_root else None
        now = _allergies(base, profile)
        return _render(
            "briefs.html",
            status,
            mode=state.mode,
            profiles=[t for t, _ in _profiles(base)],
            profile=profile,
            days=days(base, profile) if base else [],
            sections=[(n, brief.TITLES[n]) for n in brief.SECTIONS] + ([(brief.DIARIES, "Diaries")] if base and profile and any(_kept(base, profile).values()) else []),
            offer_set=brief.set_view_ready(),
            may_be_one=brief.MAY_BE_ONE,
            papers_said=papers_left.lines(papers_left.waiting(cfg, profile)) if base and profile else [],
            brief_confirm_rows=_brief_confirm_rows(base, profile, now["allergy"]),
            **{"allergy_typed": {}} | now | _questions(base, profile) | typed,
            message=message,
            error=error,
            nav=build_nav_context(state, request, cfg, profile),
        )

    def _back(profile: str, form, msg: str, at: str) -> RedirectResponse:
        """To where the form was: the preview as it stood (its sections and range view), or the page."""
        if form.get("return_to") == "preview":
            hide = brief.hidden_sections(v for v in form.getlist("hide") if isinstance(v, str))
            view = "set" if form.get("view") == "set" else "printed"
            return RedirectResponse(f"/briefs/{profile}/preview?{urlencode([*(('hide', h) for h in hide), ('view', view)])}#{at}", status_code=303)
        return RedirectResponse(f"/briefs?profile={profile}&msg={msg}#{at}", status_code=303)

    @r.get("/briefs")
    def briefs_page(request: Request, profile: str = "", msg: str = ""):
        cfg = _load(state)
        tokens = tokens_of(cfg)
        resp = _page(request, cfg, _resolve_profile(request, tokens, profile), message=MESSAGES.get(msg))
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @r.post("/briefs/{profile}/allergies")
    async def brief_allergies(request: Request, profile: str):
        """"Any allergies?": the person's own answer, an allergy they add, and taking either back."""
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in tokens_of(cfg):
            return missing()
        form = await request.form()
        typed = {k: v for k, v in form.items() if isinstance(v, str)}
        try:
            skin, listed = await run_in_threadpool(_skin, cfg.data_root, profile) if typed.get("action") in ("skin_test", "none") else ([], [])
            msg = allergy_log.act(cfg.data_root, profile, typed, cfg.machine_id, skin=skin, listed=listed)
        except (UserError, OSError) as exc:
            why = f"{exc}." if isinstance(exc, UserError) else "the event file couldn't be written. Try again."
            return await run_in_threadpool(_page, request, cfg, profile, 422, error=f"Allergies couldn't be saved: {why}",
                         allergy_typed=typed if typed.get("action") == "add" else {})
        _auto_rebuild(state, cfg)
        return _back(profile, form, msg, "allergies")

    @r.post("/briefs/{profile}/questions")
    async def brief_questions(request: Request, profile: str):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in tokens_of(cfg):
            return missing()
        form = await request.form()
        raw_text = form.get("questions")
        raw_str = raw_text if isinstance(raw_text, str) else ""
        action = form.get("action")
        try:
            if action == "set_aside":
                brief_agent.set_draft_aside(cfg.data_root, profile, str(form.get("draft") or ""))
                msg = "brief_draft_set_aside"
            elif action == "earlier":
                brief_agent.answer_earlier(cfg.data_root, profile, {k[2:]: v for k, v in form.items() if k.startswith("q-") and isinstance(v, str)})
                msg = "brief_earlier_answered"
            else:
                brief_agent.save_owner_questions(cfg.data_root, profile, raw_str.splitlines())
                msg = "brief_questions_saved"
        except (UserError, OSError) as exc:
            why = f"{exc}." if isinstance(exc, UserError) else "the file couldn't be written. Try again."
            return await run_in_threadpool(_page, request, cfg, profile, 422, error=f"Questions couldn't be saved: {why}",
                         **{} if action in ("set_aside", "earlier") else {"questions_text": raw_str})
        return _back(profile, form, msg, "questions")

    def tokens_of(cfg) -> list[str]:
        return [t for t, _ in _profiles(cfg.data_root if cfg is not None and cfg.data_root else None)]

    @r.get("/briefs/{profile}/preview")
    def brief_preview(request: Request, profile: str):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in tokens_of(cfg):
            return missing()
        q = request.query_params
        hidden = hidden_from({k: q.getlist(k) for k in ("show", "hide", "picked")})
        # A UserError (a cache to rebuild) is shown by the app's handler. A set
        # view the cache is behind on shows a banner here, where the PDF is refused.
        now = _allergies(cfg.data_root, profile)
        made = brief.current(cfg.data_root, state.ctx.cache_db, profile, hidden=hidden, view=brief.check_view(q.get("view")),
                             stale_ok=True, said=now["allergy"], papers=papers_left.waiting(cfg, profile))
        kept = _kept(cfg.data_root, profile)
        html = brief.render_html(made, brief.identity(cfg.data_root, profile), kept=None if brief.DIARIES in hidden else kept, preview={
            "diaries": any(kept.values()),
            "script_sri": preview_js()[1],
            "earlier": brief_agent.for_page(cfg.data_root, profile, date.today().isoformat())["waiting"],
        } | now)
        return HTMLResponse(html, headers={"Content-Security-Policy": PREVIEW_CSP})

    @r.post("/briefs/{profile}/render")
    async def brief_render(request: Request, profile: str):
        cfg = _load(state)
        if cfg is None or not cfg.data_root or profile not in tokens_of(cfg):
            return missing()
        form = await request.form()
        hidden = hidden_from({k: [v for v in form.getlist(k) if isinstance(v, str)] for k in ("show", "hide", "picked")})
        asked = form.get("view")
        today = date.today().isoformat()  # one day for the folder and the redirect, even across midnight

        async def failed(why: str):
            return await run_in_threadpool(_page, request, cfg, profile, 422, error=f"The brief couldn't be saved: {why}")

        if "questions" not in hidden and brief_agent.for_page(cfg.data_root, profile, today)["waiting"]:
            return await failed("you wrote or got some of its questions on an earlier day. Under Still want to ask these? below, "
                          "keep or remove each one, then save the brief again.")
        try:
            view = brief.check_view(asked if isinstance(asked, str) else None)
        except UserError as exc:
            return await failed(f"{exc}.")
        try:
            # The brief carries the name and date of birth, so the encryption check runs as for `brief render`.
            gates.check_encryption(state.ctx, cfg, what="Save the brief")
        except GateRefused as exc:
            return await failed(f"{exc}.")
        if not state.run_lock.acquire(blocking=False):  # not while Update database or a setup task writes
            return await failed("another task is running. Wait a moment and try again.")
        try:
            await run_in_threadpool(brief.render, cfg, state.ctx.cache_db, profile, today, None, hidden, view)
        except UserError as exc:
            return await failed(f"{exc}.")
        except OSError as exc:
            state.log(exc)
            return await failed("a file couldn't be written. Try again.")
        finally:
            state.run_lock.release()
        return RedirectResponse(f"/briefs/{profile}/{today}?saved=1", status_code=303)

    @r.get("/briefs/{profile}/{day}")
    async def brief_page(request: Request, profile: str, day: str, saved: str = ""):
        cfg = _load(state)
        base = cfg.data_root if cfg is not None and cfg.data_root else None
        path = pdf_path(base, profile, day) if base else None
        if path is None:
            return missing()
        pages = page_count(path)
        return _render(
            "brief_view.html",
            mode=state.mode,
            profile=profile,
            day=day,
            pages=pages,
            holds=holds(base, profile, day, pages),
            file_name=file_name(profile, day),
            saved=saved == "1",
            allergies_unchecked=_allergies_unchecked(base, profile, day),
            taken_back=_taken_back(base, profile, day),
            nav=build_nav_context(state, request, cfg, profile),
        )

    @r.get("/briefs/{profile}/{day}/page/{n}.png")
    async def brief_image(profile: str, day: str, n: int):
        base = root()
        path = pdf_path(base, profile, day) if base else None
        png = page_png(path, n) if path else None
        return Response(png, media_type="image/png") if png else missing()

    @r.get("/briefs/{profile}/{day}/brief.pdf")
    async def brief_file(profile: str, day: str, download: str = ""):
        base = root()
        path = pdf_path(base, profile, day) if base else None
        try:
            data = path.read_bytes() if path else None
        except OSError:
            data = None
        if not data:
            return missing()
        how = "attachment" if download == "1" else "inline"
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'{how}; filename="{file_name(profile, day)}"'})

    @r.get("/static/brief-preview.js")
    async def brief_preview_script():
        return Response(preview_js()[0], media_type="text/javascript")

    return r
