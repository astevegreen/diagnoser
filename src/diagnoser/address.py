"""Codes that stand in an address where a health word would: a test, a measurement, a diary (ARCHITECTURE 5.7).

A browser keeps the addresses it opened, and Windows can list them. A code is the same on every start and every
computer, so an open tab or a bookmark still works. It keeps the word out of sight and is no secret: whoever has this
code can work out which test it stands for. `kind` keeps two lists' codes apart."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable

PATTERN = r"[0-9a-f]{16}"


def code(kind: str, key: str) -> str:
    return hashlib.sha256(f"{kind}\x1f{key}".encode("utf-8")).hexdigest()[:16]


def find(kind: str, wanted: str, items: Iterable, key: Callable = lambda item: item.key):
    """The item whose code is `wanted`, or None."""
    return next((item for item in items if code(kind, key(item)) == wanted), None)
