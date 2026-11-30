"""The local page (PLAN §4.5). In M0 it holds the settings gate and this machine's status.

Protections, all checked on every request:
- `Host` must be `127.0.0.1:<port>`; writes must also carry `Origin: http://127.0.0.1:<port>`
  (only `POST /_reopen`, which a second launch calls from Python, may omit it);
- with real data, every request needs the session cookie. The browser gets it once, by
  trading a one-time token (60 s, single use, never printed or written to disk) at `/_auth`;
- strict headers: a CSP with no scripts at all, no framing, no caching, and a referrer
  policy that keeps the token out of any `Referer`.

Owner-only actions live here, never in the CLI:
- confirming the agent data settings (the settings gate), and revoking that confirmation;
- M1.0: assigning a profile to each document in a raw root that mixes people;
- M1.0: choosing the OCR benchmark's pages and judging where the engines disagree.

The inventory screen shows file names, because this page is the one place
real names may appear (PLAN §4.2).
"""

from __future__ import annotations

import hmac
import re
import secrets
import threading
import time
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape

from diagnoser import gates
from diagnoser.config import ConfigError, Context
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, check_layout

COOKIE = "diagnoser_session"
TOKEN_TTL_SECONDS = 60
IDLE_MINUTES = 240

HERE = Path(__file__).parent
_env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))

CSP = "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"

MESSAGES = {
    "confirmed": ("ok", "Confirmed. The agent read commands can now run on this machine."),
    "revoked": ("warn", "Confirmation removed. The agent read commands refuse again on this machine."),
    "both": ("warn", "Tick both boxes, after checking both settings, to confirm."),
    "noconfig": ("warn", "This machine has no config yet. Run `uv run diagnoser init <data root>` first."),
    "assigned": ("ok", "Saved. Run `uv run diagnoser inventory` again any time; it keeps these choices."),
    "unchanged": ("warn", "Nothing changed."),
    "pages": ("ok", "Saved. Now run `uv run diagnoser ocr-bench` in your own terminal, then come back here."),
    "fewpages": ("warn", "Saved, but fewer than 5 pages makes a weak comparison. Add more if you can, then run `uv run diagnoser ocr-bench`."),
    "toomany": ("warn", "Choose at most 10 pages. Nothing was saved."),
    "judged": ("ok", "Saved. The scores below include these answers."),
}
_DOC_FIELD = re.compile(rf"doc-({DOC_ID})")
_PAGE_FIELD = re.compile(rf"p-({DOC_ID})-(\d{{1,5}})")
_SPOT_FIELD = re.compile(r"v-([0-9a-f]{12})")
_CROP_NAME = re.compile(r"([0-9a-f]{12})\.png")
_PAGE_NAME = re.compile(rf"({DOC_ID})-p(\d{{1,5}})\.png")


@dataclass
class ServeState:
    ctx: Context
    port: int
    mode: str = "real"  # "real" or "fixtures"
    opener: Callable[[str], None] | None = None
    idle_seconds: float = IDLE_MINUTES * 60
    clock: Callable[[], float] = time.monotonic
    shutdown: Callable[[], None] | None = None
    tokens: dict[str, float] = field(default_factory=dict)
    sessions: set[str] = field(default_factory=set)
    last_activity: float = 0.0
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.last_activity = self.clock()

    @property
    def host(self) -> str:
        return f"127.0.0.1:{self.port}"

    @property
    def origin(self) -> str:
        return f"http://{self.host}"

    @property
    def needs_auth(self) -> bool:
        return self.mode == "real"

    # ---- one-time tokens and sessions -------------------------------------------
    def new_token(self) -> str:
        token = secrets.token_urlsafe(32)
        now = self.clock()
        with self._lock:
            self.tokens = {t: exp for t, exp in self.tokens.items() if exp > now}
            self.tokens[token] = now + TOKEN_TTL_SECONDS
        return token

    def take_token(self, token: str) -> bool:
        """True once, for a token issued less than 60 s ago."""
        if not token:
            return False
        with self._lock:
            match = next((t for t in self.tokens if hmac.compare_digest(t, token)), None)
            if match is None:
                return False
            expires = self.tokens.pop(match)
        return self.clock() <= expires

    def new_session(self) -> str:
        sid = secrets.token_urlsafe(32)
        with self._lock:
            self.sessions.add(sid)
        return sid

    def valid_session(self, sid: str | None) -> bool:
        if not sid:
            return False
        with self._lock:
            return any(hmac.compare_digest(s, sid) for s in self.sessions)

    def entry_url(self) -> str:
        if not self.needs_auth:
            return self.origin + "/"
        return f"{self.origin}/_auth?t={self.new_token()}"

    def open_window(self) -> None:
        if self.opener is not None:
            self.opener(self.entry_url())

    def touch(self) -> None:
        self.last_activity = self.clock()

    def idle(self) -> bool:
        return self.clock() - self.last_activity > self.idle_seconds


def _render(name: str, status: int = 200, **ctx) -> HTMLResponse:
    return HTMLResponse(_env.get_template(name).render(**ctx), status_code=status)


def _profiles(root: Path | None) -> list[tuple[str, str]]:
    if root is None:
        return []
    path = root / "private" / "profiles.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return []
    return [(t, str(p.get("display_name", ""))) for t, p in sorted(data.get("profiles", {}).items())]


def page_model(state: ServeState) -> dict:
    ctx = state.ctx
    try:
        cfg, cfg_error = ctx.load(), None
    except ConfigError as exc:
        cfg, cfg_error = None, str(exc)
    model: dict = {
        "mode": state.mode, "cfg": cfg, "cfg_error": cfg_error, "enc": None, "layout": None, "profiles": [], "inv": None,
    }
    if cfg is not None:
        model["enc"] = gates.encryption_status(ctx, cfg)
        if cfg.data_root:
            model["layout"] = check_layout(cfg.data_root)
            model["profiles"] = _profiles(cfg.data_root)
            model["inv"] = inventory_model(cfg, listings=False)
    return model


def inventory_model(cfg, *, listings: bool = True) -> dict:
    """The inventory as the page shows it: totals, the documents needing a profile, every file."""
    from diagnoser import formats, inventory

    root = cfg.data_root
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
    except UserError as exc:
        return {"error": str(exc)}
    names = dict(_profiles(root))
    rows = []
    for e in inv.entries.values():
        profile = inventory.profile_of(e, owners)
        rows.append({
            "e": e,
            "profile": profile,
            "kinds": inventory.kinds_brief(e),
            "choices": owners.get(e.root, []) if len(owners.get(e.root, [])) >= 2 else [],
        })
    rows.sort(key=lambda r: (r["profile"] or "", r["e"].root, r["e"].path))
    model = {
        "error": None,
        "count": len(inv.entries),
        "classified": sum(1 for e in inv.entries.values() if e.classifier),
        "totals": inventory.totals(inv, owners),
        "kind_labels": inventory.KIND_LABELS,
        "names": names,
        "rows": [r for r in rows if not r["e"].missing],
        "mixed": [r for r in rows if r["choices"] and not r["e"].missing],
        "pending": len(inventory.needs_profile(inv, owners)),
        "missing": [r for r in rows if r["e"].missing],
        "listings": [],
    }
    if listings:
        model["listings"] = [x for x in [formats.describe_genome(cfg.genome_reports, cfg.exclude), *formats.describe_inbox(root)] if x]
    return model


def benchmark_model(ctx: Context, cfg) -> dict:
    """The OCR benchmark as the page shows it: the scan pages to choose from, then the spots to judge."""
    from diagnoser import inventory, ocrbench

    try:
        inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    except UserError as exc:
        return {"error": str(exc)}
    selected = set(ocrbench.load_selection(ctx))
    choices = [
        {"e": e, "page": n, "kind": inventory.KIND_LABELS.get(kind, kind), "field": f"p-{e.doc_id}-{n}", "on": (e.doc_id, n) in selected}
        for e, n, kind in ocrbench.candidates(inv)
    ]
    results = ocrbench.load_results(ctx)
    model: dict = {
        "error": None, "choices": choices, "selected": len(selected), "results": None,
        "min_pages": ocrbench.MIN_PAGES, "max_pages": ocrbench.MAX_PAGES, "labels": ocrbench.LABELS,
        "engines": ocrbench.ENGINES, "status": ocrbench.engine_status(), "install": ocrbench.TESSERACT_INSTALL,
    }
    if results is None:
        return model
    verdicts = ocrbench.load_verdicts(ctx)
    pages = []
    for p in results.pages:
        agree, spots = p.compare()
        e = inv.entries.get(p.doc_id)
        pages.append({
            "p": p, "name": f"{e.root} {e.path}" if e else p.doc_id, "agree": agree, "errors": p.errors,
            "spots": [{"s": s, "verdict": verdicts.get(s.key)} for s in spots],
        })
    model["results"] = {"run": results, "pages": pages, "summary": ocrbench.summarize(results, verdicts)}
    return model


def create_app(state: ServeState) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def protect(request: Request, call_next):
        state.touch()
        if request.headers.get("host") != state.host:
            return PlainTextResponse("Wrong host.", status_code=421)
        if request.method not in ("GET", "HEAD"):
            origin = request.headers.get("origin")
            if not (origin == state.origin or (origin is None and request.url.path == "/_reopen")):
                return PlainTextResponse("Wrong origin.", status_code=403)
        open_paths = ("/_auth", "/_reopen")
        if state.needs_auth and request.url.path not in open_paths and not state.valid_session(request.cookies.get(COOKIE)):
            response = _render("closed.html", 403, title="Sign-in needed", text=(
                "Open Diagnoser from its desktop shortcut. This window has no valid session."
            ))
        else:
            response = await call_next(request)
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        return response

    @app.get("/_auth")
    async def auth(request: Request, t: str = ""):
        if state.take_token(t):
            response = RedirectResponse("/", status_code=302)
            response.set_cookie(COOKIE, state.new_session(), httponly=True, samesite="strict", path="/")
        elif state.valid_session(request.cookies.get(COOKIE)):
            response = RedirectResponse("/", status_code=302)
        else:
            response = _render("closed.html", 403, title="Link expired", text=(
                "This link works once, within a minute. Open Diagnoser from its desktop shortcut again."
            ))
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @app.post("/_reopen")
    async def reopen():
        threading.Thread(target=state.open_window, daemon=True).start()
        return Response(status_code=204)

    @app.post("/_quit")
    async def quit_():
        if state.shutdown is not None:
            threading.Timer(0.2, state.shutdown).start()
        return _render("closed.html", title="Stopped", text="Diagnoser has stopped. You can close this window.")

    @app.get("/")
    async def index(msg: str = ""):
        model = page_model(state)
        return _render("index.html", message=MESSAGES.get(msg), **model)

    @app.post("/settings/agent-data")
    async def confirm_agent_data(request: Request):
        form = await request.form()
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        if form.get("claude_training_off") != "on" or form.get("antigravity_telemetry_off") != "on":
            return RedirectResponse("/?msg=both", status_code=303)
        cfg.agent_settings.claude_training_off = True
        cfg.agent_settings.antigravity_telemetry_off = True
        cfg.agent_settings.confirmed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=confirmed", status_code=303)

    @app.post("/settings/agent-data/revoke")
    async def revoke_agent_data():
        cfg = _load(state)
        if cfg is None:
            return RedirectResponse("/?msg=noconfig", status_code=303)
        cfg.agent_settings.claude_training_off = False
        cfg.agent_settings.antigravity_telemetry_off = False
        cfg.agent_settings.confirmed_at = None
        state.ctx.save(cfg)
        return RedirectResponse("/?msg=revoked", status_code=303)

    @app.get("/inventory")
    async def inventory_page(msg: str = ""):
        cfg = _load(state)
        model = {"mode": state.mode, "cfg": cfg, "inv": None}
        if cfg is not None and cfg.data_root:
            model["inv"] = inventory_model(cfg)
        return _render("inventory.html", message=MESSAGES.get(msg), **model)

    @app.post("/inventory/assign")
    async def assign_profiles(request: Request):
        from diagnoser import inventory

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        choices: dict[str, str | None] = {}
        for key, value in form.multi_items():
            m = _DOC_FIELD.fullmatch(key)
            if m and isinstance(value, str):
                choices[m.group(1)] = value or None
        try:
            changed = inventory.assign_profiles(cfg.data_root, choices)
        except UserError:
            return RedirectResponse("/inventory", status_code=303)
        return RedirectResponse(f"/inventory?msg={'assigned' if changed else 'unchanged'}", status_code=303)

    @app.get("/benchmark")
    async def benchmark_page(msg: str = ""):
        cfg = _load(state)
        model = {"mode": state.mode, "cfg": cfg, "bench": None}
        if cfg is not None and cfg.data_root:
            model["bench"] = benchmark_model(state.ctx, cfg)
        return _render("benchmark.html", message=MESSAGES.get(msg), **model)

    @app.post("/benchmark/pages")
    async def choose_pages(request: Request):
        from diagnoser import inventory, ocrbench

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/benchmark?msg=noconfig", status_code=303)
        try:
            inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
        except UserError:
            return RedirectResponse("/benchmark", status_code=303)
        allowed = {(e.doc_id, n) for e, n, _ in ocrbench.candidates(inv)}
        picked = []
        for key, value in form.multi_items():
            m = _PAGE_FIELD.fullmatch(key)
            if m and value == "on" and (m.group(1), int(m.group(2))) in allowed:
                picked.append((m.group(1), int(m.group(2))))
        picked = sorted(set(picked))
        if len(picked) > ocrbench.MAX_PAGES:
            return RedirectResponse("/benchmark?msg=toomany", status_code=303)
        ocrbench.save_selection(state.ctx, picked)
        return RedirectResponse(f"/benchmark?msg={'pages' if len(picked) >= ocrbench.MIN_PAGES else 'fewpages'}", status_code=303)

    @app.post("/benchmark/verdicts")
    async def judge_spots(request: Request):
        from diagnoser import ocrbench

        form = await request.form()
        results = ocrbench.load_results(state.ctx)
        if results is None:
            return RedirectResponse("/benchmark", status_code=303)
        choices: dict[str, str | None] = {}
        for key, value in form.multi_items():
            m = _SPOT_FIELD.fullmatch(key)
            if m and isinstance(value, str):
                choices[m.group(1)] = value or None
        changed = ocrbench.save_verdicts(state.ctx, results, choices)
        return RedirectResponse(f"/benchmark?msg={'judged' if changed else 'unchanged'}#spots", status_code=303)

    @app.get("/benchmark/crop/{name}")
    async def spot_crop(name: str):
        from diagnoser import ocrbench

        m = _CROP_NAME.fullmatch(name)
        results = ocrbench.load_results(state.ctx) if m else None
        for p in results.pages if results else []:
            for s in p.compare()[1]:
                if s.key == m.group(1):
                    data = ocrbench.crop_png(state.ctx, p, s.box)
                    if data:
                        return Response(data, media_type="image/png")
        return PlainTextResponse("Not found.", status_code=404)

    @app.get("/benchmark/page/{name}")
    async def bench_page_image(name: str):
        from diagnoser import ocrbench

        m = _PAGE_NAME.fullmatch(name)
        results = ocrbench.load_results(state.ctx) if m else None
        for p in results.pages if results else []:
            if p.doc_id == m.group(1) and p.page == int(m.group(2)):
                data = ocrbench.page_png(state.ctx, p)
                if data:
                    return Response(data, media_type="image/png")
        return PlainTextResponse("Not found.", status_code=404)

    @app.get("/static/app.css")
    async def css():
        return Response((HERE / "static" / "app.css").read_bytes(), media_type="text/css")

    return app


def _load(state: ServeState):
    try:
        return state.ctx.load()
    except ConfigError:
        return None
