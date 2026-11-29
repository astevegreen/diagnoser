"""The local page (PLAN §4.5). In M0 it holds the settings gate and this machine's status.

Protections, all checked on every request:
- `Host` must be `127.0.0.1:<port>`; writes must also carry `Origin: http://127.0.0.1:<port>`
  (only `POST /_reopen`, which a second launch calls from Python, may omit it);
- with real data, every request needs the session cookie. The browser gets it once, by
  trading a one-time token (60 s, single use, never printed or written to disk) at `/_auth`;
- strict headers: a CSP with no scripts at all, no framing, no caching, and a referrer
  policy that keeps the token out of any `Referer`.

Owner-only actions live here, never in the CLI. M0 has one: confirming the
agent data settings (the settings gate), and revoking that confirmation.
"""

from __future__ import annotations

import hmac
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
from diagnoser.layout import check_layout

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
    "noconfig": ("warn", "This machine has no config yet. Run `diagnoser init <data root>` first."),
}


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
    model: dict = {"mode": state.mode, "cfg": cfg, "cfg_error": cfg_error, "enc": None, "layout": None, "profiles": []}
    if cfg is not None:
        model["enc"] = gates.encryption_status(ctx, cfg)
        if cfg.data_root:
            model["layout"] = check_layout(cfg.data_root)
            model["profiles"] = _profiles(cfg.data_root)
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

    @app.get("/static/app.css")
    async def css():
        return Response((HERE / "static" / "app.css").read_bytes(), media_type="text/css")

    return app


def _load(state: ServeState):
    try:
        return state.ctx.load()
    except ConfigError:
        return None
