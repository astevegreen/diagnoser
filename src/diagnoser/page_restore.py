"""Restoring a backup from the page, for people who don't use a terminal (the routes are in `serve/backup_page.py`).

`backup.run_restore` does the restoring, with every check it makes for `diagnoser restore`. What differs is where it
writes. The page serves a computer that already has a data root, so the backup is unpacked into a new folder beside it
and trades places with it only when everything has checked out:

- The records already here are never merged with, overwritten or deleted. Their folder is renamed to
  `<name> (set aside <date> <time>)`, and only after the owner chose that. A data root that holds nothing but `init`'s
  untouched starter files is replaced without keeping a copy.
- Until the renames, nothing the app reads has changed. If a later one fails, the earlier ones are undone.
- `.local/restore.json` (folders and the public key; never the secret) says what was under way, so `recover`, when the
  server next starts, undoes a restore that was cut short, or finishes one whose folders had already traded places.
  `.local/restore.lock` stays open while a restore runs: Windows then refuses to delete it, which tells a second server
  that the restore is alive.
- Agents must not read the new folders either, so they join machine.toml's denied paths before anything is written there.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import shutil
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

from diagnoser import backup
from diagnoser.config import ConfigError, Context, MachineConfig
from diagnoser.datainit import SKELETONS
from diagnoser.errors import UserError
from diagnoser.layout import BAD, RULES, is_junk
from diagnoser.paths import atomic_write_text, is_within
from diagnoser.serve.tasks import TaskCancelled

JOURNAL = "restore.json"
LOCK = "restore.lock"
SCRATCH = "restore-tmp"  # under .local/: where the unpacking keeps the machine.toml it writes, which is then dropped
_NOT_RECORDS = ("locks", "refcache")  # made or fetched again, so they hold nothing to keep
_WAITS = (0.0, 0.2, 0.5, 1.0, 2.0)  # a virus scanner or Drive can hold a folder for a moment


# ---- what the owner is shown -------------------------------------------------------


def typed_path(text: str) -> Path | None:
    """A path as typed or pasted (Explorer's "Copy as path" adds quotes), or None when it isn't a full path.
    Every path a person gives these pages goes through here."""
    cleaned = (text or "").strip().strip('"').strip()
    path = Path(cleaned)
    return path if cleaned and "\0" not in cleaned and path.is_absolute() else None


def find_archives(place: Path) -> list[Path]:
    """The backups at `place`: the file itself, or those in the folder, newest first."""
    try:
        if place.is_file():
            return [place] if place.name.lower().endswith(".tar.age") else []
        found = [p for p in place.iterdir() if p.name.lower().endswith(".tar.age") and p.is_file()]
        return sorted(found, key=lambda p: (p.stat().st_mtime, p.name), reverse=True)
    except OSError:
        return []


@dataclass
class Holdings:
    """What a data root or a backup holds, as counts and dates."""

    files: int = 0
    documents: int = 0  # reviewed documents
    entry_days: int = 0  # days with typed entries (check-ins, medicines, ...), per person
    people: int = 0
    last_entry: str = ""  # the newest day with an entry
    last_change: str = ""  # the day of a data root's newest file, or the day a backup was made


def _holdings(rels: list[str], last_change: str) -> Holdings:
    """`rels` are paths relative to a data root."""
    parts = [r.split("/") for r in rels]
    days = {(p[1], p[3].removesuffix(".jsonl")[-10:]) for p in parts if p[0] == "events" and len(p) == 4 and p[3].endswith(".jsonl")}
    return Holdings(
        files=len(rels),
        documents=sum(1 for p in parts if p[0] == "verified" and p[-1].endswith(".json")),
        entry_days=len(days),
        people=len({p[1] for p in parts if p[0] in ("verified", "staging", "events") and len(p) >= 3}),
        last_entry=max((d for _, d in days), default=""),
        last_change=last_change,
    )


def records_in(root: Path) -> list[str]:
    """The files in a data root an owner would miss: not junk, `init`'s untouched starter files, locks or refcache."""
    return [r for r in backup._files_in(root, True) if r.split("/")[0] not in _NOT_RECORDS]


def here(root: Path) -> Holdings:
    rels = records_in(root)
    newest = 0.0
    for r in rels:
        try:
            newest = max(newest, (root / r).stat().st_mtime)
        except OSError:
            pass
    return _holdings(rels, date.fromtimestamp(newest).isoformat() if newest else "")


def in_backup(counts: dict) -> Holdings:
    """Counted as `here` counts a data root: without `init`'s untouched starter files."""
    starters = {"data/" + "/".join(parts): hashlib.sha256(text.encode("utf-8")).hexdigest() for parts, text in SKELETONS.items()}
    names = [n.removeprefix("data/") for n in counts["names"] if n.startswith("data/") and starters.get(n) != counts["hashes"][n]]
    return _holdings([n for n in names if n.split("/")[0] not in _NOT_RECORDS], counts["created"])


def not_in_backup(root: Path, counts: dict) -> int:
    """How many files of records here the backup lacks or holds otherwise: what a restore would leave in the set-aside
    folder only. The note of the backup itself, written after it was made, doesn't count; a file that can't be read does."""
    apart = 0
    for rel in records_in(root):
        if rel == f"private/{backup.SHARED_FILE}":
            continue
        try:
            same = hashlib.sha256((root / rel).read_bytes()).hexdigest() == counts["hashes"].get(f"data/{rel}")
        except OSError:
            same = False
        apart += not same
    return apart


def look(archive: Path, identity, tick=None) -> dict:
    """Decrypt the whole archive and check every file, writing nothing: `backup --check`, with the counts kept."""
    counts = backup._read_archive(archive, identity, tick=tick)
    unknown = 0
    for name in counts["names"]:
        if name.startswith("data/"):
            top, *rest = name.removeprefix("data/").split("/")
            stray = is_junk(rest[-1]) or rest[-1].lower().endswith(".tmp")  # what `check_layout` only warns about, a backup may hold
            if not stray and RULES[top](tuple(rest), False) == BAD:
                unknown += 1
    if unknown:
        raise backup.ArchiveRefused(f"the archive holds {unknown} file(s) this version of Diagnoser doesn't know", "newer")
    return {**counts, "stamp": _stamp(archive)}


def _stamp(archive: Path) -> tuple[int, int]:
    try:
        st = archive.stat()
    except OSError:
        raise UserError("The backup file isn't there any more. Plug its disk in, then start again. Nothing was changed.") from None
    return st.st_size, st.st_mtime_ns


def plain(exc: UserError) -> str:
    """A refusal in words for someone who has never heard of an archive."""
    why = getattr(exc, "why", "")
    if why == "key":
        return (
            "This key doesn't open that backup, or the start of the file is damaged: the two look the same from here. Nothing was changed. "
            "Check that you pasted the whole key. If you have made more than one backup key, try the others: a backup opens only with a key "
            "that was in use when it was made. If none opens it, copy the file from its disk again, or try an older backup."
        )
    if why == "damaged":
        return (
            "That backup file is damaged or incomplete. Nothing was changed. If you copied it from another disk, "
            "copy it again and wait until the copy is done. Otherwise try an older backup."
        )
    if why == "newer":
        return (
            "That backup was made by a newer version of Diagnoser than the one on this computer. Nothing was changed. "
            "Update Diagnoser first, then restore."
        )
    if why == "foreign":
        return "That file opened, but it isn't a Diagnoser backup. Nothing was changed. Choose another file."
    text = str(exc)
    return text[:1].upper() + text[1:]


# ---- the restore -------------------------------------------------------------------


@dataclass
class Outcome:
    kept: str = ""  # the set-aside folder's name, when the records that were here are kept
    papers: int = 0
    papers_left: list[str] = field(default_factory=list)  # tokens this computer keeps reading from the folder it had
    papers_missing: list[str] = field(default_factory=list)  # tokens in the backup that no folder here stands for
    key_added: bool = False
    key_unused: bool = False


def _move(src: Path, dest: Path) -> None:
    for n, wait in enumerate(_WAITS, start=1):
        time.sleep(wait)
        try:
            os.rename(src, dest)
            return
        except OSError:
            if n == len(_WAITS):
                raise


def holds_papers(folder: Path) -> bool:
    """Whether this computer's own papers folder is in use. One that can't be read in full (a protected folder at the top
    of a disk, say) counts as in use, so it keeps its place."""
    try:
        return folder.is_dir() and bool(backup._files_in(folder, False))
    except (OSError, UserError):
        return True


def _deny(ctx: Context, add: list[Path], drop: list[Path] = []) -> None:
    """Keep agents out of `add`, and forget those of `drop` that are gone. The deny rules in the agents' own settings are
    written again only where the owner has applied them (`diagnoser guard --apply`)."""
    from diagnoser.guard import rules

    cfg = ctx.require()
    denied = [p for p in cfg.extra_denied if not (p in drop and not p.exists())]
    denied += [p for p in add if p not in denied]
    if denied != cfg.extra_denied:
        cfg.extra_denied = denied
        ctx.save(cfg)
    if (ctx.guard_dir / "applied.json").is_file():
        python = Path(sys.executable).with_name("python.exe")  # the page may run under pythonw, which gives a hook no output
        rules.apply_project(ctx, rules.generate(ctx, cfg, python if python.is_file() else None))


def _paths(plan: dict, *keys: str) -> list[Path]:
    return [Path(plan[k]) for k in keys if plan[k]]


def _clean(ctx: Context, plan: dict) -> bool:
    """Remove the unfinished copy and the notes of it; False when some of the copy stays."""
    copies = _paths(plan, "staging", "raw_staging")
    for folder in (*copies, ctx.local / SCRATCH):
        shutil.rmtree(folder, ignore_errors=True)
    if any(folder.exists() for folder in copies):
        return False
    try:
        _deny(ctx, [], drop=[*copies, *_paths(plan, "aside", "extra")])
    except (OSError, ValueError, ConfigError):
        pass  # a rule too many keeps agents out of more, never less
    (ctx.local / JOURNAL).unlink(missing_ok=True)
    return True


def _put_back(ctx: Context, plan: dict) -> None:
    """Undo the first rename. A save made in between starts a new folder there; it is moved out of the way, not deleted."""
    root, aside, extra = Path(plan["root"]), Path(plan["aside"]), Path(plan["extra"])
    if root.exists():
        n = 1
        while extra.exists():  # from an earlier try
            n += 1
            extra = extra.with_name(f"{Path(plan['extra']).name} {n}")
        if n > 1:
            _deny(ctx, [extra])  # the first name is denied since before the restore began
        _move(root, extra)
    _move(aside, root)


def _extras(plan: dict) -> str:
    """Names the folders `_put_back` made, for the owner."""
    if not plan["extra"]:
        return ""
    first = Path(plan["extra"])
    try:
        names = sorted(p.name for p in first.parent.iterdir() if p.name.startswith(first.name))
    except OSError:
        return ""
    if not names:
        return ""
    return " What was saved while it ran is not in your records: it is in " + " and ".join(f'"{n}"' for n in names) + ", next to the data folder."


def _swap(ctx: Context, plan: dict) -> None:
    root, staging = Path(plan["root"]), Path(plan["staging"])
    if plan["aside"]:
        _move(root, Path(plan["aside"]))
    try:
        _move(staging, root)
        if plan["raw_staging"]:
            try:
                _move(Path(plan["raw_staging"]), Path(plan["raw_to"]))
            except OSError:
                _move(root, staging)
                raise
    except OSError:
        if plan["aside"]:
            _put_back(ctx, plan)
        raise


def _write_journal(ctx: Context, plan: dict) -> None:
    atomic_write_text(ctx.local / JOURNAL, json.dumps(plan, indent=2) + "\n")


def _is_empty(root: Path) -> bool:
    """No records in this data root, for certain: any doubt keeps the folder."""
    try:
        return not records_in(root)
    except (OSError, ValueError, UserError):
        return False


def _settle(ctx: Context, plan: dict) -> Outcome:
    """After the folders traded places: this computer's settings. Safe to run again."""
    if not plan["swapped"]:
        plan["swapped"] = True
        _write_journal(ctx, plan)
    out = Outcome(papers=plan["papers"], papers_left=plan["papers_left"], papers_missing=plan["papers_missing"])
    if plan["raw_staging"] and Path(plan["raw_staging"]).exists():
        _move(Path(plan["raw_staging"]), Path(plan["raw_to"]))  # cut short between the last two renames
    cfg = ctx.require()
    cfg.raw_roots.update({t: Path(p) for t, p in plan["raw_roots"].items()})
    if not cfg.backup_recipients:
        cfg.backup_recipients.append(plan["public"])  # as `diagnoser restore` does: its secret was just pasted
        out.key_added = True
    out.key_unused = plan["public"] not in cfg.backup_recipients
    ctx.save(cfg)
    for aside in _paths(plan, "aside"):
        if plan["starter_only"] and _is_empty(aside):
            shutil.rmtree(aside, ignore_errors=True)
        else:
            out.kept = aside.name
    made = _paths(plan, "aside", "extra", "raw_to")
    # A papers folder this computer no longer reads stays closed to agents, there or not: its disk may only be unplugged.
    closed = [Path(p) for p in plan["old_roots"]]
    drop = [p for p in (*made, *_paths(plan, "staging", "raw_staging")) if p not in closed]
    _deny(ctx, [*(p for p in made if p.exists()), *closed], drop=drop)
    shutil.rmtree(ctx.local / SCRATCH, ignore_errors=True)
    (ctx.local / JOURNAL).unlink(missing_ok=True)
    return out


def _room_for(folder: Path, need: int) -> None:
    try:
        free = shutil.disk_usage(folder).free
    except OSError:
        return
    if free < need + 50_000_000:
        raise UserError(
            f"There isn't enough room on the disk: the backup needs {need / 1_000_000:.0f} MB and {free / 1_000_000:.0f} MB is free. "
            "Nothing was changed. Make room, then try again."
        )


def _papers_folder(cfg: MachineConfig, raw_to: Path, tokens: list[str]) -> dict[str, str]:
    """Check the folder for the papers; returns the raw roots to point into it. A folder here that holds papers keeps its token."""
    if raw_to.is_symlink() or raw_to.is_junction() or (raw_to.exists() and (not raw_to.is_dir() or any(raw_to.iterdir()))):
        raise UserError("The folder for the papers isn't empty. Choose a new folder. Nothing was changed.")
    if not raw_to.parent.is_dir():
        raise UserError("The folder for the papers has to be inside a folder that exists. Check how it is spelled. Nothing was changed.")
    pointed = {t: str(raw_to / t) for t in tokens if t not in cfg.raw_roots or not holds_papers(cfg.raw_roots[t])}
    for token, folder in cfg.raw_roots.items():
        if token not in pointed and (is_within(raw_to, folder) or is_within(folder, raw_to)):
            raise UserError("The folder for the papers overlaps a papers folder this computer already uses. Choose another. Nothing was changed.")
    return pointed


def restore(ctx: Context, archive: Path, identity, counts: dict, *, raw_to: Path | None, set_aside: bool, tick=None) -> Outcome:
    """Restore `archive`, whose `counts` `look` gave, in place of this computer's data root. See the module's notes.

    `raw_to` is a new folder for the papers (the raw roots' files), or None to leave them out."""
    if (ctx.local / JOURNAL).is_file():  # an earlier one that couldn't tidy up
        notice = recover(ctx)
        raise UserError(notice[1] if notice else "A restore is already running. Wait until it is done. Nothing was changed.")
    cfg = ctx.require()
    root = cfg.data_root
    if _stamp(archive) != counts["stamp"]:
        raise UserError("The backup file changed since you looked inside it. Start again. Nothing was changed.")
    if not counts["raw"]:
        raw_to = None
    if raw_to is not None and any(is_within(raw_to, p) or is_within(p, raw_to) for p in (root, ctx.repo, ctx.app_data)):
        raise UserError("The folder for the papers can't be inside Diagnoser's own folders, or around them. Choose another. Nothing was changed.")
    backup.restore_targets(ctx, root, raw_to)
    if root.parent == root or root.is_symlink() or root.is_junction() or not root.parent.is_dir():
        raise UserError(
            "Diagnoser's data folder is a whole disk, a link, or on a disk that isn't there, so this page can't restore into it. Nothing was changed."
        )
    starter_only = not records_in(root)
    if not starter_only and not set_aside:
        raise UserError("This computer already holds records. Choose to set them aside, or leave everything as it is. Nothing was changed.")
    pointed = _papers_folder(cfg, raw_to, counts["raw_tokens"]) if raw_to is not None else {}
    data, papers = counts["bytes"] - counts["raw_bytes"], counts["raw_bytes"] if raw_to is not None else 0
    same_disk = raw_to is not None and raw_to.drive.lower() == root.drive.lower()
    _room_for(root.parent, data + (papers if same_disk else 0))
    if raw_to is not None and not same_disk:
        _room_for(raw_to.parent, papers)

    tag = secrets.token_hex(3)
    aside = root.with_name(f"{root.name} (set aside {datetime.now().strftime('%Y-%m-%d %H.%M.%S')})") if root.exists() else None
    staging = root.with_name(f"restoring-{tag}")  # short, so a deep file stays inside Windows' path limit
    raw_staging = raw_to.with_name(f"restoring-{tag}-papers") if raw_to is not None else None
    plan = {
        "root": str(root), "aside": str(aside or ""), "extra": f"{aside} extra" if aside else "", "staging": str(staging),
        "raw_to": str(raw_to or ""), "raw_staging": str(raw_staging or ""),
        "raw_roots": pointed, "old_roots": [str(cfg.raw_roots[t]) for t in pointed if t in cfg.raw_roots],
        "public": str(identity.to_public()), "papers": counts["raw"] if raw_to is not None else 0,
        "papers_left": [t for t in counts["raw_tokens"] if raw_to is not None and t not in pointed],
        "papers_missing": [] if raw_to is not None else [t for t in counts["raw_tokens"] if t not in cfg.raw_roots],
        "starter_only": starter_only and not set_aside, "swapped": False,
    }
    ctx.local.mkdir(parents=True, exist_ok=True)
    try:
        (ctx.local / LOCK).unlink(missing_ok=True)  # refused while another restore holds it open
        lock = open(ctx.local / LOCK, "w", encoding="utf-8")
    except OSError:
        raise UserError("A restore is already running. Wait until it is done. Nothing was changed.") from None
    with lock:
        _unpack_and_swap(ctx, plan, archive, identity, tick)
        try:
            return _settle(ctx, plan)
        except (OSError, ValueError, UserError, ConfigError) as exc:
            raise UserError(
                f"The records are restored, but this computer's settings couldn't be saved ({type(exc).__name__}). Don't restore again. "
                "Press Stop Diagnoser, then open it again: it finishes the settings."
            ) from None


def _unpack_and_swap(ctx: Context, plan: dict, archive: Path, identity, tick) -> None:
    """The part that can fail. It leaves the new records in place, or everything as it was."""
    raw_to = Path(plan["raw_to"]) if plan["raw_to"] else None
    swapping = False
    try:
        _write_journal(ctx, plan)
        try:
            _deny(ctx, _paths(plan, "staging", "raw_staging", "aside", "extra"))
        except (OSError, ValueError, ConfigError):
            raise UserError("The list of folders AI tools may not read couldn't be updated, so nothing was restored.") from None
        shutil.rmtree(ctx.local / SCRATCH, ignore_errors=True)
        apart = Context(repo=ctx.repo, app_data=ctx.app_data, home=ctx.home, local=ctx.local / SCRATCH)
        _msg, ok = backup.run_restore(
            apart, archive, Path(plan["staging"]), identity,
            raw_to=Path(plan["raw_staging"]) if plan["raw_staging"] else None, skip_raw=not plan["raw_staging"], tick=tick,
        )
        if not ok:
            raise backup.ArchiveRefused("the restored files don't fit this version of Diagnoser", "newer")
        if tick is not None:
            tick(1.0)  # the last moment to cancel
        if raw_to is not None and raw_to.exists():
            raw_to.rmdir()  # it was empty; this refuses if a file arrived since
        swapping = True
        _swap(ctx, plan)
    except BaseException as exc:
        if plan["aside"] and Path(plan["aside"]).exists():  # the undo failed too: the journal stays, for the next start
            raise UserError(
                "The restore stopped halfway, and your records couldn't be moved back to their place yet. They are safe, in the folder "
                f"called \"{Path(plan['aside']).name}\". Press Stop Diagnoser, then open it again: it sorts this out."
            ) from None
        left = _extras(plan) + ("" if _clean(ctx, plan) else " Part of the unfinished copy couldn't be deleted yet; Diagnoser tries again when it next starts.")
        if isinstance(exc, TaskCancelled):
            raise TaskCancelled(f"Restore cancelled. Your records are as they were.{left}") from None
        if isinstance(exc, OSError):
            busy = " A file in the data folder may be open in another program: close it, or restart the computer, then try again." if swapping else ""
            raise UserError(f"The restore couldn't finish ({type(exc).__name__}). Your records are as they were.{busy}{left}") from None
        if isinstance(exc, UserError):
            raise UserError(f"{plain(exc)} Your records are as they were.{left}") from None
        raise


def recover(ctx: Context) -> tuple[str, str] | None:
    """When the server starts: undo or finish a restore that was cut short. Returns a notice for the owner, or None."""
    if not (ctx.local / JOURNAL).is_file():
        return None
    try:
        (ctx.local / LOCK).unlink(missing_ok=True)
    except OSError:
        return None  # another server is restoring right now
    try:
        plan = json.loads((ctx.local / JOURNAL).read_text(encoding="utf-8"))
        root, staging = Path(plan["root"]), Path(plan["staging"])
        aside = Path(plan["aside"]) if plan["aside"] else None
        if plan["swapped"] or (root.exists() and not staging.exists() and (aside is None or aside.exists())):
            _settle(ctx, plan)
            return "ok", "The restore was cut short just before its last step, and is finished now. Press Update database on Setup."
        if aside is not None and aside.exists():
            _put_back(ctx, plan)
        cleaned = _clean(ctx, plan)
    except (OSError, ValueError, KeyError, TypeError, UserError, ConfigError):
        return "warn", (
            "A restore was cut short, and Diagnoser couldn't tidy up after it. Your records haven't been deleted: if a folder next to the "
            "data folder has \"set aside\" in its name, they are in there. Close other programs, then stop Diagnoser and open it again."
        )
    return "warn", (
        "The last restore was cut short, so nothing was restored and your records are as they were. Start it again when you are ready."
        + _extras(plan) + ("" if cleaned else " Part of the unfinished copy couldn't be deleted yet; Diagnoser tries again when it next starts.")
    )
