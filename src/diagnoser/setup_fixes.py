"""What Setup says when something goes wrong: messages redacted for the page, and the links that fix them."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from diagnoser import scrub
from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError, redact
from diagnoser.serve.page_words import page_words


_API_KEY_RE = re.compile(r"AIza[A-Za-z0-9_-]{10,}")


@dataclass(frozen=True)
class FixAction:
    label: str
    href: str
    method: str = "get"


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
