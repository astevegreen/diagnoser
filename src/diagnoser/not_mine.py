"""A paper that isn't this person's: out of their records, and back again if that was wrong.

- It leaves with everything that was read from it. The original file isn't touched, moved or renamed.
- It is a dismissal (`review.dismiss`) that says why, so every reader of the records, an older version's included, already
  leaves it out: `document_dismissed` with `why: "not_mine"`, undone by `document_restored`. A checked paper's file goes from
  `verified/` too. What was checked becomes the staging file's record, and `not_mine` in it keeps the rest of the verified
  file, so that "Put it back" writes the same file again.
- Filed under another of the household, the staging file moves to that person's folder and waits on Review as any new paper
  does, with `moved_from` in it; the Inventory's own answer to whose the file is changes with it. Nothing of it counts for
  them until they check it, and it is never read automatically: their name was not what the page was checked for.
- What the person put on their lists themselves (a medicine, an issue) stays theirs to take back, and a brief already saved
  keeps what it printed.
"""

from __future__ import annotations

import contextlib
import json
import re
import secrets
import tomllib
from pathlib import Path

from diagnoser import inventory, review
from diagnoser.errors import UserError
from diagnoser.events import append as append_event
from diagnoser.paths import atomic_write_text

WHY = "not_mine"
AWAY = "not_mine"  # in the staging file of a paper taken out
CAME = "moved_from"  # in that of a paper filed under somebody else
BY_HAND = "filed_by_hand"  # and there for good: such a paper is never read automatically
_ASKED = ("paper_name", "wrong_person")  # what the page was found to say about another person's records
FHIR = ("this came with a health-record file, which is one person's as a whole, so it can't be taken out on its own. "
        "Drop its rows below instead")


def household(root: Path) -> dict[str, str]:
    """Everybody's profile token and the name they go by here."""
    try:
        people = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles") or {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    return {t: str(p.get("display_name") or t) for t, p in people.items() if isinstance(p, dict)} if isinstance(people, dict) else {}


def _path(root: Path, profile: str, doc_id: str) -> Path:
    return review.staging_path(root, profile, doc_id)


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _event(kind: str, now: str, doc_id: str, **said) -> dict:
    return {"id": f"ev-{secrets.token_hex(8)}", "ts": now, "kind": kind, "doc_id": doc_id, **said}


def _together(root: Path, doc_id: str) -> list[str]:
    """The paper, and the other parts of the long text it is a part of: one text is one person's."""
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    return list(dict.fromkeys([doc_id, *(p.doc_id for p in inv.parts_of(doc_id))]))


def _theirs(root: Path, profile: str, doc_id: str) -> tuple[dict, dict | None]:
    """The paper as it stands in this person's records: its staging file, and its verified one when it was checked."""
    verified = _read(review.verified_path(root, profile, doc_id))
    staging = _read(_path(root, profile, doc_id))
    if staging is None and verified is None:
        raise UserError("that paper isn't in these records; reload the page")
    if (verified or (staging or {}).get("record") or {}).get("source_kind") == "fhir":
        raise UserError(FHIR)
    if staging is not None and review.open_reading(staging):
        raise UserError("results read from this note are waiting to be checked. Check them or set them aside first, then come back here")
    return staging or {}, verified


def give(root: Path, choices: dict[str, str], machine: str, now: str | None = None) -> tuple[int, int, list[str]]:
    """Say whose papers are, for several at once: {doc_id: a person of this household}. A paper nobody has read yet is
    simply theirs from now on. One that is in somebody else's records is taken out there and filed under them, as
    "This paper isn't mine" does. Returns (how many papers changed, how many of those had been read, why the rest couldn't)."""
    path = root / "private" / "inventory.json"
    names, owners = household(root), inventory.root_owners(root)
    inv = inventory.Inventory.load_or_empty(path)
    read, unread, refused = [], 0, []
    settled: set[str] = set()
    for doc_id, to in choices.items():
        if doc_id in settled or doc_id not in inv.entries or to not in names:
            continue
        docs = [doc_id, *(p.doc_id for p in inv.parts_of(doc_id) if p.doc_id != doc_id)]
        settled |= set(docs)
        elsewhere = next(((d, who) for d in docs if (who := owners.holder(d)) not in (None, to)), None)
        if elsewhere:
            read.append((*elsewhere, to))
        elif any(inventory.profile_of(inv.entries[d], owners) != to for d in docs):
            for d in docs:
                inv.entries[d].profile = to
            unread += 1
    if unread:
        atomic_write_text(path, inv.to_json())
    for d, who, to in read:
        try:
            take_out(root, who, d, machine, to=to, now=now)
        except UserError as exc:
            refused.append(str(exc))
    moved = len(read) - len(refused)
    return unread + moved, moved, refused


def about(root: Path, profile: str, doc_id: str) -> dict:
    """What the page that asks shows. Raises UserError when the paper can't be taken out."""
    from diagnoser import trust

    staging, verified = _theirs(root, profile, doc_id)
    if staging.get("status") == "skipped" and verified is None and not staging.get(AWAY):
        raise UserError("this paper is already dismissed. Restore it on the Review page first")
    names = household(root)
    rec = verified or staging.get("record") or {}
    return {
        "profile": profile, "doc_id": doc_id, "me": names.get(profile, profile), "doc_date": rec.get("doc_date"), "doc_type": rec.get("doc_type"),
        "others": [(t, n) for t, n in names.items() if t != profile], "parts": len(_together(root, doc_id)),
        "checked": verified is not None and not trust.is_auto_read_doc(verified), "saved": verified is not None,
        "away": bool(staging.get(AWAY)) and verified is None, "came_from": _came_from(root, profile, doc_id),
        "likely": next((t for t in [*(staging.get("paper_name") or {}).get("like", []), *(staging.get("wrong_person") or [])] if t in names and t != profile), ""),
    }


def take_out(root: Path, profile: str, doc_id: str, machine: str, to: str = "", now: str | None = None) -> list[dict]:
    """Take a paper, and the other parts of its text, out of this person's records; file it under `to` when that is given.
    Returns the events."""
    now = now or review._now()
    if to and (to == profile or to not in household(root)):
        raise UserError("pick somebody else of this household from the list")
    if to and _came_from(root, profile, doc_id) == to:  # back where it was before, as it was there
        put_back(root, to, doc_id, machine, now)
        return []
    docs, found = _together(root, doc_id), {}
    for d in docs:
        try:
            staging, verified = _theirs(root, profile, d)
        except UserError:
            if d == doc_id:
                raise
            continue  # a part that was never read has nothing to take out
        if staging.get("status") == "skipped" and verified is None and not (staging.get(AWAY) and to):
            if d == doc_id:
                raise UserError("this paper is already out of these records; reload the page")
            continue
        if to and (_path(root, to, d).exists() or review.verified_path(root, to, d).exists()):
            raise UserError(f"{household(root)[to]}'s records already hold this paper, so it can only be taken out here")
        found[d] = (staging, verified)
    had = _file_under(root, docs, to) if to else {}
    out, done = [], []
    try:
        for d, (staging, verified) in found.items():
            out.append(_take_one(root, profile, d, machine, now, staging, verified, to, had.get(d)))
            done.append(d)
    except OSError:
        if had and not done:
            _file_back(root, had)
        raise
    if any(review.date_order.proves(s) for s, _ in found.values()):
        review._dates_again(root, profile, None)
    return out


def _take_one(root: Path, profile: str, doc_id: str, machine: str, now: str, staging: dict, verified: dict | None, to: str, had) -> dict:
    away = staging.get(AWAY)
    kept = dict(staging)
    if away is None or verified is not None:
        away = {"at": now, "machine": machine, "was": "staged"}
        if verified is not None:
            away |= {"was": "verified", "rest": {k: verified[k] for k in review._META if k in verified}, "checked_at": staging.get("verified_at") or verified.get("verified_at")}
            kept["record"] = {k: v for k, v in verified.items() if k not in review._META}
            for k in ("review", "reopened", "verified_at"):  # a correction that was open ends with the paper
                kept.pop(k, None)
        kept |= {"doc_id": doc_id, "profile": profile}
    kept.pop(CAME, None)  # who had it before them can no longer undo that: it is this person's to give back
    path, checked = _path(root, profile, doc_id), review.verified_path(root, profile, doc_id)
    before = path.read_text(encoding="utf-8") if path.exists() else None
    checked_before = checked.read_text(encoding="utf-8") if checked.exists() else None
    event = _event("document_dismissed", now, doc_id, why=WHY, **({"to": to} if to else {}))
    if to:
        theirs = {k: v for k, v in kept.items() if k not in (*_ASKED, AWAY, "dismissed_at", "dismissed_machine")}
        if "dismissed_review" in theirs:
            theirs["review"] = theirs.pop("dismissed_review")
        theirs |= {
            "status": "staged", "profile": to, BY_HAND: True,
            CAME: {**away, "profile": profile, "inventory": had, "asked": {k: kept[k] for k in _ASKED if k in kept}, "checks": kept.get("checks") or []},
        }
        if away["was"] == "verified":  # its warnings were answered then, and its rows may have moved since they were made
            theirs["checks"] = []
        new = _path(root, to, doc_id)
        new.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(new, _dump(theirs))
    else:
        kept |= {"status": "skipped", "dismissed_at": now, "dismissed_machine": machine, AWAY: away}
        if "review" in kept:  # kept so that putting it back brings the draft back
            kept["dismissed_review"] = kept.pop("review")
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, _dump(kept))
    try:
        if to and before is not None:
            path.unlink()
        if checked_before is not None:
            checked.unlink()
        append_event(root, profile, machine, event)
    except OSError:
        with contextlib.suppress(OSError):
            if before is not None:
                atomic_write_text(path, before)
            elif not to:
                path.unlink()
            if checked_before is not None:
                atomic_write_text(checked, checked_before)
            if to:
                _path(root, to, doc_id).unlink()
        raise
    return event


def _file_under(root: Path, docs: list[str], to: str) -> dict[str, str | None]:
    """Say in the Inventory whose the files are now. Returns what it said before."""
    path = root / "private" / "inventory.json"
    inv = inventory.Inventory.load_or_empty(path)
    had = {d: inv.entries[d].profile for d in docs if d in inv.entries}
    for d in had:
        inv.entries[d].profile = to
    if had:
        atomic_write_text(path, inv.to_json())
    return had


def _file_back(root: Path, had: dict[str, str | None]) -> None:
    path = root / "private" / "inventory.json"
    inv = inventory.Inventory.load_or_empty(path)
    for d, profile in had.items():
        if d in inv.entries:
            inv.entries[d].profile = profile
    atomic_write_text(path, inv.to_json())


def _where(root: Path, profile: str, doc_id: str) -> tuple[Path, dict, dict] | None:
    """Where a paper taken out of this person's records lies now: (its staging file, that file's content, how it was)."""
    path = _path(root, profile, doc_id)
    data = _read(path)
    if data is not None and data.get("status") == "skipped" and isinstance(data.get(AWAY), dict):
        return path, data, data[AWAY]
    for other in sorted((root / "staging").glob(f"*/{doc_id}.json")):
        data = _read(other)
        if data is not None and other.parent.name != profile and isinstance(data.get(CAME), dict) and data[CAME].get("profile") == profile:
            return other, data, data[CAME]
    return None


def _came_from(root: Path, profile: str, doc_id: str) -> str:
    """Who had a paper that was filed under this person and that nobody has checked since, or ""."""
    data = _read(_path(root, profile, doc_id)) or {}
    if data.get("status") != "staged" or not isinstance(data.get(CAME), dict) or review.verified_path(root, profile, doc_id).exists():
        return ""
    return str(data[CAME].get("profile") or "")


def is_away(root: Path, profile: str, doc_id: str) -> bool:
    return _where(root, profile, doc_id) is not None


def put_back(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> bool:
    """Undo `take_out`, for every part of the text. Returns whether the paper counts again at once: it does when it was
    checked before, and otherwise it waits on Review as it did."""
    now = now or review._now()
    found = {d: w for d in _together(root, doc_id) if (w := _where(root, profile, d))}
    if doc_id not in found:
        raise UserError("that paper is already back; reload the page")
    names = household(root)
    for d, (path, data, _) in found.items():
        holder = path.parent.name
        if holder != profile and (data.get("status") != "staged" or review.verified_path(root, holder, d).exists()):
            raise UserError(f"{names.get(holder, holder)} has checked this paper since. Open it there and choose This paper isn't mine")
        if review.verified_path(root, profile, d).exists():
            raise UserError("these records already hold this paper")
    had = {d: away.get("inventory") for d, (_, _, away) in found.items() if "inventory" in away}
    counts = False
    for d, (path, data, away) in found.items():
        counts = _put_one(root, profile, d, machine, now, path, data, away) or counts
    if had:
        _file_back(root, had)
    if any(review.date_order.of(data) for _, data, _ in found.values()):
        review._dates_again(root, profile, None)
    return counts


def _put_one(root: Path, profile: str, doc_id: str, machine: str, now: str, path: Path, data: dict, away: dict) -> bool:
    before = path.read_text(encoding="utf-8")
    back = {k: v for k, v in data.items() if k not in (AWAY, CAME, BY_HAND, "dismissed_at", "dismissed_machine")} | {"profile": profile, "status": "staged"}
    if CAME in data:
        back |= {**(away.get("asked") or {}), "checks": away.get("checks") or []}
    if "dismissed_review" in back:
        back["review"] = back.pop("dismissed_review")
    home, checked = _path(root, profile, doc_id), review.verified_path(root, profile, doc_id)
    was_checked = away.get("was") == "verified" and isinstance(away.get("rest"), dict)
    if was_checked:
        rest = away["rest"]
        back.pop("review", None)
        back |= {"status": "auto_read" if isinstance(rest.get("reading"), dict) and not rest.get("verified_at") else "verified"}
        if away.get("checked_at"):
            back["verified_at"] = away["checked_at"]
        checked.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(checked, _dump(data["record"] | rest))
    try:
        home.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(home, _dump(back))
        append_event(root, profile, machine, _event("document_restored", now, doc_id, why=WHY))
        if path != home:
            path.unlink()
    except OSError:
        with contextlib.suppress(OSError):
            if was_checked:
                checked.unlink()
            if path != home:
                home.unlink()
            atomic_write_text(path, before)
        raise
    return was_checked


def took(root: Path, profile: str, doc_id: str) -> str:
    """Who holds a paper taken out of these records: a profile token, or "" for nobody."""
    found = _where(root, profile, doc_id) if re.fullmatch(review.DOC_ID, doc_id) else None
    return found[0].parent.name if found and found[0].parent.name != profile else ""
