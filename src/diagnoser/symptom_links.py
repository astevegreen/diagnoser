"""From a symptom a document tells of to an issue (PLAN §6.6, the third part; owner, 24 Dec 2026).

A verified document's `symptoms` rows say what the person felt; an issue is a problem the owner follows on the page.
The owner joins the two on the document's Rows page, which the Issues page links to for each symptom in no issue:
**Start an issue from this** makes a new issue filled in from the row (a closed one with its dates, when it is over), and
**Add to an existing issue** links the row to one there is. Both are events (`issues.py`: `from_symptom` on `issue_reported`, and `symptom_attached`) that name
the row by its document and row key (`rowkey.py`), so a correction keeps the link. A row in an issue isn't offered again, until
**Take it out** ends the link (`symptom_detached`): the row stays, in no issue, and offers the two forms. That goes for the issue the
row started too, which stays with its title, dates and check-ins: the owner may have worked on it since.

Nothing is linked by code: two symptoms with the same words can be two problems, and that is the owner's to say. A row
nobody linked still reaches a differential (`evidence.py`, `other_symptoms`).
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from diagnoser import events, ideas, issues, review_words, rowdrop, rowkey
from diagnoser.dates import date_precision, read_event_date
from diagnoser.errors import UserError
from diagnoser.place import place

TABLE = "symptoms"
_GONE = "that symptom isn't one the page listed; reload the page"
_NOTED = ("course", "triggers", "relief", "treatment_tried", "detail")  # what goes in the new issue's notes, in the document's words


class Rows:
    """The verified rows that row keys name, each document read once."""

    def __init__(self, root: Path, profile: str):
        self._root, self._profile = root, profile
        self._history = rowkey.lineage(ev for _who, ev in events.read(root, (rowkey.REVISED,), profile))
        self._docs: dict[str, tuple[dict, str, dict[str, int]] | None] = {}

    def record(self, doc_id: str) -> tuple[dict, str, dict[str, int]] | None:
        """(the record, its stamp, print -> place among its symptoms), or None when it isn't verified here."""
        if doc_id not in self._docs:
            try:
                rec = rowdrop._verified(self._root, self._profile, doc_id)
                self._docs[doc_id] = rec, rowkey.stamp(rec), {p: i for i, p in enumerate(rowkey.prints(rec.get(TABLE)))}
            except UserError:
                self._docs[doc_id] = None
        return self._docs[doc_id]

    def find(self, named: dict) -> int | None:
        """The place of the row `named` (`doc_id`, `row_key`) among its document's symptoms as they are now, or None."""
        got = self.record(named["doc_id"])
        if got is None:
            return None
        _rec, stamp, places = got
        return places.get(rowkey.trace(named["row_key"], TABLE, self._history.get(named["doc_id"], {}), stamp))


def _links(rows: Rows, profile: str, book: issues.Book) -> dict[tuple[str, int], list[str]]:
    """(doc_id, place) -> the issues the row is in, for each link that still finds its row."""
    out: dict[tuple[str, int], list[str]] = {}
    for link in book.symptoms:
        if link["profile"] == profile and (at := rows.find(link)) is not None:
            mine = out.setdefault((link["doc_id"], at), [])
            if link["issue_id"] not in mine:
                mine.append(link["issue_id"])
    return out


def _date(value, day_first: bool) -> str:
    """A date as the form takes it, or "" for one it can't ("six months")."""
    got = read_event_date(value, day_first=day_first)[0] if value else None
    return got if date_precision(got) else ""


def _start(item: dict, day_first: bool) -> dict:
    """What "Start an issue from this" is filled in with: the row's own words, for the owner to change."""
    labels, ended, status = review_words.labels(TABLE), _date(item.get("ended"), day_first), item.get("status")
    noted = "; ".join(f"{labels[k]}: {item[k]}" for k in _NOTED if item.get(k))
    over = status == ideas.RESOLVED or bool(ended and status != ideas.ACTIVE)
    return {
        "title": str(item.get("title") or "")[:issues.TEXT_MAX], "body_site": str(item.get("body_site") or "")[:issues.TEXT_MAX], "body_system": None,
        "onset": _date(item.get("onset"), day_first), "notes": noted[:issues.NOTE_MAX],
        "over": over, "ended": ended if over else "",  # an end beside "still there" would be refused as it stands
    }


def told(item: dict) -> str:
    """A symptom in a line: what, where, and when as the document says it."""
    when = [f"{word} {item[k]}" for k, word in (("onset", "began"), ("ended", "ended")) if item.get(k)]
    status = {ideas.ACTIVE: "still there", ideas.RESOLVED: "gone"}.get(item.get("status"))
    title, site = str(item.get("title") or ""), str(item.get("body_site") or "")
    where = "" if site.casefold() in title.casefold() else site  # "aching left knee" has said where
    return ", ".join(x for x in (title, where, *when, status) if x)


def picked(root: Path, profile: str, book: issues.Book, form: dict) -> dict:
    """The row a form names, as an event names it. Refused when it isn't there now, is dropped, or is in an issue already."""
    named = {"doc_id": str(form.get("symptom_doc") or ""), "row_key": str(form.get("symptom_key") or "")}
    rows = Rows(root, profile)
    at = rows.find(named)
    if at is None:
        raise UserError(_GONE)
    if at in rowdrop.dropped(root, profile, named["doc_id"]).get(TABLE, set()):
        raise UserError("that symptom's row is dropped; restore it first")
    if _links(rows, profile, book).get((named["doc_id"], at)):
        raise UserError("that symptom is already in an issue; reload the page")
    rec, _stamp, _places = rows.record(named["doc_id"])
    return named | {"row_key": rowkey.keys(rec, TABLE)[at]}


def linked(root: Path, profile: str, book: issues.Book, issue_id: str, form: dict) -> list[dict]:
    """The links that put the row a form names in this issue, as their events name it. More than one only when two machines
    each added it, on either side of a correction. Refused when the row isn't there now, or isn't in the issue."""
    named = {"doc_id": str(form.get("symptom_doc") or ""), "row_key": str(form.get("symptom_key") or "")}
    rows = Rows(root, profile)
    at = rows.find(named)
    if at is None:
        raise UserError(_GONE)
    mine = [{"doc_id": x["doc_id"], "row_key": x["row_key"]} for x in book.symptoms
            if (x["profile"], x["issue_id"], x["doc_id"]) == (profile, issue_id, named["doc_id"]) and rows.find(x) == at]
    if not mine:
        raise UserError("that symptom isn't in this issue; reload the page")
    return mine


def for_rows(root: Path, profile: str, doc_id: str, items: list, keys: list[str], *, day_first: bool = False) -> tuple[dict[int, dict], list[dict]]:
    """For a document's Rows page: place -> the row as a form names it (`symptom`), with the issues it is in (`in_issues`) or
    what the two forms are filled in with (`start`); and the profile's issues, to pick one from."""
    book = issues.load(root, profile)
    links = _links(Rows(root, profile), profile, book)
    out: dict[int, dict] = {}
    for i, item in enumerate(items):
        mine = links.get((doc_id, i))
        if mine:
            out[i] = {"symptom": {"doc_id": doc_id, "row_key": keys[i]}, "in_issues": [book.issues[(profile, x)] for x in mine]}
        elif isinstance(item, dict):
            out[i] = {"symptom": {"doc_id": doc_id, "row_key": keys[i], "start": _start(item, day_first)}}
    return out, listed(book, profile)


def listed(book: issues.Book, profile: str) -> list[dict]:
    """The profile's issues for a list to pick from, the active ones first."""
    mine = [i for i in book.issues.values() if i["profile"] == profile]
    return sorted(mine, key=lambda i: (i["status"] != "active", i["title"].casefold(), i["issue_id"]))


def _shown(profile: str, doc_id: str, key: str, item: dict, doc: dict) -> dict:
    return {"told": told(item), "place": place(item), "doc_id": doc_id, "doc_type": doc.get("doc_type"), "doc_date": doc.get("doc_date"),
            "href": f"/review/{profile}/{doc_id}/rows#{TABLE}-{key.split('.', 1)[1]}"}


def by_issue(root: Path, profile: str, book: issues.Book) -> dict[str, list[dict]]:
    """issue_id -> the documents' symptoms in it, for the Issues page. A dropped row isn't listed."""
    if not any(link["profile"] == profile for link in book.symptoms):
        return {}
    rows = Rows(root, profile)
    links = _links(rows, profile, book)
    gone = {doc_id: rowdrop.dropped(root, profile, doc_id).get(TABLE, set()) for doc_id in {d for d, _at in links}}
    out: dict[str, list[dict]] = {}
    for (doc_id, at), mine in sorted(links.items()):
        rec, _stamp, _places = rows.record(doc_id)
        if at not in gone[doc_id]:
            for issue_id in mine:
                out.setdefault(issue_id, []).append(_shown(profile, doc_id, rowkey.keys(rec, TABLE)[at], rec[TABLE][at], rec))
    return out


def loose(root: Path, profile: str, book: issues.Book, cache_db: Path | None) -> list[dict]:
    """The documents' symptoms that are in no issue, as of the last rebuild, for the Issues page: each links to its row, which
    has the two forms. Empty without a cache."""
    from diagnoser import trends

    conn = trends.open_cache(cache_db) if cache_db else None
    if conn is None:
        return []
    try:
        cached = [dict(r) for r in conn.execute(
            "SELECT s.*, d.doc_type, d.doc_date, k.key AS row_key FROM symptoms s JOIN documents d USING (doc_id) "
            "JOIN profiles p ON p.profile_id = s.profile_id JOIN row_keys k ON k.tbl = 'symptoms' AND k.row_id = s.id "
            "WHERE p.token = ? ORDER BY COALESCE(d.doc_date, '') DESC, s.id", (profile,))]
    except sqlite3.Error:
        return []  # a cache from before symptoms, or one that can't be read
    finally:
        conn.close()
    rows = Rows(root, profile)
    links = _links(rows, profile, book)
    linked = {doc_id for doc_id, _at in links}  # only these documents are read
    return [_shown(profile, r["doc_id"], r["row_key"], r, r) for r in cached
            if r["doc_id"] not in linked or (r["doc_id"], rows.find(r)) not in links]
