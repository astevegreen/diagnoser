"""Path helpers: NFC normalization, containment, atomic writes."""

from __future__ import annotations

import fnmatch
import os
import secrets
import unicodedata
from collections.abc import Sequence
from pathlib import Path, PurePosixPath


def nfc(s: str) -> str:
    return unicodedata.normalize("NFC", s)


def rel_key(rel: str) -> str:
    """A raw-root-relative path as stored in inventory.json: NFC, '/', no leading './'."""
    s = nfc(rel).replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.strip("/")


def _canon(p: Path | str) -> str:
    return os.path.normcase(os.path.abspath(nfc(str(p)))).rstrip("\\/")


def is_within(child: Path | str, parent: Path | str) -> bool:
    """True if `child` is `parent` or inside it (case-insensitive on Windows, NFC)."""
    c, p = _canon(child), _canon(parent)
    return c == p or c.startswith(p + os.sep)


def is_exclude_pattern(value: str) -> bool:
    return "*" in value or "?" in value


def _norm_glob(s: str) -> str:
    out = nfc(s).replace("\\", "/")
    return out.casefold() if os.name == "nt" else out


def matches_exclude_pattern(path: Path | str, pattern: str, *, rel: str | None = None) -> bool:
    pat = nfc(pattern).strip()
    if not pat:
        return False
    if Path(pat).is_absolute():
        pat_abs_norm = _norm_glob(os.path.abspath(pat))
        full_norm = _norm_glob(os.path.abspath(nfc(str(path))))
        return fnmatch.fnmatchcase(full_norm, pat_abs_norm)
    if "/" in pat or "\\" in pat or ":" in pat:
        if rel is None:
            return False
        pat_rel_norm = _norm_glob(rel_key(pat))
        rel_norm = _norm_glob(rel_key(rel))
        return fnmatch.fnmatchcase(rel_norm, pat_rel_norm)
    target = rel_key(rel) if rel is not None else str(path)
    name = PurePosixPath(target).name if "/" in target else Path(target).name
    return fnmatch.fnmatchcase(_norm_glob(name), _norm_glob(pat))


def is_excluded_path(
    path: Path | str,
    exclude: Sequence[Path] = (),
    exclude_patterns: Sequence[str] = (),
    *,
    rel: str | None = None,
) -> bool:
    if exclude and any(is_within(path, x) for x in exclude):
        return True
    if exclude_patterns and any(matches_exclude_pattern(path, pat, rel=rel) for pat in exclude_patterns):
        return True
    return False


def tmp_name(final: Path) -> Path:
    """Our own interrupted writes look like `<name>.<8 hex>.tmp`."""
    return final.with_name(f"{final.name}.{secrets.token_hex(4)}.tmp")


def atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tmp_name(path)
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def atomic_write_text(path: Path, text: str) -> None:
    atomic_write_bytes(path, text.encode("utf-8"))
