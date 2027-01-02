"""The spot check of FHIR imports on the page (PLAN §6 M1.1; the owner's choice, 3 Dec 2026).

`import` writes a FHIR bundle straight to `verified/`: its values are already
structured, so there is no transcription to verify. The owner checks a sample
of its rows against the source record instead.

- **The sample:** up to SAMPLE_LABS lab rows and SAMPLE_OTHER rows of every
  other table. Which ones is decided by hashing each row's key, so the sample
  is the same on both machines and at every visit. Rows dropped on the Rows
  page are left out.
- **"These rows match"** appends a `fhir_spot_checked` event naming the
  document and its version (`rowkey.stamp`), with the counts. It holds no free
  text and changes nothing in the cache.
- **A wrong row** is dropped on the Rows page or fixed with Correct. A
  correction makes a new version, which waits for its own check, on a new
  sample. Dropping or restoring a row doesn't make a new version, so a document
  already checked stays checked.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from diagnoser import events, rowdrop_page, rowkey
from diagnoser.dates import local_day
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID, PROFILE

KIND = "fhir_spot_checked"
SAMPLE_LABS = 10
SAMPLE_OTHER = 3


def _fhir_documents(root: Path) -> tuple[list[tuple[str, str, dict]], int]:
    """(profile, doc_id, record) of each verified FHIR document, and how many verified files couldn't be read."""
    out, unreadable = [], 0
    for path in sorted((root / "verified").glob("*/*.json")):
        profile, doc_id = path.parent.name, path.stem
        if not (re.fullmatch(PROFILE, profile) and re.fullmatch(DOC_ID, doc_id)):
            continue
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            unreadable += 1
            continue
        if isinstance(rec, dict) and rec.get("source_kind") == "fhir":
            out.append((profile, doc_id, rec))
    return out, unreadable


def _range(row: dict) -> str:
    """The range as imported: a FHIR row often has bounds and no range text."""
    low, high = row.get("ref_low"), row.get("ref_high")
    if low is None and high is None:
        return ""
    return f"{low} to {high}" if low is not None and high is not None else (f"from {low}" if high is None else f"up to {high}")


def _document(root: Path, profile: str, doc_id: str, rec: dict) -> dict:
    """One document as the page shows it: its sample, and `seen`, which names exactly that sample."""
    model = rowdrop_page.page_model(root, profile, doc_id)
    tables, picked, total = [], [], 0
    for t in model["tables"]:
        rows = [r for r in t["rows"] if not r["dropped"]]
        total += len(rows)
        limit = SAMPLE_LABS if t["table"] == "lab_results" else SAMPLE_OTHER
        chosen = sorted(rows, key=lambda r: hashlib.sha256(r["key"].encode("ascii")).hexdigest())[:limit]
        chosen.sort(key=lambda r: r["i"])
        if t["table"] == "lab_results":
            at = list(rowdrop_page.LAB_LABELS).index("ref_text")
            for r in chosen:
                item = rec["lab_results"][r["i"]]
                r["cells"][at] = r["cells"][at] or (_range(item) if isinstance(item, dict) else "")
        picked += [f"{t['table']}:{r['key']}" for r in chosen]
        if chosen:
            tables.append({"heading": t["heading"], "labels": t["labels"], "rows": chosen, "of": len(rows)})
    version = rowkey.stamp(rec)
    return {
        "profile": profile, "doc_id": doc_id, "doc_date": model["doc_date"], "reopened": model["reopened"], "tables": tables,
        "version": version, "rows": len(picked), "total": total,
        "seen": hashlib.sha256("\n".join([version, *picked]).encode("ascii")).hexdigest()[:16],
    }


def _checked(root: Path) -> dict[tuple[str, str, str], str]:
    """(profile, doc_id, version) -> when it was last checked."""
    out = {}
    for who, ev in events.read(root, (KIND,)):
        doc_id, version = ev.get("doc_id"), ev.get("version")
        if isinstance(doc_id, str) and isinstance(version, str):
            out[who, doc_id, version] = str(ev.get("ts") or "")
    return out


def page_model(root: Path) -> dict:
    """The FHIR documents still to check, each with its sample, and those checked as they are now."""
    docs, unreadable = _fhir_documents(root)
    checked = _checked(root)
    waiting, done = [], []
    for profile, doc_id, rec in docs:
        try:
            when = checked.get((profile, doc_id, rowkey.stamp(rec)))
            if when is None:
                waiting.append(_document(root, profile, doc_id, rec))
            else:
                done.append({"profile": profile, "doc_id": doc_id, "doc_date": rec.get("doc_date"), "at": local_day(when)})
        except UserError:
            unreadable += 1
    return {"waiting": waiting, "done": done, "unreadable": unreadable}


def confirm(root: Path, profile: str, doc_id: str, seen: str, machine: str, now: str | None = None) -> str:
    """Record that the sample the owner saw matches its source. Returns the page message.

    A second submit of the same check appends nothing."""
    rec = next((r for p, d, r in _fhir_documents(root)[0] if (p, d) == (profile, doc_id)), None)
    if rec is None:
        raise UserError("that document isn't a FHIR import the page listed")
    doc = _document(root, profile, doc_id, rec)
    if doc["reopened"]:
        raise UserError(f"document {doc_id} is open for a correction; verify the correction first")
    if (profile, doc_id, doc["version"]) in _checked(root):
        return "unchanged"
    if seen != doc["seen"]:
        raise UserError(f"document {doc_id} changed since the page was shown; check the rows below")
    events.append(root, profile, machine, events.new(KIND, now, doc_id=doc_id, version=doc["version"], rows=doc["rows"], total=doc["total"]))
    return "spot_checked"
