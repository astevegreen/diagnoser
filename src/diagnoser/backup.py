"""`diagnoser backup <dest>`: an age-encrypted archive on an external disk (PLAN §4.4, owner 12a).

- It runs the importers `import` runs first (Garmin, FHIR, Genome, phone, through
  `cli.run_imports`), so phone responses, FHIR bundles and Garmin exports waiting
  in inbox/ are in the archive as imported results. An import that fails hard
  refuses the backup, with nothing archived.
- It still refuses while files the importers couldn't take sit in inbox/ (an
  unmatched bundle, a stray file): owner decision 12a. Responses the phone
  importer quarantines move to imports/ and don't block it.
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
  saves nothing). A second key is added only with `--add-key`.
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
from datetime import date, datetime, timezone
from pathlib import Path

from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.layout import BACKED_UP, check_layout, iter_files
from diagnoser.paths import atomic_write_text, is_excluded_path, is_within, tmp_name
from diagnoser.serve.tasks import TaskCancelled

STATUS_FILE = "backup_status.json"


def record_backup_status(ctx: Context, cfg: MachineConfig, files_count: int, size_bytes: int) -> dict:
    """Record the latest backup summary under `.local/` (never inside `data_root`, never any destination path)."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    status = {
        "last_backup_at": now.isoformat().replace("+00:00", "Z"),
        "last_backup_date": now.astimezone().date().isoformat(),
        "machine": cfg.machine_id,
        "files": int(files_count),
        "size_bytes": int(size_bytes),
    }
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


def last_status(ctx: Context) -> dict | None:
    """Read `.local/backup_status.json` safely, returning None when missing or malformed."""
    path = ctx.local / STATUS_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    parsed = _parse_backup_date(data.get("last_backup_date"), data.get("last_backup_at"))
    if parsed is None:
        return None
    files_count = _non_neg_int(data.get("files"))
    size_bytes = _non_neg_int(data.get("size_bytes"))
    machine = data.get("machine")
    if files_count is None or size_bytes is None or (machine is not None and not isinstance(machine, str)):
        return None
    date_str, at_str = parsed
    return {
        **data,
        "last_backup_date": date_str,
        "last_backup_at": at_str,
        "machine": machine or "",
        "files": files_count,
        "size_bytes": size_bytes,
    }


def _quiet(text: str = "", err: bool = False) -> None:
    pass


def import_inbox(ctx: Context, cfg: MachineConfig, say=_quiet, stopped: list[str] | None = None) -> str | None:
    """Run every importer `import` runs, the same code path; returns the import log's name, if one was written.

    The exception classes of any importer that stopped are appended to `stopped`.
    """
    from diagnoser.cli import run_imports_checked

    try:
        log, classes = run_imports_checked(ctx, cfg, say)
        if stopped is not None:
            stopped.extend(classes)
        return log
    except UserError as exc:
        raise UserError(
            f"backup refused: the import stopped ({exc}). Nothing was archived; fix that, "
            "run `uv run diagnoser import`, then back up."
        ) from None


def new_key(ctx: Context, stdin=None, say=print, prompt=None, add: bool = False) -> str:
    """Make a key pair; save its public half only after the owner pastes the secret back.

    The secret is shown once through `say`; the owner stores it, then pastes it at a hidden prompt.
    A mismatch, an empty answer or end of input saves nothing. When a key is already saved, a
    second one is added only with `add=True`, since any one secret then opens every backup.
    """
    import getpass

    import pyrage

    stdin = sys.stdin if stdin is None else stdin
    prompt = getpass.getpass if prompt is None else prompt
    if stdin is None or not stdin.isatty():
        raise UserError("Run `uv run diagnoser backup --new-key` in your own terminal; the secret key is shown only there.")
    cfg = ctx.require()
    have = len(cfg.backup_recipients)
    if have and not add:
        raise UserError(
            f"A backup key is already saved ({have} so far). Another one is added next to it, not instead of it: "
            "any one of the secret keys then opens every backup, and the old backups still need the old secret. "
            "To add one anyway, run `uv run diagnoser backup --new-key --add-key`. Nothing was saved."
        )
    ident = pyrage.x25519.Identity.generate()
    secret = str(ident)
    say(
        (f"This is backup key {have + 1}; the {'first still opens' if have == 1 else 'earlier ones still open'} backups.\n\n" if have else "")
        + "New backup key. Save this secret key in your password manager now; it is shown only once\n"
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
    cfg.backup_recipients.append(str(ident.to_public()))
    ctx.save(cfg)
    return f"Saved. The pasted secret matched; backup key {have + 1} is now in use."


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

    if not cfg.backup_recipients:
        raise UserError("No backup key yet. Run `uv run diagnoser backup --new-key` in your own terminal first.")
    recipients = [pyrage.x25519.Recipient.from_str(r) for r in cfg.backup_recipients]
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
    log = import_inbox(ctx, cfg, say, stopped=stopped)
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Backup cancelled.")
    rep = check_layout(cfg.data_root)
    if rep.import_candidates:
        why = f".local/logs/{log} and the page" if log else "the page"
        raise UserError(
            f"backup refused: the import left {len(rep.import_candidates)} file(s) in inbox/ it couldn't take "
            f"(why: {why}). Nothing was archived; sort them out, then back up."
        )
    if not rep.ok:
        raise UserError(f"backup refused: the data root fails the allowed-names check ({rep.summary()}). Run `uv run diagnoser doctor`.")

    members = _members(cfg)
    if cancel is not None and cancel.is_set():
        raise TaskCancelled("Backup cancelled.")
    if on_progress is not None:
        on_progress(0, len(members))

    stem = f"diagnoser-backup-{date.today().isoformat()}-{cfg.machine_id}"
    target, n = dest / f"{stem}.tar.age", 2
    while target.exists():
        target, n = dest / f"{stem}-{n}.tar.age", n + 1
    size = encrypt_stream(
        lambda out: write_tar(out, members, cfg.machine_id, on_progress=on_progress, cancel=cancel),
        target,
        recipients,
    )
    record_backup_status(ctx, cfg, len(members), size)
    msg = f"Wrote {target.name}: {len(members)} files, {size / 1_000_000:.1f} MB, encrypted to {len(recipients)} key(s)."
    if stopped:
        msg += f" Backed up, but one import step stopped ({', '.join(stopped)}); see the import log."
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
) -> None:
    """The archive as a tar stream into `out`, each file read in chunks; the manifest goes last."""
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


def encrypt_stream(produce, target: Path, recipients) -> int:
    """Encrypt what `produce(out)` writes into `target`, with no plaintext on any disk.

    `produce` runs in a thread and writes into an OS pipe (kernel memory); age
    reads the other end in chunks and writes ciphertext to a temporary file
    beside `target`, which is renamed into place only when both sides finish.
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

    tmp = tmp_name(target)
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
    """Member names of a backup, for tests and a later `restore`."""
    import pyrage

    plain = pyrage.decrypt(archive.read_bytes(), [pyrage.x25519.Identity.from_str(identity)])
    with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
        return tar.getnames()
