"""Guided, plain-English Setup page logic (checklist + forms).

Every checklist item is computed live from actual files, config, keyring, and
cache — there is no separate wizard state file. Forms write atomically with
`atomic_write_text`, validate before and after saving, and never echo secrets.
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Any

from diagnoser import (
    backup,
    date_order,
    inventory,
    keystore,
    layout,
    review,
    scrub,
    set_ranges,
    transcribe,
)
from diagnoser import cli, rebuild, sources  # noqa: F401
from diagnoser.config import (
    ConfigError, Context, MachineConfig, validate_exclude_pattern,
)
from diagnoser.dates import day_words
from diagnoser.errors import UserError
from diagnoser.paths import _canon, is_exclude_pattern, is_within, nfc
from diagnoser.setup_actions import (  # noqa: F401
    backup_folder, backup_level, choose_backup_folder, files_here, remember_backup_dest, run_backup_action, run_import_action,
    run_inventory_action, run_rebuild_action, run_refs_action, validate_backup_dest,
)
from diagnoser.setup_add_person import (  # noqa: F401
    ProfileAddedError, add_profile, give_folder, header_problem, next_profile_token, one_persons_folder,
)
from diagnoser.setup_checklist import (  # noqa: F401
    KEY_NEEDED, MAPPINGS_FOR, SetupStep, SetupSummary, StepButton, _cache_current, _has_gemini_key, build_checklist,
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
