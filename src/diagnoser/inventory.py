"""private/inventory.json: doc_id -> raw root token, relative path, SHA-256.

M0 holds only the lookup rules; M1.0 fills the inventory. Paths are relative
to their raw root, use '/', and are NFC-normalized, and so are lookups,
because files uploaded from a Mac or an iPhone can have NFD names.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

from diagnoser.paths import rel_key


def doc_id_for(sha256: str) -> str:
    return sha256[:16]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@dataclass
class Entry:
    doc_id: str
    root: str
    path: str
    sha256: str


@dataclass
class Inventory:
    entries: dict[str, Entry] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "Inventory":
        data = json.loads(path.read_text(encoding="utf-8"))
        docs = data.get("documents", {})
        return cls({k: Entry(k, v["root"], rel_key(v["path"]), v["sha256"]) for k, v in docs.items()})

    def to_json(self) -> str:
        docs = {
            k: {"root": e.root, "path": e.path, "sha256": e.sha256} for k, e in sorted(self.entries.items())
        }
        return json.dumps({"version": 1, "documents": docs}, indent=2, ensure_ascii=False) + "\n"

    def add(self, root: str, rel: str, sha256: str) -> Entry:
        e = Entry(doc_id_for(sha256), root, rel_key(rel), sha256)
        self.entries[e.doc_id] = e
        return e

    def lookup(self, root: str, rel: str) -> Entry | None:
        key = rel_key(rel)
        for e in self.entries.values():
            if e.root == root and e.path == key:
                return e
        return None

    def by_hash(self, sha256: str) -> Entry | None:
        return self.entries.get(doc_id_for(sha256))
