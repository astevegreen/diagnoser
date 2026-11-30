"""Scrubbing free text against `private/identities.json` (PLAN §4.2).

Identifiers are left out where a field can be dropped; free text that is kept
(a condition label, a reaction, a note) passes through `Scrubber`, which
replaces every listed name, identifier, phone, address and email, and each
part of a listed name, with `[redacted]`. Matching ignores case and Unicode
normalization form. Numbers in lab values are never scrubbed: callers pass
only text fields.
"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

MASK = "[redacted]"
FIELDS = ("names", "identifiers", "phones", "addresses", "emails")
MIN_PART = 3  # name parts shorter than this ("Al", "Jo") would mask ordinary words


class Scrubber:
    def __init__(self, strings: list[str]):
        terms = {unicodedata.normalize("NFC", s).strip() for s in strings if s and s.strip()}
        self.terms = sorted(terms, key=len, reverse=True)
        self._re = (
            re.compile("|".join(rf"(?<!\w){re.escape(t)}(?!\w)" for t in self.terms), re.IGNORECASE) if self.terms else None
        )

    @classmethod
    def from_identities(cls, path: Path) -> "Scrubber":
        if not path.exists():
            return cls([])
        data = json.loads(path.read_text(encoding="utf-8"))
        strings: list[str] = []
        for person in data.get("profiles", {}).values():
            for field in FIELDS:
                strings += person.get(field, [])
            for name in person.get("names", []):
                strings += [p for p in re.split(r"[\s,.-]+", name) if len(p) >= MIN_PART]
        return cls(strings)

    def __call__(self, text):
        if not isinstance(text, str) or self._re is None:
            return text
        return self._re.sub(MASK, unicodedata.normalize("NFC", text))
