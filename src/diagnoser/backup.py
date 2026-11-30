"""`diagnoser backup <dest>`: an age-encrypted archive on an external disk (PLAN §4.4, owner 12a).

- It runs `import` first and refuses while unimported files sit in inbox/.
  (M0 has no importers yet, so any import candidate makes it refuse.)
- It covers the raw roots, less the `[inventory] exclude` paths (files that belong
  to no one in Diagnoser), plus private/, staging/, verified/, events/,
  differentials/, imports/, inbox/, exports/ and mappings/. The cache and
  refcache/ are rebuilt, not backed up.
- The archive is built and encrypted in memory, so no plaintext copy touches a disk.
- `--new-key` makes an age key pair in the owner's own terminal: the secret
  key is shown once, for the password manager, and only the public key is saved.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
from datetime import date
from pathlib import Path

from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.layout import BACKED_UP, check_layout, iter_files
from diagnoser.paths import atomic_write_bytes, is_within


def import_inbox(ctx: Context, cfg: MachineConfig) -> int:
    """Importers arrive in M1 (FHIR) and M2 (Form JSON, Garmin). Nothing to run in M0."""
    return 0


def new_key(ctx: Context, stdin=None) -> str:
    import pyrage

    stdin = sys.stdin if stdin is None else stdin
    if stdin is None or not stdin.isatty():
        raise UserError("Run `uv run diagnoser backup --new-key` in your own terminal; the secret key is shown only there.")
    cfg = ctx.require()
    ident = pyrage.x25519.Identity.generate()
    cfg.backup_recipients.append(str(ident.to_public()))
    ctx.save(cfg)
    return (
        "New backup key. Save this secret key in your password manager now; it is shown only once\n"
        "and Diagnoser keeps only the public half:\n\n"
        f"    {ident}\n\n"
        "Without it, the backups can't be decrypted."
    )


def _members(cfg: MachineConfig) -> list[tuple[str, Path]]:
    out: list[tuple[str, Path]] = []
    for token, root in sorted(cfg.raw_roots.items()):
        if not root.is_dir():
            raise UserError(f"backup refused: raw root {token} isn't reachable")
        out += [(f"raw/{token}/{rel}", p) for rel, p in iter_files(root, cfg.exclude)]
    for folder in BACKED_UP:
        out += [(f"data/{folder}/{rel}", p) for rel, p in iter_files(cfg.data_root / folder)]
    return out


def run_backup(ctx: Context, cfg: MachineConfig, dest: Path) -> str:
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

    import_inbox(ctx, cfg)
    rep = check_layout(cfg.data_root)
    if rep.import_candidates:
        raise UserError(
            f"backup refused: {len(rep.import_candidates)} file(s) in inbox/ haven't been imported yet. "
            "Import them first, then back up."
        )
    if not rep.ok:
        raise UserError(f"backup refused: the data root fails the allowed-names check ({rep.summary()}). Run `uv run diagnoser doctor`.")

    members = _members(cfg)
    manifest = {"format": 1, "created": date.today().isoformat(), "machine": cfg.machine_id, "files": []}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for arcname, path in members:
            data = path.read_bytes()
            manifest["files"].append({"name": arcname, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()})
            info = tarfile.TarInfo(arcname)
            info.size = len(data)
            info.mtime = int(os.stat(path).st_mtime)
            tar.addfile(info, io.BytesIO(data))
        mbytes = json.dumps(manifest, indent=1, ensure_ascii=False).encode("utf-8")
        info = tarfile.TarInfo("manifest.json")
        info.size = len(mbytes)
        tar.addfile(info, io.BytesIO(mbytes))
    encrypted = pyrage.encrypt(buf.getvalue(), recipients)
    buf.close()

    stem = f"diagnoser-backup-{date.today().isoformat()}-{cfg.machine_id}"
    target, n = dest / f"{stem}.tar.age", 2
    while target.exists():
        target, n = dest / f"{stem}-{n}.tar.age", n + 1
    atomic_write_bytes(target, encrypted)
    size_mb = len(encrypted) / 1_000_000
    return f"Wrote {target.name}: {len(members)} files, {size_mb:.1f} MB, encrypted to {len(recipients)} key(s)."


def decrypt_listing(archive: Path, identity: str) -> list[str]:
    """Member names of a backup, for tests and a later `restore`."""
    import pyrage

    plain = pyrage.decrypt(archive.read_bytes(), [pyrage.x25519.Identity.from_str(identity)])
    with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
        return tar.getnames()
