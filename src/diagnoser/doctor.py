"""`diagnoser doctor`: check this machine's setup (PLAN §6, M0).

Agents may run it, so it prints only labels and counts. Lists of files go
to `.local/logs/doctor-*.txt`, which only the owner reads.
"""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from diagnoser import gates, winsys
from diagnoser.config import ConfigError, Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.layout import PROFILE, check_layout, is_junk
from diagnoser.paths import is_within, nfc

MANUAL_CHECKLIST = [
    "Claude Code: run /status in a session opened on this repo, and check that every deny rule is listed, "
    "including paths with spaces.",
    'Antigravity App: Settings > "Outside of folder file access policy" is Always Deny, and the rules in '
    ".local/guard/antigravity-app-rules.txt are entered under Global Permissions > Deny.",
    "Antigravity CLI: allowNonWorkspaceAccess stays off (the default), and /hooks lists diagnoser-guard.",
    "Drive for desktop: the data root and every streamed raw root are set to Available offline.",
    "Agent data settings: Claude's model-training setting and Antigravity's Enable Telemetry are off, "
    "confirmed on the page (`uv run diagnoser serve`).",
    "Laptop only: BitLocker (or Device Encryption) is on, with the recovery key in a password manager; "
    "a Windows Hello PIN and a short screen lock; Find my device on.",
]


@dataclass
class Check:
    status: str  # ok | warn | fail | info
    title: str
    detail: str = ""


def drive_mode(path: Path) -> str:
    """'stream' (Drive's virtual drive), 'mirror' (a mirrored My Drive folder), or 'local'."""
    parts = [p.lower() for p in Path(path).parts]
    drive = os.path.splitdrive(str(path))[0]
    label = winsys.volume_label(drive) if len(drive) == 2 else None
    if (label or "").lower() == "google drive" or ".shortcut-targets-by-id" in parts:
        return "stream"
    if "my drive" in parts:
        return "mirror"
    return "local"


def online_only_count(base: Path, limit: int = 100_000) -> int:
    n = 0
    for i, (dirpath, dirnames, filenames) in enumerate(os.walk(base)):
        dirnames[:] = [d for d in dirnames if not is_junk(d)]
        for name in filenames:
            if is_junk(name):
                continue
            try:
                attrs = getattr(os.stat(os.path.join(dirpath, name), follow_symlinks=False), "st_file_attributes", 0)
            except OSError:
                continue
            if attrs & winsys.ONLINE_ONLY_MASK:
                n += 1
        if i > limit:
            break
    return n


def _git_names(repo: Path) -> tuple[list[str], list[str]] | None:
    if not (repo / ".git").exists():
        return None
    try:
        tracked = subprocess.run(["git", "-C", str(repo), "ls-files", "-z"], capture_output=True, check=True).stdout
        hist = subprocess.run(
            ["git", "-C", str(repo), "log", "--all", "--format=", "--name-only", "-z"], capture_output=True, check=True
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    def split(b):
        return sorted({p for p in b.decode("utf-8", "replace").replace("\n", "\0").split("\0") if p})
    return split(tracked), split(hist)


def run_doctor(ctx: Context) -> tuple[list[Check], str]:
    checks: list[Check] = []
    details: list[str] = []
    try:
        cfg = ctx.load()
    except ConfigError as exc:
        checks.append(Check("fail", "Machine config", str(exc)))
        cfg = None
    else:
        if cfg is None:
            checks.append(Check("fail", "Machine config", "missing; run `uv run diagnoser init <data root>`"))
        else:
            checks.append(Check("ok", "Machine config", f"machine '{cfg.machine_id}', portable: {'yes' if cfg.portable else 'no'}"))

    if cfg is not None:
        _check_encryption(ctx, cfg, checks)
        checks.append(
            Check("ok", "Agent data settings", f"confirmed {cfg.agent_settings.confirmed_at}")
            if cfg.agent_settings.confirmed
            else Check("ok", "Agent data settings", "marked not used; agent read commands stay blocked")
            if cfg.agent_settings.not_used
            else Check("warn", "Agent data settings", "not confirmed; agent read commands refuse until the owner confirms on the page")
        )
        _check_key(checks)
        _check_ocr(checks)
        if cfg.data_root:
            _check_data(ctx, cfg, checks, details)

    _check_git(ctx, checks, details)

    from diagnoser.guard.rules import generate, rule_file_status

    gen = generate(ctx, cfg)
    for status, title, detail in rule_file_status(ctx, gen):
        checks.append(Check(status, title, detail))

    log_name = _write_details(ctx, checks, details)
    return checks, log_name


def _check_encryption(ctx: Context, cfg: MachineConfig, checks: list[Check]) -> None:
    st = gates.encryption_status(ctx, cfg)
    if st.ok:
        checks.append(Check("ok", "Disk encryption", st.describe()))
    elif cfg.portable:
        checks.append(Check("fail", "Disk encryption", st.describe() + "; this machine is portable, so real-data commands refuse"))
    else:
        checks.append(Check("warn", "Disk encryption", st.describe() + "; accepted risk on this desktop"))


def _check_ocr(checks: list[Check]) -> None:
    """RapidOCR, the local engine M1.3 checks Gemini with on scans."""
    from diagnoser.ocr import RapidOCREngine

    found = RapidOCREngine.installed()
    if found:
        checks.append(Check("ok", "OCR engine", f"RapidOCR {found}"))
    else:
        checks.append(Check("warn", "OCR engine", "RapidOCR not installed; run `uv sync`"))


def _check_key(checks: list[Check]) -> None:
    from diagnoser import keystore

    try:
        stored = keystore.has_gemini_key()
    except Exception as exc:  # a broken keyring backend
        checks.append(Check("warn", "Gemini API key", f"keyring unavailable ({type(exc).__name__})"))
        return
    checks.append(
        Check("ok", "Gemini API key", "stored in the system keyring")
        if stored
        else Check("warn", "Gemini API key", "not stored; run `uv run diagnoser set-gemini-key` in your own terminal")
    )


def _check_identities(root: Path) -> Check:
    """The scrubber's list: usable, names for every profile, and no field it would ignore. Tokens and counts only."""
    from diagnoser.scrub import FIELDS, load_identities

    from diagnoser.agent_scrub import for_agents

    title = "Scrubber list"
    try:
        people = load_identities(root / "private" / "identities.json")["profiles"]
    except UserError as exc:
        return Check("fail", title, f"{exc}. Commands that scrub refuse until then")
    try:
        for_agents(root)
    except UserError as exc:
        prefix = "no profiles listed; " if not people else ""
        return Check("fail", title, f"{prefix}{exc}. Commands that scrub refuse until then")
    profiles = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles", {})
    tokens = sorted({*people, *profiles})
    bare = [t if re.fullmatch(PROFILE, t) else "(not a token)" for t in tokens if not any(n.strip() for n in people.get(t, {}).get("names", []))]
    ignored = sum(1 for person in people.values() for f in person if f not in FIELDS)
    problems = [f"no names listed for profile {t}" for t in bare]
    if not tokens:
        problems.append("no profiles listed")
    if ignored:
        problems.append(f"{ignored} field(s) the scrubber doesn't know, so it ignores them (it reads {', '.join(FIELDS)})")
    return Check("warn", title, "; ".join(problems)) if problems else Check("ok", title, f"names for {len(tokens)} profile(s)")


def _check_birth_dates(root: Path) -> Check:
    """Warn for each profile without a usable birth date: a printed date of birth then reaches agents unmasked.

    Profile tokens only, through `redact()`.
    """
    from diagnoser.agent_scrub import birth_date
    from diagnoser.errors import redact

    title = "Birth dates"
    profiles = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles", {})
    missing = [t if re.fullmatch(PROFILE, t) else "(not a token)" for t, e in sorted(profiles.items()) if not birth_date(e)]
    if not missing:
        return Check("ok", title, f"set for {len(profiles)} profile(s), so a printed date of birth is masked")
    detail = (
        f"no birth date for profile {', '.join(missing)}; a printed date of birth reaches doc, query and context "
        "unmasked until it is set on the page (Setup, profile settings)"
    )
    return Check("warn", title, redact(detail))


def _exists_nfc(path: Path) -> bool:
    """Check whether `path` exists on disk, tolerating NFC/NFD normalization differences in path segments."""
    if path.exists():
        return True
    missing_parts: list[str] = []
    cur = path
    while not cur.exists():
        parent = cur.parent
        if parent == cur:
            return False
        missing_parts.append(cur.name)
        cur = parent
    for part in reversed(missing_parts):
        want = os.path.normcase(nfc(part))
        try:
            names = os.listdir(cur)
        except OSError:
            return False
        match = next((n for n in names if os.path.normcase(nfc(n)) == want), None)
        if match is None:
            return False
        cur = cur / match
    return cur.exists()


def _check_data(ctx: Context, cfg: MachineConfig, checks: list[Check], details: list[str]) -> None:
    root = cfg.data_root
    rep = check_layout(root)
    if rep.root_missing:
        checks.append(Check("fail", "Data root", "doesn't exist on this machine (is Drive syncing it?)"))
    else:
        status = "ok" if rep.ok and not (rep.warnings or rep.our_tmp) else ("fail" if not rep.ok else "warn")
        checks.append(Check(status, "Allowed names", rep.summary()))
        details += ["== Data root: allowed names ==", rep.details(), ""]

        ident = _check_identities(root)
        checks.append(ident)
        if ident.status != "fail":
            checks.append(_check_birth_dates(root))

    _check_backup(ctx, cfg, checks)
    _check_schema(ctx, checks)

    # Drive mode and offline availability.
    places = [("data root", root)] + [(f"raw root {t}", p) for t, p in sorted(cfg.raw_roots.items())]
    for label, path in places:
        mode = drive_mode(path)
        if not path.is_dir():
            checks.append(Check("fail", f"Drive: {label}", f"{mode}; not reachable"))
            continue
        n = online_only_count(path)
        if n:
            checks.append(Check("fail", f"Drive: {label}", f"{mode}; {n} file(s) online-only; set it Available offline"))
        else:
            note = "streams; keep it Available offline" if mode == "stream" else mode
            checks.append(Check("ok", f"Drive: {label}", note))

    # No managed folder inside a raw root, and no raw root inside the data root.
    bad = []
    for token, raw in sorted(cfg.raw_roots.items()):
        if is_within(root, raw):
            bad.append(f"the data root is inside raw root {token}")
        if is_within(raw, root):
            bad.append(f"raw root {token} is inside the data root")
        if is_within(ctx.app_data, raw):
            bad.append(f"the app-data folder is inside raw root {token}")
        if is_within(ctx.repo, raw):
            bad.append(f"the repo is inside raw root {token}")
    if is_within(root, ctx.repo):
        bad.append("the data root is inside the repo")
    checks.append(Check("fail", "Folder containment", "; ".join(bad)) if bad else Check("ok", "Folder containment", "no managed folder inside a raw root"))

    # [inventory] exclude: each path should be inside a raw root or the Genome reports folder.
    if cfg.exclude or cfg.exclude_patterns:
        homes = [*cfg.raw_roots.values(), *([cfg.genome_reports] if cfg.genome_reports else [])]
        outside = sum(1 for x in cfg.exclude if not any(is_within(x, h) for h in homes))
        absent = sum(1 for x in cfg.exclude if not _exists_nfc(x))
        problems = []
        if outside:
            problems.append(f"{outside} outside every raw root and the Genome reports, so they do nothing")
        if absent:
            problems.append(f"{absent} not on this machine")
        n_paths, n_pats = len(cfg.exclude), len(cfg.exclude_patterns)
        if n_paths and n_pats:
            head = f"{n_paths} path(s), {n_pats} pattern(s)"
        elif n_pats:
            head = f"{n_pats} pattern(s)"
        else:
            head = f"{n_paths} path(s)"
        checks.append(
            Check("warn", "Inventory excludes", f"{head}: " + "; ".join(problems))
            if problems
            else Check("ok", "Inventory excludes", f"{head}, skipped by the inventory and backup")
        )


def _check_schema(ctx: Context, checks: list[Check]) -> None:
    """The cache's layout against this code's: a mismatch means one machine was updated and the other wasn't."""
    from diagnoser import rebuild, versioning

    skew = versioning.cache_skew(ctx.cache_db, rebuild.SCHEMA_VERSION)
    if skew:
        checks.append(Check("warn", "Database version", versioning.skew_notice(skew).replace("The local database", "the local database")))


def _check_backup(ctx: Context, cfg: MachineConfig, checks: list[Check]) -> None:
    """The last backup's age (the shared record, or this machine's own) and the keys it encrypts to. Counts and tokens only."""
    from diagnoser import backup
    from diagnoser.errors import redact

    title = "Backup"
    keys = backup.effective_recipients(cfg)
    waiting = len(backup.unconfirmed_recipients(cfg))
    key_note = f"{len(keys)} key(s) in use" + (
        f", {waiting} more only in the shared file: confirm it on Setup under Encrypted backup if it is yours" if waiting else ""
    )
    status = backup.last_status(ctx)
    if status is None:
        if keys:
            hint = "run a backup from the page, or `uv run diagnoser backup <folder>`"
        else:
            hint = "then run a backup from the page" if waiting else "make one on Setup under Encrypted backup, or run `uv run diagnoser backup --new-key` in your own terminal"
        checks.append(Check("warn", title, redact(f"no backup recorded on any machine ({key_note}); {hint}")))
        return
    days = backup.backup_age_days(status)
    where = "the shared record" if status["source"] == "shared" else "this machine's own record"
    machine = f"machine '{status['machine']}', " if status["machine"] else ""
    detail = f"last backup {days} day(s) ago ({machine}{status['files']} file(s), from {where}); {key_note}"
    if status["not_imported"]:
        detail += f"; {status['not_imported']} file(s) in it couldn't be imported (Setup, Encrypted backup, names them on the computer that made it)"
    if days > backup.STALE_DAYS:
        checks.append(Check("warn", title, redact(f"{detail}; older than {backup.STALE_DAYS} days, so back up again")))
    elif not keys:
        checks.append(Check("warn", title, redact(f"{detail}; no key in use here, so the next backup refuses until one is confirmed or added")))
    else:
        checks.append(Check("warn" if status["not_imported"] else "ok", title, redact(detail)))


def _check_git(ctx: Context, checks: list[Check], details: list[str]) -> None:
    from diagnoser.guard.precommit import path_reason

    names = _git_names(ctx.repo)
    if names is None:
        checks.append(Check("info", "Data in git", "not a git checkout"))
        return
    tracked, history = names
    bad_tracked = [(p, r) for p in tracked if (r := path_reason(p))]
    bad_history = [(p, r) for p in history if (r := path_reason(p)) and p not in tracked]
    if bad_tracked or bad_history:
        checks.append(Check("fail", "Data in git", f"{len(bad_tracked)} tracked file(s), {len(bad_history)} more in history"))
        details += ["== Data in git ==", *[f"  {p}: {r}" for p, r in bad_tracked + bad_history], ""]
    else:
        checks.append(Check("ok", "Data in git", f"none in {len(tracked)} tracked files or history"))


def _write_details(ctx: Context, checks: list[Check], details: list[str]) -> str:
    ctx.logs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"doctor-{stamp}.txt"
    lines = [f"[{c.status}] {c.title}: {c.detail}" for c in checks] + [""] + details
    (ctx.logs_dir / name).write_text("\n".join(lines) + "\n", encoding="utf-8")
    return name


def format_report(checks: list[Check], log_name: str) -> tuple[str, int]:
    width = max(len(c.title) for c in checks)
    lines = ["Diagnoser doctor"]
    lines += [f"  [{c.status:<4}] {c.title:<{width}}  {c.detail}" for c in checks]
    lines += ["", "Manual checklist (doctor can't check these):"]
    lines += [f"  - {item}" for item in MANUAL_CHECKLIST]
    fails = sum(c.status == "fail" for c in checks)
    warns = sum(c.status == "warn" for c in checks)
    lines += ["", f"{fails} failure(s), {warns} warning(s). Details: .local/logs/{log_name}"]
    return "\n".join(lines), (1 if fails else 0)
