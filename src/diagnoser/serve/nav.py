"""The sidebar and what stands around every page: its groups, the person it is open for, and the banners."""

from __future__ import annotations

import re
import sqlite3
import tomllib
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from fastapi import Request

from diagnoser import skipped
from diagnoser.config import ConfigError, MachineConfig
from diagnoser.serve import people as people_list
from diagnoser.serve import upkeep
from diagnoser.serve.page_base import ServeState, _load, _profiles, _resolve_profile, _text_size, _theme

PROFILE_SCOPED_PATHS = frozenset({
    "/issues",
    "/medications",
    "/trends",
    "/trends/reports",
    "/diaries",
    "/duplicates",
    "/possibilities",
    "/briefs",
    "/card",
    "/garmin",
    "/genome",
    "/phone",
    "/lab-marks",
})

NAV_GROUPS = (
    ("Home", (("/", "Home"),)),
    # What the records say first; the work of getting records in second.
    ("Health", (("/issues", "Issues"), ("/medications", "Medications"), ("/trends", "Trends"), ("/diaries", "Diaries"), ("/briefs", "Briefs"), ("/possibilities", "Possibilities"), ("/garmin", "Garmin"), ("/genome", "Genome"))),
    ("Records", (("/review", "Review"), ("/spot-check", "Spot-check"), ("/duplicates", "Duplicates"), ("/inventory", "Inventory"))),
    ("Settings", (("/setup", "Setup"), ("/mappings", "LOINC map"), ("/ranges", "Set ranges"), ("/panels", "Panel names"), ("/safety", "Safety rules"), ("/sources", "Source map"), ("/phone", "Phone queue"), ("/sent", "What was sent"), ("/share-check", "Share check"))),
)
# The groups the sidebar links one by one. The pages of every other group are listed on Records & setup
# (upkeep.py), so a new upkeep page is one more link above.
SIDEBAR_GROUPS = ("Home", "Health")
# Health pages the sidebar shows only for a person who has that data; their addresses always work.
DATA_PAGES = ("/garmin", "/genome")


def _nav_item_active(req_path: str, item_path: str) -> bool:
    if item_path == "/":
        return req_path == "/"
    return req_path == item_path or req_path.startswith(item_path + "/")


_POST_ONLY_PREFIXES = (
    ("/briefs/", "/briefs"),
    ("/issues/", "/issues"),
    ("/medications/", "/medications"),
    ("/phone/", "/phone"),
    ("/lab-marks/", "/lab-marks"),
    ("/trends/", "/trends"),
    ("/duplicates/", "/duplicates"),
    ("/possibilities/", "/possibilities"),
    ("/spot-check/", "/spot-check"),
    ("/ranges/", "/ranges"),
    ("/panels/", "/panels"),
    ("/safety/", "/safety"),
    ("/settings/", "/"),
    ("/inventory/", "/inventory"),
    ("/profile/", "/"),
    ("/home/", "/"),
    ("/trust/", "/"),
)
_SETUP_POST_ONLY = frozenset({
    "/setup/identities",
    "/setup/profiles",
    "/setup/profiles/add",
    "/setup/gemini-key",
    "/setup/excludes",
    "/setup/auto-read",
    "/setup/auto-read/allow",
    "/setup/run/inventory",
    "/setup/run/import",
    "/setup/run/refs",
    "/setup/run/rebuild",
    "/setup/run/backup",
    "/setup/tasks/inventory",
    "/setup/tasks/extract",
    "/setup/tasks/import",
    "/setup/tasks/refs",
    "/setup/tasks/backup",
    "/setup/tasks/reading-test",
})


def _canonical_get_path(path: str) -> str:
    if path in _SETUP_POST_ONLY:
        return "/setup"
    if path.startswith("/setup/tasks/") and path.endswith("/cancel"):
        base = path[: -len("/cancel")]
        tid = base.rsplit("/", 1)[-1]
        return base if re.fullmatch(r"[0-9a-f]{16}", tid) else "/setup"
    if path.startswith("/review/") and (path.endswith("/dismiss") or path.endswith("/reopen") or path.endswith("/mask") or path.endswith("/set-aside") or path.endswith("/not-mine") or path.endswith("/delete")):
        return "/review"
    if path in PROFILE_SCOPED_PATHS:  # a page of its own under another one, as /trends/reports
        return path
    for prefix, target in _POST_ONLY_PREFIXES:
        if path.startswith(prefix):
            return target
    return path


def _safe_switch_target(raw_next: str, profile: str) -> str:
    if not raw_next or any(ord(c) < 32 or ord(c) == 127 for c in raw_next):
        return "/"
    if not raw_next.startswith("/") or raw_next.startswith("//") or raw_next.startswith("/\\"):
        return "/"
    parsed = urlsplit(raw_next)
    if parsed.scheme or parsed.netloc:
        return "/"
    path = parsed.path or "/"
    if not path.startswith("/") or path.startswith("//") or path.startswith("/\\"):
        return "/"
    path = _canonical_get_path(path)
    if path.startswith("/review/"):
        return "/review"
    if path.startswith("/briefs/"):
        return f"/briefs?profile={profile}"
    if path in PROFILE_SCOPED_PATHS:
        return f"{path}?profile={profile}{_kept_view(path, parse_qs(parsed.query).get('view', [''])[0])}"
    return path


def _kept_view(path: str, view: str) -> str:
    """The query part that keeps Trends in the set view across a switch of profile."""
    return "&view=set" if path == "/trends" and view == "set" else ""


def _pages_without_data(cache_db: Path, profile: str) -> set[str]:
    """The Garmin and Genome pages the sidebar leaves out: those the database holds nothing for, for this person.
    A database that can't be read hides neither, since it may hold the data."""
    from diagnoser import genome_reports

    tables = {
        "/garmin": ("garmin_weekly", "biometrics_daily"),  # the table: the unified view drops metrics with no picked source
        "/genome": ("pgx_phenotypes", "pgx_drug_links", *(r.table for r in genome_reports.REPORTS)),
    }
    try:
        if not cache_db.exists():
            return set(DATA_PAGES)
        conn = sqlite3.connect(f"file:{cache_db.as_posix()}?mode=ro", uri=True)
        try:
            held = {name for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
            return {
                page for page, names in tables.items()
                if not any(conn.execute(f"SELECT 1 FROM {t} JOIN profiles p USING (profile_id) WHERE p.token = ? LIMIT 1",
                                        (profile,)).fetchone() for t in names if t in held)
            }
        finally:
            conn.close()
    except (sqlite3.Error, OSError):
        return set()


def build_nav_context(
    state: ServeState,
    request: Request | None,
    cfg: MachineConfig | None = None,
    active_profile: str = "",
) -> dict:
    try:
        if cfg is None:
            cfg = _load(state)
        profiles_list = _profiles(cfg.data_root) if cfg is not None and cfg.data_root else []
    except (ConfigError, OSError, tomllib.TOMLDecodeError, ValueError, AttributeError):
        profiles_list = []

    tokens = [t for t, _ in profiles_list]
    if active_profile and active_profile in tokens:
        resolved = active_profile
    else:
        resolved = _resolve_profile(request, tokens)

    profiles_meta = [
        {
            "token": tok,
            "display_name": name or tok,
            "slot": idx % 4,
            "active": tok == resolved,
        }
        for idx, (tok, name) in enumerate(profiles_list)
    ]
    active_obj = next((p for p in profiles_meta if p["active"]), None)
    req_path = request.url.path if request is not None else "/"
    nav_path = _canonical_get_path(req_path)
    if nav_path in PROFILE_SCOPED_PATHS and active_obj is not None:
        asked_view = request.query_params.get("view", "") if request is not None else ""
        current_path = f"{nav_path}?profile={active_obj['token']}{_kept_view(nav_path, asked_view)}"
    else:
        current_path = nav_path

    hidden = _pages_without_data(state.ctx.cache_db, active_obj["token"] if active_obj else "")
    nav_groups = []
    for group_label, items in NAV_GROUPS:
        if group_label not in SIDEBAR_GROUPS:
            continue
        group_items = []
        for path, label in items:
            if path in hidden:
                continue
            href = f"{path}?profile={active_obj['token']}" if (path in PROFILE_SCOPED_PATHS and active_obj is not None) else path
            group_items.append({
                "label": label,
                "href": href,
                "path": path,
                "current": "page" if _nav_item_active(req_path, path) else "",
            })
        nav_groups.append({"label": group_label, "items": group_items})

    # One link for every upkeep page: current on the list itself ("page") and on any page it lists ("true").
    on_upkeep_page = any(_nav_item_active(req_path, path) for path, _ in upkeep.listed())
    nav_groups.append({"label": "", "items": [{
        "label": upkeep.LABEL,
        "href": upkeep.PATH,
        "path": upkeep.PATH,
        "current": "page" if _nav_item_active(req_path, upkeep.PATH) else "true" if on_upkeep_page else "",
        **upkeep.summary(upkeep.reading(state, cfg)),
    }]})

    return {
        "current_path": current_path,
        "profiles_meta": profiles_meta,
        "people": people_list.state(cfg.data_root) if cfg is not None and cfg.data_root else "",
        "active_profile": active_obj,
        "nav_groups": nav_groups,
        "upkeep_back": on_upkeep_page,
        "theme": _theme(request),
        "text_size": _text_size(request),
        "version_notice": _version_notice(state),
        "skipped": skipped.notices(state.ctx.cache_db),
    }


def _version_notice(state: ServeState) -> str:
    """The banner when the cache was built by other code than this machine runs (one small read of its `meta` table)."""
    from diagnoser import rebuild, versioning

    return versioning.skew_notice(versioning.cache_skew(state.ctx.cache_db, rebuild.SCHEMA_VERSION))
