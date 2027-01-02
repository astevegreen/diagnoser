"""Delete Diagnoser's copy of a paper for good (docs/decisions, 17 and 18): the second step, after a paper was taken out.

- **What goes:** every file of the paper in `staging/` and `verified/`, whoever's folder it is in. The versions kept so that it
  could be put back are inside those files (`not_mine`, `moved_from`), however deep, and so are its draft and its paid replies.
- **What stays,** and the page names it: the original, saved briefs, recorded possibilities, portal files, the log, backups.
- **The marker** is a staging file with nothing of the paper in it: dismissed, an empty record, and `inventory.DELETED`. What
  asks whether a paper was read finds it as it finds any other, so the file in the person's folder isn't offered again.
- Only a paper that is in nobody's records can go, with every part of its text. The marker is written last: until then the
  paper is still listed as dismissed, so a delete that was cut short is finished by pressing the button again.
"""

from __future__ import annotations

import json
from pathlib import Path

from diagnoser import inventory, not_mine, review_files
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text

GONE = "this paper was already deleted for good"


def _files(root: Path, doc_id: str) -> list[Path]:
    """Every file of a paper, its readable copy (`.md`) and a copy that Google Drive made of one (` (1).json`) included."""
    return [p for kind in ("staging", "verified") for p in sorted((root / kind).glob(f"*/{doc_id}*")) if p.is_file()]


def _ready(root: Path, profile: str, doc_id: str) -> list[str]:
    """The paper and the other parts of its text, once all of them may go. Raises UserError when one may not."""
    if inventory.is_deleted(root, doc_id):
        raise UserError(GONE)
    parts = not_mine.together(root, doc_id)
    for path in (p for d in parts for p in _files(root, d) if p.name == f"{d}.json"):
        try:
            not_mine.read(path)  # one that can't be read may be somebody's checked copy
        except UserError:
            raise not_mine.damaged(root, path) from None
    names = not_mine.household(root)
    for d in parts:
        if who := not_mine.holder(root, d):
            whose = f"in {names.get(who, who)}'s records"
            raise UserError(f"this paper is still {whose}. Take it out there first" if d == doc_id else
                            f"another part of this text is still {whose}, and they go together. Take it out there first")
    staging = not_mine.read(review_files.staging_path(root, profile, doc_id)) or {}
    if "record" not in staging or staging.get("status") != "skipped":
        raise UserError("that paper isn't among the dismissed ones; reload the page")
    return parts


def about(root: Path, profile: str, doc_id: str) -> dict:
    """What the page that asks shows. Raises UserError when the paper can't be deleted."""
    parts = _ready(root, profile, doc_id)
    rec = (not_mine.read(review_files.staging_path(root, profile, doc_id)) or {}).get("record") or {}
    names = not_mine.household(root)
    entered = [(names[who], e) for who in names if any(e := not_mine.entered_from(root, who, parts))]  # it may have been with somebody else before
    entry = inventory.Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
    return {"profile": profile, "doc_id": doc_id, "me": names.get(profile, profile), "parts": len(parts),
            "doc_date": rec.get("doc_date"), "doc_type": rec.get("doc_type"), "filename": entry.name if entry and entry.path else "",
            "entered": entered}


@not_mine.one_at_a_time
def delete(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> int:
    """Delete every file of a dismissed paper and of the other parts of its text. Returns how many papers went."""
    parts = _ready(root, profile, doc_id)
    for d in sorted(parts, key=lambda d: d == doc_id):  # the one that was asked for goes last: its page can finish the rest
        left = review_files.staging_path(root, profile, d)
        for path in _files(root, d):
            if path != left:
                path.unlink(missing_ok=True)
        left.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(left, json.dumps({"doc_id": d, "profile": profile, "status": "skipped", "record": {},
                                            inventory.DELETED: now or review_files._now(), "deleted_machine": machine}, indent=2, sort_keys=True) + "\n")
    return len(parts)
