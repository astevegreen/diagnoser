"""Path helpers: NFC normalization, containment, atomic writes."""

from __future__ import annotations

import os
import secrets
import unicodedata
from pathlib import Path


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
