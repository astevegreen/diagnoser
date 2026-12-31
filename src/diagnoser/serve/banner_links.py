"""Links inside banner text: a banner that names a page or button takes the owner there.

Messages are plain text (they are also printed, logged and compared), so the link is added when a page shows one: every
template puts a banner's text through the `linked` filter, and a background task's result carries `find()`'s links for
enhance.js. Only the phrases below become links, always to the fixed address beside them.
"""

from __future__ import annotations

import re

from markupsafe import Markup, escape

from diagnoser.serve.page_words import page_words

UPDATE_DATABASE = "/setup#update-database"
IMPORT_INBOX = "/setup#step-import_rebuild"
EXTRACT = "/setup/run/extract"
SCAN = "/setup#step-inventory"

# What a message says -> where it is done. The longest phrase that fits wins.
PHRASES = {
    "Update database on Setup": UPDATE_DATABASE,
    "Update database": UPDATE_DATABASE,
    "Import inbox & Garmin on Setup": IMPORT_INBOX,
    "Import inbox & Garmin": IMPORT_INBOX,
    "Read new papers on Setup": EXTRACT,
    "Read new papers": EXTRACT,
    "Scan record folders on Setup": SCAN,
    "Scan record folders": SCAN,
    "AI reader key on Setup": "/setup#gemini-key",
    "Look up medication names on Setup": "/setup#step-meds_issues",
    "Agent data settings on the Home page": "/#agent-data",
    "Privacy list section on Setup": "/setup#identities",
    "on Setup under Encrypted backup": "/setup#backup",
    "on Setup under Auto-read": "/setup#auto-read",
    "under Auto-read on Setup": "/setup#auto-read",
    "Open Setup, Encrypted backup": "/setup#backup",
    "Open Restore a backup": "/setup/restore/review",
    "sex is male on Setup": "/setup#profiles",
    "turned off on the Home page": "/#agent-data",
    "ready for your review": "/review",
    "see why they wait": EXTRACT + "#waiting",
    "open Briefs and look under Allergies": "/briefs#allergies",
    "on Inventory": "/inventory#assign",
    "Open Inventory": "/inventory#assign",
    "Source map": "/sources",
    "Phone queue": "/phone",
    "Safety rules": "/safety",
    "Issues page": "/issues",
    "Home page": "/",
    "the page What was sent": "/sent",
    "Open Setup": "/setup",
    "on Setup": "/setup",
}
# "Update database refused: ..." names what was refused, not what to press, so it is no link.
_FIND = re.compile(r"\b(?:" + "|".join(re.escape(p) for p in sorted(PHRASES, key=len, reverse=True)) + r")\b(?! refused)")


def find(text: str) -> list[dict[str, str]]:
    """The phrases of `text` that are links, in the order they stand, each with its address."""
    return [{"text": m.group(), "href": PHRASES[m.group()]} for m in _FIND.finditer(text or "")]


def linked(text: object) -> Markup:
    """`text` in the page's words (`page_words`) and escaped, with its phrases as links. Text that is already markup is left as it is."""
    if isinstance(text, Markup):
        return text
    raw = "" if text is None else page_words(str(text))
    out, at = Markup(""), 0
    for m in _FIND.finditer(raw):
        out += escape(raw[at:m.start()]) + Markup('<a href="{}">{}</a>').format(PHRASES[m.group()], m.group())
        at = m.end()
    return out + escape(raw[at:])
