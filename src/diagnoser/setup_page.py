"""Guided, plain-English Setup page logic (checklist + forms).

Every checklist item is computed live from actual files, config, keyring, and
cache — there is no separate wizard state file. Forms write atomically with
`atomic_write_text`, validate before and after saving, and never echo secrets.
"""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from diagnoser import (
    agent_scrub,
    backup,
    date_order,
    extract,
    inventory,
    issues,
    keystore,
    layout,
    medications,
    normalize,
    pages,
    review,
    scrub,
    set_ranges,
    sources,
    transcribe,
    trends,
)
from diagnoser import cli, rebuild  # noqa: F401
from diagnoser.config import (
    ConfigError, Context, MachineConfig, validate_exclude_pattern,
)
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError
from diagnoser.paths import _canon, is_exclude_pattern, is_within, nfc
from diagnoser.setup_actions import (  # noqa: F401
    backup_folder, backup_level, choose_backup_folder, files_here, remember_backup_dest, run_backup_action, run_import_action,
    run_inventory_action, run_rebuild_action, run_refs_action, validate_backup_dest,
)
from diagnoser.setup_add_person import (  # noqa: F401
    ProfileAddedError, add_profile, give_folder, header_problem, next_profile_token, one_persons_folder,
)
from diagnoser.setup_fixes import (  # noqa: F401
    FixAction, _write_action_log, explain_error, redact_message, section_from_fixes, suggest_fixes, suggest_notice_fixes,
)
from diagnoser.setup_papers import (  # noqa: F401
    EXTRACT_BATCH_CHOICES, NO_LONGER_THERE, NO_PERSON, NO_PICTURE_ANSWER, NOBODYS_FOLDER, SEND_AGAIN, SENDING_SKIPS, UNUSABLE,
    VALID_EXTRACT_TYPES, Doubts, ExtractPreview, ReadyFile, doubted_ids, parse_batch_limit, preview_extract, select_extract_candidates,
    whose_doubts,
)
from diagnoser.setup_people import (  # noqa: F401
    IDENTITY_FIELD_META, _PROFILE_RE, EmptiesFields, HeaderNotFound, _birth_date_str, _load_identities_raw, _load_profiles_raw,
    _sex_other, ask_to_empty, identities_hash, keep_typed, save_identities, save_profile,
)
from diagnoser.setup_reading import (  # noqa: F401
    _SEND_AGAIN, NotAllRead, PagesChanged, PagesOverCeiling, ShownPages, _not_all_read, _read_elsewhere, again_mark, check_again,
    check_extract_pages, check_whose, extract_batch_href, extract_plan, gemini_trouble, hold_doubted_dates, is_fixtures_extract_allowed,
    model_of, parse_confirm_pages, parse_shown, reextract_state, run_extract_action, run_reextract_action,
)
from diagnoser.setup_reading_test import (  # noqa: F401
    _load_qualified_models, parse_second_model, reading_test_model, run_reading_test_action, second_model_view,
)
from diagnoser.setup_waiting import (  # noqa: F401
    _SETTLED, AUTHOR_LABELS, NewPapers, authors_model, folder_label, folder_labels, folder_words, new_copy_rows, new_papers, nothing_new,
    nothing_waiting, page_picture, personal_file, personal_masker, unread_documents, waiting_for_owner, waits_on_inventory,
)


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


def save_gemini_key(state: Any, raw_key: str) -> str:
    """Validate and save the Gemini API key. Never touches real keyring in fixtures mode."""
    clean = keystore._validate_gemini_key(raw_key)
    if getattr(state, "mode", "real") == "fixtures":
        state.demo_gemini_key_set = True
        return "gemini_key_demo"
    keystore.store_gemini_key(clean)
    return "gemini_key_saved"
