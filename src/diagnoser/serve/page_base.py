"""What every page and every router of the local page stands on: the server's state, the templates, the cookies, the field
patterns and the helpers that answer a request. Nothing here adds a route."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
import tomllib
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from diagnoser.serve.tasks import TaskState

from fastapi import Request
from fastapi.responses import HTMLResponse, Response
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup

from diagnoser import address, body_scans, docname, gates, markdown_view, microbiome, skin_tests, trust
from diagnoser.config import ConfigError, Context, MachineConfig
from diagnoser.dates import day_words, is_iso_day, local_day
from diagnoser.errors import GateRefused, UserError, log_exception
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.place import place
from diagnoser.serve import banner_links, page_words
from diagnoser.serve import tour as _tour
from diagnoser.serve.dashboard import backup_due

COOKIE = "diagnoser_session"
PROFILE_COOKIE = "diagnoser_profile"
THEME_COOKIE = "diagnoser_theme"  # "light" or "dark"; no cookie means follow Windows
TEXT_COOKIE = "diagnoser_text_size"  # "large" or "xlarge"; no cookie means Normal
THEMES = ("light", "dark")
TOKEN_TTL_SECONDS = 60
IDLE_MINUTES = 240

HERE = Path(__file__).parent
_env = Environment(loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(["html"]))
_env.filters["place"] = place  # a row's page or lines, one label on every screen
_env.filters["is_iso_day"] = is_iso_day
_env.filters["doc_label"] = docname.label  # a document by its type and date, never its id alone (docname.py)
_env.filters["local_day"] = local_day  # a ruling's UTC stamp, shown as the day it was here (as the brief and record-differential)
_env.filters["day_words"] = day_words  # a date for a person to read, with the month as a word
_env.filters["highlight_redacted"] = markdown_view.highlight_redacted_text
_env.filters["page_words"] = page_words.page_words  # a message as the page says it, with no command in it
_env.filters["linked"] = banner_links.linked  # a banner's text, with the pages it names as links
_env.filters["person"] = lambda token, nav: next((p["display_name"] for p in (nav or {}).get("profiles_meta", ()) if p["token"] == token), token)
_env.globals["backup_due"] = backup_due
_env.globals["scan_value"] = body_scans.shown
_env.globals["how_checked"] = lambda mark: "" if not mark else Markup(  # beside a value no person checked (`trust.mark`)
    ' <span class="muted">{}</span>' if mark == trust.MARKS[trust.IMPORTED] else ' <span class="badge info">{}</span>').format(mark)
_env.globals["address_code"] = address.code  # in a link, where a health word would stand
_env.globals["long_group"] = microbiome.LONG_GROUP  # a longer table on the microbiome page starts closed
_env.globals["tour"] = _tour.anchor  # a step's marker in a template (serve/tour.py)
_env.globals["tour_panel"] = _tour.current_panel
_env.globals["skin_heading"], _env.globals["skin_no_date"] = skin_tests.HEADING, skin_tests.NO_DATE  # the Briefs page and the card
_env.filters["tour_rich"] = _tour.rich

CSP = "default-src 'none'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
SCRIPT_CSP = "default-src 'none'; script-src 'self'; connect-src 'self'; style-src 'self'; img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"

_DOC_FIELD = re.compile(rf"doc-({DOC_ID})")
_PICTURE_FIELD = re.compile(rf"pic-({DOC_ID})")
_REVIEW_DOC = re.compile(rf"({PROFILE})/({DOC_ID})")
_PROFILE_RE = re.compile(PROFILE)
_EVENT_ID_RE = re.compile(r"ev-[0-9a-f]{8,32}")
_SCRIPT_PAGE_PATH = re.compile(rf"/(?:medications|issues)(?:/{PROFILE})?|/card|/setup(?:/run/extract|/tasks/[0-9a-f]{{16}})?")
# A lab row is six fields and an inventory row one, so a long report passes Starlette's own limit of 1000.
MAX_FIELDS = 20_000


def _has_checkin(root: Path, profile: str, checkin_id: str) -> bool:
    """Whether the check-in is on this person's log now: an old address, or another person's, says nothing was saved."""
    from diagnoser import issues

    if not profile or not _EVENT_ID_RE.fullmatch(checkin_id):
        return False
    try:
        return issues.load(root, profile).find_checkin(profile, checkin_id) is not None
    except (UserError, OSError):
        return False


@lru_cache(maxsize=1)
def _enhance_integrity() -> str:
    body = (HERE / "static" / "enhance.js").read_bytes()
    return f"sha256-{base64.b64encode(hashlib.sha256(body).digest()).decode('ascii')}"


def _same(ours: str, theirs: str) -> bool:
    """Compared as bytes: `compare_digest` refuses a text that isn't ASCII, which a request can send."""
    return hmac.compare_digest(ours.encode("utf-8"), theirs.encode("utf-8", "replace"))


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
    demo_gemini_key_set: bool = False
    # The guided tour (serve/tour.py), on the demo only: where it is, and the demo copy the launcher made.
    tour: _tour.TourRun | None = None
    tour_finished: bool = False
    demo_base: Path | None = None
    launch_tour: Callable[[], None] | None = None  # the real page's Take the tour: starts the demo window
    setup_notice: tuple[str, str] | None = None
    home_notice: tuple[str, str, str] | None = None  # level, text, and the card it is said on (its id; "" is the top of the page)
    rebuild_notice: tuple[str, str] | None = None
    # What waits on the upkeep pages, kept for the sidebar (upkeep.py): (key, when, statuses).
    upkeep_reading: tuple | None = None
    upkeep_generation: int = 0
    last_activity: float = 0.0
    again_round: str = field(default_factory=lambda: secrets.token_hex(8))  # setup_reading.again_mark: new with each "Send again"
    tasks: dict[str, TaskState] = field(default_factory=dict)
    bg_refs_thread: threading.Thread | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    run_lock: threading.Lock = field(default_factory=threading.Lock)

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
            match = next((t for t in self.tokens if _same(t, token)), None)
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
            return any(_same(s, sid) for s in self.sessions)

    def entry_url(self, path: str = "/") -> str:
        """The address a new window opens. Only the demo opens elsewhere than Home (the tour, `serve --tour`)."""
        if not self.needs_auth:
            return self.origin + path
        return f"{self.origin}/_auth?t={self.new_token()}"

    def open_window(self, path: str = "/") -> None:
        if self.opener is not None:
            self.opener(self.entry_url(path))

    def reopen_window(self, path: str = "/") -> None:
        """A second launch's window, opened in its own thread, where an error would print its traceback."""
        try:
            self.open_window(path)
        except Exception as exc:
            self.log(exc)

    def log(self, exc: Exception) -> None:
        """The full traceback goes to `.local/logs/`, never to the console. A log that can't be written is dropped."""
        try:
            log_exception(self.ctx.logs_dir, exc)
        except Exception:
            pass

    def set_setup_notice(self, level: str, text: str) -> None:
        with self._lock:
            self.setup_notice = (level, text)

    def pop_setup_notice(self) -> tuple[str, str] | None:
        with self._lock:
            notice, self.setup_notice = self.setup_notice, None
            return notice

    def set_home_notice(self, level: str, text: str, card: str = "") -> None:
        with self._lock:
            self.home_notice = (level, text, card)

    def pop_home_notice(self) -> tuple[str, str, str] | None:
        with self._lock:
            notice, self.home_notice = self.home_notice, None
            return notice

    def set_rebuild_notice(self, level: str, text: str) -> None:
        with self._lock:
            self.rebuild_notice = (level, text)

    def add_rebuild_notice(self, level: str, text: str) -> None:
        """As `set_rebuild_notice`, keeping what an earlier notice not yet shown said."""
        with self._lock:
            if self.rebuild_notice is not None:
                level = "warn" if "warn" in (level, self.rebuild_notice[0]) else level
                text = f"{self.rebuild_notice[1]} {text}"
            self.rebuild_notice = (level, text)

    def pop_rebuild_notice(self) -> tuple[str, str] | None:
        with self._lock:
            notice, self.rebuild_notice = self.rebuild_notice, None
            return notice

    def touch(self) -> None:
        self.last_activity = self.clock()

    def idle(self) -> bool:
        return self.clock() - self.last_activity > self.idle_seconds


def _undo_doc(raw: str) -> str:
    """A `profile/doc_id` to offer Undo for, from the query string; anything else is dropped."""
    return raw if _REVIEW_DOC.fullmatch(raw or "") else ""


def _render(name: str, status: int = 200, *, headers: dict[str, str] | None = None, **ctx) -> HTMLResponse:
    """A page from its template. `theme` (base.html's colour scheme) comes from the shell's nav, or is given
    directly for a page without the shell (`_closed`). `text_size` comes the same way."""
    ctx.setdefault("nav", None)
    ctx.setdefault("theme", (ctx["nav"] or {}).get("theme", ""))
    ctx.setdefault("text_size", (ctx["nav"] or {}).get("text_size", ""))
    return HTMLResponse(_env.get_template(name).render(**ctx), status_code=status, headers=headers)


def _refilled(resp: HTMLResponse, root: Path, action: str, form: dict, fill: bool = True) -> HTMLResponse:
    """A refused save's page with the sent form still filled in (`refill`), unless what was typed holds an identifier: that is
    never shown again (`medications.shown_again`)."""
    from diagnoser import medications
    from diagnoser.serve import refill

    names = ("action", "item_id", "issue_id", "ask_id", "key", "mode", "symptom_doc", "symptom_key", "shown", "items", "tests")
    safe = medications.shown_again(root, {k: v for k, v in form.items() if k not in names})
    return refill.answer(resp, action, form if safe else {}, fill)


def _closed(request: Request | None, status: int, title: str, text: str) -> HTMLResponse:
    """A page without the shell (sign-in needed, an error, stopped), in the owner's Appearance and
    Text size picks."""
    return _render("closed.html", status, nav=None, theme=_theme(request), text_size=_text_size(request), title=title, text=text)


def _set_profile_cookie(response: Response, token: str) -> None:
    response.set_cookie(PROFILE_COOKIE, token, httponly=True, samesite="strict", path="/")


def _theme(request: Request | None) -> str:
    """The page's colour scheme: "light" or "dark" from the owner's pick, or "" to follow Windows."""
    value = request.cookies.get(THEME_COOKIE, "") if request is not None else ""
    return value if value in THEMES else ""


def _text_size(request: Request | None) -> str:
    """The page's text size: "large" or "xlarge" from the owner's pick, or "" for Normal."""
    from diagnoser import trends

    value = request.cookies.get(TEXT_COOKIE, "") if request is not None else ""
    return value if value in trends.TEXT_SCALES else ""


def _resolve_profile(request: Request | None, valid_tokens: list[str], explicit: str = "") -> str:
    if explicit and explicit in valid_tokens:
        return explicit
    if request is not None:
        cookie = request.cookies.get(PROFILE_COOKIE)
        if cookie and cookie in valid_tokens:
            return cookie
    return valid_tokens[0] if valid_tokens else ""


def _profiles(root: Path | None) -> list[tuple[str, str]]:
    if root is None:
        return []
    path = root / "private" / "profiles.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return [(t, str(p.get("display_name", ""))) for t, p in sorted(data.get("profiles", {}).items())]
    except (OSError, ValueError, AttributeError):  # not TOML, not UTF-8 or the wrong shape: the front page says so (inventory_model)
        return []


def _logs_hint(state: ServeState) -> str:
    return f"the demo log folder ({state.ctx.logs_dir})" if state.mode == "fixtures" else ("." + "local/logs")


def _refresh_form(state: ServeState, cfg: MachineConfig) -> None:
    """Bring the phone Form's choices and reminder days up to date after a medication or phone-queue save. It never fails
    the save: the next import writes the same file."""
    from diagnoser import phone

    try:
        phone.refresh_choices(cfg.data_root)
    except Exception as exc:
        state.log(exc)


def _auto_rebuild(state: ServeState, cfg: MachineConfig) -> None:
    """Refresh health.sqlite after an owner save without ever failing or rolling back the save."""
    from diagnoser import rebuild, setup_fixes

    if not state.run_lock.acquire(blocking=False):
        state.set_rebuild_notice(
            "warn",
            "Saved, but the database refresh was skipped because another setup task is running. "
            "Click Update database on Setup when it finishes.",
        )
        return
    try:
        gates.check_encryption(state.ctx, cfg, what="Update database")
        rebuild.run_rebuild(state.ctx, cfg)
    except GateRefused as exc:
        state.set_rebuild_notice(
            "warn",
            f"Saved, but the database refresh was skipped ({setup_fixes.redact_message(state.ctx, cfg, str(exc))}).",
        )
    except UserError as exc:
        state.set_rebuild_notice(
            "warn",
            f"Saved, but the database refresh failed ({setup_fixes.redact_message(state.ctx, cfg, str(exc))}). "
            "Open Setup to check and retry.",
        )
    except (sqlite3.DatabaseError, OSError) as exc:
        state.log(exc)
        state.set_rebuild_notice(
            "warn",
            "Saved, but the local database couldn't be refreshed right now. "
            "Your change is safe; click Update database on Setup to retry.",
        )
    except Exception as exc:
        state.log(exc)
        state.set_rebuild_notice(
            "warn",
            "Saved, but the database refresh couldn't finish. "
            "Your change is safe; click Update database on Setup to retry.",
        )
    else:
        state.pop_rebuild_notice()  # the page's own message says it is saved; an earlier refresh that failed is made up for
    finally:
        state.run_lock.release()


def _load(state: ServeState):
    try:
        return state.ctx.load()
    except ConfigError:
        return None
