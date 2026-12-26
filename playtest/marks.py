"""What the app itself points at on the page of a paper being checked.

The desk keeps the marks of every such page a tester had in front of them (`marks.jsonl`), and the report asks them whether
a planted mistake was marked. So a check that the app gains or loses shows in the next round without a change here.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
_SILENT = {"option", "button", "script", "style"}  # words that aren't said about the row
_BOXES = {"hidden", "checkbox", "radio", "submit"}


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.found: list[dict] = []
        self.open: list[tuple[str, str]] = []  # (tag, what it is: a "mark", its "says", the "unread" lines, or "")
        self.unread = ""

    def _in(self, what: str) -> bool:
        return any(w == what for _, w in self.open)

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        names, ident = set(a.get("class", "").split()), a.get("id", "")
        if tag in _VOID:
            if tag == "input" and self._in("mark") and a.get("type", "text") not in _BOXES:
                self.found[-1]["text"] += f" {a.get('value', '')}"
            return
        what = ""
        if self._in("mark"):
            what = "says" if "checks" in names else ""
        elif self._in("unread"):
            what = "mark" if tag == "li" else ""
        elif tag == "fieldset" and ident.startswith("unread-"):
            what, self.unread = "unread", ident
        elif "flagged" in names or "checks" in names or {"banner", "warn"} <= names or (tag == "tr" and "warn" in names):
            what = "mark"
        if what == "mark":
            # Without a flagged row around it, all of it is what the app says.
            self.found.append({"id": self.unread if self._in("unread") else ident, "text": "", "says": "", "whole": "flagged" not in names})
        self.open.append((tag, what))

    def handle_endtag(self, tag):
        if tag in [t for t, _ in self.open]:
            while self.open.pop()[0] != tag:
                pass

    def handle_data(self, data):
        if self._in("mark") and not any(t in _SILENT for t, _ in self.open):
            self.found[-1]["text"] += f" {data}"
            if self._in("says"):
                self.found[-1]["says"] += f" {data}"


def marks_on(html: str) -> list[dict]:
    """Each mark on a page: the `id` of its place, the `text` there (with what the boxes hold), and what the app `says`."""
    page = _Page()
    page.feed(html)
    page.close()
    return [{"id": m["id"], "text": " ".join(m["text"].split()), "says": " ".join(m["text" if m["whole"] else "says"].split())} for m in page.found]


def _names(word: str, mark: dict) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", mark["text"], re.I) is not None


def pointing_at(what: str, test: str, marks: list[dict]) -> str:
    """What the app says of one planted mistake (its kind, and the test, medicine or allergy it is about), or nothing."""
    first = test.split()[0] if test else ""
    for m in marks:
        row, line = m["id"].split("-")[0], m["id"].startswith("unread-")
        if what == "date":
            hit = re.search(r"\bdate\b[^.;]*\bisn't printed", m["says"], re.I)
        elif what in ("row", "allergy"):
            hit = line and _names(test, m)
        elif what in ("strength", "start"):  # read wrongly: its row; a quoted line may be about something else of this medicine
            hit = row == "med" and _names(first, m)
        elif what in ("time", "extra dose"):  # left out: the printed line, or the row it is missing from
            hit = (line or row == "med") and _names(first, m)
        else:
            hit = row == "lab" and _names(test, m)
        if hit:
            return m["says"]
    return ""
