"""`diagnoser backup <dest>`: an age-encrypted archive on an external disk (PLAN §4.4, owner 12a).

- It runs the importers `import` runs first (Garmin, FHIR, Genome, phone, through
  `cli.run_imports`), so phone responses, FHIR bundles and Garmin exports waiting
  in inbox/ are in the archive as imported results. An import that fails hard
  refuses the backup, with nothing archived.
- A file the importers couldn't take (an unmatched bundle, a stray file) doesn't stop
  it (docs/decisions, 21, which changes owner decision 12a). The file is archived in
  inbox/ as it is, and the backup never looks like one where everything went in: its
  message, its record, Setup, Home and `doctor` all say so. Setup names the file and
  why; those names stay in this machine's own record, and the terminal and the shared
  record get only the count. One that can't be opened still refuses the backup, as it
  can't be archived either.
- It covers the raw roots, less the `[inventory] exclude` paths (files that belong
  to no one in Diagnoser), plus private/, staging/, verified/, events/,
  differentials/, imports/, inbox/, exports/ and mappings/. The cache and
  refcache/ are rebuilt, not backed up.
- The archive is streamed: a tar of each file read in chunks goes through an OS
  pipe into the age encryptor, so no plaintext copy touches a disk and memory
  stays small however large the raw roots grow.
- `--new-key` makes an age key pair in the owner's own terminal: the secret
  key is shown once, for the password manager, and only the public key is saved,
  and only after the owner pastes the secret back at a hidden prompt (a mismatch or end of input
  saves nothing). A second key is added only with `--add-key`. The page makes one by the same rules, and
  restores too (`serve/backup_page.py`, `page_restore.py`), for people who don't use a terminal.
- The last backup's summary (time, machine, counts, the manifest's hash) and the backup keys' public halves are
  also kept in `private/backup_state.json` in the data root, which Drive shares, so the second machine sees the
  same last backup and is offered the same keys. A key only the shared file lists is not used until the owner
  confirms it on the Setup page (`confirm_shared_key`; the CLI can't), and it stays listed there meanwhile. The
  per-machine `backup_status.json` under the machine-local folder stays as a fallback and is still written;
  `last_status` says how the two records merge. The secret key is never written to either.
- A key is named by its `fingerprint`, the same on every machine and for the secret and public halves alike.
- `backup --check <archive>` decrypts an archive as a stream and checks every file
  against the manifest's size and hash, writing nothing: proof that the key opens it.
- `restore <archive> <root>` makes the same check, then a second pass writes each
  file beside its place and moves them all in only when that pass checks out too.
  It never overwrites a file, then lays out the folders a backup leaves out with
  `init_root`. The raw roots' files go to `--originals-to`, one folder per token. A failure
  before the first move leaves the target as it was, with no folder made.
- `machine.toml` stays out of the archive: it holds this machine's own paths (the
  home folder, Drive's mount, the raw roots' folders), which are wrong on another
  machine. The raw-root tokens are in the archive's paths already: when `restore` writes
  a new machine.toml it points each token at the folder it restored. It prints the lines
  still to set by hand, and the setup guide's §9 lists them.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import sys
import tarfile
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path

from diagnoser.config import MACHINE_ID_RE, ConfigError, Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.layout import BACKED_UP, OUR_TMP, check_layout, iter_files, phone_id
from diagnoser.paths import atomic_write_text, is_excluded_path, is_within, nfc, tmp_name
from diagnoser.serve.tasks import TaskCancelled

STATUS_FILE = "backup_status.json"  # per machine, in the machine-local folder: the fallback
SHARED_FILE = "backup_state.json"  # in the data root's private/, shared through Drive (layout.PRIVATE_FILES)
STALE_DAYS = 30  # a last backup older than this warns (the page's Backup card, Home's loose ends and `doctor`)


def record_backup_status(
    ctx: Context, cfg: MachineConfig, files_count: int, size_bytes: int, manifest_sha256: str = "", left: list[dict] | None = None,
    stopped: int = 0,
) -> dict:
    """Record the latest backup summary under `.local/` (never inside `data_root`, never any destination path).

    `left`: the files in it that couldn't be imported (`not_imported`). `stopped`: how many parts of the import stopped."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    status = {
        "last_backup_at": now.isoformat().replace("+00:00", "Z"),
        "last_backup_date": now.astimezone().date().isoformat(),
        "machine": cfg.machine_id,
        "files": int(files_count),
        "size_bytes": int(size_bytes),
    }
    if manifest_sha256:
        status["manifest_sha256"] = manifest_sha256
    if left:
        status |= {"not_imported": len(left), "not_imported_files": left}
    if stopped:
        status["import_stopped"] = stopped
    ctx.local.mkdir(parents=True, exist_ok=True)
    atomic_write_text(ctx.local / STATUS_FILE, json.dumps(status, indent=2) + "\n")
    return status


def _parse_backup_date(raw_date: object, raw_at: object) -> tuple[str, str] | None:
    date_str = ""
    at_str = ""
    if raw_at is not None:
        if not isinstance(raw_at, str) or not raw_at.strip():
            return None
        try:
            parsed_at = datetime.fromisoformat(raw_at.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        at_str = raw_at.strip()
        local_at = parsed_at.astimezone() if parsed_at.tzinfo is not None else parsed_at
        date_str = local_at.date().isoformat()
    if raw_date is not None:
        if not isinstance(raw_date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date.strip()):
            return None
        try:
            date.fromisoformat(raw_date.strip())
        except ValueError:
            return None
        date_str = raw_date.strip()
    if not date_str:
        return None
    return date_str, at_str


def _non_neg_int(value: object, default: int = 0) -> int | None:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _parse_status(data: object, own: bool = False) -> dict | None:
    """A status record (either file's) made safe, or None when it is malformed. File names are taken from this machine's `own` only."""
    if not isinstance(data, dict):
        return None
    parsed = _parse_backup_date(data.get("last_backup_date"), data.get("last_backup_at"))
    if parsed is None:
        return None
    files_count = _non_neg_int(data.get("files"))
    size_bytes = _non_neg_int(data.get("size_bytes"))
    left = _non_neg_int(data.get("not_imported"))
    machine = data.get("machine")
    if files_count is None or size_bytes is None or left is None or (machine is not None and not isinstance(machine, str)):
        return None
    if not (isinstance(machine, str) and MACHINE_ID_RE.match(machine)):
        machine = ""  # free text from a file Drive shares never reaches a message or the page
    date_str, at_str = parsed
    named = data.get("not_imported_files") if own else None
    named = [f for f in named if isinstance(f, dict) and all(isinstance(f.get(k), str) for k in ("name", "why"))] if isinstance(named, list) else []
    return {
        **data,
        "last_backup_date": date_str,
        "last_backup_at": at_str,
        "machine": machine or "",
        "files": files_count,
        "size_bytes": size_bytes,
        "not_imported": left,
        "not_imported_files": named,
    }


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _valid_recipient(text: object) -> bool:
    """An age public key (`age1...`). A secret key, or anything else, is not one."""
    import pyrage

    if not isinstance(text, str) or not text.startswith("age1"):
        return False
    try:
        pyrage.x25519.Recipient.from_str(text)
    except Exception:  # pyrage's RecipientError
        return False
    return True


def shared_path(cfg: MachineConfig | None) -> Path | None:
    return None if cfg is None or cfg.data_root is None else cfg.data_root / "private" / SHARED_FILE


def read_shared(cfg: MachineConfig | None) -> dict:
    """`private/backup_state.json`: {"recipients": [valid public keys], "status": parsed record or None, "raw": dict}.

    A missing, unreadable or malformed file reads as empty, never as an error. Drive conflict copies
    (`backup_state (1).json`) are never read; `check_layout` warns about them.
    """
    path = shared_path(cfg)
    data = _read_json(path) if path is not None else None
    if not isinstance(data, dict):
        return {"recipients": [], "status": None, "raw": {}}
    listed = data.get("recipients")
    keys: list[str] = []
    for r in listed if isinstance(listed, list) else []:
        if _valid_recipient(r) and r not in keys:
            keys.append(r)
    return {"recipients": keys, "status": _parse_status(data), "raw": data}


def effective_recipients(cfg: MachineConfig | None) -> list[str]:
    """The keys a backup encrypts to: this machine's `[backup] recipients`, which holds each key the owner made or
    confirmed here. A key only the shared file lists waits in `unconfirmed_recipients`."""
    return [] if cfg is None else list(cfg.backup_recipients)


def unconfirmed_recipients(cfg: MachineConfig | None) -> list[str]:
    """The keys only the shared file lists: whoever can write that file could add one, so the owner confirms each on the page."""
    own = effective_recipients(cfg)
    return [r for r in read_shared(cfg)["recipients"] if r not in own]


def known_recipients(cfg: MachineConfig | None) -> list[str]:
    """Every key either source lists, this machine's first. The shared file keeps them all: nothing is ever dropped."""
    return effective_recipients(cfg) + unconfirmed_recipients(cfg)


def fingerprint(public: str) -> str:
    """A key's short name: 64 bits of the public key's SHA-256 as letters, `abcd-efgh-ijkl-mnop`.

    Letters only, so it can't read as an ID or a phone number; 64 bits, so another key can't be made to match one.
    """
    letters = "".join("abcdefghijklmnop"[int(c, 16)] for c in hashlib.sha256(public.encode("ascii", "replace")).hexdigest()[:16])
    return "-".join(letters[i:i + 4] for i in range(0, 16, 4))


def _prints(keys: list[str]) -> str:
    return ", ".join(fingerprint(k) for k in keys)


def confirm_shared_key(ctx: Context, wanted: str) -> str:
    """The Setup page's action, never the CLI's: use a key that only the shared file lists. Returns what to tell the owner."""
    cfg = ctx.require()
    if any(fingerprint(k) == wanted for k in effective_recipients(cfg)):
        return f"This computer already uses backup key {wanted}."
    match = [k for k in unconfirmed_recipients(cfg) if fingerprint(k) == wanted]
    if len(match) != 1:
        raise UserError("That backup key isn't in the shared backup file any more, so nothing was changed. Reload Setup and look again.")
    cfg.backup_recipients.append(match[0])
    ctx.save(cfg)
    return f"Confirmed. Backups made on this computer from now on can be opened with backup key {wanted} too."


def publish_shared(cfg: MachineConfig, status: dict | None = None) -> bool:
    """Write the shared state: the merged public keys, and, when `status` is given, this backup's summary.

    Without `status` the file's last-backup fields are kept as they were (a new key says nothing about backups).
    Returns False when the file couldn't be written; the backup itself doesn't depend on it.
    """
    path = shared_path(cfg)
    if path is None or not path.parent.is_dir():
        return False
    cur = read_shared(cfg)
    data: dict = {"format": 1, "recipients": [r for r in known_recipients(cfg) if _valid_recipient(r)]}
    keep = ("last_backup_at", "last_backup_date", "machine", "files", "size_bytes", "manifest_sha256", "not_imported")  # the count: never the files' names
    source = status if status is not None else (cur["raw"] if cur["status"] is not None else {})
    data.update({k: source[k] for k in keep if k in source})
    try:
        atomic_write_text(path, json.dumps(data, indent=2) + "\n")
    except OSError:
        return False
    return True


def own_status(ctx: Context) -> dict | None:
    """This machine's own record: the backup it made last."""
    return _parse_status(_read_json(ctx.local / STATUS_FILE), own=True)


def last_status(ctx: Context) -> dict | None:
    """The latest backup's record, or None when neither source holds a usable one.

    Two sources: the shared `private/backup_state.json` (written by whichever machine backed up last) and this
    machine's own `backup_status.json` (the older, per-machine record). The newer of the two wins, so a status
    from before the shared file existed still counts, and a failed shared write hides nothing.
    """
    found: list[dict] = []
    own = own_status(ctx)
    if own is not None:
        found.append({**own, "source": "machine"})
    try:
        cfg = ctx.load()
    except (ConfigError, OSError):
        cfg = None
    shared = read_shared(cfg)["status"]
    if shared is not None:
        found.append({**shared, "source": "shared"})
    return max(found, key=_recency) if found else None


def _recency(status: dict) -> tuple[float, str]:
    """Sort key for `last_status`: the record's UTC instant, or its date at midnight UTC when it has no time."""
    at = status["last_backup_at"]
    try:
        when = datetime.fromisoformat(at.replace("Z", "+00:00")) if at else None
    except ValueError:
        when = None
    if when is None:
        when = datetime.fromisoformat(status["last_backup_date"]).replace(tzinfo=timezone.utc)
    elif when.tzinfo is None:
        when = when.astimezone()
    return when.timestamp(), status["last_backup_date"]


def backup_age_days(status: dict, today: date | None = None) -> int:
    """Whole days since the record's (local) backup date; never negative."""
    return max(0, ((today or date.today()) - date.fromisoformat(status["last_backup_date"])).days)


def _quiet(text: str = "", err: bool = False) -> None:
    pass


def import_inbox(ctx: Context, cfg: MachineConfig, say=_quiet, stopped: list[str] | None = None, left: list[str] | None = None) -> str | None:
    """Run every importer `import` runs, the same code path; returns the import log's name, if one was written.

    The exception classes of any importer that stopped are appended to `stopped`, and what was left behind, with why, to `left`.
    """
    from diagnoser.cli import run_imports_checked

    try:
        log, classes = run_imports_checked(ctx, cfg, say, left)
        if stopped is not None:
            stopped.extend(classes)
        return log
    except UserError as exc:
        raise UserError(
            f"backup refused: the import stopped ({exc}). Nothing was archived; fix that, "
            "press Import inbox & Garmin on Setup (or run `uv run diagnoser import`), then back up."
        ) from None


# An importer's reason, by words it holds, as Setup says it. The importers write theirs for the log.
_WHY = (
    ("not JSON", "It is damaged, or it isn't a health-records file."),
    ("matches no profile", "Diagnoser can't tell whose records it holds: the name and numbers in it fit nobody in the Privacy list on Setup, or more than one "
                           "person. Add them there as the file has them, then import again."),
    ("isn't shaped as FHIR", "Its records aren't laid out in a way that Diagnoser can read."),
    ("survived scrubbing", "A name or number that must stay hidden was still in its text, so nothing was saved from it."),
    ("a Garmin export, but", "It is a Garmin export, and Diagnoser doesn't know whose. Choose the Garmin owner on Setup, under About each person."),
    ("would count twice", "Its activities would count twice, because the key they were stored with is missing or another one. A backup from before holds that key."),
    ("matches no wearable mapping", "Diagnoser doesn't know this table's columns yet. See the Source map page."),
    ("matches more than one mapping", "Its columns fit more than one source. Pick one on the Source map page."),
    ("quarantined", "It is an answer from the phone that Diagnoser couldn't accept, so nothing was saved from it. The newest import log says why."),
    ("import folder isn't readable", "It was imported before, and the folder that holds that import couldn't be read. Diagnoser tries again at the next import."),
    ("readable yet", "It couldn't be read. It may still be copying, or be open in another program."),
)


_MOVED = ("could not be moved out", "could not be removed")  # everything in the file was imported; only the file stayed behind
_TABLES_LEFT = "wearable files left in inbox/"  # wearables.run_import, when a mapping file can't be read: it names no file


def _in_inbox(root: Path, candidates: list[str]) -> list[tuple[str, Path]]:
    """What the import left in inbox/, as (name in one Unicode form, path as the disk spells it): `check_layout`'s `candidates`, the
    phone's answers that still wait, and unfinished copies."""
    def left(name: str) -> bool:
        low = name.lower()
        return f"inbox/{name}" in candidates or (low.startswith("phone/") and low.endswith(".json")) or (low.endswith(".tmp") and not OUR_TMP.fullmatch(name))

    return [(name, path) for rel, path in iter_files(root / "inbox") if left(name := nfc(rel))]


def not_imported(names: list[str], problems: list[str], stopped: list[str]) -> list[dict]:
    """The files the import left in inbox/ and took nothing from, as {"name", "why"}, in words for the page."""
    out = []
    for name in names:
        low = name.lower()
        phone = low.startswith("phone/") and low.endswith(".json")
        label = phone_id(name.removeprefix("phone/")) if phone else name  # the phone's importer names an answer by its ID
        lines = [p[len(label) + 2 :] for p in problems if p.startswith(f"{label}: ")]
        said = " ".join(lines) if lines else None
        if said is not None and any(words in said for words in _MOVED) and "quarantined" not in said:
            continue
        if said is not None:
            why = next((plain for words, plain in _WHY if words in said), "Diagnoser couldn't use what is in it. The newest import log says more.")
        elif low.endswith(".tmp"):
            why = "It looks like a copy that didn't finish. Copy the file again, then delete this one."
        elif stopped:
            why = "A part of the import stopped before it finished, so this file may not have been tried."
        elif phone:
            why = "It is an answer sent from the phone, and it is still in the inbox. Diagnoser tries it again at the next import."
        elif "/" in name:
            why = "It is inside a folder. Diagnoser looks only at files placed straight in the inbox."
        elif low.endswith((".csv", ".tsv")) and any(p.startswith(_TABLES_LEFT) for p in problems):
            why = "The files that say how to read tables can't be read, so no table was tried. See the Source map page."
        elif low.endswith((".csv", ".tsv")):
            why = "It looks like a table of lab results. Move it to a records folder, and Diagnoser reads it from there."
        elif low.endswith(".zip"):
            why = "It isn't a Garmin export, or it is damaged. Unpack any other zip file into a records folder."
        elif low.endswith(".json"):
            why = "It isn't a health-records export that Diagnoser knows."
        else:
            why = "It isn't a kind of file that Diagnoser imports from the inbox. A paper or a photo goes in a records folder."
        out.append({"name": name, "why": why})
    return out


def make_key() -> tuple[str, str]:
    """A new age key pair, saved nowhere: (secret, public)."""
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    return str(ident), str(ident.to_public())


def save_key(ctx: Context, public: str) -> MachineConfig:
    """Use a key from now on, once the owner has shown they hold its secret. Only the public half ever gets here."""
    cfg = ctx.require()  # read again: the page may have saved a confirmed key or a folder while the owner was asked
    if public not in cfg.backup_recipients:
        cfg.backup_recipients.append(public)
        ctx.save(cfg)
    publish_shared(cfg)  # the other machine is then offered this key too; the public half only
    return cfg


def new_key(ctx: Context, stdin=None, say=print, prompt=None, add: bool = False) -> str:
    """Make a key pair; save its public half only after the owner pastes the secret back.

    The secret is shown once through `say`; the owner stores it, then pastes it at a hidden prompt.
    A mismatch, an empty answer or end of input saves nothing. When a key is already saved, a
    second one is added only with `add=True`, since any one of the keys in use then opens each backup.
    """
    import getpass

    stdin = sys.stdin if stdin is None else stdin
    prompt = getpass.getpass if prompt is None else prompt
    if stdin is None or not stdin.isatty():
        raise UserError(
            "Run `uv run diagnoser backup --new-key` in your own terminal, or make the key on Setup under Encrypted backup; "
            "the secret key is shown only there."
        )
    cfg = ctx.require()
    have, waiting = effective_recipients(cfg), unconfirmed_recipients(cfg)
    if (have or waiting) and not add:
        saved = [f"in use on this computer: {_prints(have)}"] if have else []
        saved += [f"only in the shared backup file: {_prints(waiting)}"] if waiting else []
        raise UserError(
            f"A backup key is already saved ({'; '.join(saved)}). "
            + ("To use the shared one on this computer, confirm it on Setup under Encrypted backup. " if waiting else "")
            + "Another key is added next to it, not instead of it: any one of the keys in use when a backup is made opens "
            "that backup, and the old backups still need an old secret. "
            "To add one anyway, run `uv run diagnoser backup --new-key --add-key`. Nothing was saved."
        )
    secret, public = make_key()
    name = fingerprint(public)
    say(
        (f"This key is added next to {_prints(have + waiting)}. Backups made before now still need a secret they were made with.\n\n"
         if have or waiting else "")
        + f"New backup key, fingerprint {name} (note it beside the secret, to tell your keys apart).\nSave this secret key in your password manager now; it is shown only once\n"
        "and Diagnoser keeps only the public half:\n\n"
        f"    {secret}\n\n"
        "Without it, the backups can't be decrypted."
    )
    try:
        again = prompt("Paste the secret key back from your password manager to confirm (hidden): ")
    except (EOFError, KeyboardInterrupt):
        raise UserError("No answer, so the key was not saved. Run `--new-key` again for a new one.") from None
    if again.strip() != secret:
        raise UserError(
            "What you pasted is not the secret key shown above, so the key was not saved. "
            "Run `--new-key` again for a new one, and copy the secret from your password manager this time."
        )
    cfg = save_key(ctx, public)
    return f"Saved. The pasted secret matched; backup key {name} is now in use on this computer ({len(cfg.backup_recipients)} in all)."


def _members(cfg: MachineConfig) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []

    def refuse(what: str):
        def onerror(_exc: OSError):
            raise UserError(f"backup refused: a folder in {what} couldn't be read. Nothing was archived.") from None

        return onerror

    def refuse_links(root: Path, token: str) -> None:
        if os.path.islink(root) or root.is_junction():
            raise UserError(f"backup refused: raw root {token} is a symlink or junction. Nothing was archived.")
        for dirpath, dirnames, filenames in os.walk(root, onerror=refuse(f"raw root {token}")):
            rel_dir = Path(dirpath).relative_to(root)
            rel_prefix = "" if rel_dir == Path(".") else rel_dir.as_posix()
            kept = []
            for d in dirnames:
                p = Path(dirpath) / d
                d_rel = f"{rel_prefix}/{d}" if rel_prefix else d
                if is_excluded_path(p, cfg.exclude, cfg.exclude_patterns, rel=d_rel):
                    continue
                if os.path.islink(p) or p.is_junction():
                    raise UserError(f"backup refused: raw root {token} contains a symlink or junction. Nothing was archived.")
                kept.append(d)
            dirnames[:] = kept
            for f in filenames:
                p = Path(dirpath) / f
                f_rel = f"{rel_prefix}/{f}" if rel_prefix else f
                if is_excluded_path(p, cfg.exclude, cfg.exclude_patterns, rel=f_rel):
                    continue
                if os.path.islink(p):
                    raise UserError(f"backup refused: raw root {token} contains a symlink. Nothing was archived.")

    for token, root in sorted(cfg.raw_roots.items()):
        if not root.is_dir():
            raise UserError(f"backup refused: raw root {token} isn't reachable")
        refuse_links(root, token)
        out += [
            (f"raw/{token}/{rel}", p)
            for rel, p in iter_files(root, cfg.exclude, refuse(f"raw root {token}"), exclude_patterns=cfg.exclude_patterns)
        ]
    for folder in BACKED_UP:
        out += [(f"data/{folder}/{rel}", p) for rel, p in iter_files(cfg.data_root / folder, onerror=refuse(f"{folder}/"))]
    return out


def _drive_of(path: Path | str) -> str:
    return os.path.splitdrive(str(path))[0].upper()


def _system_drive() -> str:
    return (os.environ.get("SystemDrive") or "C:").upper()


def dest_warnings(cfg: MachineConfig, dest: Path) -> list[str]:
    """Why a backup folder may not protect anything. Warnings only, not a refusal: the owner may choose this folder on purpose."""
    from diagnoser.doctor import drive_mode

    out: list[str] = []
    data = cfg.data_root
    on_data_disk = data is not None and bool(_drive_of(dest)) and _drive_of(dest) == _drive_of(data)
    if drive_mode(dest) != "local" or (on_data_disk and drive_mode(data) == "stream"):
        out.append(
            "This backup folder is on Google Drive, the same place as your records. "
            "It won't help if the Drive account is lost or a bad sync deletes files. Use an external disk."
        )
    elif on_data_disk:
        out.append(
            "This backup folder is on the same disk as your records, so it won't survive that disk failing. Use an external disk."
        )
    elif _drive_of(dest) == _system_drive():
        out.append("This backup folder is on the C: drive, this computer's own disk, so it won't survive the computer being lost. Use an external disk.")
    return out


def require_key(cfg: MachineConfig) -> None:
    """Refuse a backup with no key in use here, saying which step is missing."""
    if effective_recipients(cfg):
        return
    waiting = unconfirmed_recipients(cfg)
    if waiting:
        raise UserError(
            f"The backup key ({_prints(waiting)}) is listed only in the shared backup file, and you haven't confirmed it on this computer. "
            "Open Setup, Encrypted backup, check the fingerprint and confirm the key, then back up. Nothing was archived."
        )
    raise UserError(
        "No backup key yet. Make one on Setup under Encrypted backup, or run `uv run diagnoser backup --new-key` in your own terminal."
    )


LEFTOVER_AGE = 60  # seconds without a write


def clear_leftovers(dest: Path, machine_id: str) -> int:
    """Remove what a backup of this computer left in the backup folder when it was killed midway; returns how many files.

    Only a file named exactly as `run_backup` names its unfinished one, for this computer: with its id between dots, which no
    id holds. Before that name, "pc"'s second backup of a day and "pc-2"'s first were named the same, so such a file is
    removed only when it can't be another computer's. One that another running backup
    writes stays: Windows refuses to delete a file that is held open, and one written to within the last minute isn't tried
    (it is closed for a moment before it gets its real name)."""
    me = re.escape(machine_id)
    before = "" if re.search(r"-\d+$", machine_id) else rf"|{me}\.tar\.age"
    ours = re.compile(rf"diagnoser-backup-\d{{4}}-\d{{2}}-\d{{2}}-({me}(-\d+)?\.tar\.age\.{me}{before})\.[0-9a-f]{{8}}\.tmp")
    gone = 0
    try:
        found = [p for p in dest.iterdir() if ours.fullmatch(p.name)]
    except OSError:
        return 0
    for path in found:
        try:
            if path.is_symlink() or not path.is_file() or time.time() - path.stat().st_mtime < LEFTOVER_AGE:
                continue
            path.unlink()
            gone += 1
        except OSError:
            continue
    return gone


def _opens(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            fh.read(1)
        return True
    except OSError:
        return False


def run_backup(
    ctx: Context,
    cfg: MachineConfig,
    dest: Path,
    say=_quiet,
    *,
    on_progress=None,
    cancel=None,
) -> str:
    """Import, then archive. `say` prints the import's counts (the CLI passes its redacting printer)."""
    import pyrage

    keys = effective_recipients(cfg)
    require_key(cfg)
    recipients = [pyrage.x25519.Recipient.from_str(r) for r in keys]
    if not dest.is_absolute() or not dest.is_dir():
        raise UserError("give the destination as an existing folder, on an external disk")
    for label, inside in (
        ("the data root", cfg.data_root),
        ("the repo", ctx.repo),
        ("the app-data folder", ctx.app_data),
        *((f"raw root {t}", p) for t, p in cfg.raw_roots.items()),
    ):
        if is_within(dest, inside):
            raise UserError(f"the destination can't be inside {label}")

    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Backup cancelled.")

    stopped: list[str] = []
    problems: list[str] = []
    import_inbox(ctx, cfg, say, stopped=stopped, left=problems)
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Backup cancelled.")
    rep = check_layout(cfg.data_root)
    if not rep.ok:
        raise UserError(f"backup refused: the data root fails the allowed-names check ({rep.summary()}). Run `uv run diagnoser doctor`.")

    waits = _in_inbox(cfg.data_root, rep.import_candidates)
    if shut := sum(not _opens(path) for _, path in waits):
        raise UserError(
            f"backup refused: {shut} file(s) in inbox/ can't be opened, so a backup can't hold them. Nothing was archived. "
            "They may still be copying, or be open in another program: wait or close it, then back up."
        )
    left = not_imported([name for name, _ in waits], problems, stopped)

    members = _members(cfg)
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Backup cancelled.")
    if on_progress is not None:
        on_progress(0, len(members))

    swept = clear_leftovers(dest, cfg.machine_id)
    stem = f"diagnoser-backup-{date.today().isoformat()}-{cfg.machine_id}"
    target, n = dest / f"{stem}.tar.age", 2
    while target.exists():
        target, n = dest / f"{stem}-{n}.tar.age", n + 1
    manifest_hash: list[str] = []
    size = encrypt_stream(
        lambda out: manifest_hash.append(write_tar(out, members, cfg.machine_id, on_progress=on_progress, cancel=cancel)),
        target,
        recipients,
        cfg.machine_id,
    )
    status = record_backup_status(ctx, cfg, len(members), size, (manifest_hash or [""])[0] or "", left, len(stopped))
    shared_ok = publish_shared(cfg, status)
    waiting = unconfirmed_recipients(cfg)
    partly = (
        f"Not everything was imported: {len(left)} file(s) in the inbox couldn't be. They are in this backup as they are, but what they hold "
        "isn't in your records yet. Setup names them under Encrypted backup, with the reason. "
    ) if left else ""
    msg = partly + f"Wrote {target.name}: {len(members)} files, {size / 1_000_000:.1f} MB, encrypted to {len(recipients)} key(s): {_prints(keys)}."
    if waiting:
        msg += (
            f" Not used: {_prints(waiting)}, listed only in the shared backup file, so it doesn't open this backup. "
            "If it is your key, confirm it on Setup under Encrypted backup."
        )
    if swept:
        msg += f" Removed {swept} unfinished file(s) that an earlier backup left there when it was cut short."
    if not shared_ok:
        msg += " Warning: the shared backup record in the data root couldn't be written, so the other machine won't see this backup."
    if stopped:
        msg += f" Backed up, but one import step stopped ({', '.join(stopped)}); see the import log."
    for w in dest_warnings(cfg, dest):
        msg += f" Warning: {w}"
    return msg


class _Hashing:
    """A file read in chunks, hashed as tarfile copies it."""

    def __init__(self, fh):
        self.fh = fh
        self.sha = hashlib.sha256()

    def read(self, n=-1):
        data = self.fh.read(n)
        self.sha.update(data)
        return data


def write_tar(
    out,
    members: list[tuple[str, Path]],
    machine_id: str,
    *,
    on_progress=None,
    cancel=None,
) -> str:
    """The archive as a tar stream into `out`, each file read in chunks; the manifest goes last. Returns the manifest's SHA-256."""
    manifest = {"format": 1, "created": date.today().isoformat(), "machine": machine_id, "files": []}
    total = len(members)
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for idx, (arcname, path) in enumerate(members, start=1):
            if cancel is not None and cancel.is_set():
                raise TaskCancelled("Backup cancelled.")
            with open(path, "rb") as fh:
                st = os.fstat(fh.fileno())
                info = tarfile.TarInfo(arcname)
                info.size, info.mtime = st.st_size, int(st.st_mtime)
                src = _Hashing(fh)
                tar.addfile(info, src)
            manifest["files"].append({"name": arcname, "size": st.st_size, "sha256": src.sha.hexdigest()})
            if on_progress is not None:
                on_progress(idx, total)
        if cancel is not None and cancel.is_set():
            raise TaskCancelled("Backup cancelled.")
        mbytes = json.dumps(manifest, indent=1, ensure_ascii=False).encode("utf-8")
        info = tarfile.TarInfo("manifest.json")
        info.size = len(mbytes)
        tar.addfile(info, io.BytesIO(mbytes))
    return hashlib.sha256(mbytes).hexdigest()


def encrypt_stream(produce, target: Path, recipients, owner: str = "") -> int:
    """Encrypt what `produce(out)` writes into `target`, with no plaintext on any disk.

    `produce` runs in a thread and writes into an OS pipe (kernel memory); age
    reads the other end in chunks and writes ciphertext to a temporary file
    beside `target` (its name holds `owner`, the computer writing it), which is
    renamed into place only when both sides finish.
    Memory stays at a few chunks whatever the archive's size. Returns the size.
    """
    import pyrage

    failure: list[BaseException] = []

    def run(wfd: int):
        try:
            with os.fdopen(wfd, "wb") as w:
                produce(w)
        except BaseException as exc:  # handed to the main thread, which then keeps no file
            failure.append(exc)

    tmp = tmp_name(target.with_name(f"{target.name}.{owner}") if owner else target)
    try:
        with open(tmp, "wb") as fh:
            rfd, wfd = os.pipe()
            r = os.fdopen(rfd, "rb")
            worker = threading.Thread(target=run, args=(wfd,), name="backup-tar", daemon=True)
            try:
                worker.start()
            except BaseException:
                os.close(wfd)  # the worker never ran, so it can't close its end
                r.close()
                raise
            try:
                pyrage.encrypt_io(r, fh, recipients)
            finally:
                r.close()  # a writer still mid-chunk gets a broken pipe instead of blocking
                worker.join()
            if failure:
                raise failure[0]
            fh.flush()
            os.fsync(fh.fileno())
        size = tmp.stat().st_size
        os.replace(tmp, target)
        return size
    finally:
        if tmp.exists():
            tmp.unlink()


def decrypt_listing(archive: Path, identity: str) -> list[str]:
    """Member names of a backup, read whole into memory: for tests. `check_archive` streams."""
    import pyrage

    plain = pyrage.decrypt(archive.read_bytes(), [pyrage.x25519.Identity.from_str(identity)])
    with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
        return tar.getnames()


# ---- check and restore -------------------------------------------------------------

_CHUNK = 1 << 20


class ArchiveRefused(UserError):
    """The archive can't be used. `why` is "key" (or a damaged header, which age reports the same way), "damaged", "newer" or
    "foreign", for the page's own words."""

    def __init__(self, message: str, why: str):
        super().__init__(message)
        self.why = why


MACHINE_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")


def read_secret(command: str, stdin=None, prompt=None):
    """The backup's secret key, pasted at a hidden prompt in the owner's own terminal, as an age identity."""
    import getpass

    stdin = sys.stdin if stdin is None else stdin
    prompt = getpass.getpass if prompt is None else prompt
    if stdin is None or not stdin.isatty():
        raise UserError(
            f"Run `uv run diagnoser {command}` in your own terminal: it asks for the backup's secret key at a hidden prompt."
        )
    try:
        secret = prompt("Paste the backup's secret key from your password manager (hidden): ")
    except (EOFError, KeyboardInterrupt):
        raise UserError("No key given, so nothing was read.") from None
    return identity_from(secret)


def identity_from(secret):
    """An age identity from its text; anything that isn't one is refused without echoing it."""
    import pyrage

    if not isinstance(secret, str):
        return secret
    try:
        return pyrage.x25519.Identity.from_str(secret.strip())
    except Exception:  # pyrage's IdentityError, or a ValueError for text it can't parse
        raise UserError("That isn't an age secret key (it starts with AGE-SECRET-KEY-). Nothing was read.") from None


_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?", re.I)


def _bad_part(p: str) -> bool:
    """A path part Windows would read as something else: empty, `.`/`..`, a separator, a device name, a trailing dot or space."""
    return (
        p in ("", ".", "..")
        or "\\" in p
        or ":" in p
        or p.endswith((".", " "))
        or bool(_DEVICE.fullmatch(p))
    )


def _member_parts(name: str) -> tuple[str, str, str]:
    """('data', folder, rel) or ('raw', token, rel) for an archive member; anything else refuses."""
    from diagnoser.config import ROOT_TOKEN_RE

    parts = name.split("/")
    if len(parts) >= 3 and not any(_bad_part(p) for p in parts):
        if parts[0] == "data" and parts[1] in BACKED_UP:
            return "data", parts[1], "/".join(parts[2:])
        if parts[0] == "raw" and ROOT_TOKEN_RE.fullmatch(parts[1]):
            return "raw", parts[1], "/".join(parts[2:])
    raise ArchiveRefused("the archive holds a file outside data/ and raw/, so it isn't a Diagnoser backup. Nothing was written.", "foreign")


def _read_archive(archive: Path, identity, sink=None, tick=None) -> dict:
    """Decrypt `archive` as a stream and check every file against its manifest; returns the counts.

    age decrypts in a thread into an OS pipe; the tar is read from the other end a chunk at a time, so the plaintext
    is never whole in memory and touches no disk unless `sink(name, tarinfo)` returns a file to copy it into.
    `tick(share)` is called as it goes with the share of the archive read, 0 to 1; it may raise `TaskCancelled` to stop.
    """
    import pyrage

    def foreign(text):
        return ArchiveRefused(text, "foreign")
    def damaged(text):
        return ArchiveRefused(text, "damaged")

    try:
        src = open(archive, "rb")
    except OSError:
        raise UserError("the archive couldn't be opened; give the path of a .tar.age file") from None
    failure: list[BaseException] = []
    rfd, wfd = os.pipe()
    r, w = os.fdopen(rfd, "rb"), os.fdopen(wfd, "wb")

    def run():
        try:
            with w:
                pyrage.decrypt_io(src, w, [identity])
        except BaseException as exc:  # handed to the main thread
            failure.append(exc)

    worker = threading.Thread(target=run, name="backup-decrypt", daemon=True)
    whole = os.fstat(src.fileno()).st_size or 1
    seen: dict[str, tuple[int, str]] = {}
    folded: set[str] = set()
    manifest = None
    problem: BaseException | None = None
    try:
        try:
            worker.start()
        except BaseException:
            w.close()
            raise
        with tarfile.open(fileobj=r, mode="r|") as tar:
            for info in tar:
                if manifest is not None:
                    raise foreign("the archive has files after its manifest, so it isn't a Diagnoser backup. Nothing was written.")
                if info.name == "manifest.json" and info.isreg():
                    manifest = json.loads(tar.extractfile(info).read().decode("utf-8"))
                    continue
                _member_parts(info.name)
                if not info.isreg():
                    raise foreign("the archive holds something other than a plain file, so it isn't a Diagnoser backup. Nothing was written.")
                if info.name.casefold() in folded:  # Windows folders don't tell names apart by case
                    raise foreign("the archive holds one file twice, so it isn't a Diagnoser backup. Nothing was written.")
                folded.add(info.name.casefold())
                fh = tar.extractfile(info)
                out = sink(info.name, info) if sink is not None else None
                sha, size = hashlib.sha256(), 0
                try:
                    while chunk := fh.read(_CHUNK):
                        if tick is not None:
                            tick(min(1.0, src.tell() / whole))
                        sha.update(chunk)
                        size += len(chunk)
                        if out is not None:
                            out.write(chunk)
                finally:
                    if out is not None:
                        out.close()
                seen[info.name] = (size, sha.hexdigest())
        while r.read(_CHUNK):  # the tar's end padding: read it all, so age finishes and checks the last chunk
            pass
    except BaseException as exc:
        problem = exc
    finally:
        r.close()  # after a refusal, a writer still mid-chunk gets a broken pipe instead of blocking
        worker.join()
        src.close()
    if isinstance(problem, (UserError, KeyboardInterrupt, TaskCancelled)):
        raise problem
    if isinstance(problem, OSError):  # writing a restored file failed; age then only saw the pipe close
        raise UserError(f"a file couldn't be written ({type(problem).__name__}). Nothing was restored.") from None
    if failure:
        raise ArchiveRefused(
            "the archive couldn't be decrypted: this key doesn't open it, or the file is damaged or incomplete. Nothing was written.",
            "key" if "No matching keys" in str(failure[0]) else "damaged",
        )
    if problem is not None:
        raise foreign("the archive decrypted, but it isn't a readable Diagnoser backup. Nothing was written.") from None
    made_as = manifest.get("format") if isinstance(manifest, dict) else None
    if isinstance(made_as, int) and made_as > 1:
        raise ArchiveRefused(
            "the archive was made by a newer version of Diagnoser than this one. Update Diagnoser, then try again. Nothing was written.",
            "newer",
        )
    if made_as != 1 or not isinstance(manifest.get("files"), list):
        raise damaged("the archive has no manifest Diagnoser can read, so it is incomplete. Nothing was written.")
    try:
        listed = {f["name"]: (int(f["size"]), str(f["sha256"])) for f in manifest["files"]}
    except (KeyError, TypeError, ValueError):
        raise damaged("the archive's manifest is damaged. Nothing was written.") from None
    if listed != seen:
        differ = len(set(listed) ^ set(seen)) + sum(1 for n in set(listed) & set(seen) if listed[n] != seen[n])
        raise damaged(
            f"{differ} file(s) in the archive don't match its manifest, so it is damaged. Nothing was written."
        )
    raw = [n for n in seen if n.startswith("raw/")]
    machine = manifest.get("machine")
    created = manifest.get("created")
    return {
        "names": sorted(seen),
        "hashes": {name: sha for name, (_size, sha) in seen.items()},
        "files": len(seen),
        "data": len(seen) - len(raw),
        "raw": len(raw),
        "raw_tokens": sorted({n.split("/")[1] for n in raw}),
        "bytes": sum(size for size, _ in seen.values()),
        "raw_bytes": sum(seen[n][0] for n in raw),
        "machine": machine if isinstance(machine, str) and MACHINE_RE.fullmatch(machine) else "",
        "created": created if isinstance(created, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", created) else "",
    }


def _made(counts: dict) -> str:
    made = f" made {counts['created']}" if counts["created"] else ""
    return made + (f" on machine '{counts['machine']}'" if counts["machine"] else "")


def check_archive(archive: Path, identity) -> str:
    """`backup --check`: decrypt the archive and check every file against its manifest, writing nothing."""
    identity = identity_from(identity)
    counts = _read_archive(archive, identity)
    raw = f" and {counts['raw']} raw file(s) from {len(counts['raw_tokens'])} raw root(s)" if counts["raw"] else ""
    return (
        f"The archive{_made(counts)} opens with this key ({fingerprint(str(identity.to_public()))}): {counts['files']} file(s), {counts['data']} from the data root{raw}, "
        f"{counts['bytes'] / 1_000_000:.1f} MB, and every one matches the manifest. Nothing was written."
    )


def _files_in(folder: Path, data_root: bool) -> list[str]:
    """Files already in `folder` that a restore must not land on: junk and init's untouched skeletons don't count.
    A folder that can't be read is refused: taking it for an empty one could cost the owner what is in it."""
    from diagnoser.datainit import is_untouched_skeleton
    from diagnoser.layout import is_junk

    def unreadable(exc: OSError) -> None:
        raise UserError(f"a folder there couldn't be read just now ({type(exc).__name__}), so nothing was changed. Try again.") from None

    found: list[str] = []
    if not folder.is_dir():
        return found
    for dirpath, _dirs, files in os.walk(folder, onerror=unreadable):
        for f in files:
            rel = (Path(dirpath) / f).relative_to(folder).as_posix()
            if is_junk(f) or (data_root and is_untouched_skeleton(folder, rel)):
                continue
            found.append(rel)
    return found


def restore_targets(ctx: Context, root: Path, raw_to: Path | None) -> MachineConfig | None:
    """Refuse targets a restore can't use, writing nothing; returns this machine's config, if it has one yet."""
    from diagnoser.datainit import check_root

    cfg = check_root(ctx, root)
    if raw_to is not None:
        if not raw_to.is_absolute():
            raise UserError("give --originals-to as an absolute path")
        if raw_to.exists() and not raw_to.is_dir():
            raise UserError("the --originals-to folder exists and isn't a folder")
        for label, inside in (("the repo", ctx.repo), ("the app-data folder", ctx.app_data)):
            if is_within(raw_to, inside):
                raise UserError(f"the --originals-to folder can't be inside {label}")
        if is_within(raw_to, root) or is_within(root, raw_to):
            raise UserError("the data root and the --originals-to folder can't contain each other")
    return cfg


def _keep_key(ctx: Context, cfg: MachineConfig | None, public: str) -> str:
    """After a restore: save the key that opened the archive when this machine has none, else say whether backups use it."""
    if cfg is None or public in effective_recipients(cfg):
        return ""
    if not cfg.backup_recipients:
        cfg.backup_recipients.append(public)  # not a shared-only key taken on trust: its secret was just pasted
        ctx.save(cfg)
        return f" Saved this key's public half ({fingerprint(public)}) in machine.toml, so the next backup uses the same key."
    how = (
        "is listed only in the shared backup file, so the next backup won't use it until you confirm it on Setup under Encrypted backup"
        if public in unconfirmed_recipients(cfg)
        else "isn't among the backup keys in machine.toml or the shared backup file, so the next backup won't use it"
    )
    return (
        f" The key that opened this archive ({fingerprint(public)}) {how}; keep the secret for this archive, and the one for "
        f"the key in use ({_prints(effective_recipients(cfg))}), in your password manager. machine.toml was left as it was."
    )


def run_restore(
    ctx: Context,
    archive: Path,
    root: Path,
    identity,
    *,
    raw_to: Path | None = None,
    skip_raw: bool = False,
    into_existing: bool = False,
    tick=None,
) -> tuple[str, bool]:
    """`diagnoser restore`: check the whole archive first, then unpack it, then lay out the rest as `init` does.

    Nothing is written until every file has been decrypted and matched to the manifest. A file already in a target
    is never overwritten (only `init`'s untouched starter files are), and without `into_existing` a target must
    hold no files at all. Each file is written beside its place and moved in only after the second pass checks out.
    `tick(share)` is called while the archive is read, 0 to 1 over both passes; it may raise `TaskCancelled`.
    """
    from diagnoser.datainit import init_root, is_untouched_skeleton

    identity = identity_from(identity)
    if raw_to is not None and skip_raw:
        raise UserError("give --originals-to or --skip-originals, not both")
    new_machine = restore_targets(ctx, root, raw_to) is None  # no machine.toml yet: this restore writes it
    if not archive.is_file():
        raise UserError("the archive isn't there; give the path of a .tar.age file")
    if not into_existing:
        for label, folder, is_root in (("data root", root, True), ("--originals-to folder", raw_to, False)):
            if folder is not None and _files_in(folder, is_root):
                raise UserError(
                    f"the {label} already holds {len(_files_in(folder, is_root))} file(s). Restore into a new, empty folder, "
                    "or add --into-existing to add the archive's files next to them (an existing file is never overwritten). "
                    "Nothing was written."
                )

    counts = _read_archive(archive, identity, tick=tick and (lambda share: tick(share / 2)))  # pass 1: the whole archive checks out before anything is written
    if counts["raw"] and raw_to is None and not skip_raw:
        raise UserError(
            f"the archive holds {counts['raw']} raw file(s) from {len(counts['raw_tokens'])} raw root(s). Give --originals-to "
            "<an empty folder> for them (each raw root goes in a subfolder named by its token), or --skip-originals to leave "
            "them out because the raw roots are still there. Nothing was written."
        )

    def dest_of(name: str) -> Path | None:
        kind, top, rel = _member_parts(name)
        if kind == "data":
            return root / top / Path(rel)
        return None if raw_to is None else raw_to / top / Path(rel)

    def taken(dest: Path) -> bool:
        if not (dest.exists() or dest.is_symlink()):
            return False
        return not (is_within(dest, root) and is_untouched_skeleton(root, dest.relative_to(root).as_posix()))

    clashes = sum(1 for n in counts["names"] if (d := dest_of(n)) is not None and taken(d))
    if clashes:
        raise UserError(
            f"{clashes} file(s) in the archive are already in the target folders, and a restore never overwrites a file. "
            "Restore into a new, empty folder. Nothing was written."
        )

    written: list[tuple[Path, Path, int]] = []  # (temporary file, final place, mtime)
    made: list[Path] = []  # folders this restore created, outermost first

    def make_folder(folder: Path) -> None:
        missing = []
        while not folder.exists() and folder != folder.parent:  # a missing drive has no parent to stop at; mkdir then says so
            missing.append(folder)
            folder = folder.parent
        for f in reversed(missing):
            f.mkdir(exist_ok=True)
            made.append(f)

    def tidy() -> int:
        """Remove the temporary files and the empty folders this restore made; returns how many temporary files stay."""
        left = 0
        for tmp, _dest, _m in written:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                left += 1
        for folder in reversed(made):
            try:
                folder.rmdir()  # refuses a folder that holds anything
            except OSError:
                pass
        return left

    class _Out:
        def __init__(self, tmp: Path):
            self.fh = open(tmp, "wb")

        def write(self, data: bytes) -> None:
            self.fh.write(data)

        def close(self) -> None:
            if not self.fh.closed:
                self.fh.flush()
                os.fsync(self.fh.fileno())
                self.fh.close()

    def inside_target(dest: Path) -> None:
        """Refuse a place that a junction or link in the target folders would move outside them."""
        base = root if is_within(dest, root) else raw_to
        if base is None or not is_within(dest.parent.resolve(), base.resolve()):
            raise UserError(
                "a folder inside the target leads outside it (a junction or link), so the restore stopped. "
                "Restore into a new, empty folder. Nothing was restored."
            )

    def sink(name: str, info) -> _Out | None:
        dest = dest_of(name)
        if dest is None:
            return None
        inside_target(dest)
        make_folder(dest.parent)
        inside_target(dest)
        tmp = tmp_name(dest)
        written.append((tmp, dest, int(info.mtime)))
        return _Out(tmp)

    moved = 0
    try:
        again = _read_archive(archive, identity, sink, tick and (lambda share: tick(0.5 + share / 2)))  # pass 2: written beside their places, checked again
        if again["names"] != counts["names"] or any(taken(dest) for _tmp, dest, _m in written):
            raise UserError("the archive or a target folder changed during the restore. Nothing was restored; run it again.")
        try:
            for tmp, dest, mtime in written:
                inside_target(dest)
                os.replace(tmp, dest)
                moved += 1
                try:
                    os.utime(dest, (mtime, mtime))
                except OSError:
                    pass
        except (OSError, KeyboardInterrupt, UserError) as exc:
            in_place = [dest for tmp, dest, _m in written if not tmp.exists() and dest.exists()]  # an interrupt can land after a move, before its count
            moved = len(in_place)
            if not moved and isinstance(exc, UserError):
                raise
            if not moved:
                raise UserError(
                    f"the restore couldn't move its files into place ({type(exc).__name__}). Nothing was restored; run it again."
                ) from None
            in_root = sum(1 for dest in in_place if is_within(dest, root))
            where = f" ({in_root} into the data root, {moved - in_root} into the --originals-to folder)" if raw_to is not None else ""
            again = (
                "The target folders may hold files of yours from before, so don't empty them: restore into a new, empty folder instead."
                if into_existing
                else "Empty the target folders (or remove the moved files) before you run it again, since a restore never overwrites a file."
            )
            raise UserError(
                f"the restore stopped while moving files into place ({type(exc).__name__}): {moved} file(s) were moved{where} "
                f"and {len(written) - moved} were not. {again}"
            ) from None
    except BaseException as exc:
        left = tidy()
        note = f" {left} temporary file(s) ending in .tmp couldn't be removed from the target folders; delete them by hand." if left else ""
        if isinstance(exc, KeyboardInterrupt) and not moved:
            raise UserError(f"the restore was stopped. Nothing was restored.{note}") from None
        if note and isinstance(exc, UserError):
            raise UserError(f"{exc}{note}") from None
        raise

    raw_note = ""
    try:
        rep, notes = init_root(ctx, root)  # the folders a backup leaves out (refcache/, locks/, ...), and machine.toml if absent
        cfg = ctx.load()
        if new_machine and cfg is not None and raw_to is not None and counts["raw_tokens"]:
            cfg.raw_roots = {token: raw_to / token for token in counts["raw_tokens"]}
            ctx.save(cfg)
            raw_note = f" Set [raw_roots] in machine.toml to the restored folders ({', '.join(counts['raw_tokens'])})."
            notes = [n.replace(" Add raw roots there by hand.", "") for n in notes]
        key_note = _keep_key(ctx, cfg, str(identity.to_public()))
    except (OSError, UserError, ConfigError) as exc:
        raise UserError(
            f"all {moved} file(s) were restored and match the manifest, but setting up this machine stopped ({type(exc).__name__}). "
            "Don't restore again: run `uv run diagnoser init` with the same data root, then check [raw_roots] and [backup] in "
            "machine.toml and run `uv run diagnoser doctor`."
        ) from None
    restored_raw = counts["raw"] if raw_to is not None else 0
    raw = (
        f" and {restored_raw} raw file(s) into {len(counts['raw_tokens'])} folder(s) named by token ({', '.join(counts['raw_tokens'])})"
        if restored_raw else ""
    )
    skipped = f" Left out {counts['raw']} raw file(s) (--skip-originals)." if counts["raw"] and skip_raw else ""
    steps = (
        " Next: in .local/machine.toml, "
        + (
            "add any other raw root the old machine had under [raw_roots]"
            if raw_note
            else "add each raw root under [raw_roots] with its token"
            + (" (the restored folders, or the originals if they are still there)" if restored_raw else "")
        )
        + ", set portable and any [time_zones] and [inventory] exclude lines this machine had; "
        "then run `uv run diagnoser doctor` and `uv run diagnoser rebuild`."
    )
    msg = (
        f"Restored the archive{_made(counts)}: {counts['data']} file(s) into the data root{raw}. "
        f"Every file matched the manifest. Data root: {rep.summary()}.{skipped}"
        + "".join(f" {n}" for n in notes)
        + raw_note
        + key_note
        + steps
    )
    return msg, rep.ok
