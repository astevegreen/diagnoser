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
import secrets
import sqlite3
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath
from typing import Any

from diagnoser import (
    agent_scrub,
    backup,
    cli,
    date_order,
    date_settle,
    extract,
    fhir,
    gates,
    inventory,
    issues,
    keystore,
    layout,
    medications,
    normalize,
    pages,
    rebuild,
    review,
    scrub,
    sending,
    sent_papers,
    set_ranges,
    skipped,
    sources,
    transcribe,
    trends,
)
from diagnoser.config import (
    SECOND_MODEL_RE, ConfigError, Context, MachineConfig, same_model, validate_exclude_pattern,
)
from diagnoser.dates import day_words, local_day
from diagnoser.errors import UserError, log_exception
from diagnoser.paths import _canon, is_exclude_pattern, is_within, nfc
from diagnoser.serve.tasks import TaskCancelled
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


def save_gemini_key(state: Any, raw_key: str) -> str:
    """Validate and save the Gemini API key. Never touches real keyring in fixtures mode."""
    clean = keystore._validate_gemini_key(raw_key)
    if getattr(state, "mode", "real") == "fixtures":
        state.demo_gemini_key_set = True
        return "gemini_key_demo"
    keystore.store_gemini_key(clean)
    return "gemini_key_saved"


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
