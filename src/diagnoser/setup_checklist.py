"""The Setup checklist: its ten steps, each computed live from the files, the config, the keyring and the cache."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from diagnoser import agent_scrub, extract, inventory, issues, keystore, layout, medications, normalize, pages, review, sources, trends
from diagnoser.config import MachineConfig
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.setup_actions import files_here
from diagnoser.setup_people import _load_identities_raw, _load_profiles_raw
from diagnoser.setup_waiting import NewPapers, new_papers, waiting_for_owner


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
