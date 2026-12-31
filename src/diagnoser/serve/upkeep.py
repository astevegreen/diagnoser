"""Records & setup (`/records`): the list of upkeep pages, and whether each needs anything now.

The sidebar shows Home, the Health pages and one link to this list, with the number of listed pages that need
something. An upkeep page is any `NAV_GROUPS` page (app.py) outside `SIDEBAR_GROUPS`, so adding one there lists it;
its line and its check go in `PAGES` below.

Each check reads what its page reads. A check that fails says "couldn't check", never that nothing waits: a failed
read must not look like an empty queue. The sidebar is on every page, so it reuses one reading for up to
`KEEP_SECONDS`, dropped after any form is sent (`forget`); this page and each look at it read afresh.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from fastapi import APIRouter, Request

from diagnoser.errors import UserError

PATH = "/records"
LABEL = "Records & setup"
KEEP_SECONDS = 60

WAITING, UNKNOWN, CLEAR, NO_QUEUE = "waiting", "unknown", "clear", "none"
_ORDER = {WAITING: 0, UNKNOWN: 1, CLEAR: 2, NO_QUEUE: 2}


@dataclass(frozen=True)
class Status:
    level: str
    text: str = ""
    profile: str = ""  # whose page the link opens, when what waits there is one person's
    link: str = ""  # where the text leads, when the first thing to do is on another page


def _count(n: int, one: str, many: str) -> Status:
    return Status(WAITING, f"{n} {one if n == 1 else many}") if n else Status(CLEAR, "Nothing waiting")


_UNREAD = Status(UNKNOWN, "Couldn't check; open the page to see why")
_PEOPLE_UNREAD = Status(UNKNOWN, "Couldn't check: the list of people can't be read")
# What to do first, or nothing yet. These don't count as pages that need somebody: Setup lists the step, and counts it once.
_NOBODY = Status(NO_QUEUE, "Add a person first", link="/setup#add-person")
_NOTHING_YET = Status(NO_QUEUE, "Nothing to check yet")
_UPDATE_FIRST = Status(NO_QUEUE, "Press Update database first", link="/setup#update-database")


def _no_people(root: Path) -> Status | None:
    """What a page that needs a person says without one."""
    from diagnoser.serve import people

    return {people.NOBODY: _NOBODY, people.UNREAD: _PEOPLE_UNREAD}.get(people.state(root))


def _any_records(root: Path) -> bool:
    """Whether something was added or checked that a database would hold."""
    from diagnoser.layout import iter_files

    def refuse(exc: OSError) -> None:
        raise exc

    return any((root / top).exists() and next(iter(iter_files(root / top, onerror=refuse)), None) is not None
               for top in ("verified", "staging", "imports", "events"))


def _no_database(root: Path) -> Status:
    return _no_people(root) or (_UPDATE_FIRST if _any_records(root) else _NOTHING_YET)


def _unreadable_staging(root: Path) -> bool:
    """The review queue leaves out a staged file it can't read, so an empty queue alone doesn't say "nothing". One
    that holds only `transcripts` (a kept Gemini reply, not staged yet) reads fine and waits for no review."""
    for path in (root / "staging").glob("*/*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return True
        if not isinstance(data, dict) or not ("record" in data or "transcripts" in data):
            return True
    return False


def _unreadable_events(root: Path) -> bool:
    """`events.read` leaves out a file or folder it can't open (Drive holds it, or hasn't fetched it), and the pages
    that read decisions and phone notes from it then look empty."""
    from diagnoser.layout import iter_files

    def refuse(exc: OSError) -> None:
        raise exc

    base = root / "events"
    try:
        if base.exists():
            for rel, path in iter_files(base, onerror=refuse):
                if rel.endswith(".jsonl"):
                    path.read_bytes()
    except OSError:
        return True
    return False


def _review(state, cfg) -> Status:
    from diagnoser import review

    return _count(len(review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))), "document to check", "documents to check")


def _spot_check(state, cfg) -> Status:
    from diagnoser import spotcheck

    model = spotcheck.page_model(cfg.data_root)
    if not model["waiting"] and model["unreadable"]:
        return _UNREAD
    return _count(len(model["waiting"]), "import to check", "imports to check")


def _inventory(state, cfg) -> Status:
    from diagnoser import inventory

    inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    n = len(inventory.needs_profile(inv, inventory.root_owners(cfg.data_root)))
    return _count(n, "file needs a profile", "files need a profile")


def _setup(state, cfg) -> Status:
    from diagnoser import setup_page

    steps = setup_page.build_checklist(state, cfg).steps
    n = sum(1 for s in steps if not s.done and not s.optional)
    return _count(n, "set-up step left", "set-up steps left")


def _mappings(state, cfg) -> Status:
    from diagnoser import mappings, normalize, trends

    conn = trends.open_cache(state.ctx.cache_db)
    if conn is None:
        return _no_database(cfg.data_root)
    try:
        conn.row_factory = None
        n = len(mappings.waiting_names(conn, normalize.load_map(cfg.data_root)))
    finally:
        conn.close()
    return _count(n, "test name waits for a code", "test names wait for a code")


def _tokens(root: Path) -> list[str]:
    from diagnoser.serve.ranges import _people

    return [p["token"] for p in _people(root)]


def _ranges(state, cfg) -> Status:
    """Tests in a person's records with a drafted range that fits them and no decision from them, drafts changed
    since they were accepted, and draws waiting for a fasting mark. A draft for a test the records don't hold waits
    for nothing yet."""
    from diagnoser import range_drafts, set_ranges, trends
    from diagnoser.serve.ranges import _fits, _people, fasting_draws

    root = cfg.data_root
    people = _people(root)
    if missing := _no_people(root):
        return missing
    drafts = {d.draft_id: d for d in range_drafts.DRAFTS}
    open_tests: set[tuple[str, str]] = set()
    unmarked = skipped = 0
    conn = trends.open_cache(state.ctx.cache_db)
    if conn is None:
        return _no_database(root)
    try:
        results = {(token, loinc) for token, loinc in conn.execute(
            "SELECT p.token, l.loinc FROM lab_results l JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)")}
        for p in people:
            decided = set_ranges.decisions_now(root, p["token"])
            skipped += decided.skipped
            held = set(decided.printed)
            for draft_id, accepted in decided.ranges.items():
                draft = drafts.get(draft_id)
                if draft is None:
                    continue
                test = (draft.loinc, draft.unit)
                if accepted["draft_hash"] != range_drafts.draft_hash(draft):
                    open_tests.add(test)
                held.add(test)
            open_tests |= {(d.loinc, d.unit) for d in drafts.values()
                           if (p["token"], d.loinc) in results and _fits(d, p["sex"])} - held
            unmarked += sum(1 for draw in fasting_draws(conn, p["token"], decided) if draw["mark"] is None)
    finally:
        conn.close()
    parts = []
    if open_tests:
        parts.append(_count(len(open_tests), "test's range to decide", "tests' ranges to decide").text)
    if unmarked:
        parts.append(_count(unmarked, "draw to mark as fasting or not", "draws to mark as fasting or not").text)
    if parts:
        return Status(WAITING, ", ".join(parts))
    return _UNREAD if skipped else Status(CLEAR, "Nothing waiting")


def _panels(state, cfg) -> Status:
    from diagnoser import panel_drafts, panels

    if missing := _no_people(cfg.data_root):
        return missing
    tokens = _tokens(cfg.data_root)
    decided = panels.decisions_now(cfg.data_root, tokens)
    n = 0
    for draft in panel_drafts.DRAFTS:
        answer = decided.accepted.get(draft.panel_id) or decided.declined.get(draft.panel_id)
        n += answer is None or answer["draft_hash"] != panel_drafts.draft_hash(draft)
    if not n and decided.skipped:
        return _UNREAD
    return _count(n, "drafted panel to decide", "drafted panels to decide")


def _safety(state, cfg) -> Status:
    """Drafted safety rules that some person has neither accepted nor declined, or whose draft changed since.
    Unanswered drafts count, as on the other drafted pages: no rule is in force until the owner answers. Withdrawing
    one leaves it unanswered there too, until it is declined."""
    from diagnoser import safety_drafts, safety_rules

    if missing := _no_people(cfg.data_root):
        return missing
    tokens = _tokens(cfg.data_root)
    decided = [safety_rules.decisions_now(cfg.data_root, token) for token in tokens]
    n = 0
    for draft in safety_drafts.DRAFTS:
        now = safety_drafts.draft_hash(draft)
        answers = [d.rules.get(draft.draft_id) or d.declined.get(draft.draft_id) for d in decided]
        n += any(a is None or a["draft_hash"] != now for a in answers)
    if not n and any(d.skipped for d in decided):
        return _UNREAD
    return _count(n, "drafted rule to decide", "drafted rules to decide")


def _sources(state, cfg) -> Status:
    """Proposed mappings to confirm, inbox files no one mapping reads, and metrics with no preferred source."""
    from diagnoser import biometrics, sources, trends, wearables

    root = cfg.data_root
    proposals = len(sources.pending_proposals(root))
    files = sum(1 for f in wearables.inbox_status(root) if len(f["matches"]) != 1 and not f.get("picked"))
    conn = trends.open_cache(state.ctx.cache_db)
    unpicked = conn is None and _any_records(root)  # what could need a preferred source is only in the database
    try:
        picks = sum(1 for token in (trends.profiles(conn) if conn is not None else [])
                    for m in biometrics.sources_by_metric(conn, token) if not m["pick"])
    finally:
        if conn is not None:
            conn.close()
    parts = []
    if proposals:
        parts.append(_count(proposals, "proposed mapping to confirm", "proposed mappings to confirm").text)
    if files:
        parts.append(_count(files, "inbox file without one mapping", "inbox files without one mapping").text)
    if picks:
        parts.append(_count(picks, "measurement needs a preferred source", "measurements need a preferred source").text)
    if parts:
        return Status(WAITING, ", ".join(parts))
    return (_no_people(root) or _UPDATE_FIRST) if unpicked else Status(CLEAR, "Nothing waiting")


def _phone(state, cfg) -> Status:
    from diagnoser import phone_queue
    from diagnoser.serve.app import _profiles

    if missing := _no_people(cfg.data_root):
        return missing
    people = _profiles(cfg.data_root)
    waiting = []
    for token, name in people:
        model = phone_queue.page_model(cfg.data_root, token)
        n = len(model["answers"]) + len(model["waiting"]) + len(model["notes"]) + len(model["diary"])
        if n:
            waiting.append((token, f"{n} for {name or token}"))
    if not waiting:
        return Status(CLEAR, "Nothing waiting")
    return Status(WAITING, "Notes or answers waiting: " + ", ".join(text for _, text in waiting), waiting[0][0])


@dataclass(frozen=True)
class Page:
    group: str
    line: str
    check: Callable[[object, object], Status] | None = None
    idle: str = ""  # what a page without a queue says


_PAPERWORK, _DECIDE, _KEEP = "New paperwork", "Matching and decisions", "Set-up and sharing"
_OTHER = "Other"
GROUPS = (_PAPERWORK, _DECIDE, _KEEP, _OTHER)

# In the order each group shows them when nothing waits. A path `NAV_GROUPS` doesn't hold is simply not listed.
PAGES: dict[str, Page] = {
    "/review": Page(_PAPERWORK, "Check what was read from each new document before it counts.", _review),
    "/spot-check": Page(_PAPERWORK, "Compare a sample of each health-portal import with its source.", _spot_check),
    "/inventory": Page(_PAPERWORK, "Every file found, and whose each one is.", _inventory),
    "/duplicates": Page(_PAPERWORK, "Results that several documents carry, counted once.",
                        idle="Nothing to confirm; look when a result seems counted twice"),
    "/phone": Page(_PAPERWORK, "Quick notes and unknown names sent from the phone Form.", _phone),
    "/mappings": Page(_DECIDE, "Give each test name its code, so Trends can draw it.", _mappings),
    "/sources": Page(_DECIDE, "Say how to read a spreadsheet or wearable file.", _sources),
    "/ranges": Page(_DECIDE, "Accept or decline the drafted reference ranges.", _ranges),
    "/panels": Page(_DECIDE, "Choose which tests a panel's name stands for.", _panels),
    "/safety": Page(_DECIDE, "Accept, change or decline the drafted safety rules.", _safety),
    "/setup": Page(_KEEP, "Connect the records, set up each person, update and back up.", _setup),
    "/sent": Page(_KEEP, "Every paper that was sent to the AI reader, with the day.", idle="Nothing to do; look when you want to know what was sent"),
    "/share-check": Page(_KEEP, "Check files for personal details before sharing them.",
                         idle="Run it before you share files"),
}


def listed() -> list[tuple[str, str]]:
    """(path, label) of every upkeep page, from `NAV_GROUPS`."""
    from diagnoser.serve.app import NAV_GROUPS, SIDEBAR_GROUPS

    return [item for group, items in NAV_GROUPS if group not in SIDEBAR_GROUPS for item in items]


# Pages whose reader leaves out what it can't open without saying so: for these, "nothing waiting" stands only when
# every such file was read.
_READS_EVENTS = ("/phone", "/sources", "/ranges", "/panels", "/safety", "/setup")
_READS_STAGING = ("/review", "/setup")


def _doubted(root: Path) -> set[str]:
    out: set[str] = set()
    for unreadable, pages in ((_unreadable_events, _READS_EVENTS), (_unreadable_staging, _READS_STAGING)):
        if unreadable(root):
            out.update(pages)
    return out


def read(state, cfg) -> dict[str, Status]:
    """Each listed page with a check, read now."""
    root = cfg.data_root if cfg is not None else None
    out = {}
    for path, _label in listed():
        page = PAGES.get(path)
        if page is None or page.check is None:
            continue
        try:
            # A records folder that isn't there (Drive not running) would read as empty queues.
            out[path] = page.check(state, cfg) if root is not None and root.is_dir() else Status(
                UNKNOWN, "Couldn't check: the records folder isn't open")
        except Exception as exc:  # noqa: BLE001 - this is on every page, which one bad file mustn't take down
            if not isinstance(exc, (UserError, OSError)):
                state.log(exc)
            out[path] = _UNREAD
    if any(s.level == CLEAR for s in out.values()):
        for path in _doubted(root):
            if path in out and out[path].level == CLEAR:
                out[path] = _UNREAD
    return out


def forget(state) -> None:
    """Drop the kept reading: something may have changed."""
    state.upkeep_generation += 1
    state.upkeep_reading = None


def reading(state, cfg, *, fresh: bool = False) -> dict[str, Status]:
    """`read`, kept for `KEEP_SECONDS`. A task starting or ending changes the key, so it is read again then."""
    key = (str(cfg.data_root) if cfg is not None else "", state.run_lock.locked())
    kept = state.upkeep_reading
    if not fresh and kept is not None and kept[0] == key and time.monotonic() - kept[1] < KEEP_SECONDS:
        return kept[2]
    generation = state.upkeep_generation
    out = read(state, cfg)
    if generation == state.upkeep_generation:  # not overtaken by a form sent meanwhile
        state.upkeep_reading = (key, time.monotonic(), out)
    return out


def summary(statuses: dict[str, Status]) -> dict[str, int]:
    levels = [s.level for s in statuses.values()]
    return {"waiting": levels.count(WAITING), "unknown": levels.count(UNKNOWN)}


def groups(statuses: dict[str, Status], profile: str) -> list[dict]:
    """The list as the page shows it: by group, what needs something first."""
    from diagnoser.serve.app import PROFILE_SCOPED_PATHS

    order = list(PAGES)
    rows = []
    for path, label in listed():
        page = PAGES.get(path) or Page(_OTHER, "")
        status = statuses.get(path) or Status(NO_QUEUE, page.idle)
        who = status.profile or profile
        rows.append({
            "path": path, "label": label, "line": page.line, "status": status, "group": page.group,
            "href": f"{path}?profile={who}" if path in PROFILE_SCOPED_PATHS and who else path,
        })
    rows.sort(key=lambda r: (_ORDER[r["status"].level], order.index(r["path"]) if r["path"] in order else len(order)))
    out = [{"label": g, "rows": [r for r in rows if r["group"] == g]} for g in GROUPS]
    return [g for g in out if g["rows"]]


def router(state) -> APIRouter:
    from diagnoser.serve.app import _load, _render, build_nav_context

    r = APIRouter()

    @r.get(PATH)
    async def upkeep_page(request: Request):
        cfg = _load(state)
        statuses = reading(state, cfg, fresh=True)
        nav = build_nav_context(state, request, cfg)
        active = nav["active_profile"]
        return _render("upkeep.html", mode=state.mode, groups=groups(statuses, active["token"] if active else ""),
                       total=summary(statuses), nav=nav)

    return r
