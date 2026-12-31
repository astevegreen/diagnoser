"""Guided, plain-English Setup page logic (checklist + forms).

Every checklist item is computed live from actual files, config, keyring, and
cache — there is no separate wizard state file. Forms write atomically with
`atomic_write_text`, validate before and after saving, and never echo secrets.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import sqlite3
import tomllib
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path, PurePosixPath
from typing import Any

from diagnoser import (
    agent_scrub,
    backup,
    cli,
    date_order,
    date_settle,
    evidence,
    extract,
    fhir,
    garmin,
    gates,
    genome,
    inventory,
    issues,
    keystore,
    layout,
    medications,
    normalize,
    not_mine,
    pages,
    phone,
    rebuild,
    review,
    scrub,
    sending,
    sent_papers,
    set_ranges,
    skipped,
    sources,
    textdoc,
    transcribe,
    trends,
    whose_paper,
    whose_peek,
)
from diagnoser.config import (
    EXTRACT_PAGE_CEILING, SECOND_MODEL_RE, ConfigError, Context, MachineConfig, same_model, validate_exclude_pattern,
)
from diagnoser.dates import day_words, is_ahead, local_day, normalize_compact_date, normalize_valid_compact_date, not_yet
from diagnoser.errors import UserError, log_exception, redact
from diagnoser.paths import _canon, atomic_write_text, is_exclude_pattern, is_within, nfc
from diagnoser.serve.page_words import page_words
from diagnoser.serve.tasks import TaskCancelled

_PROFILE_RE = re.compile(layout.PROFILE)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MANAGED_PROFILE_KEYS = ("display_name", "birth_date", "sex", "garmin", "genome_sample", "date_order")
_MANAGED_KEY_RE = re.compile(r"^\s*(?:display_name|birth_date|sex|garmin|genome_sample|date_order)\s*=")
_SEX_KEY_RE = re.compile(r"^\s*sex\s*=")
_ORDER_KEY_RE = re.compile(r"^\s*date_order\s*=")
_API_KEY_RE = re.compile(r"AIza[A-Za-z0-9_-]{10,}")

IDENTITY_FIELD_META: tuple[tuple[str, str, str], ...] = (
    (
        "names",
        "Names",
        "Full names, former names, and nicknames (one per line). Matching ignores upper/lowercase and word order (each 3+ letter word matches on its own), so you don't need \"Last, First\" or uppercase variants.",
    ),
    (
        "identifiers",
        "ID numbers",
        "Medical record numbers, SSN, policy, or member IDs (one per line). IDs with 7+ digits ignore spaces, dashes, and punctuation; built-in detectors also catch SSNs and labelled IDs (MRN, Acct, Member ID, Policy).",
    ),
    (
        "phones",
        "Phone numbers",
        "Mobile, home, or work phone numbers (one per line). 10-digit US numbers ignore spaces, dashes, parentheses, and a leading +1; a built-in phone detector also catches formatted phone numbers.",
    ),
    (
        "addresses",
        "Addresses",
        "Street addresses or past addresses (one per line). Built-in detectors also catch common street addresses and state + ZIP codes.",
    ),
    (
        "emails",
        "Email addresses",
        "Personal or work email addresses (one per line). A built-in email shape detector also catches email addresses automatically.",
    ),
)


@dataclass(frozen=True)
class FixAction:
    label: str
    href: str
    method: str = "get"


@dataclass
class StepButton:
    label: str
    href: str
    method: str = "post"  # "post" or "get"
    secondary: bool = False


@dataclass
class SetupStep:
    id: str
    number: int
    title: str
    done: bool
    status_text: str
    is_next: bool = False
    optional: bool = False
    can_wait: bool = False  # not done, but the later steps don't need it finished
    action_href: str | None = None
    action_label: str | None = None
    secondary_href: str | None = None
    secondary_label: str | None = None
    buttons: list[StepButton] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ReadyFile:
    """A file that the next run would read, as the confirm screen names it."""

    doc_id: str
    name: str  # a long text's parts share their file's
    profile: str
    kind: str  # "pdf", "text", "csv", or "note" for one the owner keeps here
    pages: int  # the pages Gemini would get
    file_sha256: str
    way: str = ""  # how it goes (sending.way), which the run is held to
    author: str | None = None
    assumed: bool = False  # `author` is only the folder's remembered answer
    checked: bool = False  # the owner's or an AI chat's own: it goes masked, as the owner saw and allowed it
    parts: int = 1


@dataclass
class ExtractPreview:
    ready_pdf: int = 0
    ready_text: int = 0
    ready_csv: int = 0
    unmapped_csv: int = 0
    already_done: int = 0
    web_assets: int = 0
    kept_notes: int = 0  # the documents the owner chose to keep on this computer as notes; none is sent
    skipped: dict[str, int] = field(default_factory=dict)
    files: list[ReadyFile] = field(default_factory=list)  # every document counted as ready, one by one
    ways: dict[str, str] = field(default_factory=dict)  # doc_id -> how it goes, for `files` and the tables without a mapping
    pdf_pages: int = 0  # the pages of the ready PDFs and images that aren't blank
    pages: int = 0  # the pages Gemini would get: those, plus one for each text note it reads, plus `second_pages`
    second_pages: int = 0  # the most pages that go again, to the second model (extract.second_pages)
    second_model: str = ""  # that model, when a run would use it
    ceiling: int = EXTRACT_PAGE_CEILING  # machine.toml [extract] page_ceiling

    @property
    def estimate(self) -> str:
        return extract.estimate(self.pages)

    @property
    def page_cost(self) -> str:
        low, high = extract.PAGE_COST_USD
        return f"${low:.2f} to ${high:.2f}"

    @property
    def over(self) -> bool:
        return self.pages > self.ceiling

    @property
    def uses_gemini_count(self) -> int:
        return self.ready_pdf + self.ready_text

    @property
    def total_ready(self) -> int:
        return self.ready_pdf + self.ready_text + self.ready_csv + self.kept_notes

    @property
    def by_file(self) -> list[ReadyFile]:
        """The ready files as the owner knows them, by name: a long text is one, with its parts counted."""
        out: dict[tuple, ReadyFile] = {}
        for f in self.files:
            key = (f.file_sha256, f.kind, f.author, f.assumed)
            had = out.get(key)
            out[key] = f if had is None else replace(had, pages=had.pages + f.pages, parts=had.parts + 1)
        return sorted(out.values(), key=lambda f: f.name.lower())

    @property
    def shown_files(self) -> str:
        """The files the confirm screen names and how each goes, for its hidden field (`parse_shown`)."""
        return " ".join(f"{f.doc_id}:{f.way}" for f in self.files)

    @property
    def refused(self) -> int:
        """The papers whose reply was paid for and couldn't be used: only the page's own button sends them again."""
        return self.skipped.get(UNUSABLE, 0)

    @property
    def total_skipped(self) -> int:
        return self.unmapped_csv + sum(self.skipped.values())


@dataclass
class SetupSummary:
    steps: list[SetupStep]
    done_count: int
    total_count: int
    next_step: SetupStep | None
    papers: NewPapers = field(default_factory=lambda: NewPapers())

    @property
    def incomplete(self) -> bool:
        return self.next_step is not None

    @property
    def essentials_done(self) -> bool:
        """Nothing is left but optional upkeep."""
        return self.next_step is None or self.next_step.optional

    @property
    def unread(self) -> int:
        """Papers the last scan found that New papers can go on with."""
        return self.papers.unread

    @property
    def papers_next(self) -> bool:
        """New papers wait to be read, and no setup step that they need comes before them."""
        return self.unread > 0 and self.essentials_done


def _load_profiles_raw(root: Path) -> tuple[dict[str, dict[str, Any]], str | None]:
    path = root / "private" / "profiles.toml"
    if not path.exists():
        return {}, None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}, "Your profile settings file couldn't be read."
    raw = data.get("profiles")
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return {}, "Your profile settings file has an unexpected format."
    out: dict[str, dict[str, Any]] = {}
    for tok, entry in sorted(raw.items()):
        if isinstance(entry, dict):
            out[tok] = entry
    return out, None


def _birth_date_str(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return normalize_valid_compact_date(value.strip()) or ""
    return ""


def _sex_field(value: Any) -> str:
    """The Setup form's `sex`: one of `set_ranges.SEXES`, or "" for not set."""
    sex = str(value or "").strip().casefold()
    if sex and sex not in set_ranges.SEXES:
        raise UserError("Sex must be female, male or not set.")
    return sex


def _sex_other(entry: dict[str, Any]) -> str:
    """A `sex` value written by hand that isn't one of `set_ranges.SEXES` (so nothing reads it), else ""."""
    raw = entry.get("sex")
    if raw in (None, "") or set_ranges.sex_of(entry):
        return ""
    return str(raw).strip()[:40]


def _load_identities_raw(root: Path) -> tuple[dict[str, dict[str, list[str]]], str | None]:
    path = root / "private" / "identities.json"
    if not path.exists():
        return {}, None
    try:
        data = scrub.load_identities(path)
    except UserError as exc:
        return {}, str(exc)
    return data.get("profiles", {}), None


KEY_NEEDED = ("Needed to read PDFs and photos. Not needed for spreadsheets and notes: without it a note is kept on this computer, "
              "and the results in it aren't picked out.")


def _has_gemini_key(state: Any) -> tuple[bool, str | None]:
    if getattr(state, "mode", "real") == "fixtures":
        return bool(getattr(state, "demo_gemini_key_set", False)), None
    try:
        return keystore.has_gemini_key(), None
    except Exception as exc:
        return False, f"System password vault unavailable ({type(exc).__name__})."


def _unmatched_tabular_counts(cfg: MachineConfig, inv: inventory.Inventory, owners: dict[str, list[str]]) -> tuple[int, int]:
    """Return (unmatched_file_count, pending_proposal_count) without failing on empty identities."""
    root = cfg.data_root
    if root is None:
        return 0, 0
    try:
        tables = sources.load_all_tables(root)
    except (UserError, OSError):
        tables = []
    try:
        pending = len(sources.pending_proposals(root))
    except (UserError, OSError):
        pending = 0

    by_profile: dict[str, list[sources.SourceTable]] = {}
    for tbl in tables:
        by_profile.setdefault(tbl.profile, []).append(tbl)

    unmatched = 0
    inbox = root / "inbox"
    if inbox.is_dir():
        for p in sorted(inbox.iterdir()):
            if p.is_file() and p.suffix.lower() in (".csv", ".tsv"):
                if not any(sources.matches_file(p, t) for t in tables):
                    unmatched += 1

    for entry in inv.entries.values():
        if entry.missing or entry.kind != pages.TABULAR:
            continue
        prof = inventory.profile_of(entry, owners)
        if not prof:
            continue
        base = cfg.raw_roots.get(entry.root)
        path = extract.locate(base, entry.path) if base else None
        if path is None:
            continue
        ptables = [t for t in by_profile.get(prof, []) if t.layout == "labs"]
        if sum(1 for t in ptables if sources.matches_file(path, t)) != 1:
            unmatched += 1

    return unmatched, pending


def _verified_count(root: Path) -> int:
    vroot = root / "verified"
    if not vroot.is_dir():
        return 0
    total = 0
    for prof_dir in vroot.iterdir():
        if not prof_dir.is_dir() or layout.is_junk(prof_dir.name):
            continue
        for f in prof_dir.iterdir():
            if f.is_file() and f.suffix == ".json" and not layout.is_junk(f.name):
                total += 1
    return total


def _cache_ready(cache_db: Path) -> bool:
    conn = trends.open_cache(cache_db)
    if conn is None:
        return False
    try:
        conn.execute("SELECT 1 FROM profiles LIMIT 1").fetchone()
        return True
    except Exception:
        return False
    finally:
        conn.close()


def _cache_current(cache_db: Path, root: Path) -> str:
    """`brief.cache_state` by the checks `context` makes: this page counts new documents on its own."""
    from diagnoser import brief

    return brief.cache_state(root, cache_db)


MAPPINGS_FOR = "Labs print the same test under different names. Matching the names puts that test's results on one chart in Trends."


def _mappings_step(state: Any, root: Path, cache_ok: bool) -> tuple[bool, bool, str]:
    """(done, optional, status) for the Mappings step: test names in the cache that have no code yet. Never required:
    results are saved, reviewed and printed in the brief without a code."""
    first = f"{MAPPINGS_FOR} First press Update database (step 8). It can wait."
    if not cache_ok:
        return False, True, first
    from diagnoser import mappings, trends

    conn = trends.open_cache(state.ctx.cache_db)
    if conn is None:
        return False, True, first
    try:
        conn.row_factory = None
        confirmed = normalize.load_map(root)
        waiting = len(mappings.waiting_names(conn, confirmed))
    except (UserError, OSError, sqlite3.Error):
        return False, True, "Could not read the test names yet; open this step to see why. It can wait."
    finally:
        conn.close()
    if waiting:
        return False, True, f"{waiting} test name(s) waiting to be matched. {MAPPINGS_FOR} It can wait: your results are saved either way."
    if not confirmed:
        return True, True, "Optional: no test names waiting for a code."
    return True, False, f"All test names have a code ({len(confirmed)} confirmed)."


def build_checklist(state: Any, cfg: MachineConfig) -> SetupSummary:
    """Compute the live 10-step setup checklist directly from current state."""
    root = cfg.data_root
    if root is None:
        return SetupSummary(steps=[], done_count=0, total_count=0, next_step=None)

    profiles_data, profiles_err = _load_profiles_raw(root)
    identities_data, identities_err = _load_identities_raw(root)
    all_tokens = sorted({*profiles_data, *identities_data})

    # Inventory state (shared across steps 3, 5, 6, 7)
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
        inv_err = None
    except UserError as exc:
        inv = inventory.Inventory()
        owners = {}
        inv_err = str(exc)

    active_entries = [e for e in inv.entries.values() if not e.missing]
    active_count = files_here(inv)
    pending_profiles = len(inventory.needs_profile(inv, owners)) if inv_err is None else 0
    ai_doc_count = sum(1 for e in active_entries if e.is_document and e.kind != pages.TABULAR)
    tabular_count = sum(1 for e in active_entries if e.kind == pages.TABULAR)

    steps: list[SetupStep] = []

    # 1. People & profile settings
    if profiles_err:
        prof_done = False
        prof_status = profiles_err
        prof_href = "#profiles"
    elif not profiles_data:
        prof_done = False
        prof_status = "Add the first person so Diagnoser knows whose records these are."
        prof_href = "#add-person"
    else:
        missing_display = [t for t, p in profiles_data.items() if not str(p.get("display_name") or "").strip()]
        garmin_owners = [t for t, p in profiles_data.items() if p.get("garmin") is True]
        if missing_display:
            prof_done = False
            prof_status = f"Add a display name for {', '.join(missing_display)}."
        elif len(garmin_owners) > 1:
            prof_done = False
            prof_status = f"Only one profile can own Garmin exports (currently {', '.join(garmin_owners)})."
        elif no_birth := [t for t, p in profiles_data.items() if not agent_scrub.birth_date(p)]:
            prof_done = False
            prof_status = (
                f"Add a birth date for {', '.join(no_birth)}. Without it, a printed date of birth "
                "isn't hidden from AI tools."
            )
        else:
            prof_done = True
            garmin_note = f" Garmin owner: {garmin_owners[0]}." if garmin_owners else " No Garmin owner selected (optional)."
            prof_status = f"Display names set for all {len(profiles_data)} profile(s).{garmin_note}"
        prof_href = "#profiles"
    steps.append(SetupStep(
        id="profiles",
        number=1,
        title="Add people & profile settings",
        done=prof_done,
        status_text=prof_status,
        action_href=prof_href,
        action_label="Add the first person" if not profiles_data and not profiles_err else "Edit profile settings",
    ))

    # 2. Privacy list
    if identities_err:
        id_done = False
        id_status = f"Needs attention: {identities_err}."
    elif not all_tokens:
        id_done = False
        id_status = "Add the first person above, then list personal details to scrub from extracted text and AI read tools."
    else:
        missing_names = [
            t for t in all_tokens
            if not any(n.strip() for n in identities_data.get(t, {}).get("names", []))
        ]
        if missing_names:
            id_done = False
            id_status = f"Add at least one name for {', '.join(missing_names)} so personal details can be scrubbed."
        else:
            id_done = True
            id_status = f"Privacy list has names for all {len(all_tokens)} profile(s)."
    steps.append(SetupStep(
        id="identities",
        number=2,
        title="Fill in your privacy list",
        done=id_done,
        status_text=id_status,
        action_href="#identities",
        action_label="Edit privacy list",
    ))

    # 3. AI reader key (Gemini API key)
    has_key, key_err = _has_gemini_key(state)
    no_ai_files = active_count > 0 and ai_doc_count == 0
    if has_key:
        key_done = True
        key_optional = False
        if getattr(state, "mode", "real") == "fixtures":
            key_status = "Saved for this demo session only (your real password vault is untouched)."
        else:
            key_status = "Saved securely in your Windows password vault."
    elif no_ai_files:
        key_done = True
        key_optional = True
        key_status = "Optional — none of your files are PDFs, notes, Word files, web pages, or pictures you chose to read yet, so local mode is ready without a key."
    else:
        key_done = False
        key_optional = False
        key_status = key_err or (
            KEY_NEEDED
        )
    steps.append(SetupStep(
        id="gemini_key",
        number=3,
        title="Add your AI reader key",
        done=key_done,
        optional=key_optional,
        status_text=key_status,
        action_href="#gemini-key",
        action_label="Update key" if has_key else "Add key",
    ))

    # 4. Agent privacy settings confirmed
    agent_done = bool(cfg.agent_settings.settled)
    agent_optional = bool(cfg.agent_settings.not_used and not cfg.agent_settings.confirmed)
    if cfg.agent_settings.confirmed:
        agent_status = f"Confirmed on {day_words(local_day(cfg.agent_settings.confirmed_at))}."
    elif cfg.agent_settings.not_used:
        agent_status = "Skipped — you marked that you don't use Claude or Antigravity on this computer. AI tools can't read your records through Diagnoser."
    else:
        agent_status = "Confirm that AI training and telemetry are turned off before an AI tool reads your records."
    steps.append(SetupStep(
        id="agent_settings",
        number=4,
        title="Confirm AI privacy settings",
        done=agent_done,
        optional=agent_optional,
        status_text=agent_status,
        action_href="/#agent-data",
        action_label="Review on home page" if agent_done else "Confirm on home page",
    ))

    # 5. Scan record folders
    if inv_err:
        inv_done = False
        inv_status = f"Could not read the folder scan yet: {inv_err}."
        inv_label = "Open inventory"
    elif active_count == 0:
        inv_done = False
        inv_status = "No record folders scanned yet. Click Scan record folders to list your files."
        inv_label = "Open inventory"
    elif pending_profiles > 0:
        inv_done = False
        inv_status = f"Found {active_count} file(s), and {pending_profiles} file(s) from a shared folder need a person assigned."
        if inventory.unowned_folders(inv, owners):
            inv_status = f"Found {active_count} file(s), and {pending_profiles} of them need a person: say whose they are, or whose folder it is."
        inv_label = "Assign profiles"
    else:
        inv_done = True
        inv_status = f"Scanned {active_count} file(s) across your record folders."
        if waiting := inventory.undecided_pictures(inv):
            inv_status += f" {waiting} picture(s) wait for you to say which are documents."
        inv_label = "View inventory"
    steps.append(SetupStep(
        id="inventory",
        number=5,
        title="Scan your record folders",
        done=inv_done,
        status_text=inv_status,
        action_href="/inventory",
        action_label=inv_label,
        buttons=[StepButton("Scan record folders", "/setup/run/inventory", "post")],
    ))

    # 6. Map CSV columns
    unmatched_csv, pending_proposals = _unmatched_tabular_counts(cfg, inv, owners)
    if unmatched_csv == 0 and pending_proposals == 0:
        csv_done = True
        csv_optional = tabular_count == 0
        csv_status = (
            "Optional — no spreadsheet files found yet."
            if tabular_count == 0
            else f"All {tabular_count} spreadsheet file(s) have matching column mappings."
        )
    else:
        csv_done = False
        csv_optional = False
        parts = []
        if unmatched_csv:
            parts.append(f"{unmatched_csv} spreadsheet file(s) need column mapping")
        if pending_proposals:
            parts.append(f"{pending_proposals} proposed mapping(s) waiting for confirmation")
        csv_status = "; ".join(parts).capitalize() + "."
    steps.append(SetupStep(
        id="sources",
        number=6,
        title="Map spreadsheet columns",
        done=csv_done,
        optional=csv_optional,
        status_text=csv_status,
        action_href="/sources",
        action_label="Open column mappings",
    ))

    # 7. Extract & review records
    counts = review.progress_counts(root, auto_read=cfg.auto_read_digital_labs)
    staged_count = counts["waiting"]
    verified_count = counts["verified"]
    # Dismissing every extracted record is a finished review too.
    extract_done = staged_count == 0 and (verified_count > 0 or counts["skipped"] > 0)
    if staged_count > 0 and verified_count == 0:
        extract_status = f"{staged_count} record(s) waiting for review. Verify at least one, or dismiss them all, to move on; the rest can wait."
        extract_label = None
    elif staged_count > 0:
        extract_status = (
            f"{verified_count} of {counts['total']} verified — you can stop anytime "
            f"({staged_count} waiting for review)."
        )
        extract_label = None  # the first button already opens Review
    elif verified_count > 0:
        extract_status = f"{verified_count} record(s) verified and none waiting for review."
        extract_label = "Open review"
    elif counts["skipped"] > 0:
        extract_status = f"No records waiting for review: {counts['skipped']} dismissed, none verified."
        extract_label = "Open review"
    else:
        extract_status = "No records extracted and verified yet. Press Read new papers to see what is ready, then check each one on Review."
        extract_label = "Open review"
    if inv_err is None and (asked := waiting_for_owner(root, inv)):
        extract_status += f" {asked} file(s) wait for you on Read new papers: say who wrote them, or check what would be sent."
    papers = new_papers(cfg, inv, owners) if inv_err is None else NewPapers()
    if papers.unread:
        extract_status += f" {papers.unread} new paper(s) found and not read yet."
    steps.append(SetupStep(
        id="extract_review",
        number=7,
        title="Extract and review records",
        done=extract_done,
        can_wait=staged_count > 0 and verified_count > 0,
        status_text=extract_status,
        action_href="/review" if extract_label else None,
        action_label=extract_label,
        buttons=(
            [StepButton("Review records", "/review", "get"),
             StepButton("Read new papers", "/setup/run/extract", "get", secondary=True)]
            if staged_count > 0
            else [StepButton("Read new papers", "/setup/run/extract", "get")]
        ),
    ))

    # 8. Import Garmin / inbox & update database
    rep = layout.check_layout(root)
    inbox_waiting = len(rep.import_candidates)
    cache_ok = _cache_ready(state.ctx.cache_db)
    cache_state = _cache_current(state.ctx.cache_db, root) if cache_ok else "current"
    cache_stale = cache_state != "current"
    import_done = cache_ok and not cache_stale and inbox_waiting == 0
    status_bits = []
    if inbox_waiting:
        status_bits.append(f"{inbox_waiting} file(s) waiting in your inbox folder to be imported")
    else:
        status_bits.append("Inbox folder is clear")
    if cache_state == "behind":
        status_bits.append("local database is behind your files: click Update database")
    elif cache_state == "unchecked":
        status_bits.append("the local database couldn't be checked: click Update database")
    elif cache_ok:
        status_bits.append("local database is ready")
    else:
        status_bits.append("local database has not been built yet")
    import_status = "; ".join(status_bits).capitalize() + "."
    steps.append(SetupStep(
        id="import_rebuild",
        number=8,
        title="Import inbox files and update database",
        done=import_done,
        status_text=import_status,
        buttons=[
            StepButton("Import inbox & Garmin", "/setup/run/import", "post"),
            StepButton("Update database", "/setup/run/rebuild", "post", secondary=True),
        ] if inbox_waiting else [
            StepButton("Update database", "/setup/run/rebuild", "post"),
            StepButton("Import inbox & Garmin", "/setup/run/import", "post", secondary=True),
        ],
    ))

    # 9. Confirm LOINC codes for test names: Trends draw only tests that have one
    map_done, map_optional, map_status = _mappings_step(state, root, cache_ok)
    steps.append(SetupStep(
        id="mappings",
        number=9,
        title="Match test names for the charts",
        done=map_done,
        optional=map_optional,
        status_text=map_status,
        action_href="/mappings",
        action_label="Open mappings",
    ))

    # 10. Confirm current medications & add an issue
    meds_confirmed = False
    issue_count = 0
    for tok in all_tokens:
        try:
            log = medications.load(root, tok)
            if log.confirmed.get(tok):
                meds_confirmed = True
        except (UserError, OSError):
            pass
        try:
            book = issues.load(root, tok)
            issue_count += len(book.issues)
        except (UserError, OSError):
            pass
    has_issue = issue_count > 0
    meds_issues_done = meds_confirmed and has_issue
    if meds_issues_done:
        mi_status = f"Current medications confirmed and {issue_count} health issue(s) recorded."
    elif meds_confirmed:
        mi_status = "Current medications confirmed. Add at least one health issue to track."
    elif has_issue:
        mi_status = f"{issue_count} health issue(s) recorded. Confirm your current medication list."
    else:
        mi_status = "Confirm your current medications and add at least one health issue to track."
    steps.append(SetupStep(
        id="meds_issues",
        number=10,
        title="Confirm medications and add an issue",
        done=meds_issues_done,
        status_text=mi_status,
        action_href="/medications",
        action_label="Open medications",
        secondary_href="/issues",
        secondary_label="Open issues",
        buttons=[StepButton("Look up medication names", "/setup/run/refs", "post", secondary=True)],
    ))

    # A pile of records waiting for review never hides the steps after it; it comes back once they are done.
    todo = [s for s in steps if not s.done]
    # Optional upkeep comes last, after everything that waits for the owner.
    next_step = min(todo, key=lambda s: (s.optional, s.can_wait), default=None)
    if next_step is not None:
        next_step.is_next = True

    done_count = sum(1 for s in steps if s.done)
    return SetupSummary(
        steps=steps,
        done_count=done_count,
        total_count=len(steps),
        next_step=next_step,
        papers=papers,
    )


def _scan_subfolders(base: Path, limit: int = 200) -> list[tuple[str, int, Path]]:
    if not base.is_dir():
        return []
    depth1: list[tuple[str, Path]] = []
    try:
        entries1 = sorted(os.scandir(base), key=lambda d: nfc(d.name).casefold())
    except OSError:
        return []
    for d in entries1:
        name = nfc(d.name)
        p = Path(d.path)
        if layout.is_junk(name) or d.is_symlink() or d.is_junction() or p.is_symlink() or p.is_junction():
            continue
        if d.is_dir(follow_symlinks=False):
            depth1.append((name, p))
            if len(depth1) >= limit:
                break
    collected: list[tuple[str, int, Path]] = [(rel, 1, p) for rel, p in depth1]
    remaining = limit - len(collected)
    if remaining > 0:
        for rel1, p1 in depth1:
            if remaining <= 0:
                break
            try:
                entries2 = sorted(os.scandir(p1), key=lambda d: nfc(d.name).casefold())
            except OSError:
                continue
            for d in entries2:
                name2 = nfc(d.name)
                p2 = Path(d.path)
                if layout.is_junk(name2) or d.is_symlink() or d.is_junction() or p2.is_symlink() or p2.is_junction():
                    continue
                if d.is_dir(follow_symlinks=False):
                    collected.append((f"{rel1}/{name2}", 2, p2))
                    remaining -= 1
                    if remaining <= 0:
                        break
    collected.sort(key=lambda item: item[0].casefold())
    return collected


def raw_root_subfolders(cfg: MachineConfig) -> list[dict[str, Any]]:
    """List subfolders (depth <= 2, max 200 per root) across configured raw roots."""
    out: list[dict[str, Any]] = []
    for token, base in sorted(cfg.raw_roots.items()):
        for rel, depth, subpath in _scan_subfolders(base):
            out.append({
                "root": token,
                "rel": rel,
                "depth": depth,
                "value": f"{token}:{rel}",
                "path": subpath,
                "checked": any(is_within(subpath, ex) for ex in cfg.exclude),
            })
    return out


def custom_excludes_text(cfg: MachineConfig, subfolders: list[dict[str, Any]]) -> str:
    checkbox_canon = {_canon(item["path"]) for item in subfolders}
    custom_paths = [str(p) for p in cfg.exclude if _canon(p) not in checkbox_canon]
    return "\n".join([*custom_paths, *cfg.exclude_patterns])


def save_excludes(ctx: Context, cfg: MachineConfig, folder_values: list[str], custom_text: str) -> MachineConfig:
    """Validate and save GUI folder checkboxes + custom paths/glob patterns to machine.toml."""
    selected_folders: list[Path] = []
    for raw_val in folder_values:
        val = (raw_val or "").strip()
        if ":" not in val:
            raise UserError("Invalid folder selection.")
        token, rel = val.split(":", 1)
        if token not in cfg.raw_roots:
            raise UserError("Unknown record folder token in selection.")
        rel_clean = nfc(rel).replace("\\", "/").strip("/")
        if not rel_clean or any(ord(c) < 32 or ord(c) == 127 for c in rel_clean) or ".." in PurePosixPath(rel_clean).parts:
            raise UserError("Invalid folder path in selection.")
        base = cfg.raw_roots[token]
        target = base / rel_clean
        if not is_within(target, base) or _canon(target) == _canon(base):
            raise UserError("Selected folder must sit inside a configured record folder.")
        selected_folders.append(target)

    dedup_folders: list[Path] = []
    seen_folders: set[str] = set()
    for p in selected_folders:
        c = _canon(p)
        if c not in seen_folders:
            seen_folders.add(c)
            dedup_folders.append(p)
    kept_folders = [
        p for p in dedup_folders
        if not any(_canon(p) != _canon(other) and is_within(p, other) for other in dedup_folders)
    ]

    custom_paths: list[Path] = []
    patterns: list[str] = []
    for line in (custom_text or "").splitlines():
        item = line.strip()
        if not item:
            continue
        if any(ord(c) < 32 or ord(c) == 127 for c in item):
            raise UserError("Custom exclude entries cannot contain control characters.")
        if is_exclude_pattern(item):
            try:
                patterns.append(validate_exclude_pattern(item))
            except ConfigError as exc:
                raise UserError(str(exc)) from None
        else:
            p = Path(item)
            if not p.is_absolute():
                raise UserError("Each custom exclude must be an absolute path or a glob pattern containing '*' or '?'.")
            custom_paths.append(p)

    new_exclude: list[Path] = []
    seen_paths: set[str] = set()
    for p in [*kept_folders, *custom_paths]:
        c = _canon(p)
        if c not in seen_paths:
            seen_paths.add(c)
            new_exclude.append(p)

    new_patterns: list[str] = []
    seen_pats: set[str] = set()
    for pat in patterns:
        if pat not in seen_pats:
            seen_pats.add(pat)
            new_patterns.append(pat)

    cfg.exclude = new_exclude
    cfg.exclude_patterns = new_patterns
    ctx.save(cfg)
    return cfg


def silent_error_summary(root: Path) -> dict[str, int]:
    """Sum forward-only silent-error counters across all profiles (counts only, never values).

    A count from before `skipped_rows` took rows nobody had opened for error-free ones, so it is left out."""
    from diagnoser import events

    totals = {"unchecked_rows": 0, "unchecked_edits": 0, "rows_added": 0, "skipped_rows": 0}
    eroot = root / "events"
    if not eroot.is_dir():
        return totals
    for prof_dir in sorted(eroot.iterdir()):
        if not prof_dir.is_dir() or not _PROFILE_RE.fullmatch(prof_dir.name):
            continue
        for _who, ev in events.read(root, ("document_verified", "document_revised"), prof_dir.name):
            if "skipped_rows" not in ev:
                continue
            for k in totals:
                v = ev.get(k)
                if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                    totals[k] += v
    return totals


def page_model(state: Any, *, active_section: str | None = None) -> dict[str, Any]:
    """Full view model for GET /setup."""
    try:
        cfg, cfg_error = state.ctx.load(), None
    except ConfigError as exc:
        cfg, cfg_error = None, str(exc)

    if cfg is None or cfg.data_root is None:
        return {
            "mode": state.mode,
            "cfg": cfg,
            "cfg_error": cfg_error,
            "checklist": None,
            "profiles": [],
            "identities_forms": [],
            "identity_fields": IDENTITY_FIELD_META,
            "has_gemini_key": False,
            "gemini_key_error": None,
            "gemini_step_optional": False,
            "exclude_subfolders": [],
            "custom_excludes": "",
            "folder_summary": [],
            "backup_status": None,
            "backup_key_set": False,
            "backup_keys": [],
            "backup_unconfirmed": [],
            "backup_folder_warnings": [],
            "disclosure_open": {},
            "section_badges": {},
            "auto_read_digital_labs": False,
            "second_model": None,
            "silent_errors": {"unchecked_rows": 0, "unchecked_edits": 0, "rows_added": 0, "skipped_rows": 0},
            "qualified_models": [],
            "reading_test": None,
            "stopped_labs": [],
            "active_section": active_section,
        }

    root = cfg.data_root
    checklist = build_checklist(state, cfg)
    profiles_data, profiles_err = _load_profiles_raw(root)
    identities_data, identities_err = _load_identities_raw(root)
    all_tokens = sorted({*profiles_data, *identities_data})

    profile_rows = []
    for tok, p in profiles_data.items():
        profile_rows.append({
            "token": tok,
            "display_name": str(p.get("display_name") or ""),
            "birth_date": _birth_date_str(p.get("birth_date")),
            "sex": set_ranges.sex_of(p) or "",
            "sex_other": _sex_other(p),
            "date_order": date_order.setting_of(p) or "",
            "garmin": p.get("garmin") is True,
            "genome_sample": str(p.get("genome_sample") or ""),
        })

    identities_forms = []
    for tok in all_tokens:
        entry = identities_data.get(tok, {})
        display = str(profiles_data.get(tok, {}).get("display_name") or tok)
        entries = {
            f: "\n".join(entry.get(f, []))
            for f in scrub.FIELDS
        }
        identities_forms.append({
            "token": tok,
            "display_name": display,
            "entries": entries,
            "list_hash": identities_hash(entry),
        })

    has_key, key_err = _has_gemini_key(state)
    subfolders = raw_root_subfolders(cfg)
    custom_excludes = custom_excludes_text(cfg, subfolders)
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
        folder_rows = inventory.folder_summary(inv, owners)
    except UserError:
        folder_rows = []

    backup_status = backup.last_status(state.ctx)
    backup_unconfirmed = [backup.fingerprint(k) for k in backup.unconfirmed_recipients(cfg)]
    steps_by_id = {s.id: s for s in checklist.steps}
    next_id = checklist.next_step.id if checklist.next_step is not None else None
    gemini_step_optional = bool(steps_by_id.get("gemini_key") and steps_by_id["gemini_key"].optional)

    show_next = active_section is None
    disclosure_open = {
        "identities": bool(identities_err or active_section == "identities" or (show_next and next_id == "identities")),
        "profiles": bool(profiles_err or active_section == "profiles" or (show_next and next_id == "profiles")),
        "gemini_key": bool(key_err or active_section == "gemini_key" or (show_next and next_id == "gemini_key")),
        "excludes": bool(active_section == "excludes"),
        "backup": bool(active_section == "backup"),
        "auto_read": bool(active_section == "auto_read"),
    }

    def _badge(level: str, label: str) -> dict[str, str]:
        return {"level": level, "label": label}

    id_step = steps_by_id.get("identities")
    prof_step = steps_by_id.get("profiles")
    excl_count = len(cfg.exclude) + len(cfg.exclude_patterns)
    section_badges = {
        "identities": (
            _badge("warn", "Needs attention") if identities_err
            else _badge("ok", "Done") if (id_step and id_step.done)
            else _badge("warn", "Next step") if next_id == "identities"
            else _badge("calm", "To do")
        ),
        "profiles": (
            _badge("warn", "Needs attention") if profiles_err
            else _badge("ok", "Done") if (prof_step and prof_step.done)
            else _badge("warn", "Next step") if next_id == "profiles"
            else _badge("calm", "To check")
        ),
        "gemini_key": (
            _badge("ok", "Saved") if has_key
            else _badge("warn", "Vault unavailable") if key_err
            else _badge("calm", "Optional — local mode ready") if gemini_step_optional
            else _badge("warn", "Next step") if next_id == "gemini_key"
            else _badge("calm", "Needed for PDFs and photos")
        ),
        "excludes": (
            _badge("ok", f"{excl_count} exclusion(s) active") if excl_count
            else _badge("calm", "Optional")
        ),
        "backup": (
            _badge("warn", "Confirm a key") if backup_unconfirmed
            else _badge("warn", "Not everything was imported") if backup_status and backup_status["not_imported"]
            else _badge("ok", f"Last backed up {day_words(backup_status['last_backup_date'])}") if backup_status
            else _badge("calm", "Ready (optional)") if backup.effective_recipients(cfg)
            else _badge("calm", "Optional — key not set yet")
        ),
    }

    return {
        "mode": state.mode,
        "cfg": cfg,
        "cfg_error": cfg_error,
        "checklist": checklist,
        "profiles": profile_rows,
        "profiles_error": profiles_err,
        "sexes": set_ranges.SEXES,
        "folder_labels": folder_labels(state.ctx, cfg),
        "identities_forms": identities_forms,
        "identities_error": identities_err,
        "identity_fields": IDENTITY_FIELD_META,
        "has_gemini_key": has_key,
        "gemini_key_error": key_err,
        "gemini_step_optional": gemini_step_optional,
        "exclude_subfolders": subfolders,
        "custom_excludes": custom_excludes,
        "folder_summary": folder_rows,
        "backup_status": backup_status,
        "backup_key_set": bool(backup.effective_recipients(cfg)),
        "backup_keys": [backup.fingerprint(k) for k in backup.effective_recipients(cfg)],
        "backup_unconfirmed": backup_unconfirmed,
        "backup_folder_warnings": backup.dest_warnings(cfg, cfg.backup_destination) if cfg.backup_destination else [],
        "disclosure_open": disclosure_open,
        "section_badges": section_badges,
        "auto_read_digital_labs": bool(cfg.auto_read_digital_labs),
        "silent_errors": silent_error_summary(root),
        "qualified_models": _load_qualified_models(root),
        "second_model": second_model_view(cfg),
        "reading_test": reading_test_model(root, transcribe.second_model(cfg)),
        "stopped_labs": review.stopped_labs(root),
        "active_section": active_section,
    }


def _load_qualified_models(root: Path) -> list[dict]:
    """The readers that passed the test set by themselves, as the app reads today: another prompt or set of checks needs a
    new pass. A pair's pass isn't one of them: nothing is read automatically without the first reader's own."""
    from diagnoser import trust
    from diagnoser.contract import PROMPT_VERSION

    return [e for e in trust.load_qualifications(root) if e.get("passed") is True and e.get("prompt_version") == PROMPT_VERSION
            and e.get("checks_version") == trust.CHECKS_VERSION and not e.get("second_model")]


def parse_second_model(raw: str) -> str:
    """The second reading model as typed on Setup, or "" for none."""
    name = str(raw or "").strip().lower()
    if not name:
        return ""
    if not SECOND_MODEL_RE.fullmatch(name):
        raise UserError("Not saved: the second model has to be another Gemini model, by the exact name Google lists it under. The name starts with gemini-.")
    if same_model(name, transcribe.DEFAULT_MODEL):
        raise UserError("Not saved: that is the model Diagnoser already reads with, or could be under another name. A second opinion needs a different model.")
    return name


def second_model_view(cfg: MachineConfig) -> dict[str, Any]:
    """The second model as Setup shows it: its name, whether it is the first one, and whether a run would use it."""
    return {"name": cfg.second_model, "same": bool(cfg.second_model) and not transcribe.second_model(cfg),
            "in_use": bool(cfg.data_root and extract.pair_ready(cfg, transcribe.DEFAULT_MODEL))}


def reading_test_model(root: Path, second: str = "") -> dict[str, Any]:
    """The reading test as Setup shows it: what a run sends and costs, and the last verdict on the model the app reads with,
    alone and together with the `second` model when there is one."""
    from diagnoser import reading_testset, trust
    from diagnoser.contract import PROMPT_VERSION

    done = trust.load_qualifications(root)

    def verdict(second_model: str | None) -> dict[str, Any]:
        mine = (transcribe.READER, transcribe.DEFAULT_MODEL, PROMPT_VERSION, trust.CHECKS_VERSION, second_model)
        last = next((e for e in done if tuple(
            e.get(k) or None for k in ("reader", "model", "prompt_version", "checks_version", "second_model")) == mine), None)
        return {"last": last, "test_changed": last is not None and last.get("test_set") != reading_testset.TEST_SET}

    pages_sent = reading_testset.PAGES * (2 if second else 1)
    return {
        "model": transcribe.DEFAULT_MODEL, "reports": len(reading_testset.CASES), "pages": pages_sent,
        "cost": extract.estimate(pages_sent), **verdict(None),
        "second": {"model": second, "each": reading_testset.PAGES, **verdict(second)} if second else None,
    }


_TEST_STOPPED = {
    transcribe.KEY_REJECTED: "Gemini rejected the key",
    transcribe.QUOTA_REACHED: "the Gemini quota is used up",
    transcribe.UNAVAILABLE: "Gemini is unavailable right now",
    "timeout": "Gemini didn't answer in time",
    "network": "Gemini couldn't be reached",
}


def run_reading_test_action(state: Any, cfg: MachineConfig, transcriber, *, second=None, on_progress=None, cancel=None) -> str:
    """Send the invented lab reports to the reading model, and to the `second` one, keep the verdict, and say it in plain
    English. Two models give two verdicts: the first one's own, which auto-read needs in any case, and the pair's.

    Only the owner starts it, on Setup: it costs money. A run that stops early keeps nothing, so the verdict before it stands."""
    from diagnoser import reading_testset, trust

    kept = "Nothing was saved, so the result from before still counts. Reports already sent were still paid for."
    for reader in (transcriber, second):
        if cancel is not None and hasattr(reader, "cancel"):
            reader.cancel = cancel  # Gemini checks it between attempts too
    pair = {"second_transcriber": second, "second_model": second.model} if second is not None else {}
    try:
        both = reading_testset.qualify_transcriber(transcriber, model=transcriber.model, on_progress=on_progress, cancel=cancel, **pair)
    except transcribe.Cancelled:
        raise TaskCancelled(f"The reading test was stopped. {kept}") from None
    except reading_testset.SameModel as exc:
        raise UserError(f"The reading test stopped: {exc}. Name a different model under Second model, or empty the box. "
                        "Nothing was saved. Reports already sent were still paid for.") from None
    except transcribe.GeminiError as exc:
        why = _TEST_STOPPED.get(exc.kind, "Gemini refused a request")
        whose = f", reading with {exc.model}" if pair and exc.model else ""
        if pair and exc.model == second.model and exc.code in (400, 404):
            whose += ": check that model's name under Second model"
        raise UserError(f"The reading test stopped: {why}{f' (HTTP {exc.code})' if exc.code else ''}{whose}. {kept}") from None
    result = both.first_alone()
    for verdict in (result, both) if pair else (result,):
        trust.record_qualification(
            cfg.data_root, reader=transcribe.READER, model=verdict.model, prompt_version=verdict.prompt_version,
            checks_version=verdict.checks_version, passed=verdict.passed, silent_errors=len(verdict.silent_errors),
            caught_errors=len(verdict.caught_errors), false_alarms=len(verdict.false_alarms),
            mistakes=(*verdict.silent_errors, *verdict.caught_errors, *verdict.false_alarms), test_set=reading_testset.TEST_SET,
            **({"second_reader": transcribe.READER, "second_model": verdict.second_model} if verdict.second_model else {}),
        )
    said = f"{result.model}: {result.reason}"
    if pair:
        said += f" Together with {both.second_model}: {both.reason}"
        if result.passed and not both.passed:
            said += " So the second model isn't used."
    if not cfg.auto_read_digital_labs:
        return said + (" Auto-read is off; you can turn it on under Auto-read on Setup." if result.passed else " Every result still waits in Review.")
    if result.passed:  # reports that waited only for a model that passes are decided on again, with no model asked
        with contextlib.suppress(OSError):
            date_settle.decide_again(cfg.data_root, cfg)
    try:  # the verdict decides which values already read count
        rebuild.run_rebuild(state.ctx, cfg)
    except (UserError, OSError, sqlite3.DatabaseError) as exc:
        if not isinstance(exc, UserError):
            log_exception(state.ctx.logs_dir, exc)
        return said + " The database couldn't be updated with this yet: press Update database on Setup."
    return said + (" Auto-read uses it from now on." if result.passed else " Every result this model reads waits in Review.")


def _clean_lines(raw: str) -> list[str]:
    """Split text into non-empty stripped lines, deduplicated while preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        item = line.strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def identities_hash(entry: dict[str, Any]) -> str:
    """A short hash of one profile's privacy-list fields, as the form renders them."""
    canon = json.dumps({f: list(entry.get(f, [])) for f in scrub.FIELDS}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def keep_typed(forms: list[dict[str, Any]], profile: str, form: dict[str, str]) -> None:
    """Put a refused save's typed fields on that profile's form, where they differ from the saved list."""
    for person in forms:
        if person["token"] == profile:
            person["typed"] = {
                f: form[f]
                for f in scrub.FIELDS
                if f in form and _clean_lines(form[f]) != _clean_lines(person["entries"][f])
            }


class EmptiesFields(UserError):
    """A save that would leave a field with saved entries empty, and wasn't confirmed. `counts`: field to how many."""

    def __init__(self, counts: dict[str, int]):
        super().__init__("Nothing was saved yet: this save would leave a box with saved entries empty.")
        self.counts = counts


def ask_to_empty(forms: list[dict[str, Any]], profile: str, form: dict[str, str], counts: dict[str, int]) -> None:
    """Re-show that profile's form holding what was typed, with the control that confirms emptying those fields.

    The form keeps the hash it was sent with, so confirming is refused if the list has changed since."""
    for person in forms:
        if person["token"] == profile:
            person["entries"] = {f: form.get(f, "") for f in scrub.FIELDS}
            person["list_hash"] = form["list_hash"]
            labels = {key: label for key, label, _ in IDENTITY_FIELD_META}
            person["emptying"] = [(f, labels[f], n) for f, n in counts.items()]


def save_identities(root: Path, profile: str, form: dict[str, str]) -> int:
    """Update one profile's 5 scrub.FIELDS in private/identities.json atomically.

    The form must carry `list_hash` (the hash of this profile's list as the form was rendered). A save with
    no hash, or one that no longer matches the file's list, is refused with nothing written: a name added
    since would be dropped. A save that would empty a field with saved entries raises `EmptiesFields`, with nothing
    written, unless `confirm_empty` (space-separated field names) names that field. Returns how many saved entries
    the save removed."""
    if not _PROFILE_RE.fullmatch(profile or ""):
        raise UserError("Invalid profile token.")

    path = root / "private" / "identities.json"
    if path.exists():
        data = scrub.load_identities(path)
    else:
        data = {"version": 1, "profiles": {}}

    profiles_map = dict(data.get("profiles", {}))
    existing = dict(profiles_map.get(profile, {}))
    if form.get("list_hash") != identities_hash(existing):
        raise UserError(
            "The privacy list changed since you opened this page (for example by \"Mask this everywhere\", "
            "or on your other computer). Nothing was saved. The boxes below show the list as it is now, with "
            "what you typed under them: copy your change across and save again."
        )
    updated: dict[str, Any] = {k: v for k, v in existing.items() if k not in scrub.FIELDS}
    removed, emptied = 0, {}
    confirmed = form.get("confirm_empty", "").split()
    for f in scrub.FIELDS:
        updated[f] = _clean_lines(form.get(f, ""))
        saved = _clean_lines("\n".join(existing.get(f, [])))
        removed += len(set(saved) - set(updated[f]))
        if saved and not updated[f]:
            emptied[f] = len(saved)
    if set(emptied) - set(confirmed):  # asked again about every emptied field, so one confirmation covers them all
        raise EmptiesFields(emptied)

    profiles_map[profile] = updated
    new_data = dict(data)
    new_data["profiles"] = profiles_map

    # Validate shape before writing
    payload = json.dumps(new_data, indent=2, ensure_ascii=False) + "\n"
    parsed = json.loads(payload)
    if not isinstance(parsed.get("profiles"), dict):
        raise UserError("Could not build a valid privacy list.")

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, payload)

    # Re-validate after save
    scrub.load_identities(path)
    return removed


def _order_field(raw: str | None) -> str:
    """How a person's papers usually write dates, as a form gives it: "" for Not set."""
    order = (raw or "").strip()
    if order and order not in date_order.ORDERS:
        raise UserError("Pick month first, day first or Not set for how dates are usually written.")
    return order


def save_profile(root: Path, profile: str, form: dict[str, str], cfg: MachineConfig | None = None, read: list[str] | None = None) -> bool:
    """Update display_name, birth_date, sex, garmin, genome_sample and date_order in private/profiles.toml.

    A form without a `sex` or a `date_order` field leaves the file's as it is. A changed `date_order` also works out
    again the dates of the documents still waiting, never of a verified one;
    with `cfg`, those that waited only for that are read automatically where it is on, and `read` takes them. Returns whether the birth date or the sex changed:
    My set range reads them at the next rebuild."""
    if not _PROFILE_RE.fullmatch(profile or ""):
        raise UserError("Invalid profile token.")

    display_name = (form.get("display_name") or "").strip()
    if not display_name:
        raise UserError("Enter a display name for this profile.")

    birth_raw = normalize_compact_date(form.get("birth_date")) or ""
    if birth_raw:
        if not _DATE_RE.fullmatch(birth_raw):
            raise UserError("Birth date must be in YYYY-MM-DD format (for example, 1980-05-14).")
        try:
            date.fromisoformat(birth_raw)
        except ValueError:
            raise UserError("That birth date isn't a real calendar date.") from None
        if is_ahead(birth_raw):
            raise UserError(f"{not_yet(birth_raw)}. Check the birth date.")

    sex_given = "sex" in form
    sex = _sex_field(form.get("sex"))
    order_given = "date_order" in form
    order = _order_field(form.get("date_order"))

    garmin_checked = str(form.get("garmin") or "").strip().lower() in ("on", "true", "1", "yes")

    sample = (form.get("genome_sample") or "").strip()
    if sample and (not genome._PLAIN.fullmatch(sample) or sample in (".", "..")):
        raise UserError("Genome sample must be a plain folder name (no slashes or dots).")

    path = root / "private" / "profiles.toml"
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("Your profile settings file couldn't be read.") from None

    all_profiles = data.get("profiles") or {}
    if profile not in all_profiles:
        raise UserError(f"Profile {profile} isn't in your profile settings file.")
    entry = all_profiles[profile] if isinstance(all_profiles[profile], dict) else {}
    old_birth, old_sex = _birth_date_str(entry.get("birth_date")), set_ranges.sex_of(entry) or ""

    if garmin_checked:
        other_garmin = [
            tok for tok, entry in sorted(all_profiles.items())
            if tok != profile and isinstance(entry, dict) and entry.get("garmin") is True
        ]
        if other_garmin:
            raise UserError(
                f"Only one profile can own Garmin exports (currently {', '.join(other_garmin)}). "
                "Uncheck Garmin on that profile first."
            )

    lines = text.splitlines(keepends=True)
    header = f"[profiles.{profile}]"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        raise HeaderNotFound(lines, profile)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))

    eol = "\r\n" if lines[start].endswith("\r\n") else "\n"
    body = [ln for ln in lines[start + 1 : end] if not _MANAGED_KEY_RE.match(ln)
            or (not sex_given and _SEX_KEY_RE.match(ln)) or (not order_given and _ORDER_KEY_RE.match(ln))]

    insert_lines = [f"display_name = {json.dumps(display_name, ensure_ascii=False)}{eol}"]
    if birth_raw:
        insert_lines.append(f"birth_date = {birth_raw}{eol}")
    if sex_given and sex:
        insert_lines.append(f"sex = {json.dumps(sex)}{eol}")
    if order_given and order:
        insert_lines.append(f"{date_order.SETTING_KEY} = {json.dumps(order)}{eol}")
    if garmin_checked:
        insert_lines.append(f"garmin = true{eol}")
    if sample:
        insert_lines.append(f"genome_sample = {json.dumps(sample, ensure_ascii=False)}{eol}")

    at = len(body)
    while at > 0 and not body[at - 1].strip():
        at -= 1
    if at > 0 and not body[at - 1].endswith(("\n", "\r")):
        body[at - 1] += eol
    body[at:at] = insert_lines

    new_text = "".join([*lines[: start + 1], *body, *lines[end:]])
    try:
        tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        raise UserError("Updated profile settings were not valid; nothing was saved.") from None

    atomic_write_text(path, new_text)
    if order_given and (order or None) != date_order.setting_of(entry):
        try:
            done = date_settle.rework(root, profile, cfg)
            if read is not None:
                read += done
        except OSError:
            pass  # the setting is saved; a document that couldn't be written keeps the order its page gives
    return birth_raw != old_birth or (sex_given and sex != old_sex)


_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class ProfileAddedError(UserError):
    """The profile was written but its privacy list entry was not."""

    def __init__(self, token: str) -> None:
        super().__init__(
            "The new person was added, but their privacy list couldn't be started. "
            "Fill it in under Privacy list; don't add them again."
        )
        self.token = token


def next_profile_token(existing: set[str]) -> str:
    """The first unused token in pa, pb, ... pz, then p1, p2, ..."""
    for c in "abcdefghijklmnopqrstuvwxyz":
        if f"p{c}" not in existing:
            return f"p{c}"
    n = 1
    while f"p{n}" in existing:
        n += 1
    return f"p{n}"


class HeaderNotFound(UserError):
    """A person's section in profiles.toml doesn't start with a line that reads exactly `[profiles.<token>]`: the file was
    edited by hand, and Diagnoser writes into a section only by that line. The message names the line to correct."""

    def __init__(self, lines: list[str], token: str) -> None:
        header = f"[profiles.{token}]"
        loose = re.compile(rf"^\s*\[\s*[\"']?profiles[\"']?\s*\.\s*[\"']?{re.escape(token)}[\"']?\s*\]")
        found = next((ln.strip() for ln in lines if loose.match(ln)), None)
        where = "Your profile settings file (private\\profiles.toml in the data folder)"
        if found:
            said = (f"{where} has the line {found} where it should read exactly {header}, with nothing else on the line. "
                    "Correct that line there, then try again. Nothing was saved.")
        else:
            said = (f"{where} has no line that reads exactly {header}, so Diagnoser can't tell where this person's settings start. "
                    f"If the line is spelled otherwise there, correct it to {header}, then try again. Nothing was saved.")
        super().__init__(said)
        self.token = token


def header_problem(root: Path, token: str) -> str | None:
    """What `HeaderNotFound` says of this person's section in profiles.toml now, or None when its line is as it should be."""
    try:
        lines = (root / "private" / "profiles.toml").read_bytes().decode("utf-8").splitlines(keepends=True)
    except (OSError, UnicodeDecodeError):
        return None
    if any(ln.strip() == f"[profiles.{token}]" for ln in lines):
        return None
    return str(HeaderNotFound(lines, token))


def _set_list(lines: list[str], owner: str, key: str, values: list[str], eol: str) -> None:
    """Write `key = [...]` into one person's section of profiles.toml, over the line or lines that hold it now."""
    header = f"[profiles.{owner}]"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        raise HeaderNotFound(lines, owner)
    is_key = re.compile(rf"^\s*{re.escape(key)}\s*=")
    at = next((i for i in range(start + 1, len(lines)) if is_key.match(lines[i]) or lines[i].lstrip().startswith("[")), None)
    new_line = f"{key} = {json.dumps(values)}{eol}"
    if at is None or not is_key.match(lines[at]):
        if not lines[start].endswith(("\n", "\r")):
            lines[start] += eol
        lines.insert(start + 1, new_line)
        return
    for end in range(at + 1, len(lines) + 1):  # a list written over several lines is replaced whole
        try:
            tomllib.loads("".join(lines[at:end]))
        except tomllib.TOMLDecodeError:
            continue
        lines[at:end] = [new_line]
        return
    raise UserError("Your profile settings file couldn't be read.")


def give_folder(root: Path, cfg: MachineConfig, folder: str, people: list[str]) -> None:
    """Say whose papers are in a papers folder that is nobody's yet: the same `raw_roots` list "Add person" writes.
    With more than one person it is a shared folder, and each file is asked about on Inventory."""
    path = root / "private" / "profiles.toml"
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    if folder not in cfg.raw_roots and folder not in {e.root for e in inv.entries.values()}:
        raise UserError("Pick a papers folder from the list.")
    if inventory.root_owners(root).get(folder):
        raise UserError("Somebody already said whose papers are in that folder.")
    try:
        text = path.read_bytes().decode("utf-8") if path.exists() else ""
        profiles = tomllib.loads(text).get("profiles") or {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("Your profile settings file couldn't be read.") from None
    people = sorted(set(people))
    if not people or any(p not in profiles for p in people):
        raise UserError("Tick whose papers are in that folder.")
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    want = {}
    for p in people:
        now = profiles[p].get("raw_roots", [])
        want[p] = [*(r for r in (now if isinstance(now, list) else []) if isinstance(r, str)), folder]
        _set_list(lines, p, "raw_roots", want[p], "\n")
    added = {p: {"raw_roots": want[p]} for p in people}
    # One person was ticked and nobody else: that is the word that only their papers go in there. Somebody who is the only
    # person here was never asked, so whoever is added later has the question put (`inventory.Owners.nobody_said`).
    if len(people) == 1 and len(profiles) > 1:
        now = profiles[people[0]].get(inventory.ONE_PERSONS, [])
        own = [*(r for r in (now if isinstance(now, list) else []) if isinstance(r, str)), folder]
        _set_list(lines, people[0], inventory.ONE_PERSONS, own, "\n")
        added[people[0]][inventory.ONE_PERSONS] = own
    new_text = "".join(lines)
    try:
        after = tomllib.loads(new_text)["profiles"]
    except (tomllib.TOMLDecodeError, KeyError):
        after = None
    if after != {p: (v | added.get(p, {})) for p, v in profiles.items()}:
        raise UserError("The new profile settings were not valid; nothing was saved.")
    atomic_write_text(path, new_text)


def one_persons_folder(root: Path, folder: str) -> str:
    """Say that a papers folder holds nobody's papers but those of the one person who listed it, so that its papers aren't
    asked about one by one (`inventory.Owners.nobody_said`). Returns whose it is."""
    path = root / "private" / "profiles.toml"
    owner = inventory.root_owners(root).nobody_said.get(folder)
    if owner is None:
        raise UserError("Whose papers are in that folder is already settled.")
    try:
        text = path.read_bytes().decode("utf-8")
        profiles = tomllib.loads(text)["profiles"]
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, KeyError):
        raise UserError("Your profile settings file couldn't be read.") from None
    now = profiles[owner].get(inventory.ONE_PERSONS, [])
    want = [*(r for r in (now if isinstance(now, list) else []) if isinstance(r, str)), folder]
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    _set_list(lines, owner, inventory.ONE_PERSONS, want, "\n")
    new_text = "".join(lines)
    try:
        after = tomllib.loads(new_text)["profiles"]
    except (tomllib.TOMLDecodeError, KeyError):
        after = None
    if after != {p: (v | {inventory.ONE_PERSONS: want} if p == owner else v) for p, v in profiles.items()}:
        raise UserError("The new profile settings were not valid; nothing was saved.")
    atomic_write_text(path, new_text)
    return owner


def add_profile(root: Path, cfg: MachineConfig, form: Any) -> str:
    """Append a new person to private/profiles.toml and return its token.

    `form` maps field names to a string, or to a list of strings for the
    repeated checkboxes `raw_roots` and `logged_by`. The new person logs for
    themself; each profile ticked under `logged_by` may also log for them on
    the phone Form. The privacy list gets an empty entry for the new token.
    """
    def one(key: str) -> str:
        v = form.get(key, "")
        return (v[0] if v else "") if isinstance(v, list) else str(v or "")

    def many(key: str) -> list[str]:
        v = form.get(key, [])
        return [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])

    display_name = one("display_name").strip()
    if not display_name:
        raise UserError("Enter a display name for the new person.")

    birth_raw = normalize_compact_date(one("birth_date")) or ""
    if birth_raw:
        if not _DATE_RE.fullmatch(birth_raw):
            raise UserError("Birth date must be in YYYY-MM-DD format (for example, 1980-05-14).")
        try:
            date.fromisoformat(birth_raw)
        except ValueError:
            raise UserError("That birth date isn't a real calendar date.") from None
        if is_ahead(birth_raw):
            raise UserError(f"{not_yet(birth_raw)}. Check the birth date.")

    sex = _sex_field(one("sex"))
    order = _order_field(one("date_order"))

    emails = _clean_lines(one("emails"))
    bad = [e for e in emails if not _EMAIL_RE.fullmatch(e)]
    if bad:
        raise UserError("Each phone Form email must be a full email address with an @ and a domain, one per line.")

    roots = sorted(set(many("raw_roots")))
    unknown_roots = [r for r in roots if r not in cfg.raw_roots]
    if unknown_roots:
        raise UserError("Pick records folders from the list; one of them isn't set up on this machine.")

    path = root / "private" / "profiles.toml"
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        data = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("Your profile settings file couldn't be read.") from None
    all_profiles = data.get("profiles") or {}
    if not isinstance(all_profiles, dict):
        raise UserError("Your profile settings file couldn't be read.")

    taken = {
        str(e).strip().lower()
        for entry in all_profiles.values() if isinstance(entry, dict)
        for e in (entry.get("emails") or []) if isinstance(e, str)
    }
    if any(e.lower() in taken for e in emails):
        raise UserError(
            "One of those emails already belongs to someone else's profile. Each person needs their own "
            "phone Form email; tick them under who may log instead."
        )

    logged_by = sorted(set(many("logged_by")))
    if any(t not in all_profiles for t in logged_by):
        raise UserError("Pick who may log for this person from the list of existing people.")

    token = next_profile_token(set(all_profiles))
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)

    # Let each ticked profile log for the new one: rewrite its can_log_for line.
    for owner in logged_by:
        current = all_profiles[owner].get("can_log_for", [owner]) if isinstance(all_profiles[owner], dict) else [owner]
        allowed = [t for t in current if isinstance(t, str)] if isinstance(current, list) else [owner]
        if token not in allowed:
            allowed.append(token)
        _set_list(lines, owner, "can_log_for", allowed, eol)

    section = [
        f"[profiles.{token}]",
        f"display_name = {json.dumps(display_name, ensure_ascii=False)}",
    ]
    if birth_raw:
        section.append(f"birth_date = {birth_raw}")
    if sex:
        section.append(f"sex = {json.dumps(sex)}")
    if order:
        section.append(f"{date_order.SETTING_KEY} = {json.dumps(order)}")
    section += [
        f"raw_roots = {json.dumps(roots)}",
        f"emails = {json.dumps(emails, ensure_ascii=False)}",
        f"can_log_for = {json.dumps([token])}",
    ]
    head = "".join(lines)
    if head and not head.endswith(("\n", "\r")):
        head += eol
    if head.strip():
        head += eol
    new_text = head + eol.join(section) + eol
    try:
        parsed = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        raise UserError("The new profile settings were not valid; nothing was saved.") from None
    if token not in (parsed.get("profiles") or {}):
        raise UserError("The new profile settings were not valid; nothing was saved.")

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, new_text)

    try:
        ids = root / "private" / "identities.json"
        known = scrub.load_identities(ids).get("profiles", {}) if ids.exists() else {}
        if token not in known:
            save_identities(root, token, {"list_hash": identities_hash({})})
    except (OSError, UserError) as exc:
        # The person is saved; only their empty privacy list entry is missing, and
        # the privacy list form lists them anyway. Retrying would add them twice.
        raise ProfileAddedError(token) from exc
    return token


def save_gemini_key(state: Any, raw_key: str) -> str:
    """Validate and save the Gemini API key. Never touches real keyring in fixtures mode."""
    clean = keystore._validate_gemini_key(raw_key)
    if getattr(state, "mode", "real") == "fixtures":
        state.demo_gemini_key_set = True
        return "gemini_key_demo"
    keystore.store_gemini_key(clean)
    return "gemini_key_saved"


def redact_message(
    ctx: Context,
    cfg: MachineConfig | None,
    text: str,
    *,
    extra_labels: dict[str, str] | None = None,
) -> str:
    """Any message shown in HTML: file paths, API keys and listed personal identifiers redacted, and in the page's own words."""
    return page_words(_redacted(ctx, cfg, text, extra_labels=extra_labels))


def _redacted(ctx: Context, cfg: MachineConfig | None, text: str, *, extra_labels: dict[str, str] | None = None) -> str:
    labels = ctx.path_labels(cfg)
    if extra_labels:
        labels = {**labels, **extra_labels}
    out = redact(str(text or ""), labels)
    out = _API_KEY_RE.sub("[redacted-key]", out)
    if cfg is not None and cfg.data_root is not None:
        id_path = cfg.data_root / "private" / "identities.json"
        if id_path.exists():
            try:
                scrubber = scrub.Scrubber.from_identities(id_path)
                out = scrubber(out)
            except (UserError, OSError):
                pass
    return out


_SECTION_ANCHORS: tuple[tuple[str, str], ...] = (
    ("#identities", "identities"),
    ("#profiles", "profiles"),
    ("#gemini-key", "gemini_key"),
    ("#excludes", "excludes"),
    ("#backup", "backup"),
)


def section_from_fixes(fixes: list[FixAction]) -> str | None:
    """Infer a Setup disclosure section to expand from a list of FixAction links."""
    for fix in fixes:
        for anchor, section in _SECTION_ANCHORS:
            if fix.href.endswith(anchor):
                return section
    return None


def suggest_fixes(
    text: str,
    *,
    action: str = "",
    status_code: int = 422,
    is_fixtures: bool = False,
) -> list[FixAction]:
    """Map a redacted error or partial-run message to direct, plain-English FixAction links."""
    low = (text or "").lower()

    if status_code == 500 or "newest error file" in low:
        return [FixAction("Back to Setup", "/setup")]
    if status_code == 409 or "already running" in low:
        return [FixAction("Refresh Setup", "/setup")]
    if "bitlocker" in low:
        return [
            FixAction("Check disk encryption", "/#encryption"),
            FixAction("Back to Setup", "/setup"),
        ]
    if "demo mode" in low:
        if action == "extract" or "extract" in low:
            return [
                FixAction("Extract local notes or spreadsheets", "/setup/run/extract"),
                FixAction("Back to Setup", "/setup"),
            ]
        return [FixAction("Back to Setup", "/setup")]
    if "no gemini api key" in low or "gemini api key is needed" in low or "ai reader (gemini) key" in low or ("api key" in low and "need" in low):
        if is_fixtures:
            return [
                FixAction("Extract local notes or spreadsheets", "/setup/run/extract"),
                FixAction("Back to Setup", "/setup"),
            ]
        add_key = FixAction("Add AI reader key", "/setup#gemini-key")
        return [add_key] if action == "reading-test" else [add_key, FixAction("Extract local notes or spreadsheets", "/setup/run/extract")]
    if ("telemetry" in low and "model-training" in low) or ("agent" in low and ("privacy settings" in low or "confirmed" in low)):
        return [FixAction("Confirm AI privacy settings", "/#agent-data")]
    if "no record folders" in low or "no [raw_roots]" in low:
        return [FixAction("Check machine status", "/#layout")]
    if "no backup key" in low or "backup --new-key" in low or "backup encryption key" in low:
        return [FixAction("Make a backup key", "/setup/backup/key"), FixAction("Back to Backup settings", "/setup#backup")]
    if action == "backup" or "backup folder" in low or "external disk" in low:
        return [FixAction("Check Backup folder", "/setup#backup")]
    if "source mapping" in low or "column mapping" in low or "unmapped" in low or "source map" in low:
        return [FixAction("Open column mappings", "/sources")]
    if "assign" in low and ("profile" in low or "person" in low or "inventory" in low) or "needs a profile" in low or "no profile yet" in low:
        return [FixAction("Assign profiles on Inventory", "/inventory#assign")]
    if "phone queue" in low or "phone check-in" in low:
        return [FixAction("Open Phone queue", "/phone")]
    if "identities.json" in low or "privacy list" in low:
        return [FixAction("Open Privacy list", "/setup#identities")]
    if "profiles.toml" in low or "profile settings" in low or "genome sample" in low or "birth date" in low or "garmin" in low:
        return [FixAction("Open About each person", "/setup#profiles")]
    if "doesn't look like an api key" in low or "password vault" in low or action == "gemini_key":
        return [FixAction("Check AI reader key", "/setup#gemini-key")]
    if "exclude" in low or "glob pattern" in low or action == "excludes":
        return [FixAction("Check Skip folders & patterns", "/setup#excludes")]
    if "new papers page" in low:
        return [FixAction("Say who wrote each file", "/setup/run/extract#authors")]
    if "batch limit" in low or action == "extract":
        return [FixAction("Back to New papers", "/setup/run/extract")]
    return []


def suggest_notice_fixes(text: str) -> list[FixAction]:
    """Suggest direct next-step links only when a notice mentions partial/actionable issues."""
    low = (text or "").lower()
    fixes: list[FixAction] = []
    seen: set[str] = set()

    def _add(fix: FixAction) -> None:
        if fix.href not in seen:
            seen.add(fix.href)
            fixes.append(fix)

    if "inventory" in low and ("assign" in low or "need a person" in low or "fhir" in low):
        _add(FixAction("Assign profiles on Inventory", "/inventory#assign"))
    if "source map" in low or "column mapping" in low:
        _add(FixAction("Open column mappings", "/sources"))
    if "add an ai reader key" in low or (("ai reader key" in low or "gemini" in low) and "saved" not in low):
        _add(FixAction("Add AI reader key", "/setup#gemini-key"))
    if "phone queue" in low:
        _add(FixAction("Open Phone queue", "/phone"))
    if "profile settings" in low or "about each person" in low:
        _add(FixAction("Check About each person", "/setup#profiles"))
    if "scan record folders" in low:
        _add(FixAction("Scan record folders", "/setup#checklist"))
    if "ready for your review" in low:
        _add(FixAction("Open Review", "/review"))
    return fixes


def explain_error(
    ctx: Context,
    cfg: MachineConfig | None,
    text: str,
    *,
    extra_labels: dict[str, str] | None = None,
    action: str = "",
    status_code: int = 422,
    is_fixtures: bool = False,
) -> tuple[str, list[FixAction]]:
    """Redact an error and translate recoverable gate/setup errors into plain English + FixActions."""
    redacted = _redacted(ctx, cfg, text, extra_labels=extra_labels)
    low = redacted.lower()

    plain = redacted
    if status_code == 409 or "already running" in low:
        plain = "Another setup task is already running. Wait a moment and try again."
    elif "bitlocker" in low:
        plain = redacted
    elif "no gemini api key" in low or "gemini api key is needed" in low or ("api key" in low and "need" in low):
        plain = (
            "No AI reader (Gemini) key is saved yet. Add your key under AI reader key on Setup, "
            "or extract mapped spreadsheets and local scrubbed notes without a key."
        )
    elif ("telemetry" in low and "model-training" in low) or ("agent" in low and ("privacy settings" in low or "confirmed" in low)):
        plain = (
            "AI privacy settings are not confirmed on this computer yet. "
            "Confirm that AI training and telemetry are turned off on the Home page first."
        )
    elif "no record folders" in low or "no [raw_roots]" in low:
        plain = (
            "No record folders are set up on this computer yet. Look under Data folder on the Home page, "
            "or ask the person who set this up."
        )
    elif "no backup key" in low or "backup --new-key" in low:
        plain = (
            "No backup key is set up yet. Make one on Setup under Encrypted backup, and keep it somewhere safe."
        )
    elif "identities.json" in low and "restore it" in low:
        plain = (
            "Your privacy list file is missing or unreadable, so records cannot be scrubbed yet. "
            "Open the Privacy list section on Setup to save entries, or restore private/identities.json."
        )
    elif "no matching source mapping" in low:
        plain = "That spreadsheet doesn't have a confirmed column mapping yet. Open Source map to confirm its columns."
    elif "no profile yet" in low:
        plain = "Some files from a shared folder need a person assigned first. Open Inventory to assign each file."

    fixes = suggest_fixes(plain, action=action, status_code=status_code, is_fixtures=is_fixtures)
    return page_words(plain), fixes


def _write_action_log(logs_dir: Path, prefix: str, text: str) -> None:
    try:
        from datetime import datetime, timezone

        logs_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        (logs_dir / f"{prefix}-{stamp}.log").write_text(text.rstrip() + "\n", encoding="utf-8")
    except OSError:
        pass


SEND_AGAIN = "again"  # the batch of papers whose reply couldn't be used, sent only by its own button on New papers
UNUSABLE = "the AI reader answered, but its answer couldn't be used"
VALID_EXTRACT_TYPES = frozenset({"all", "pdf", "text", "csv", SEND_AGAIN})
EXTRACT_BATCH_CHOICES = (3, 5, 10)  # the confirm screen's batch sizes (setup_extract.html)


def parse_batch_limit(raw: str | int | None) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, int):
        if isinstance(raw, bool) or raw <= 0:
            raise UserError("Batch limit must be a positive whole number.")
        return raw
    cleaned = str(raw).strip()
    if not cleaned:
        return None
    try:
        val = int(cleaned)
    except ValueError:
        raise UserError("Batch limit must be a positive whole number.") from None
    if val <= 0:
        raise UserError("Batch limit must be a positive whole number.")
    return val


def select_extract_candidates(
    cfg: MachineConfig,
    *,
    file_type: str = "all",
    batch_limit: int | None = None,
    text_as_note: bool = False,
    model: str = transcribe.DEFAULT_MODEL,
) -> tuple[list[str] | None, ExtractPreview]:
    """Select filtered/limited ready document IDs and compute the matching ExtractPreview.

    A document whose paid Gemini reply was refused (under the default model) is skipped while it would go to Gemini;
    a text file staged as a local note never does. `SEND_AGAIN` picks exactly those, under every other rule here. One without an
    author, or a personal one the owner hasn't cleared, waits (sending.py)."""
    if file_type not in VALID_EXTRACT_TYPES:
        raise UserError("Unknown extract file type filter.")
    if batch_limit is not None and (isinstance(batch_limit, bool) or not isinstance(batch_limit, int) or batch_limit <= 0):
        raise UserError("Batch limit must be a positive whole number.")

    root, again = cfg.data_root, file_type == SEND_AGAIN
    text_as_note = text_as_note and not again
    ceiling = extract.page_ceiling(cfg)
    preview = ExtractPreview(ceiling=ceiling)
    if root is None:
        return ([] if (file_type != "all" or batch_limit is not None) else None), preview
    second_model = preview.second_model = extract.pair_ready(cfg, model)
    second_pages: dict[str, int] = {}  # doc_id -> the pages the second model may get

    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    owners = inventory.root_owners(root)
    try:
        tables = sources.load_all_tables(root)
    except (UserError, OSError):
        tables = []

    by_profile: dict[str, list[sources.SourceTable]] = {}
    for tbl in tables:
        by_profile.setdefault(tbl.profile, []).append(tbl)

    def _skip(reason: str) -> None:
        preview.skipped[reason] = preview.skipped.get(reason, 0) + 1

    personal = textdoc.Masker.from_identities(root / "private" / "identities.json", personal=True) if inv.entries else None
    listed = textdoc.Masker.from_identities(root / "private" / "identities.json").version if inv.entries else ""
    ready: dict[str, ReadyFile] = {}
    ready_items: list[tuple[str, str, int, bool]] = []  # doc_id, file type, pages Gemini would get, kept as a local note
    for doc_id, entry in sorted(inv.entries.items()):
        if any((root / "verified").glob(f"*/{doc_id}.json")) or extract.is_staged(root, doc_id):
            preview.already_done += 1
            continue
        uses_gemini = extract.uses_gemini(entry, text_as_note)
        if again and not (uses_gemini and extract.is_rejected(root, doc_id, entry.sha256, model, entry.approved)):
            continue
        if not entry.missing and not entry.problem and pages.is_web_asset(entry.kind, entry.format):
            preview.web_assets += 1
            continue
        if entry.kind == pages.IMAGE and not entry.is_document and not entry.missing:
            _skip(NO_PICTURE_ANSWER if entry.undecided_picture
                  else "pictures marked as not documents")
            continue
        if entry.missing:
            _skip(NO_LONGER_THERE)
            continue
        if entry.problem or not entry.is_document:
            _skip("couldn't be opened, or not a kind of file Diagnoser reads")
            continue
        if entry.source_kind not in (*extract.EXTRACTABLE, pages.TEXT, pages.TABULAR):
            _skip("blank or unclassified")
            continue
        if uses_gemini and not again and extract.is_rejected(root, doc_id, entry.sha256, model, entry.approved):
            _skip(UNUSABLE)
            continue
        if extract.too_long(entry, ceiling, text_as_note):
            _skip(extract.split_reason(ceiling))
            continue
        if entry.left_out:  # nobody has to say whose it is
            _skip(SENDING_SKIPS[sending.LEFT_OUT])
            continue
        prof = inventory.profile_of(entry, owners)
        if prof is None:
            _skip(NO_PERSON if owners.get(entry.root) else NOBODYS_FOLDER)
            continue
        base = cfg.raw_roots.get(entry.root)
        path = extract.locate(base, entry.path) if base else None
        if path is None:
            _skip("file not found on this machine")
            continue
        why = sending.blocked(entry, path, personal) if uses_gemini else None
        if why is not None:
            _skip(SENDING_SKIPS.get(why, why))
            continue
        sent = extract.pages_sent(entry, text_as_note)
        kind = "note" if entry.kept_as_note else {pages.TEXT: "text", pages.TABULAR: "csv"}.get(entry.source_kind, "pdf")
        ready[doc_id] = ReadyFile(doc_id, PurePosixPath(entry.path).name, prof, kind, sent, entry.file_sha256,
                                  way=sending.way(entry, prof, listed), author=entry.author, assumed=entry.author_assumed,
                                  checked=uses_gemini and entry.author in inventory.PERSONAL)
        if entry.kept_as_note:
            preview.kept_notes += 1
            ready_items.append((doc_id, "text" if entry.source_kind == pages.TEXT else "pdf", 0, True))
        elif entry.source_kind == pages.TEXT:
            preview.ready_text += 1
            ready_items.append((doc_id, "text", sent, False))
        elif entry.source_kind == pages.TABULAR:
            ptables = [t for t in by_profile.get(prof, []) if t.layout == "labs"]
            if sum(1 for t in ptables if sources.matches_file(path, t)) == 1:
                preview.ready_csv += 1
                ready_items.append((doc_id, "csv", 0, False))
            else:
                preview.unmapped_csv += 1
        else:
            preview.ready_pdf += 1
            preview.pdf_pages += sent
            ready_items.append((doc_id, "pdf", sent, False))
            if second_model:
                second_pages[doc_id] = extract.second_pages(entry, text_as_note)
    preview.second_pages = sum(second_pages.values())
    preview.pages = sum(n for _, _, n, _ in ready_items) + preview.second_pages

    preview.files = [ready[doc_id] for doc_id, _, _, _ in ready_items]
    preview.ways = {doc_id: f.way for doc_id, f in ready.items()}

    if file_type == "all" and batch_limit is None:
        return None, preview

    filtered = [item for item in ready_items if file_type in ("all", SEND_AGAIN) or item[1] == file_type]
    if batch_limit is not None:  # smallest first: a test batch of 3 files is never 3 long ones
        filtered = sorted(filtered, key=lambda item: item[2])[:batch_limit]

    second = sum(second_pages.get(doc_id, 0) for doc_id, _, _, _ in filtered)
    batch_preview = ExtractPreview(
        ready_pdf=sum(1 for _, cat, _, kept in filtered if cat == "pdf" and not kept),
        ready_text=sum(1 for _, cat, _, kept in filtered if cat == "text" and not kept),
        ready_csv=sum(1 for _, cat, _, _ in filtered if cat == "csv"),
        kept_notes=sum(1 for _, _, _, kept in filtered if kept),
        unmapped_csv=preview.unmapped_csv,
        already_done=preview.already_done,
        web_assets=preview.web_assets,
        skipped=dict(preview.skipped),
        files=[ready[doc_id] for doc_id, _, _, _ in filtered],
        ways={doc_id: ready[doc_id].way for doc_id, _, _, _ in filtered},
        pdf_pages=sum(n for _, cat, n, _ in filtered if cat == "pdf"),
        pages=sum(n for _, _, n, _ in filtered) + second,
        second_pages=second,
        second_model=second_model,
        ceiling=ceiling,
    )
    return [item[0] for item in filtered], batch_preview


class Doubts(dict):
    """doc_id -> why the paper may be somebody else's. `left`: the papers nobody had time to look at yet."""

    left: tuple[str, ...] = ()


def whose_doubts(cfg: MachineConfig, files: list[ReadyFile], *, seconds: float | None = whose_peek.SECONDS) -> Doubts:
    """doc_id -> why a paper that is ready to read may not be the person's it is down as, in plain words. Looked up on this
    computer, before anything is sent, for the papers with text of their own (whose_peek.py)."""
    if cfg.data_root is None or not files:
        return Doubts()
    known = whose_paper.people(cfg.data_root)
    inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    names = not_mine.household(cfg.data_root)
    found = whose_peek.look(cfg, [inv.entries[f.doc_id] for f in files if f.doc_id in inv.entries], known, seconds=seconds)
    out = Doubts()
    out.left = found.left
    for f in files:
        peek = found.get(f.doc_id)
        if peek is not None and (block := (peek.doubt or {}).get(f.profile)) is not None:
            if not block["like"] and whose_paper.known(cfg.data_root, f.profile, block["key"]):
                continue  # the same name was said to be theirs on an earlier paper
            out[f.doc_id] = whose_paper.words(block, names.get(f.profile, f.profile), names)
    return out


def doubted_ids(cfg: MachineConfig, doc_ids: list[str]) -> list[str]:
    """Those of `doc_ids` that may be somebody else's, for the command line: never a name."""
    if cfg.data_root is None or not doc_ids:
        return []
    inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
    owners = inventory.root_owners(cfg.data_root)
    files = [ReadyFile(doc_id=d, name="", profile=inventory.profile_of(inv.entries[d], owners) or "", kind="", pages=0, file_sha256="")
             for d in doc_ids if d in inv.entries]
    found = whose_doubts(cfg, files, seconds=None)
    return [d for d in doc_ids if d in found]


NO_PERSON = "nobody has said whose they are"
NOBODYS_FOLDER = "in a papers folder that is nobody's yet"
NO_PICTURE_ANSWER = "pictures not decided yet: say on the Inventory page which are documents"
NO_LONGER_THERE = "no longer in the folder"
# Why a file waits, as the New papers page says it (sending.py gives the reasons an `extract` run prints).
SENDING_SKIPS = {
    sending.NO_AUTHOR: "nobody has said who wrote it",
    sending.NOT_APPROVED: "written by you or an AI, and not checked before sending",
    sending.CHANGED: "what would be sent changed since you checked it",
    sending.LEFT_OUT: "left out by you",
    sending.UNREADABLE: "couldn't be opened to show what would be sent",
}
# Files that wait for nothing: gone, or set aside by the owner's own word.
_SETTLED = frozenset({NO_LONGER_THERE, "pictures marked as not documents", SENDING_SKIPS[sending.LEFT_OUT]})
AUTHOR_LABELS = {"provider": "A clinic, lab or pharmacy", "self": "Me", "ai": "An AI chat, or its summary"}


def unread_documents(root: Path, inv: inventory.Inventory, staged: bool = False) -> list[inventory.Entry]:
    """The documents here that need an author and aren't read yet, in folder order. With `staged`, the ones read already
    that wait in Review: `extract <doc_id>` can read one again, and goes by the same word."""
    done = {p.stem for p in (root / "verified").glob("*/*.json")}
    return sorted(
        (e for e in inv.entries.values() if sending.needs_author(e) and not e.missing and not e.problem and e.doc_id not in done
         and extract.is_staged(root, e.doc_id) == staged and not inventory.is_deleted(root, e.doc_id)),
        key=lambda e: (e.root, inventory.folder_of(e.path), e.path),
    )


@dataclass(frozen=True)
class NewPapers:
    """The files of the last scan that aren't read yet, for everybody. A file with copies counts once."""

    now: int = 0  # New papers can read them now, or offers to send one again whose reply couldn't be used
    later: int = 0  # can't be read yet; New papers says why (#waiting)
    asked: int = 0  # of `later`: the owner has to say who wrote them, or look at what would be sent
    unmapped: int = 0  # of `later`: spreadsheets without a column mapping

    @property
    def unread(self) -> int:
        """What New papers can go on with: read them, or ask who wrote them."""
        return self.now + self.asked

    @property
    def words(self) -> str:
        """For Home, through `banner_links.linked`."""
        out = f"New papers, for everybody: {self.now or 'none'} can be read now"
        return out + (f", {self.later} can't be read yet (see why they wait)" if self.later else "")


def new_papers(cfg: MachineConfig, inv: inventory.Inventory, owners: dict[str, list[str]]) -> NewPapers:
    """Counted from the inventory, since Home shows it on every visit: of the files, only spreadsheets are opened, to match
    their columns. So New papers may still find a file gone, or changed since the owner looked at it. It also lists files of
    a kind that is never read, such as a video; those aren't papers, so they aren't counted here."""
    root = cfg.data_root
    assert root is not None
    verified = {p.stem for p in (root / "verified").glob("*/*.json")}
    kept = {p.stem for p in (root / "staging").glob("*/*.json")}
    ceiling = extract.page_ceiling(cfg)
    try:
        tables = [t for t in sources.load_all_tables(root) if t.layout == "labs"]
    except (UserError, OSError):
        tables = []
    now: set[str] = set()
    later: set[str] = set()
    asked: set[str] = set()
    unmapped: set[str] = set()
    for doc_id, e in inv.entries.items():
        if doc_id in verified or e.missing or e.left_out or (doc_id in kept and extract.is_staged(root, doc_id)):
            continue
        sha = e.file_sha256
        if e.undecided_picture:
            later.add(sha)
            continue
        if not e.is_document:
            if e.problem and e.kind != pages.IMAGE and not pages.is_web_asset(e.kind, e.format):
                later.add(sha)
            continue
        whose = inventory.profile_of(e, owners)
        if (e.problem or e.source_kind not in (*extract.EXTRACTABLE, pages.TEXT, pages.TABULAR) or whose is None
                or extract.too_long(e, ceiling)):
            later.add(sha)
        elif e.source_kind == pages.TABULAR:
            base = cfg.raw_roots.get(e.root)
            path = extract.locate(base, e.path) if base else None
            fits = path is not None and sum(1 for t in tables if t.profile == whose and sources.matches_file(path, t)) == 1
            (now if fits else unmapped).add(sha)
        else:
            (asked if sending.undecided(e) in sending.WAITING else now).add(sha)
    asked, unmapped = asked - now, unmapped - now
    return NewPapers(len(now), len((later | asked | unmapped) - now), len(asked), len(unmapped))


def folder_words(ctx: Context, path: Path) -> str:
    """A papers folder as the owner finds it in File Explorer: from their own user folder on, without its name."""
    if ".shortcut-targets-by-id" in path.parts:  # where Drive keeps a folder that someone shared; nobody browses there
        return f"{path.name} (shared with you in Google Drive)"
    if is_within(path, ctx.home) and (rel := os.path.relpath(path, ctx.home)) != ".":
        return rel
    return str(path)


def folder_label(ctx: Context, path: Path) -> str:
    """A papers folder by its name and its place, as "Papers, in Documents": never the code it has in the settings."""
    words = folder_words(ctx, path)
    if not path.name or words.startswith(f"{path.name} ("):  # a whole disk, or a shared folder that says so itself
        return words
    return f"{path.name}, in {'your own user folder' if words == path.name else Path(words).parent}"


def folder_labels(ctx: Context, cfg: MachineConfig) -> dict[str, str]:
    """Each papers folder's label. Two that would read the same, as two shared folders of one name can, are numbered."""
    labels = {token: folder_label(ctx, path) for token, path in sorted(cfg.raw_roots.items())}
    same: dict[str, list[str]] = {}
    for token, label in labels.items():
        same.setdefault(label, []).append(token)
    return {t: f"{label}, folder {same[label].index(t) + 1}" if len(same[label]) > 1 else label for t, label in labels.items()}


def nothing_new(ctx: Context, cfg: MachineConfig, preview: ExtractPreview) -> tuple[str, str]:
    """(level, text) right after a look in the papers folders that found nothing to read: which folder, and what to do."""
    there, gone = _papers_folders(ctx, cfg)
    out = []
    if there:
        out.append(f"No new papers were found. Put the new paper in {_one_of(there)}.")
    if gone:
        out.append(_not_opened(gone))
    out.append("Then press Add new papers again.")
    return "warn" if gone else "info", " ".join(out + _others(cfg, preview))


def nothing_waiting(ctx: Context, cfg: MachineConfig, preview: ExtractPreview) -> tuple[str, str]:
    """(level, text) for New papers when it has nothing to read. The page doesn't look in the folders, so it speaks of the last look."""
    there, gone = _papers_folders(ctx, cfg)
    if not (cfg.data_root / "private" / "inventory.json").is_file():
        out = ["Your papers folders haven't been looked at yet. Press Add new papers to look."]
    else:
        out = [f"Nothing {'else ' if preview.refused else ''}is waiting to be read from the last look in your papers folders. Press Add new papers to look again."]
    if there:
        out.append(f"A new paper goes in {_one_of(there)}.")
    if gone:
        out.append(_not_opened(gone))
    return "warn" if gone else "info", " ".join(out + _others(cfg, preview))


def _papers_folders(ctx: Context, cfg: MachineConfig) -> tuple[list[str], list[str]]:
    """The papers folders that are there, and the ones that aren't."""
    there, gone = [], []
    for path in cfg.raw_roots.values():
        (there if path.is_dir() else gone).append(folder_words(ctx, path))
    return there, gone


def _one_of(folders: list[str]) -> str:
    return f"this folder: {folders[0]}" if len(folders) == 1 else f"one of these folders: {'; '.join(folders)}"


def _not_opened(gone: list[str]) -> str:
    return (f"{'This folder' if len(gone) == 1 else 'These folders'} couldn't be opened: {'; '.join(gone)}. "
            "If that is on another disk or in Google Drive, connect the disk or start Drive.")


def _others(cfg: MachineConfig, preview: ExtractPreview) -> list[str]:
    out = []
    if waiting := len(review.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))):
        out.append(f"{waiting} paper(s) read earlier {'is' if waiting == 1 else 'are'} ready for your review.")
    if held := preview.unmapped_csv + sum(n for why, n in preview.skipped.items() if why not in _SETTLED and why != UNUSABLE):
        out.append(f"{held} other file(s) there can't be read as they are: see why they wait.")
    return out


def waits_on_inventory(preview: ExtractPreview) -> tuple[str, str, str] | None:
    """(text, address, button) when nothing is ready but files wait for an answer that is given on Inventory."""
    if n := preview.skipped.get(NOBODYS_FOLDER, 0):
        return (f"{n} new paper(s) can't be read yet: nobody has said whose papers are in {'its' if n == 1 else 'their'} folder.",
                "/inventory#whose-folder", "Next: say whose folder it is")
    if n := preview.skipped.get(NO_PERSON, 0):
        return (f"{n} new paper(s) can't be read yet: nobody has said whose {'it is' if n == 1 else 'they are'}.",
                "/inventory#assign", "Next: say whose " + ("it is" if n == 1 else "they are"))
    if n := preview.skipped.get(NO_PICTURE_ANSWER, 0):
        return (f"{n} picture(s) can't be read yet: nobody has said whether {'it is a paper' if n == 1 else 'they are papers'} to read.",
                "/inventory#pictures", "Next: look at the picture" + ("" if n == 1 else "s"))
    return None


def waiting_for_owner(root: Path, inv: inventory.Inventory) -> int:
    """The unread documents nobody gave an author, and the personal ones not decided on."""
    return len({e.file_sha256 for e in unread_documents(root, inv) if sending.undecided(e) in sending.WAITING and not e.kept_as_note})


def authors_model(cfg: MachineConfig) -> dict[str, Any]:
    """Who wrote each unread document, for the New papers page: the undecided by folder, the decided, and the personal ones
    with what the owner has said about sending them. `kept` are those that stay on this computer, whoever wrote them; one with no
    author waits for nothing. `staged` are those read already, which wait in Review."""
    root = cfg.data_root
    out: dict[str, Any] = {"folders": [], "decided": [], "personal": [], "staged": [], "kept": [], "folder_defaults": [], "undecided": 0, "to_check": 0, "labels": AUTHOR_LABELS}
    if root is None:
        return out
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    out["folder_defaults"] = [
        {"root": r_tok, "folder": folder, "author": author}
        for (r_tok, folder), author in sorted(inv.folder_authors.items())
    ]
    waiting = unread_documents(root, inv)
    personal = textdoc.Masker.from_identities(root / "private" / "identities.json", personal=True) if waiting else None
    folders: dict[tuple[str, str], dict[str, Any]] = {}

    def _row(e: inventory.Entry) -> dict[str, Any]:
        return {"doc_id": e.doc_id, "name": e.name, "root": e.root, "folder": inventory.folder_of(e.path), "author": e.author or "",
                "assumed": e.author_assumed}

    out["staged"] = [_row(e) | {"personal": e.author in inventory.PERSONAL} for e in unread_documents(root, inv, staged=True)]
    for e in waiting:
        row = _row(e)
        folder = row["folder"]
        if e.kept_as_note:
            out["kept"].append(row)
        if e.author is None and e.kept_as_note:
            continue
        if e.author is None:
            group = folders.setdefault((e.root, folder), {"key": f"f{len(folders)}", "root": e.root, "folder": folder, "files": []})
            group["files"].append(row)
            out["undecided"] += 1
            continue
        out["decided"].append(row)
        if e.author not in inventory.PERSONAL:
            continue
        why = sending.undecided(e)
        if why is None:
            base = cfg.raw_roots.get(e.root)
            path = extract.locate(base, e.path) if base else None
            why = sending.blocked(e, path, personal) if path is not None else None
        state = "kept" if e.kept_as_note else {None: "send", sending.LEFT_OUT: "left", sending.CHANGED: "changed"}.get(why, "check")
        out["personal"].append(row | {"state": state})
        out["to_check"] += state in ("check", "changed")
    out["folders"] = list(folders.values())
    return out


def personal_file(cfg: MachineConfig, doc_id: str) -> tuple[inventory.Entry, Path]:
    """(entry, path) of an unread document the owner or an AI wrote, unchanged since the scan; else a refusal."""
    root = cfg.data_root
    entry = inventory.Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id) if root else None
    if entry is None or not sending.needs_author(entry) or entry.author not in inventory.PERSONAL:
        raise UserError("only a file that you or an AI chat wrote is checked before sending; say who wrote it on the New papers page first")
    base = cfg.raw_roots.get(entry.root)
    path = extract.locate(base, entry.path) if base and not entry.missing else None
    if path is None or entry.problem:
        raise UserError("the file can't be read where it was last seen. Press Scan record folders on Setup, then try again")
    if inventory.sha256_file(path) != entry.file_sha256:
        raise UserError("the file changed since the last scan. Press Scan record folders on Setup, then check it again")
    return entry, path


def personal_masker(root: Path) -> textdoc.Masker:
    return textdoc.Masker.from_identities(root / "private" / "identities.json", personal=True)


def page_picture(path: Path, entry: inventory.Entry, page: int) -> bytes:
    """The picture a scan page is sent as: the very JPEG `extract` makes."""
    with contextlib.closing(sending.each_page(path, entry.page_kinds, entry.picture_format)) as pages_:
        for n, kind, drawn in pages_:
            if n == page and kind != pages.DIGITAL:
                return extract.scan_image(drawn)
    raise UserError("that page isn't sent as a picture")


def new_copy_rows(cfg: MachineConfig) -> dict[str, list[dict[str, str]]]:
    """Files not verified yet that stand where a document already read was (`flagged`), and those the owner kept apart (`apart`)."""
    root = cfg.data_root
    out: dict[str, list[dict[str, str]]] = {"flagged": [], "apart": []}
    if root is None:
        return out
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    for doc_id, e in sorted(inv.entries.items()):
        original = inventory.read_original(root, e) or e.kept_apart
        if e.missing or not original:
            continue
        if not e.kept_apart and any((root / "verified").glob(f"*/{doc_id}.json")):
            continue
        out["apart" if e.kept_apart else "flagged"].append({
            "doc_id": doc_id,
            "name": e.name,
            "original": original,
            "where": "Waiting in Review" if extract.is_staged(root, doc_id) else "Not extracted yet",
        })
    return out


def preview_extract(cfg: MachineConfig) -> ExtractPreview:
    """Read-only preview of unextracted files ready for extraction, plus skipped/unmapped counts."""
    _, preview = select_extract_candidates(cfg)
    return preview


def validate_backup_dest(ctx: Context, cfg: MachineConfig, raw_dest: str) -> Path:
    backup.require_key(cfg)
    return backup_folder(ctx, cfg, raw_dest)


def backup_folder(ctx: Context, cfg: MachineConfig, raw_dest: str) -> Path:
    """The folder typed on Setup, or the saved one when none was; refused when a backup couldn't go there."""
    cleaned = (raw_dest or "").strip()
    saved = not cleaned and cfg.backup_destination is not None  # the home page's one-click backup sends no folder
    if saved:
        cleaned = str(cfg.backup_destination)
    if not cleaned:
        raise UserError("Enter an existing destination folder on an external disk.")
    dest = Path(cleaned)
    if saved and not dest.is_dir():
        raise UserError("The backup folder used last time isn't there. Plug in the external disk, or enter a folder in Setup.")
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("Enter an existing absolute folder path on an external disk.")
    for label, inside in (
        ("the data root", cfg.data_root),
        ("the repo", ctx.repo),
        ("the app-data folder", ctx.app_data),
        *(("one of your records folders", p) for p in cfg.raw_roots.values()),
    ):
        if inside is not None and is_within(dest, inside):
            raise UserError(f"The destination can't be inside {label}.")
    return dest


def files_here(inv: inventory.Inventory) -> int:
    """How many different files the last scan found: a long text read in parts is one, also when another
    file holds all its parts."""
    return len({e.file_sha256 for e in [*inv.entries.values(), *inv.long_texts.values()] if not e.missing})


def run_inventory_action(state: Any, cfg: MachineConfig, *, on_progress=None, cancel=None) -> str:
    """Run inventory scan and return a plain-English counts-only summary."""
    gates.check_encryption(state.ctx, cfg, what="Scan record folders")
    if not cfg.raw_roots:
        raise UserError("No record folders are configured in your machine settings yet.")
    extra: dict[str, Any] = {}
    if on_progress is not None:
        extra["on_progress"] = on_progress
    if cancel is not None:
        extra["cancel"] = cancel
    rep = inventory.scan(cfg, **extra)
    inventory.write(cfg, rep.inventory)
    _write_action_log(state.ctx.logs_dir, "inventory", inventory.details(rep))

    total = files_here(rep.inventory)
    pending = len(inventory.needs_profile(rep.inventory, rep.owners))
    parts = [f"Scanned {total} file(s) ({rep.new} new, {rep.newly_missing} missing)."]
    if rep.long_texts:
        parts.append(
            f"{rep.long_texts} text(s) too long to read in one go were split into {rep.new_parts + rep.kept_parts} part(s): "
            f"{rep.new_parts} new" + (f" and {rep.kept_parts} already known." if rep.kept_parts else ".")
        )
    if pending:
        parts.append(f"{pending} file(s) from a shared folder need a person assigned.")
    return " ".join(parts)


def run_import_action(state: Any, cfg: MachineConfig, *, on_progress=None, cancel=None) -> str:
    """Run every importer the CLI's `import` runs (one shared list) and return plain-English counts."""
    gates.check_encryption(state.ctx, cfg, what="Import inbox files")
    assert cfg.data_root is not None

    def _check_cancel(done_steps: int) -> None:
        if cancel is not None and cancel.is_set():
            raise TaskCancelled(f"Import cancelled after {done_steps} of {len(cli.importers())} step(s).")

    run = cli.run_all_imports(cfg, on_step=on_progress, check_cancel=_check_cancel, cache_db=state.ctx.cache_db)
    notes = run.failure_notes()
    problems = run.problems() + notes
    if problems:
        _write_action_log(state.ctx.logs_dir, "import", "\n".join(problems))
    if run.refused is not None:  # a refusal with the project's own message, as before, after the log is written
        raise run.refused

    steps = {s.key: s for s in cli.importers()}
    counts = [f"{run.reports[k].imported} {steps[k].label}" for k in steps if k in run.reports]
    msg = f"Import complete: {', '.join(counts)} imported."
    hints: list[str] = []
    for key, what in (
        ("garmin", "Garmin export(s) could not be imported (check Garmin owner under About each person on Setup; the import log gives the reason)"),
        ("fhir", "FHIR bundle(s) were not imported or were left in your inbox (check Inventory or your inbox)"),
        ("wearables", "wearable file(s) were left in your inbox (see the Source map page)"),
        ("phone", "phone check-in(s) need attention on Phone queue"),
    ):
        n = len(getattr(run.reports.get(key), "problems", []))
        if n:
            hints.append(f"{n} {what}")
    if "fhir" in run.reports and (again := fhir.said_again(run.reports["fhir"])):
        hints.append(again)
    folders = [run.reports[k] for k in ("garmin", "wearables") if k in run.reports]
    if n := sum(getattr(r, "repaired", 0) for r in folders):
        hints.append(f"{n} import folder(s) that couldn't be read were read again from the archived original; press Update database to use them")
    if bad := [s for r in folders for s in getattr(r, "skipped_folders", [])]:
        hints.append(f"{len(bad)} import folder(s) can't be read and were skipped: {'; '.join(bad)}")
    if copies := getattr(run.reports.get("phone"), "copies_differ", []):
        hints.append(f"{len(copies)} second copy(ies) of a phone response differ from the first, and only one is counted: {'; '.join(copies)}")
    hints += [f"the {steps[k].label} importer stopped ({why}); the others still ran" for k, why in run.failed.items()]
    if hints:
        msg += " " + "; ".join(hints) + "."
    return msg


def run_refs_action(state: Any, cfg: MachineConfig, *, on_progress=None, cancel=None, on_failed=None) -> str:
    """Look up the medication and supplement names `import --refs` looks up; returns counts only.

    Only the names go to RxNav, openFDA and NIH's DSLD. Each run is capped, so a long list needs several runs.
    `on_failed` is called with the number of lookups that got no answer (offline, a service down), when any did.
    """
    if getattr(state, "mode", "real") == "fixtures":
        raise UserError(
            "Demo mode never calls outside services. "
            "Start Diagnoser normally when you're ready to look up your own medication names."
        )
    gates.check_encryption(state.ctx, cfg, what="Look up medication names")
    assert cfg.data_root is not None
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Look-up cancelled before it started.")
    if on_progress is not None:
        on_progress(0, 1)
    lines: list[str] = []
    failed = cli._fetch_refs(cfg.data_root, lines.append)
    if failed and on_failed is not None:
        on_failed(failed)
    if on_progress is not None:
        on_progress(1, 1)
    return " ".join(lines) + " Press Update database to use them."


def run_rebuild_action(state: Any, cfg: MachineConfig) -> str:
    """Rebuild the local SQLite database and return plain-English counts."""
    gates.check_encryption(state.ctx, cfg, what="Update database")
    counts, _removed = rebuild.run_rebuild(state.ctx, cfg)
    n = sum(counts.get(k, 0) for k in skipped.COUNTS)
    more = f" {n} item(s) were skipped or need a look: the warning at the top of the page lists them." if n else ""
    return (
        f"Database updated: {counts.get('profiles', 0)} profile(s), "
        f"{counts.get('documents', 0)} document(s), "
        f"{counts.get('regimen_items', 0)} medication(s), and "
        f"{counts.get('issues', 0)} health issue(s).{more}"
    )


def is_fixtures_extract_allowed(
    file_type: str,
    preview: ExtractPreview,
    *,
    text_as_note: bool,
) -> bool:
    """In --fixtures mode, only explicitly local-only batches (CSVs, or text notes with text_as_note) are allowed."""
    if file_type == "csv":
        return preview.ready_pdf == 0 and preview.ready_text == 0
    if text_as_note and file_type == "text":
        return preview.ready_pdf == 0
    if text_as_note and preview.ready_pdf == 0 and preview.ready_text > 0:
        return True
    return preview.kept_notes > 0 and preview.uses_gemini_count == 0  # the owner's own files, kept on this computer


class PagesOverCeiling(UserError):
    """A batch over the page ceiling that the owner hasn't confirmed at its own page count.

    `href` opens the confirm screen on that batch, with its pages, the estimate and the go-ahead box."""

    def __init__(self, message: str, href: str):
        super().__init__(message)
        self.href = href


class PagesChanged(PagesOverCeiling):
    """A batch that would send more than the New papers page showed when the owner pressed its button."""


@dataclass(frozen=True)
class ShownPages:
    """What the New papers page said it would send at most: its pages in all, and the second model it named."""

    pages: int
    second_model: str = ""
    files: dict[str, str] | None = None  # doc_id -> how it goes (sending.way), for each file it named; None for a form without them
    doubts: frozenset[str] = frozenset()  # the papers it said may be somebody else's
    batch: bool = False  # it named one batch ("This batch: ..."), so any other file is outside it, one that stays here too
    mark: str = ""  # the `again_mark` of a form that sends papers again
    note: bool = False  # its "store locally as notes" box was ticked when it opened, so it said text files stay here


def parse_shown(pages: str | None, second_model: str | None, files: str | None = None, batch: str | None = None,
                mark: str | None = None, doubts: str | None = None, note: str | None = None) -> ShownPages:
    """The page's own counts from its hidden fields. A missing or garbled count is none shown, and without its files the
    batch is refused (`check_extract_pages`)."""
    named = None if files is None else {doc_id: how for doc_id, _, how in (f.partition(":") for f in files.split())}
    return ShownPages(parse_confirm_pages(pages) or 0, str(second_model or ""), named if pages is not None else None,
                      frozenset((doubts or "").split()), bool(batch), str(mark or ""), note == "1")


def model_of(transcriber) -> str:
    """The model the page checks refused replies under: the transcriber's, or the one a run makes by default."""
    return getattr(transcriber, "model", None) or transcribe.DEFAULT_MODEL


def extract_batch_href(file_type: str, batch_limit: int | None, text_as_note: bool) -> str:
    """The confirm screen for one batch (the type and number are form choices, never a name)."""
    from urllib.parse import urlencode

    if file_type == SEND_AGAIN:
        return _SEND_AGAIN.href
    query = {"file_type": file_type, "batch_limit": batch_limit or "", "text_as_note": "1" if text_as_note else ""}
    return "/setup/run/extract?" + urlencode(query) + "#extract-confirm"


def parse_confirm_pages(raw: str | None) -> int | None:
    """The page count the owner's go-ahead was given for, or None without one."""
    try:
        return int(str(raw or "").strip())
    except ValueError:
        return None


def extract_plan(cfg: MachineConfig, doc_ids: list[str] | None, *, text_as_note: bool, model: str) -> extract.DryRun:
    """What a batch would send, counted as the run itself chooses its documents (extract.dry_run)."""
    return extract.dry_run(cfg, model, doc_ids, text_as_note=text_as_note)


def check_extract_pages(
    cfg: MachineConfig,
    doc_ids: list[str] | None,
    *,
    text_as_note: bool,
    confirmed_pages: int | None,
    model: str,
    file_type: str = "all",
    batch_limit: int | None = None,
    shown: ShownPages | None = None,
    files: list[ReadyFile] | None = None,
) -> None:
    """Refuse a batch over the machine's page ceiling unless the owner's go-ahead was given for its own page count, and
    any batch that would send more than the page it was started from had `shown`, or one of the batch's
    `files` that it hadn't named or that would go another way than it said. A file it hadn't named that stays here is fine,
    unless the page named one batch.

    The confirm screen sends the count it showed; a different batch, or one that changed since, asks again."""
    plan = extract_plan(cfg, doc_ids, text_as_note=text_as_note, model=model)
    if not plan.over or confirmed_pages == plan.pages:
        if shown is None:
            return
        new_second = bool(plan.second_pages) and plan.second_model != shown.second_model
        if plan.pages <= shown.pages and not new_second:
            named, batch = shown.files, files or []
            if named is None:
                raise PagesChanged(
                    "Nothing was sent: the page you pressed the button on didn't say which files it would send. "
                    "Look at the list here, then start it.",
                    extract_batch_href(file_type, batch_limit, text_as_note),
                )
            unnamed = sum(1 for f in batch if (f.pages or shown.batch) and f.doc_id not in named)
            other = sum(1 for f in batch if f.doc_id in named and not sending.same_way(named[f.doc_id], f.way, sent=f.pages > 0))
            if not unnamed and not other:
                return
            which = "the batch on this page didn't name" if shown.batch else "this page didn't name"
            why = [f"{unnamed} file(s) that {which} would {'be read' if shown.batch else 'go to Gemini'} now"] if unnamed else []
            why += [f"{other} file(s) would now go another way than this page said, because the file, whose it is, who wrote it, "
                    "what you allowed or your privacy list changed"] if other else []
            raise PagesChanged(
                f"Nothing was sent: {', and '.join(why)}. Look at the new list, then start it.",
                extract_batch_href(file_type, batch_limit, text_as_note),
            )
        most = "up to " if plan.second_pages else ""
        raise PagesChanged(
            f"Nothing was sent: what waits for Gemini changed since this page was opened. This batch would now send {most}"
            f"{plan.pages} pages, {plan.estimate} (an estimate)"
            + (f", {plan.second_pages} of them to the second model" if plan.second_pages else "")
            + f". The page had shown {shown.pages} pages in all{', and not that model' if new_second else ''}. "
            "Look at the new count, then start it.",
            extract_batch_href(file_type, batch_limit, text_as_note),
        )
    asked = (f"The go-ahead was for {confirmed_pages} pages, but this batch" if confirmed_pages is not None
             else "This batch")
    raise PagesOverCeiling(
        f"{asked} would send {plan.pages} pages to Gemini, {plan.estimate} (an estimate), over this machine's limit "
        f"of {plan.ceiling} pages. Check this batch's pages and tick its box to send them, or pick a smaller batch.",
        extract_batch_href(file_type, batch_limit, text_as_note),
    )


def check_whose(cfg: MachineConfig, files: list[ReadyFile], shown: ShownPages, href: str) -> None:
    """Finish the look at the names on the papers that are about to be sent, however long it takes, and refuse when one may
    be somebody else's and the page didn't say so: it had no time to look at all of them, or something changed since."""
    found = whose_doubts(cfg, [f for f in files if f.pages], seconds=None)
    if new := len(found.keys() - shown.doubts):
        raise PagesChanged(
            f"Nothing was sent: {new} paper(s) may be somebody else's, and the page you started from didn't say so yet. "
            "Look for the words Look first in the list here, then start it.", href)


class NotAllRead(UserError):
    """A run that stopped early or read nothing, in plain words. `read` of the `total` papers it set out to read were read, and
    `fix` is the one place to go on from."""

    def __init__(self, message: str, fix: FixAction, read: int = 0, total: int = 0):
        super().__init__(message)
        self.fix, self.read, self.total = fix, read, total


_AGAIN = FixAction("Back to New papers", "/setup/run/extract")
# Without a "#": from New papers itself, a link to a place on it would only scroll, and leave the old list and its old button standing.
_SEND_AGAIN = FixAction("Go to New papers", "/setup/run/extract?look=again")
_NEW_KEY = FixAction("Put in a new AI reader key", "/setup#gemini-key")
_NO_ANSWER = ("The AI reader is too busy or isn't answering just now. Wait a while, then try again.", _AGAIN)
# Why Gemini read nothing more, in ordinary words, and where to go. The first kind that a run met is said, in this order.
_GEMINI_TROUBLE = {
    transcribe.KEY_REJECTED: ("The AI reader key saved on this computer was refused, so no paper can be read with it. "
                              "Put in a new key on Setup, then read the papers again.", _NEW_KEY),
    transcribe.QUOTA_REACHED: ("The AI reader has reached its limit for now. Wait a few minutes, then try again. If it says the same, try again tomorrow. "
                               "If it still says so then, ask the person who set this up to look at the limit.", _AGAIN),
    "network": ("This computer couldn't reach the AI reader over the internet, or the connection broke off. Check that the internet works, then try again. "
                "A paper that was being read may be charged again.", _AGAIN),
    transcribe.UNAVAILABLE: _NO_ANSWER,
    # A reply that didn't come in time may still have been charged (owner, 26 Dec 2026); a reader that is too busy says no at once.
    "timeout": (_NO_ANSWER[0] + " A paper that was being read may be charged again.", _AGAIN),
    "request": ("The AI reader refused what was sent. Try again. If it says the same, ask the person who set this up.", _AGAIN),
}


def gemini_trouble(rep: extract.ExtractReport) -> list[tuple[str, FixAction]]:
    """Why Gemini left papers unread, for the page, each reason once with the one thing that helps; none when it answered for each."""
    kinds = set(rep.unanswered) - ({transcribe.UNAVAILABLE} if "timeout" in rep.unanswered else set())  # the longer one says both
    return list(dict.fromkeys(said for kind, said in _GEMINI_TROUBLE.items() if kind in kinds))


def again_mark(state: Any, cfg: MachineConfig, doc_ids: list[str]) -> str:
    """What a "Send again" form was made for: the unusable answers kept for its papers, and that nothing was sent again since.
    The second part changes with each such run (`run_extract_action`) and with each start of the page, as a connection that
    broke off, or the same answer once more, leaves the kept answers as they were."""
    kept = []
    for doc_id in sorted(doc_ids):
        for path in sorted((cfg.data_root / "staging").glob(f"*/{doc_id}.json")):
            try:
                transcripts = json.loads(path.read_text(encoding="utf-8"))["transcripts"]
                kept.append([doc_id, {slot: entry for slot, entry in transcripts.items() if slot.startswith(transcribe.REJECTED)}])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                kept.append([doc_id, None])
    return hashlib.sha256(json.dumps([getattr(state, "again_round", ""), kept], sort_keys=True).encode()).hexdigest()


def check_again(state: Any, cfg: MachineConfig, doc_ids: list[str] | None, shown: ShownPages | None) -> None:
    """Refuse a "Send again" form that was used already, or whose papers or kept answers changed since: each sends at most once."""
    if shown is not None and shown.mark != again_mark(state, cfg, doc_ids or []):
        raise NotAllRead("This list has changed. Look at it again before sending.", replace(_SEND_AGAIN, label="Look at the list again"))


def _skip_hints(skipped: dict[str, int]) -> list[tuple[str, FixAction]]:
    """What the person can do about the files a run skipped, each with its page."""
    reasons = " ".join(skipped).lower()
    hints: list[tuple[str, FixAction]] = []
    if "paid once" in reasons:  # transcribe_cached's words for a reply that was kept and can't be used
        hints.append(("The AI reader answered, but its answer couldn't be used. New papers has a button to send such a paper again. "
                      "Sending a paper again may cost money again", _SEND_AGAIN))
    if "no profile" in reasons:
        hints.append(("Some skipped files need a person assigned on Inventory", FixAction("Assign profiles on Inventory", "/inventory#assign")))
    if any(why.lower() in reasons for why in (*sending.WAITING, sending.UNREADABLE, sending.LEFT_OUT)):
        hints.append(("Some wait for you on Read new papers: say who wrote them, or check what would be sent", FixAction("Open New papers", "/setup/run/extract")))
    if "it changed since" in reasons or "changed while this run" in reasons:
        hints.append(("Some weren't on the page you started from, or changed since: press Add new papers to see them", FixAction("Back to Setup", "/setup#checklist")))
    if "source mapping" in reasons:
        hints.append(("Some spreadsheets need column mapping on Source map", FixAction("Open column mappings", "/sources")))
    if "gemini api key" in reasons:
        hints.append(("Add an AI reader key on Setup (or extract text files as local scrubbed notes)", FixAction("Add AI reader key", "/setup#gemini-key")))
    if "file not found" in reasons or "file changed" in reasons or "not classified" in reasons:
        hints.append(("Run Scan record folders again to refresh changed files", FixAction("Scan record folders", "/setup#checklist")))
    return hints


def _unexplained(rep: extract.ExtractReport, missed: int) -> int:
    """How many of the `missed` papers none of the reasons said covers. A key or quota stop counts the paper it hit in `left`."""
    known = rep.left + sum(n for kind, n in rep.unanswered.items() if kind not in (transcribe.KEY_REJECTED, transcribe.QUOTA_REACHED))
    return max(0, missed - known - sum(n for why, n in rep.unread.items() if _skip_hints({why: n})))


def _read_elsewhere(rep: extract.ExtractReport) -> str:
    n = rep.elsewhere
    return f" {n} {'was' if n == 1 else 'were'} already read in the meantime." if n else ""


def _not_all_read(rep: extract.ExtractReport, more: str) -> NotAllRead | None:
    """What to say of a run that didn't read every paper it set out to, or None for one that did. `more` is said of the papers read.

    The main reason and its page come first, then the other reasons, then how many papers none of them covers, then what to do
    about files it never set out to read."""
    total = rep.to_read - rep.elsewhere  # a paper read elsewhere during the run is no failure of this one
    read = min(rep.staged, total)
    hints = _skip_hints(rep.skipped)
    if read == total and (total or not hints):
        return None
    if not total:
        first = "No papers were read."
    elif read:
        first = f"{read} of {total} papers {'was' if read == 1 else 'were'} read, and {total - read} {'was' if total - read == 1 else 'were'} not."
    else:
        first = "The paper wasn't read." if total == 1 else f"None of the {total} papers were read."
    trouble, of_these = gemini_trouble(rep), _skip_hints(rep.unread) if total else hints
    reasons = trouble + [(f"{h}.", fix) for h, fix in of_these]
    unknown = ""
    if (rest_of := _unexplained(rep, total - read)) or not reasons:
        them = ("the other one" if rest_of == 1 else f"the other {rest_of}") if reasons else "it" if rest_of == 1 else "them"
        unknown = f"Something went wrong while reading {them}. Try again. If it says the same, ask the person who set this up."
        if not reasons:
            reasons, unknown = [(unknown, _AGAIN)], ""
    (why, fix), others = reasons[0], " ".join(said for said, _ in reasons[1:])
    if others:
        why += f" For some of them it was something else: {others}" if trouble else f" {others}"
    if unknown:
        why += f" {unknown}"
    if left_out := [f"{h}." for h, fix_ in hints if (h, fix_) not in of_these]:
        why += f" Other papers were left out from the start: {' '.join(left_out)}"
    why += _read_elsewhere(rep)
    rest = f"What was read is ready for your review.{more} The rest stay on the list, so nothing is lost." if read else "Nothing is lost: what wasn't read stays on the list."
    return NotAllRead(f"{first} {why} {rest}", fix, read, total)


def run_extract_action(
    state: Any,
    cfg: MachineConfig,
    transcriber=None,
    *,
    text_as_note: bool = False,
    file_type: str = "all",
    batch_limit: int | None = None,
    confirm_pages: int | None = None,
    shown: ShownPages | None = None,
    on_progress=None,
    cancel=None,
    counted=None,
) -> str:
    """Extract pending documents (optionally filtered/limited) and return plain-English counts. Raises `NotAllRead` for a run
    that stopped early or read nothing. `counted(read, total)` is told how many papers were read of those it set out to read.

    A run over the page ceiling needs `confirm_pages`: the confirm screen's go-ahead, for this batch's page count.
    `shown` is what the page it was started from said it would send; a run never sends more."""
    gates.check_encryption(state.ctx, cfg, what="Read new papers")
    again = file_type == SEND_AGAIN
    text_as_note = text_as_note and not again
    model = model_of(transcriber)  # one model for the candidates and the page count, as the run uses
    doc_ids, preview = select_extract_candidates(
        cfg, file_type=file_type, batch_limit=batch_limit, text_as_note=text_as_note, model=model
    )
    needs_gemini = preview.ready_pdf > 0 or (preview.ready_text > 0 and not text_as_note)
    if shown is not None and shown.note and not text_as_note and not again and preview.ready_text:
        raise PagesChanged(
            "Nothing was sent: the page said text, Word and web-page files stay on this computer as notes, and the box that "
            "keeps them here was unticked since. To send them to Gemini, look at what would go first, with the box unticked, "
            "then start it there.", extract_batch_href(file_type, batch_limit, False))
    if transcriber is None:
        if getattr(state, "mode", "real") == "fixtures" and (
            needs_gemini or not is_fixtures_extract_allowed(file_type, preview, text_as_note=text_as_note)
        ):
            raise UserError(
                "Demo mode never calls the live Gemini API or reads your real password vault. "
                "Start Diagnoser normally when you're ready to extract your own files."
            )
        tr = cli.make_transcriber() if needs_gemini else None
        if isinstance(tr, transcribe.GeminiTranscriber) and tr._client is None and not keystore.has_gemini_key():
            raise UserError("no Gemini API key is stored; add one under AI reader key on Setup")
    else:
        tr = transcriber
    if again:
        check_again(state, cfg, doc_ids, shown)
    check_extract_pages(cfg, doc_ids, text_as_note=text_as_note, confirmed_pages=confirm_pages, model=model,
                        file_type=file_type, batch_limit=batch_limit, shown=shown, files=preview.files)
    if shown is not None:
        check_whose(cfg, preview.files, shown, extract_batch_href(file_type, batch_limit, text_as_note))
    if again and not doc_ids:
        raise NotAllRead("Nothing was sent: none of these papers can be sent again as things are now. New papers shows how each one stands.", _AGAIN)
    # Held to what was checked just now, whatever the pages change while the run goes on.
    extra: dict[str, Any] = {"promised": preview.ways}
    if again:
        extra["again"] = True
    if text_as_note:
        extra["text_as_note"] = True
    if on_progress is not None:
        extra["on_progress"] = on_progress
    if cancel is not None:
        extra["cancel"] = cancel
    if preview.second_pages and getattr(state, "mode", "real") != "fixtures":
        extra["second_transcriber"] = cli.make_second_transcriber(cfg)
    doubted = review.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
    if again:
        state.again_round = secrets.token_hex(8)  # from here on papers may go out, so no form made before now is good again
    with sent_papers.told(cfg.data_root, str(cfg.machine_id)):
        rep = extract.run_extract(
            cfg,
            tr,
            doc_ids,
            on_error=lambda exc: log_exception(state.ctx.logs_dir, exc),
            **extra,
        )
        dates_note = hold_doubted_dates(state, cfg, doubted) if cfg.auto_read_digital_labs else ""
        if rep.problems or rep.usage:
            _write_action_log(state.ctx.logs_dir, "extract", "\n".join(rep.problems + rep.usage))

        if getattr(rep, "cancelled", False):
            raise TaskCancelled(
                f"Extract cancelled after staging {rep.staged} file(s) ({rep.rows_read()}).{dates_note}"
            )

        if preview.refused and extract.REJECTED_SKIP not in rep.skipped:  # a batch never held them, but no run says nothing of them
            rep.skipped[extract.REJECTED_SKIP] = preview.refused
        skipped_count = sum(rep.skipped.values()) - rep.elsewhere
        said = f" {second}" if (second := extract.second_summary(rep)) else ""
        if (unread := _not_all_read(rep, said + dates_note)) is not None:
            raise unread
    if counted is not None and (total := rep.to_read - rep.elsewhere):
        counted(min(rep.staged, total), total)
    msg = (f"Extracted {rep.staged} file(s) ({rep.rows_read()}) ready for your review." if rep.staged
           else "No papers were read." if rep.elsewhere
           else "No new files were read, so there is nothing new to review.")
    msg += _read_elsewhere(rep) + said + dates_note
    if skipped_count:
        msg += f" {skipped_count} file(s) skipped."
        if hints := _skip_hints(rep.skipped):
            msg += " " + "; ".join(h for h, _ in hints) + "."
    return msg


def hold_doubted_dates(state: Any, cfg: MachineConfig, before: dict[str, str]) -> str:
    """After a run: when a report just read casts doubt on the dates of ones already counted, update the database at once,
    so that their results are held. Returns what to say of it, "" when no report's dates came into doubt."""
    after = review.dates_in_doubt(cfg.data_root)
    note = review.doubts_note(before, after)
    if not note:
        return ""
    try:
        rebuild.run_rebuild(state.ctx, cfg)
    except (UserError, OSError, sqlite3.DatabaseError) as exc:
        if not isinstance(exc, UserError):
            log_exception(state.ctx.logs_dir, exc)
        return f" {note}. The database couldn't be updated with this yet, so Trends still counts them: press Update database on Setup."
    return f" {note}."


def reextract_state(root: Path, profile: str, doc_id: str) -> dict[str, Any] | None:
    """What the review page offers for one staged document: None unless it is a staged table or local text note.

    `text_as_note` picks the run's route; `stale` marks a table staged under a mapping that has since changed."""
    from diagnoser import review, sources

    try:
        staging = review.load(root, profile, doc_id)
    except UserError:
        return None
    if staging.get("status") != "staged":
        return None
    rec = staging.get("record") or {}
    kind, version = rec.get("source_kind"), str(rec.get("extractor_version") or "")
    if kind == "text" and version.startswith("text-note-"):
        return {"text_as_note": True, "stale": False, "missing": False}
    if kind != "tabular":
        return None
    stale, found = False, True
    try:
        found = False
        for tbl in sources.load_profile_tables(root, profile, layout="labs"):
            if tbl.mapping_id == rec.get("mapping"):
                found = True
                stale = version != f"tabular-{tbl.mapping_hash}"
                break
    except (UserError, OSError):
        found = True  # the mappings couldn't be read: say nothing rather than guess
    return {"text_as_note": False, "stale": stale, "missing": not found}


def run_reextract_action(state: Any, cfg: MachineConfig, profile: str, doc_id: str) -> str:
    """Read one staged table or local text note again under the current mapping. Local and free: never Gemini."""
    gates.check_encryption(state.ctx, cfg, what="Re-extract")
    offer = reextract_state(cfg.data_root, profile, doc_id)
    if offer is None:
        raise UserError("only a staged table or a local text note can be re-extracted here; a PDF or image needs a paid extract")
    rep = extract.run_extract(
        cfg, None, [doc_id], text_as_note=offer["text_as_note"],
        on_error=lambda exc: log_exception(state.ctx.logs_dir, exc),
    )
    if not rep.staged:
        reason = next(iter(rep.skipped), "it was not read")
        raise UserError(reason)
    return "Re-extracted under the current mapping; check the rows below."


def run_backup_action(
    state: Any,
    cfg: MachineConfig,
    backup_dest: str,
    *,
    on_progress=None,
    cancel=None,
) -> str:
    """Run encrypted backup to `backup_dest` and return plain-English summary."""
    if getattr(state, "mode", "real") == "fixtures":
        raise UserError(
            "Demo mode cannot write an encrypted backup to disk. "
            "Start Diagnoser normally when you're ready to back up your own records."
        )
    gates.check_encryption(state.ctx, cfg, what="Run encrypted backup")
    dest = validate_backup_dest(state.ctx, cfg, backup_dest)
    extra: dict[str, Any] = {}
    if on_progress is not None:
        extra["on_progress"] = on_progress
    if cancel is not None:
        extra["cancel"] = cancel
    summary = backup.run_backup(state.ctx, cfg, dest, **extra)
    remember_backup_dest(state.ctx, dest)
    return summary


def backup_level(ctx: Context) -> str:
    """How the message of a backup this computer just finished is shown: "ok" only when everything was imported."""
    status = backup.own_status(ctx)
    return "ok" if status is not None and not status["not_imported"] and not status.get("import_stopped") else "warn"


def choose_backup_folder(state: Any, cfg: MachineConfig, raw_dest: str) -> tuple[str, str]:
    """Check the backup folder and save it, before any backup runs; returns the notice (level, text)."""
    if getattr(state, "mode", "real") == "fixtures":
        raise UserError("Demo mode doesn't save a backup folder. Start Diagnoser normally to choose one for your own records.")
    dest = backup_folder(state.ctx, cfg, raw_dest)
    remember_backup_dest(state.ctx, dest)
    saved = state.ctx.load()
    if saved is None or saved.backup_destination != dest:
        raise UserError("The backup folder is usable, but it couldn't be saved. Try again, or enter it when you run the backup.")
    warnings = backup.dest_warnings(cfg, dest)
    if warnings:
        return "warn", "Saved the backup folder, but look at this first: " + " ".join(warnings)
    return "ok", "Saved the backup folder. Leave the box empty and press Run encrypted backup to use it."


def remember_backup_dest(ctx: Context, dest: Path) -> None:
    """Keep the folder a backup just wrote to, or the owner chose, in machine.toml, so the home page can run the next one in one click.

    Re-reads the config so a setting changed while the backup ran isn't overwritten; a failed save only costs the shortcut."""
    try:
        cfg = ctx.load()
        if cfg is None or cfg.backup_destination == dest:
            return
        cfg.backup_destination = dest
        ctx.save(cfg)
    except (OSError, ConfigError):
        pass
