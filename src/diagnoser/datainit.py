"""`diagnoser init <root>`: create the data-root layout and this machine's config."""

from __future__ import annotations

import json
from itertools import count
from pathlib import Path

from diagnoser import winsys
from diagnoser.config import MACHINE_ID_RE, ConfigError, Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.layout import MANAGED, LayoutReport, check_layout, cleanup_our_tmp
from diagnoser.paths import atomic_write_text, is_within

PROFILES_TEMPLATE = """\
# Profiles: token -> display name, raw roots, and the verified emails allowed to log.
# Display names appear only on the local page, never in command output.
#
# [profiles.pa]
# display_name = ""
# brief_name = ""             # the name printed on the doctor brief, if not the display name
# birth_date = 1970-01-01     # printed on the doctor brief (a TOML date, YYYY-MM-DD)
# birth_year = 0
# sex = ""
# raw_roots = ["r1"]          # tokens from .local/machine.toml [raw_roots]
# emails = [""]                # verified Form responder emails for this person
# can_log_for = ["pa"]         # profiles this person may log for (the owner: all)
# genome_sample = ""           # this person's folder in the Genome reports folder, if any
# garmin = true                # on one profile only: the person whose export it is
"""

SKELETONS = {
    ("private", "profiles.toml"): PROFILES_TEMPLATE,
    ("private", "identities.json"): json.dumps({"version": 1, "profiles": {}}, indent=2) + "\n",
    ("private", "inventory.json"): json.dumps({"version": 1, "documents": {}}, indent=2) + "\n",
    ("mappings", "loinc_map.json"): "{}\n",
    ("mappings", "aliases.json"): "{}\n",
}


def is_untouched_skeleton(root: Path, rel: str) -> bool:
    """Whether `root/rel` is a file `init_root` wrote and nobody has changed since, so replacing it loses nothing."""
    parts = tuple(rel.split("/"))
    text = SKELETONS.get(parts) if len(parts) == 2 else None
    if text is None:
        return False
    try:
        return (root / rel).read_bytes() == text.encode("utf-8")
    except OSError:
        return False


def check_root(ctx: Context, root: Path) -> MachineConfig | None:
    """Refuse a data root `init_root` would refuse, writing nothing; returns this machine's config, if it has one."""
    if not root.is_absolute():
        raise UserError("give the data root as an absolute path")
    try:
        cfg = ctx.load()
    except ConfigError as exc:
        raise UserError(str(exc)) from None
    if cfg is not None and cfg.data_root is not None and not (is_within(root, cfg.data_root) and is_within(cfg.data_root, root)):
        raise UserError("machine.toml already points at a different data root; edit it by hand to move it")
    if is_within(root, ctx.repo):
        raise UserError("the data root can't be inside the repo, where git would see it")
    if is_within(root, ctx.app_data):
        raise UserError("the data root can't be inside the app-data folder")
    if cfg is not None:
        for token, raw in cfg.raw_roots.items():
            if is_within(root, raw) or is_within(raw, root):
                raise UserError(f"the data root and raw root {token} can't contain each other")
    if root.exists() and not root.is_dir():
        raise UserError("the data root exists and isn't a folder")
    return cfg


def _same(a: Path, b: Path) -> bool:
    return is_within(a, b) and is_within(b, a)


def check_records(ctx: Context, root: Path, records: Path, cfg: MachineConfig | None) -> None:
    """Refuse a papers folder `init --records` can't add, writing nothing. The setup file shows these words as they are."""
    if not records.is_absolute() or not records.is_dir():
        raise UserError("the papers folder must be a folder that already exists, given as an absolute path")

    def overlaps(other: Path) -> bool:
        return is_within(records, other) or is_within(other, records)

    if overlaps(root):
        raise UserError("the papers folder and Diagnoser's own data folder can't contain each other; choose a folder that holds only your papers")
    if overlaps(ctx.repo) or overlaps(ctx.app_data):
        raise UserError("the papers folder can't contain Diagnoser itself or be inside it; choose a folder that holds only your papers")
    for raw in cfg.raw_roots.values() if cfg else ():
        if overlaps(raw) and not _same(records, raw):
            raise UserError("the papers folder can't contain a papers folder that is already set, or be inside one")


def init_root(
    ctx: Context, root: Path, machine_id: str | None = None, records: Path | None = None
) -> tuple[LayoutReport, list[str]]:
    """Create the layout under `root` (never overwriting) and write machine.toml if absent.

    `records` is a folder of papers to add as a raw root; one that is already there is left alone.
    """
    if not root.is_absolute():
        raise UserError("give the data root as an absolute path")
    if machine_id is not None and not MACHINE_ID_RE.match(machine_id):
        raise UserError("--machine-id must be lowercase letters, digits and '-', such as 'desktop'")
    cfg = check_root(ctx, root)
    if records is not None:
        check_records(ctx, root, records, cfg)

    notes: list[str] = []
    root.mkdir(parents=True, exist_ok=True)
    for name in MANAGED:
        (root / name).mkdir(exist_ok=True)
    (root / "inbox" / "phone").mkdir(exist_ok=True)
    (root / "imports" / "phone").mkdir(exist_ok=True)
    for (folder, name), text in SKELETONS.items():
        path = root / folder / name
        if not path.exists():
            atomic_write_text(path, text)

    if cfg is None:
        portable = winsys.has_battery()
        cfg = MachineConfig(
            machine_id=machine_id or ("laptop" if portable else "desktop"),
            portable=portable,
            data_root=root,
        )
        ctx.save(cfg)
        notes.append(
            f"Wrote .local/machine.toml: machine '{cfg.machine_id}', portable = {str(cfg.portable).lower()}"
            + (" (Windows reports a battery)" if portable else "")
            + ("." if records else ". Add raw roots there by hand.")
        )
    elif cfg.data_root is None:
        cfg.data_root = root
        if machine_id:
            cfg.machine_id = machine_id
        ctx.save(cfg)
        notes.append("Set data_root in .local/machine.toml.")
    elif machine_id and machine_id != cfg.machine_id:
        notes.append("machine.toml already names this machine; edit it by hand to rename it.")

    if records is not None and not any(_same(records, raw) for raw in cfg.raw_roots.values()):
        token = next(t for n in count(1) if (t := f"r{n}") not in cfg.raw_roots)
        cfg.raw_roots[token] = records
        ctx.save(cfg)
        notes.append(f"Added the papers folder as raw root {token}.")

    rep = check_layout(root)
    removed = cleanup_our_tmp(root, rep)
    if removed:
        notes.append(f"Removed {removed} interrupted write(s).")
    return rep, notes
