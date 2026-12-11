"""The guided tour (docs/tour.md): one walk through the page on the demo data, step by step.

What a step says lives in `tour_steps.toml`, not here, so a page that changes changes the text there only. A step
points at a stable marker in a template, written `{{ tour("name") }}` (or a sidebar link, `nav:/path`), never at a
class or a heading, so a redesign that keeps the marker keeps the tour. `tests/test_tour.py` walks the whole tour
on the demo data and fails, naming the step, when a page loses a marker, a step's action stops working, or a page
joins the sidebar without the tour knowing.

The tour runs only on the demo data (`serve --fixtures`). The real page offers it and starts a demo window
(`launch_tour`); it never shows the panel, and no tour route touches real data. On the demo, the server keeps where
the tour is (`ServeState.tour`): a step that asks for an action ends when the server sees that request succeed,
so no script has to watch the page. `tour.js` only scrolls the marked element into view, opens the disclosure
it sits in, and reloads a panel left behind in another window.
"""

from __future__ import annotations

import base64
import contextvars
import fnmatch
import hashlib
import re
import shutil
import tempfile
import threading
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, RedirectResponse, Response
from markupsafe import Markup, escape

HERE = Path(__file__).parent
STEPS_FILE = HERE / "tour_steps.toml"
SCRIPT_FILE = HERE / "static" / "tour.js"
OFFER_COOKIE = "diagnoser_tour_seen"  # profile tokens that have seen the offer, joined by "."
ANCHOR = re.compile(r"[a-z][a-z0-9-]*")
_TOKEN = re.compile(r"[a-z0-9]{1,16}")
METHODS = ("GET", "POST")
# The demo is the only place the panel shows; there its pages may run tour.js and ask the server where the tour is.
TOUR_CSP = (
    "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; "
    "form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)


# ---- the steps file --------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Wait:
    """The request that ends a step: its method, its path (a glob; `{profile}` is the tour's profile) and form fields."""

    method: str
    path: str
    form: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Step:
    key: str
    chapter: str
    page: str
    target: str
    title: str
    text: tuple[str, ...]
    do: str = ""
    wait: Wait | None = None
    fill: tuple[tuple[str, str], ...] = ()
    done: str = ""
    medical: bool = False


@dataclass(frozen=True)
class Chapter:
    key: str
    title: str
    first: int
    count: int


@dataclass(frozen=True)
class Tour:
    profile: str
    intro: tuple[str, ...]
    chapters: tuple[Chapter, ...]
    steps: tuple[Step, ...]
    skip: dict[str, str]


class StepsError(ValueError):
    """`tour_steps.toml` doesn't hold what a tour holds; the message names the step and the key."""


def _paragraphs(text: str) -> tuple[str, ...]:
    return tuple(" ".join(p.split()) for p in re.split(r"\n\s*\n", text.strip()) if p.strip())


def _pairs(raw, where: str, what: str) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in raw.items()):
        raise StepsError(f"{where}: `{what}` must be a table of text values")
    return tuple(sorted(raw.items()))


def parse(data: dict) -> Tour:
    profile = data.get("profile")
    if not isinstance(profile, str) or not _TOKEN.fullmatch(profile):
        raise StepsError("the file needs `profile`, the demo profile the tour follows")
    skip = data.get("skip", {})
    if not isinstance(skip, dict) or not all(isinstance(v, str) and v.strip() for v in skip.values()):
        raise StepsError("`[skip]` maps a sidebar path to the reason the tour leaves it out")
    chapters, steps, seen = [], [], set()
    for c in data.get("chapter", []):
        ckey, ctitle = c.get("key"), c.get("title")
        if not (isinstance(ckey, str) and ANCHOR.fullmatch(ckey) and isinstance(ctitle, str) and ctitle.strip()):
            raise StepsError("each [[chapter]] needs a `key` (lowercase words and dashes) and a `title`")
        first = len(steps)
        for s in c.get("step", []):
            key = s.get("key")
            where = f"step {key!r}" if key else f"a step in chapter {ckey!r}"
            if not (isinstance(key, str) and ANCHOR.fullmatch(key)):
                raise StepsError(f"{where}: `key` must be lowercase words and dashes")
            if key in seen:
                raise StepsError(f"{where}: another step has this key")
            seen.add(key)
            for name in ("page", "target", "title", "text"):
                if not isinstance(s.get(name), str) or not s[name].strip():
                    raise StepsError(f"{where}: `{name}` is missing")
            page, target = s["page"], s["target"]
            if not page.startswith("/") or "?" in page or "#" in page:
                raise StepsError(f"{where}: `page` is a path such as /issues, without ? or #")
            if not (ANCHOR.fullmatch(target) or (target.startswith("nav:/"))):
                raise StepsError(f"{where}: `target` is a marker name, or nav:/path for a sidebar link")
            wait = None
            if "wait" in s:
                w = s["wait"]
                if not isinstance(w, dict) or w.get("method") not in METHODS or not str(w.get("path", "")).startswith("/"):
                    raise StepsError(f"{where}: `wait` needs `method` (GET or POST) and a `path`")
                wait = Wait(w["method"], w["path"], _pairs(w.get("form"), where, "wait.form"))
            do = s.get("do", "")
            if bool(wait) != bool(isinstance(do, str) and do.strip()):
                raise StepsError(f"{where}: a step with `wait` says what to do in `do`, and only such a step has `do`")
            unknown = set(s) - {"key", "page", "target", "title", "text", "do", "wait", "fill", "done", "medical"}
            if unknown:
                raise StepsError(f"{where}: unknown key {sorted(unknown)[0]!r}")
            steps.append(Step(
                key=key, chapter=ckey, page=page, target=target, title=s["title"].strip(), text=_paragraphs(s["text"]),
                do=" ".join(str(do).split()), wait=wait, fill=_pairs(s.get("fill"), where, "fill"),
                done=" ".join(str(s.get("done", "")).split()), medical=bool(s.get("medical", False)),
            ))
        if len(steps) == first:
            raise StepsError(f"chapter {ckey!r} has no steps")
        chapters.append(Chapter(ckey, ctitle.strip(), first, len(steps) - first))
    if not steps:
        raise StepsError("the tour has no steps")
    return Tour(profile, _paragraphs(str(data.get("intro", ""))), tuple(chapters), tuple(steps), dict(skip))


@lru_cache(maxsize=4)
def load(path: Path = STEPS_FILE) -> Tour:
    return parse(tomllib.loads(path.read_text(encoding="utf-8")))


@lru_cache(maxsize=1)
def script_integrity() -> str:
    return "sha256-" + base64.b64encode(hashlib.sha256(SCRIPT_FILE.read_bytes()).digest()).decode("ascii")


def rich(text: str) -> Markup:
    """A step's text as HTML: escaped, with **this** in bold (a button or a label the reader looks for)."""
    return Markup(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", str(escape(text))))


# ---- where the tour is -----------------------------------------------------------------------------------------
@dataclass
class TourRun:
    index: int = 0
    just_done: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


def step_url(tour: Tour, step: Step) -> str:
    from diagnoser.serve.app import PROFILE_SCOPED_PATHS

    return f"{step.page}?profile={tour.profile}" if step.page in PROFILE_SCOPED_PATHS else step.page


def _wait_path(tour: Tour, wait: Wait) -> str:
    return wait.path.replace("{profile}", tour.profile)


def matches(tour: Tour, wait: Wait, method: str, path: str, form: dict[str, str] | None = None) -> bool:
    if method != wait.method or not fnmatch.fnmatchcase(path, _wait_path(tour, wait)):
        return False
    return all((form or {}).get(k) == v for k, v in wait.form)


def advance(state, tour: Tour, from_index: int, done_text: str = "") -> None:
    """Move past step `from_index`, once; a second request for the same step (a double submit) changes nothing."""
    run = state.tour
    if run is None:
        return
    with run.lock:
        if run.index != from_index:
            return
        run.index += 1
        run.just_done = done_text
        if run.index >= len(tour.steps):
            state.tour = None
            state.tour_finished = True


# ---- the panel, per request -------------------------------------------------------------------------------------
_PANEL: contextvars.ContextVar[dict | None] = contextvars.ContextVar("tour_panel", default=None)


def _page_label(path: str) -> str:
    from diagnoser.serve.app import NAV_GROUPS

    for _, items in NAV_GROUPS:
        for p, label in items:
            if p == path:
                return label
    return path


def panel_model(state, path: str) -> dict | None:
    run = state.tour
    if state.mode != "fixtures" or run is None:
        return None
    tour = load()
    index = min(run.index, len(tour.steps) - 1)
    step = tour.steps[index]
    chapter = next(c for c in tour.chapters if c.key == step.chapter)
    here = path == step.page
    return {
        "step": step,
        "index": index,
        "n": index + 1,
        "total": len(tour.steps),
        "chapter": chapter.title,
        "chapter_n": index - chapter.first + 1,
        "chapter_total": chapter.count,
        "here": here,
        "active": step.target if here else "",
        "url": step_url(tour, step),
        "page_label": _page_label(step.page),
        "just_done": run.just_done,
        "first": index == 0,
        "last": index == len(tour.steps) - 1,
        "sri": script_integrity(),
    }


def current_panel() -> dict | None:
    return _PANEL.get()


def anchor(name: str) -> Markup:
    """`{{ tour("name") }}` in a template: the marker a step points at, and the highlight when it's that step."""
    if not (ANCHOR.fullmatch(name) or name.startswith("nav:/")):
        raise ValueError(f"tour marker {name!r}: lowercase words and dashes")
    panel = _PANEL.get()
    active = panel is not None and panel["active"] == name
    return Markup(f'data-tour="{escape(name)}"' + (" data-tour-active" if active else ""))


def _form_fields(body: bytes) -> dict[str, str]:
    try:
        return {k: v[0] for k, v in parse_qs(body.decode("utf-8"), keep_blank_values=True).items()}
    except (UnicodeDecodeError, ValueError):
        return {}


async def before(state, request: Request):
    """Called for every accepted request on the demo. A GET that a step waits for ends the step before the page is
    drawn, so the page shows the next one; a POST is judged by its answer (`after`). Returns the POST to judge."""
    if state.mode != "fixtures" or state.tour is None:
        _PANEL.set(None)
        return None
    tour = load()
    index = state.tour.index
    step = tour.steps[min(index, len(tour.steps) - 1)]
    pending = None
    path = request.url.path
    if step.wait is not None and not path.startswith("/tour"):
        if request.method == "GET" and matches(tour, step.wait, "GET", path):
            advance(state, tour, index, step.done)
        elif request.method == "POST" and step.wait.method == "POST" and fnmatch.fnmatchcase(path, _wait_path(tour, step.wait)):
            form = _form_fields(await request.body())
            if matches(tour, step.wait, "POST", path, form):
                pending = (index, step.done)
    _PANEL.set(panel_model(state, path))
    return pending


def after(state, pending, response: Response) -> None:
    """A POST a step waits for ends the step when the page accepted it (a redirect); a refusal (422) doesn't."""
    if pending is None or state.tour is None:
        return
    if response.status_code in (302, 303):
        advance(state, load(), pending[0], pending[1])


# ---- the demo data ----------------------------------------------------------------------------------------------
def reset_demo(state) -> None:
    """A fresh copy of the demo data, so every tour starts from the same records. Only a demo that the launcher
    built (it set `demo_base`) is rebuilt; the old copy is deleted once the new one is served."""
    if state.mode != "fixtures" or state.demo_base is None:
        return
    from diagnoser.fixtures import demo_fixtures

    base = Path(tempfile.mkdtemp(prefix="diagnoser-fixtures-"))
    try:
        fx = demo_fixtures(base)
    except Exception:
        shutil.rmtree(base, ignore_errors=True)
        raise
    old, state.ctx, state.demo_base = state.demo_base, fx.ctx, base
    shutil.rmtree(old, ignore_errors=True)


# ---- the offer on Home ------------------------------------------------------------------------------------------
def seen_tokens(request: Request) -> set[str]:
    raw = request.cookies.get(OFFER_COOKIE, "")
    return {t for t in raw.split(".") if _TOKEN.fullmatch(t)}


def offer(state, request: Request, profile: str) -> bool:
    """Home offers the tour once per profile: until its person takes it or says not now."""
    if state.tour is not None:
        return False
    return bool(profile) and profile not in seen_tokens(request)


def _mark_seen(response: Response, request: Request, profile: str) -> None:
    tokens = seen_tokens(request)
    if profile and _TOKEN.fullmatch(profile):
        tokens.add(profile)
    response.set_cookie(OFFER_COOKIE, ".".join(sorted(tokens)), max_age=400 * 24 * 3600, httponly=True,
                        samesite="strict", path="/")


# ---- routes -----------------------------------------------------------------------------------------------------
def router(state) -> APIRouter:
    from diagnoser.serve.app import (
        PROFILE_COOKIE, _load, _profiles, _render, _resolve_profile, build_nav_context,
    )

    r = APIRouter()

    def active_profile(request: Request) -> str:
        try:
            cfg = _load(state)
            tokens = [t for t, _ in _profiles(cfg.data_root)] if cfg is not None and cfg.data_root else []
        except Exception:
            tokens = []
        return _resolve_profile(request, tokens)

    @r.get("/tour")
    async def tour_page(request: Request, done: str = ""):
        tour = load()
        profile = active_profile(request)
        finished = done == "1" and state.tour_finished
        return _render(
            "tour.html",
            mode=state.mode,
            walk=tour,  # not `tour`: that name is the marker function in every template
            running=state.tour is not None,
            run_n=(state.tour.index + 1) if state.tour is not None else 0,
            finished=finished,
            can_launch=state.launch_tour is not None,
            nav=build_nav_context(state, request, None, profile),
        )

    @r.post("/tour/launch")
    async def tour_launch(request: Request):
        """The real page's button: the tour opens in a demo window of its own, a separate program on made-up data."""
        if state.mode == "fixtures":
            return RedirectResponse("/tour", status_code=303)
        if state.launch_tour is None:
            return RedirectResponse("/tour", status_code=303)
        try:
            state.launch_tour()
        except Exception as exc:  # its text can hold a path
            state.log(exc)
            resp = RedirectResponse("/?msg=tour_failed", status_code=303)
        else:
            resp = RedirectResponse("/?msg=tour_opening", status_code=303)
        _mark_seen(resp, request, active_profile(request))
        return resp

    @r.post("/tour/not-now")
    async def tour_not_now(request: Request):
        resp = RedirectResponse("/", status_code=303)
        _mark_seen(resp, request, active_profile(request))
        return resp

    @r.post("/tour/start")
    async def tour_start(request: Request):
        if state.mode != "fixtures":
            return RedirectResponse("/tour", status_code=303)
        tour = load()
        form = await request.form()
        chapter = str(form.get("chapter") or "")
        first = next((c.first for c in tour.chapters if c.key == chapter), 0)
        await run_in_threadpool(reset_demo, state)  # a few seconds of building; the server keeps answering
        state.tour = TourRun(index=first)
        state.tour_finished = False
        resp = RedirectResponse(step_url(tour, tour.steps[first]), status_code=303)
        resp.set_cookie(PROFILE_COOKIE, tour.profile, httponly=True, samesite="strict", path="/")
        _mark_seen(resp, request, tour.profile)
        return resp

    def go(index: int) -> RedirectResponse:
        tour = load()
        if state.tour is None:
            return RedirectResponse("/tour?done=1" if state.tour_finished else "/tour", status_code=303)
        resp = RedirectResponse(step_url(tour, tour.steps[index]), status_code=303)
        resp.set_cookie(PROFILE_COOKIE, tour.profile, httponly=True, samesite="strict", path="/")
        return resp

    @r.get("/tour/continue")
    async def tour_continue():
        if state.mode != "fixtures" or state.tour is None:
            return RedirectResponse("/tour", status_code=303)
        return go(state.tour.index)

    @r.post("/tour/next")
    async def tour_next(request: Request):
        if state.mode != "fixtures" or state.tour is None:
            return RedirectResponse("/tour", status_code=303)
        tour = load()
        form = await request.form()
        index = state.tour.index
        if str(form.get("step") or "") == tour.steps[index].key:  # a stale panel's button moves nothing
            advance(state, tour, index)
            if state.tour is not None:
                state.tour.just_done = ""
        return go(state.tour.index if state.tour is not None else 0)

    @r.post("/tour/back")
    async def tour_back(request: Request):
        if state.mode != "fixtures" or state.tour is None:
            return RedirectResponse("/tour", status_code=303)
        with state.tour.lock:
            state.tour.index = max(0, state.tour.index - 1)
            state.tour.just_done = ""
        return go(state.tour.index)

    @r.post("/tour/leave")
    async def tour_leave(request: Request):
        state.tour = None
        state.tour_finished = False
        return RedirectResponse("/", status_code=303)

    @r.get("/tour/now")
    async def tour_now():
        """Where the tour is, for tour.js to reload a panel left behind in another window."""
        n = state.tour.index + 1 if (state.mode == "fixtures" and state.tour is not None) else 0
        return JSONResponse({"step": n})

    @r.get("/static/tour.js")
    async def tour_js():
        return Response(SCRIPT_FILE.read_bytes(), media_type="text/javascript")

    return r


def reopen_path(raw: str) -> str:
    """`POST /_reopen?to=tour`: the window a second launch opens. Only these two places."""
    return "/tour" if raw == "tour" else "/"

