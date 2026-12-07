"""The Briefs page (PLAN §4.5): a profile's rendered briefs, newest first, and one of them page by page.

Read only: `uv run diagnoser brief render` makes a brief, and this page shows
what it saved in `exports/<profile>/<yyyy-mm-dd>-brief/`. A brief's pages are
drawn as images from its `brief.pdf`, so the page shows exactly what was
printed and the strict policy stays as it is (`brief.html` has inline styles,
which that policy refuses). The PDF itself opens from a link. The name and
date of birth are on it, as on every page of the owner's own here.
"""

from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from diagnoser import brief
from diagnoser.layout import DATE, PROFILE

DPI = 130
_FOLDER = re.compile(rf"({DATE})-{brief.KIND}")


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


def page_count(path: Path) -> int | None:
    """How many pages the PDF has; None when it can't be read (a Drive placeholder, or a broken file)."""
    from diagnoser.pdflib import pymupdf

    try:
        with pymupdf.open("pdf", path.read_bytes()) as doc:
            return doc.page_count
    except Exception:  # a damaged PDF raises MuPDF errors that derive straight from Exception
        return None


def page_png(path: Path, n: int) -> bytes | None:
    from diagnoser.pdflib import pymupdf

    try:
        with pymupdf.open("pdf", path.read_bytes()) as doc:
            return doc[n - 1].get_pixmap(dpi=DPI).tobytes("png") if 1 <= n <= doc.page_count else None
    except Exception:  # a damaged PDF raises MuPDF errors that derive straight from Exception
        return None


def router(state) -> APIRouter:
    from diagnoser.serve.app import _load, _profiles, _render, _resolve_profile, _set_profile_cookie, build_nav_context

    r = APIRouter()

    def root() -> Path | None:
        cfg = _load(state)
        return cfg.data_root if cfg is not None and cfg.data_root else None

    def missing() -> PlainTextResponse:
        return PlainTextResponse("Not found.", status_code=404)

    @r.get("/briefs")
    async def briefs_page(request: Request, profile: str = ""):
        cfg = _load(state)
        base = cfg.data_root if cfg is not None and cfg.data_root else None
        tokens = [t for t, _ in _profiles(base)]
        chosen = _resolve_profile(request, tokens, profile)
        resp = _render(
            "briefs.html",
            mode=state.mode,
            profiles=tokens,
            profile=chosen,
            days=days(base, chosen) if base else [],
            nav=build_nav_context(state, request, cfg, chosen),
        )
        if profile and profile in tokens:
            _set_profile_cookie(resp, profile)
        return resp

    @r.get("/briefs/{profile}/{day}")
    async def brief_page(request: Request, profile: str, day: str):
        cfg = _load(state)
        base = cfg.data_root if cfg is not None and cfg.data_root else None
        path = pdf_path(base, profile, day) if base else None
        if path is None:
            return missing()
        return _render(
            "brief_view.html",
            mode=state.mode,
            profile=profile,
            day=day,
            pages=page_count(path),
            nav=build_nav_context(state, request, cfg, profile),
        )

    @r.get("/briefs/{profile}/{day}/page/{n}.png")
    async def brief_image(profile: str, day: str, n: int):
        base = root()
        path = pdf_path(base, profile, day) if base else None
        png = page_png(path, n) if path else None
        return Response(png, media_type="image/png") if png else missing()

    @r.get("/briefs/{profile}/{day}/brief.pdf")
    async def brief_file(profile: str, day: str):
        base = root()
        path = pdf_path(base, profile, day) if base else None
        try:
            data = path.read_bytes() if path else None
        except OSError:
            data = None
        if not data:
            return missing()
        return Response(data, media_type="application/pdf", headers={"Content-Disposition": f'inline; filename="{profile}-{day}-brief.pdf"'})

    return r
