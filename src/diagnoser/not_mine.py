"""A paper that isn't this person's: out of their records, and back again if that was wrong.

- It leaves with everything that was read from it. The original file isn't touched, moved or renamed.
- It is a dismissal (`review_save.dismiss`) that says why, so every reader of the records, an older version's included, already
  leaves it out: `document_dismissed` with `why: "not_mine"`, undone by `document_restored`. A checked paper's file goes from
  `verified/` too. `not_mine` in the staging file holds both files whole, as they were (`files`), and "Put it back" writes
  exactly those: a correction that was open comes back open, and what happened to the paper meanwhile changes nothing in them.
- Filed under another of the household, a new staging file in that person's folder waits on Review as any new paper does,
  with the same block in it as `moved_from`; the Inventory's own answer to whose the file is changes with it. Nothing of it
  counts for them until they check it, and it is never read automatically: a person said whose it is, not the page.
- A move is several files, and a crash or two computers can leave it half done. The new copy is written first and the old
  person's files go last, so until then the paper is still theirs and the copy counts for nothing (`unfinished`): nobody can
  check it there, and moving it again, or back, finishes what was begun.
- A part of the text nobody has read yet has no file to move: its person changes on the Inventory only, and back again.
- A reply that was paid for and kept under the other person, with no paper there, goes back there when the paper is put back.
- What the person put on their lists themselves (a medicine, an issue) stays theirs to take back (`entered_from` lists them),
  and a brief already saved keeps what it printed.
"""

from __future__ import annotations

import contextlib
import copy
import functools
import json
import secrets
import tomllib
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from diagnoser import date_order, inventory, review_files, review_save, review_words
from diagnoser.errors import UserError
from diagnoser.events import WRITE
from diagnoser.events import append as append_event
from diagnoser.paths import atomic_write_text

WHY = "not_mine"
LEFT = "left_with"  # in a block: {person: the file they had of this paper with only a paid reply in it}
UNREAD = "unread_parts"  # in the block of the paper itself: {doc_id: whose the Inventory said a part nobody had read was}
AWAY = "not_mine"  # in the staging file of a paper taken out
CAME = "moved_from"  # in that of a paper filed under somebody else
BY_HAND = "filed_by_hand"  # and there for good: such a paper is never read automatically
_ASKED = ("paper_name", "wrong_person")  # what the page was found to say about another person's records
FHIR = ("this came with a health-record file, which is one person's as a whole, so it can't be taken out on its own. "
        "Drop its rows below instead")


def one_at_a_time(move: Callable) -> Callable:
    """Every move of a paper holds one lock from its first look to its last write, so of two presses at once the second sees
    what the first did. It is the lock of the medicine list's saves, which read the papers too, and no move waits for another."""
    @functools.wraps(move)
    def held(*args, **kwargs):
        with WRITE:
            return move(*args, **kwargs)
    return held


def household(root: Path) -> dict[str, str]:
    """Everybody's profile token and the name they go by here."""
    try:
        people = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles") or {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}
    return {t: str(p.get("display_name") or t) for t, p in people.items() if isinstance(p, dict)} if isinstance(people, dict) else {}


def _path(root: Path, profile: str, doc_id: str) -> Path:
    return review_files.staging_path(root, profile, doc_id)


def read(path: Path) -> dict | None:
    """A file's content, or None when there is no such file. One that can't be opened stops whoever asks."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise UserError("a file of this paper can't be read. Let Google Drive finish, then try again")
    return data


def damaged(root: Path, path: Path) -> UserError:
    """What a page says of one file of a paper that can't be read: which one, and what to do when waiting doesn't help."""
    kind, who = path.parent.parent.name, path.parent.name
    name = household(root).get(who, who)
    what = "checked copy" if kind == "verified" else "file waiting on Review"
    return UserError(f"one file of this paper can't be read: the {what} in {name}'s records ({kind}/{who}/{path.name} in the "
                     "Diagnoser folder). Let Google Drive finish, then try again. If it still can't be read, open that file's "
                     "version history in Google Drive (Manage versions), keep the latest version that is complete, and try again")


def _peek(path: Path) -> dict:
    """The same for a look around: a file that can't be read says nothing."""
    try:
        return read(path) or {}
    except (OSError, UserError):
        return {}


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, sort_keys=True) + "\n"


def _event(kind: str, now: str, doc_id: str, **said) -> dict:
    return {"id": f"ev-{secrets.token_hex(8)}", "ts": now, "kind": kind, "doc_id": doc_id, **said}


def _files_of(root: Path, doc_id: str) -> list[Path]:
    return [p for kind in ("staging", "verified") for p in sorted((root / kind).glob(f"*/{doc_id}.json"))]


def together(root: Path, doc_id: str) -> list[str]:
    """The paper, and the other parts of the long text it is a part of: one text is one person's. A part that was deleted for
    good (`delete_paper`) is nobody's."""
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    return list(dict.fromkeys([doc_id, *(p.doc_id for p in inv.parts_of(doc_id) if not inventory.is_deleted(root, p.doc_id))]))


# ---- where a paper is ----------------------------------------------------------------


def _trail(data: dict, checked: bool) -> list[dict]:
    """The people a copy of a paper came from, the last one first: each a block with `profile` and `files`, as it was with
    them. It ends where somebody checked the paper: from there on it is that person's to give away. `checked`: the copy's
    own person has a verified file."""
    away = data.get(AWAY) if data.get("status") == "skipped" else None
    block = away if isinstance(away, dict) else None if checked else data.get(CAME)
    out: list[dict] = []
    while isinstance(block, dict) and isinstance(block.get("files"), dict) and isinstance(block.get("profile"), str):
        out.append(block)
        if block["files"].get("verified") is not None:
            break
        block = (block["files"].get("staging") or {}).get(CAME)
    return out


def _holds(root: Path, profile: str, doc_id: str) -> bool:
    """Whether a paper is in this person's records: checked, or waiting on Review."""
    if review_files.verified_path(root, profile, doc_id).exists():
        return True
    data = _peek(_path(root, profile, doc_id))
    return "record" in data and data.get("status") != "skipped"


def unfinished(root: Path, profile: str, doc_id: str, data: dict) -> str:
    """Whose a paper still is when this person's staging file `data` is only the start of a move that never finished, or
    what one that was undone left behind; "" for any other."""
    if not isinstance(data.get(CAME), dict) or data.get("status") == "skipped" or review_files.verified_path(root, profile, doc_id).exists():
        return ""
    return next((b["profile"] for b in _trail(data, False) if b["profile"] != profile and _holds(root, b["profile"], doc_id)), "")


def holder(root: Path, doc_id: str) -> str:
    """The one person whose records a paper is in, or "" when it is in nobody's."""
    checked = sorted(p.parent.name for p in (root / "verified").glob(f"*/{doc_id}.json"))
    if checked:
        return checked[0]
    for path in sorted((root / "staging").glob(f"*/{doc_id}.json")):
        if _holds(root, path.parent.name, doc_id) and not unfinished(root, path.parent.name, doc_id, _peek(path)):
            return path.parent.name
    return ""


def elsewhere(root: Path, profile: str, doc_id: str, data: dict) -> str:
    """Somebody else whose records this paper is still in, so that `profile` can't check it, or ""."""
    checked = sorted(p.parent.name for p in (root / "verified").glob(f"*/{doc_id}.json") if p.parent.name != profile)
    return checked[0] if checked else unfinished(root, profile, doc_id, data)


def still_there(root: Path, who: str) -> str:
    """What a page says then."""
    name = household(root).get(who, who)
    return (f"this paper is still in {name}'s records, and it can be in one person's only. If it isn't {name}'s, open it in their "
            "records, choose This paper isn't mine, and say whose it is. Then check it here")


def _copies(root: Path, profile: str, doc_id: str) -> list[tuple[Path, dict, dict]]:
    """The copies of a paper that came from this person and that nobody has checked since, their own first: (the staging
    file, its content, how the paper was with this person)."""
    out = []
    for path in sorted((root / "staging").glob(f"*/{doc_id}.json"), key=lambda p: (p.parent.name != profile, p)):
        data = _peek(path)
        checked = review_files.verified_path(root, path.parent.name, doc_id).exists()
        if (block := next((b for b in _trail(data, checked) if b["profile"] == profile), None)) is not None:
            out.append((path, data, block))
    return out


def _checked_since(root: Path, profile: str, doc_id: str) -> str:
    """Who checked a paper after it came from this person, or ""."""
    for path in sorted((root / "verified").glob(f"*/{doc_id}.json")):
        data = _peek(_path(root, path.parent.name, doc_id))
        if path.parent.name != profile and any(b["profile"] == profile for b in _trail(data | {"status": ""}, False)):
            return path.parent.name
    return ""


def _came_from(root: Path, profile: str, doc_id: str) -> list[str]:
    """Those who had a paper before it was filed under this person, while nobody has checked it since."""
    checked = review_files.verified_path(root, profile, doc_id).exists()
    return [b["profile"] for b in _trail(_peek(_path(root, profile, doc_id)), checked) if b["profile"] != profile]


def is_away(root: Path, profile: str, doc_id: str) -> bool:
    return bool(_copies(root, profile, doc_id) or _checked_since(root, profile, doc_id))


def _theirs(root: Path, profile: str, doc_id: str) -> tuple[dict, dict | None]:
    """The paper as it stands in this person's records: its staging file, and its verified one when it was checked."""
    verified = read(review_files.verified_path(root, profile, doc_id))
    staging = read(_path(root, profile, doc_id))
    if verified is None and inventory.is_marker(staging):
        raise UserError("this paper was deleted for good")
    if staging is None and verified is None:
        raise UserError("that paper isn't in these records; reload the page")
    if (verified or (staging or {}).get("record") or {}).get("source_kind") == "fhir":
        raise UserError(FHIR)
    if staging is not None and review_files.open_reading(staging):
        raise UserError("results read from this note are waiting to be checked. Check them or set them aside first, then come back here")
    return staging or {}, verified


# ---- several files at once --------------------------------------------------------------


class _Steps:
    """Writes that belong together: when one of them fails, `undo` takes back those before it."""

    def __init__(self) -> None:
        self.back: list[Callable[[], object]] = []

    def _before(self, path: Path) -> Callable[[], object]:
        if not path.exists():
            return lambda: path.unlink(missing_ok=True)
        text = path.read_text(encoding="utf-8")
        return lambda: atomic_write_text(path, text)

    def write(self, path: Path, text: str) -> None:
        back = self._before(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, text)
        self.back.append(back)

    def remove(self, path: Path) -> None:
        if path.exists():
            back = self._before(path)
            path.unlink()
            self.back.append(back)

    def event(self, root: Path, profile: str, machine: str, event: dict) -> dict:
        append_event(root, profile, machine, event)
        other = "document_restored" if event["kind"] == "document_dismissed" else "document_dismissed"  # the log is never cut
        self.back.append(lambda: append_event(root, profile, machine, _event(other, event["ts"], event["doc_id"], why=WHY)))
        return event

    def file_under(self, root: Path, whose: dict[str, str | None]) -> None:
        """Say in the Inventory whose the files are."""
        path = root / "private" / "inventory.json"
        inv = inventory.Inventory.load_or_empty(path)
        changed = {d: who for d, who in whose.items() if d in inv.entries and inv.entries[d].profile != who}
        for d, who in changed.items():
            inv.entries[d].profile = who
        if changed:
            self.write(path, inv.to_json())

    def undo(self) -> None:
        for back in reversed(self.back):
            with contextlib.suppress(OSError):
                back()


# ---- out, and back ----------------------------------------------------------------------


class Given(NamedTuple):
    changed: int = 0  # papers whose person changed
    moved: int = 0  # those that wait on Review under the other person now
    back: int = 0  # those that went back to somebody who had them, as they were
    refused: tuple[str, ...] = ()  # why the rest stayed


@one_at_a_time
def give(root: Path, choices: dict[str, str], machine: str, now: str | None = None, *, picked: bool = False,
         failed: Callable[[OSError], object] = lambda exc: None) -> Given:
    """Say whose papers are, for several at once: {doc_id: a person of this household}. A paper nobody has read yet is
    simply theirs from now on. One that is in somebody else's records is taken out there and filed under them, as
    "This paper isn't mine" does. One that can't be is left where it is, and the rest go on; `failed` is told of a file
    error. `picked`: the papers were ticked for this, so one that was taken out of the person's own records goes back in."""
    path = root / "private" / "inventory.json"
    names, owners = household(root), inventory.root_owners(root)
    inv = inventory.Inventory.load_or_empty(path)
    read: list[tuple[str, str, str]] = []
    unread, moved, back, refused = 0, 0, 0, []
    settled: set[str] = set()
    for doc_id, to in choices.items():
        if doc_id in settled or doc_id not in inv.entries or to not in names:
            continue
        docs = [doc_id, *(p.doc_id for p in inv.parts_of(doc_id) if p.doc_id != doc_id)]
        settled |= set(docs)
        if not (docs := [d for d in docs if not inventory.is_deleted(root, d)]):
            refused.append("this paper was deleted for good")
            continue
        held = {d: who for d in docs if (who := owners.holder(d)) is not None}
        twice = [(d, p.parent.name, "") for d in held if picked and review_files.verified_path(root, to, d).exists()
                 for p in sorted((root / "verified").glob(f"*/{d}.json")) if p.parent.name != to]
        if twice:  # two computers had it checked for two people: it stays with the one who was picked
            read += twice
        elif other := next(((d, who) for d, who in held.items() if who != to), None):
            read.append((*other, to))
        elif again := next((d for d in held for p, _, _ in _copies(root, to, d) if picked or p != _path(root, to, d)), None):
            read.append((again, to, to))  # out of their own records before this, or a move that was begun and never finished
        elif any(inventory.profile_of(inv.entries[d], owners) != to for d in docs):
            for d in docs:
                inv.entries[d].profile = to
            unread += 1
    if unread:
        atomic_write_text(path, inv.to_json())
    for d, who, to in read:
        try:
            if to and who == to:
                put_back(root, to, d, machine, now)
                back += 1
            elif take_out(root, who, d, machine, to=to, now=now):
                moved += bool(to)
                back += not to
            else:
                back += 1
        except UserError as exc:
            refused.append(str(exc))
        except OSError as exc:
            failed(exc)
            refused.append("a file couldn't be written")
    return Given(unread + moved + back, moved, back, tuple(refused))


def about(root: Path, profile: str, doc_id: str) -> dict:
    """What the page that asks shows. Raises UserError when the paper can't be taken out."""
    from diagnoser import trust

    staging, verified = _theirs(root, profile, doc_id)
    if staging.get("status") == "skipped" and verified is None and not staging.get(AWAY):
        raise UserError("this paper is already dismissed. Restore it on the Review page first")
    names = household(root)
    rec = verified or staging.get("record") or {}
    parts = together(root, doc_id)
    return {
        "profile": profile, "doc_id": doc_id, "me": names.get(profile, profile), "doc_date": rec.get("doc_date"), "doc_type": rec.get("doc_type"),
        "others": [(t, n) for t, n in names.items() if t != profile], "parts": len(parts),
        "entered": entered_from(root, profile, parts),
        "checked": verified is not None and not trust.is_auto_read_doc(verified), "saved": verified is not None,
        "away": bool(staging.get(AWAY)) and verified is None, "came_from": _came_from(root, profile, doc_id),
        "likely": next((t for t in [*(staging.get("paper_name") or {}).get("like", []), *(staging.get("wrong_person") or [])] if t in names and t != profile), ""),
    }


class Entered(NamedTuple):
    medicines: tuple[str, ...] = ()  # names on the medicine list
    issues: tuple[str, ...] = ()  # titles on Issues


def entered_from(root: Path, profile: str, doc_ids: list[str]) -> Entered:
    """What this person put on their lists from these papers themselves, and hasn't taken back: it stays theirs when a paper
    goes, so the page lists it. Read from the document each entry names; nothing is changed."""
    from diagnoser import events, issues, medications, paper_medicines, regimen

    docs = set(doc_ids)
    try:
        log = medications.load(root, profile)
        evs = [ev for _, ev in events.read(root, regimen.EVENT_KINDS, profile)]
        meds = {log.items[i]["name_entered"]: None for ev in paper_medicines._standing(evs, log)
                if (key := paper_medicines._line_key(ev, "reconciles")) and key[0] in docs
                and (i := ev.get("item_id")) in log.items and i not in log.withdrawn}
        book = issues.load(root, profile)
        named = {(who, str(ev.get("issue_id"))) for who, ev in events.read(root, (issues.REPORTED,), profile)
                 if any(isinstance(ev.get(k), dict) and ev[k].get("doc_id") in docs for k in ("from_condition", "from_symptom"))}
        titles = {book.issues[k]["title"]: None for k in sorted(named) if k in book.issues}
    except (OSError, ValueError):  # the page still asks; it only can't list them
        return Entered()
    return Entered(tuple(meds), tuple(titles))


class Since(NamedTuple):
    papers: tuple[str, ...] = ()  # the labels a saved brief cites them by, A1, A2
    medicines: tuple[str, ...] = ()  # names it prints


def since_brief(root: Path, profile: str, data: dict, saved_at: str) -> Since:
    """What a brief saved at `saved_at` (as its `brief.json`, `data`) printed and has been taken back since, for its page: the
    papers it cites that are out of the person's records now, and the medicines it names an entry of which was taken back with
    "That was a mistake". The brief itself keeps what it printed. A paper dismissed before the brief was made was never cited."""
    from diagnoser import events, medications, regimen

    try:
        last = {ev.get("doc_id"): ev.get("kind") for _, ev in events.read(root, ("document_dismissed", "document_restored"), profile)}
        cited = [c for c in data.get("cited") or [] if isinstance(c, dict)]
        papers = tuple(dict.fromkeys(str(c.get("label")) for c in cited if last.get(c.get("doc_id")) == "document_dismissed"))
        meds = (data.get("sections") or {}).get("medications") or {}
        log = medications.load(root, profile)
        printed = {str(r.get("name") or "").casefold() for part in (meds, meds.get("planned") or {}, meds.get("stopped") or {})
                   if isinstance(part, dict) for r in part.get("rows") or [] if isinstance(r, dict)} - {""}
        first: dict[str, tuple[str, str]] = {}  # an entry taken back -> (when, its medicine): the undo the log counted
        for _, ev in events.read(root, (regimen.ENTRY_UNDONE, regimen.STOP_UNDONE), profile):
            if (target := ev.get("entry_id") or ev.get("stop_id")) in log.undone:
                first.setdefault(target, (str(ev.get("ts") or ""), str(ev.get("item_id"))))
        undone = [item for ts, item in first.values() if ts > saved_at]
        names = tuple(dict.fromkeys(n for i in undone if i in log.items and (n := log.items[i]["name_entered"]).casefold() in printed))
    except (OSError, ValueError, AttributeError):
        return Since()
    return Since(papers, names)


def _standing(root: Path, profile: str, doc_id: str) -> tuple[dict, dict | None, dict | None]:
    """(both files of a paper as they are with this person; the content to go on with; how the paper was when it was taken
    out before, or when a move of it was begun). A file that a half-done move removed already is taken from its block."""
    staging, verified = _theirs(root, profile, doc_id)
    before = next((b for _, _, b in _copies(root, profile, doc_id)), None)
    kept = (before or {}).get("files") or {}
    gone = not staging or (staging.get("status") == "skipped" and isinstance(staging.get(AWAY), dict))
    if not gone:
        files = {"staging": staging, "verified": verified}
    elif verified is not None:
        files = {"staging": kept.get("staging") if kept.get("verified") == verified else None, "verified": verified}
    else:
        files = {"staging": kept.get("staging"), "verified": kept.get("verified")}
    if files["staging"] is None and files["verified"] is None:
        return files, None, before
    data = dict(files["staging"] or {}) | {"doc_id": doc_id, "profile": profile}
    if files["verified"] is not None:  # what was checked is what they see
        data["record"] = {k: v for k, v in files["verified"].items() if k not in review_words._META}
        for k in ("review", "reopened", "verified_at"):
            data.pop(k, None)
    return files, data, before


@one_at_a_time
def take_out(root: Path, profile: str, doc_id: str, machine: str, to: str = "", now: str | None = None) -> list[dict]:
    """Take a paper, and the other parts of its text, out of this person's records; file it under `to` when that is given.
    All of the parts go or none; only one that was never read is left out. Finishes a move there that was begun.
    Returns the events; none when the paper went back to `to`, who had it before."""
    now = now or review_files._now()
    if to and (to == profile or to not in household(root)):
        raise UserError("pick somebody else of this household from the list")
    if to and to in _came_from(root, profile, doc_id):  # back where it was before, as it was there
        put_back(root, to, doc_id, machine, now)
        return []
    found: dict[str, tuple[dict, dict]] = {}
    first: dict = {}  # how the paper itself was when a move of it was begun
    unread: dict[str, str | None] = {}  # the parts nobody has read yet, and whose the Inventory says they are
    begun: set[str] = set()  # the parts that `to` has already and may have begun to check: only this person's files are left
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    for d in together(root, doc_id):
        if d != doc_id and not _path(root, profile, d).exists() and not review_files.verified_path(root, profile, d).exists():
            if d in inv.entries and not _files_of(root, d):
                unread[d] = inv.entries[d].profile
            continue  # a part that was never read has nothing to take out, but it is read later for whoever it is filed under
        try:
            files, data, before = _standing(root, profile, d)
        except UserError as exc:
            if d == doc_id:
                raise
            raise UserError(f"another part of this text can't be moved yet, and they go together: {exc}") from None
        if d == doc_id:
            first = before or {}
        if data is None or not _holds(root, profile, d) and not (to and before):
            if d == doc_id:
                raise UserError("this paper is already out of these records; reload the page")
            continue
        theirs = (read(_path(root, to, d)) or {}) if to else {}
        if to and ("record" in theirs or review_files.verified_path(root, to, d).exists()):
            if _path(root, to, d) not in [p for p, _, _ in _copies(root, profile, d)]:
                raise UserError(f"{household(root)[to]}'s records already hold this paper, so it can only be taken out here")
            if not _holds(root, profile, d):
                begun.add(d)
        elif isinstance(theirs.get("transcripts"), dict):  # only a reply that was paid for: it stays with the paper
            data["transcripts"] = theirs["transcripts"] | (data.get("transcripts") or {})
        away = {"at": now, "machine": machine} | {k: (before or {})[k] for k in ("at", "machine") if before and not _holds(root, profile, d)}
        left = dict(before[LEFT]) if before and isinstance(before.get(LEFT), dict) else {}
        if to and isinstance(theirs.get("transcripts"), dict) and "record" not in theirs:
            left[to] = theirs  # written back there if the paper comes back here
        if left:
            away[LEFT] = left
        if to or "inventory" in (before or {}):
            away["inventory"] = before["inventory"] if "inventory" in (before or {}) else inv.entries[d].profile if d in inv.entries else None
        found[d] = (data, away | {"profile": profile, "files": files})
    if to and (was := first.get(UNREAD) if isinstance(first.get(UNREAD), dict) else unread):
        found[doc_id][1][UNREAD] = was  # as it was before a move of it was begun, if one was
    steps, out = _Steps(), []
    try:
        if to:
            for d, (data, away) in found.items():
                if d not in begun:
                    steps.write(_path(root, to, d), _dump(_filed(data, away, to)))
                _drop_copies(root, steps, profile, d, but=to)
            steps.file_under(root, dict.fromkeys(found, to) | dict.fromkeys(unread, to))
        for d, (data, away) in found.items():
            home, checked = _path(root, profile, d), review_files.verified_path(root, profile, d)
            if not to and not checked.exists():
                _drop_copies(root, steps, profile, d)
            out.append(steps.event(root, profile, machine, _event("document_dismissed", now, d, why=WHY, **({"to": to} if to else {}))))
            if to:
                steps.remove(home)
            else:
                kept = {k: v for k, v in data.items() if k not in (CAME, "review")}
                steps.write(home, _dump(kept | {"status": "skipped", "dismissed_at": now, "dismissed_machine": machine, AWAY: away}))
                _drop_copies(root, steps, profile, d)
            steps.remove(checked)  # last: until it goes, the paper is theirs
        if not to:
            steps.file_under(root, {d: away["inventory"] for d, (_, away) in found.items() if "inventory" in away})
    except OSError:
        steps.undo()
        raise
    if any(date_order.proves(data) for data, _ in found.values()):
        review_save._dates_again(root, profile, None)
    return out


def _marks(files: dict) -> dict[str, list[dict]]:
    """What was doubted about the words of a medicine or a diagnosis, still to be said beside it when a checked paper is
    checked again, as after a correction (`review_save.reopen`), under the names a staging file has them by."""
    from diagnoser import paper_diagnoses, paper_medicines

    out = {}
    for key, marked in (("medicine_marks", paper_medicines.marked), ("diagnosis_marks", paper_diagnoses.marked)):
        seen = [m for kept in (files.get("staging"), files.get("verified")) if kept for m in marked(kept)]
        out[key] = [m for i, m in enumerate(seen) if m not in seen[:i]]
    return out


def _filed(data: dict, away: dict, to: str) -> dict:
    """The staging file of a paper as it waits for the person it was filed under."""
    left = (*_ASKED, AWAY, CAME, "dismissed_at", "dismissed_machine", "revisions")  # the last: another person's earlier versions
    new = {k: v for k, v in data.items() if k not in left}
    if away["files"]["verified"] is not None:  # its warnings were answered then, unless nobody has seen it
        new["checks"] = copy.deepcopy(review_files.unseen_checks(away["files"]["verified"]))
        new.pop("unread_medicines", None)
        new |= _marks(away["files"])
    return new | {"status": "staged", "profile": to, BY_HAND: True, CAME: away}


def _drop_copies(root: Path, steps: _Steps, profile: str, doc_id: str, but: str = "") -> None:
    """Take away what other moves of this person's paper left with others."""
    for path, data, _ in _copies(root, profile, doc_id):
        if path.parent.name in (profile, but):
            continue
        left: dict[str, dict] = {}
        for block in _trail(data | {"status": ""}, False):
            left |= {who: kept for who, kept in (block.get(LEFT) or {}).items() if isinstance(kept, dict)}
        here = path.parent.name
        if here in left:  # a paid reply was all they had of it: it stays, so it is never paid for again
            steps.write(path, _dump(left[here]))
        else:
            steps.remove(path)
        for who, kept in left.items():  # one that went on with the paper to a third person
            if who not in (profile, but, here) and who in household(root) and not _path(root, who, doc_id).exists():
                steps.write(_path(root, who, doc_id), _dump(kept))


def forget_unfinished(root: Path, profile: str, doc_id: str) -> None:
    """Take away what a half-done move of this person's paper left with somebody else, before the paper is dismissed here:
    it would turn up in the other person's records then."""
    steps = _Steps()
    try:
        _drop_copies(root, steps, profile, doc_id)
    except OSError:
        steps.undo()
        raise


@one_at_a_time
def put_back(root: Path, profile: str, doc_id: str, machine: str, now: str | None = None) -> bool:
    """Undo `take_out`, for every part of the text, and finish an undo that was begun. Returns whether the paper counts
    again at once: it does when it was checked before, and otherwise it waits on Review as it did."""
    now = now or review_files._now()
    parts = together(root, doc_id)
    for path in [p for d in parts for p in _files_of(root, d)]:
        try:
            read(path)  # one that can't be read may be a part to bring back, so nothing is written yet
        except UserError:
            raise damaged(root, path) from None
    found = {d: c[0] for d in parts if (c := _copies(root, profile, d))}
    names = household(root)
    for d in dict.fromkeys([doc_id, *found]):
        ours = {p.parent.name for p, _, _ in _copies(root, profile, d)} | {profile}
        checked = _checked_since(root, profile, d)
        if checked or (others := [who for who in names if who not in ours and _holds(root, who, d)]):
            who = checked or others[0]
            raise UserError(f"{names.get(who, who)} has checked this paper since. Open it there and choose This paper isn't mine"
                            if checked else f"this paper is in {names[who]}'s records now. Open it there and choose This paper isn't mine")
    if doc_id not in found:
        raise UserError("that paper is already back; reload the page")
    steps, counts, again = _Steps(), False, False
    try:
        for d, (_, _, block) in found.items():
            home, checked = _path(root, profile, d), review_files.verified_path(root, profile, d)
            staging, verified, was = read(home), read(checked), block["files"]
            again = again or bool(date_order.of(was.get("staging") or {}))
            event = _event("document_restored", now, d, why=WHY)
            if staging is not None and "record" in staging and staging.get("status") != "skipped":  # they never lost it
                steps.event(root, profile, machine, event)
                counts = counts or verified is not None
                continue
            if verified is None and was.get("verified") is not None:
                verified = was["verified"]
                steps.write(checked, _dump(verified))
            counts = counts or verified is not None
            if verified is not None:  # it counts from here on, so the log says so before anything else
                steps.event(root, profile, machine, event)
            if was.get("staging") is not None and verified == was.get("verified"):
                steps.write(home, _dump(was["staging"]))
            else:
                steps.remove(home)
            if verified is None:
                steps.event(root, profile, machine, event)
        whose = {d: block["inventory"] for d, (_, _, block) in found.items() if "inventory" in block}
        for _, _, block in found.values():
            if isinstance(block.get(UNREAD), dict):  # those still unread go back with it; one read since is somebody's own paper
                whose |= {d: who for d, who in block[UNREAD].items() if d not in found and not _files_of(root, d)}
        steps.file_under(root, whose)
        for d in found:
            _drop_copies(root, steps, profile, d)
    except OSError:
        steps.undo()
        raise
    if again:
        review_save._dates_again(root, profile, None)
    return counts


def rescrub(data: dict, scrub: Callable[[dict], dict], text: Callable[[str], str], quoted: Callable[[dict], object]) -> bool:
    """Mask a detail that was just listed in the files a paper came from too (`review_mask.mask_and_rescrub`), since "Put it back"
    writes them as they are. A checked one that held it waits on Review again then: no person has seen it so. `quoted` masks
    what else a staging file quotes from the page, its draft included."""
    changed = False
    for block in _trail(data, False):
        files = block["files"]
        staging, verified = files.get("staging"), files.get("verified")
        if verified is not None and (new := scrub(verified)) != verified:
            marks, files["verified"] = _marks(files), None
            staging = files["staging"] = {k: v for k, v in (staging or {}).items() if k not in ("review", "reopened", "verified_at", "unread_medicines", CAME)} | {
                "doc_id": data.get("doc_id"), "profile": block["profile"], "status": "staged", "checks": review_files.unseen_checks(new), **marks,
                "record": {k: v for k, v in new.items() if k not in review_words._META}}
            quoted(staging)
            changed = True
        elif staging is not None and isinstance(staging.get("record"), dict):
            old = json.dumps(staging, sort_keys=True)
            quoted(staging)
            was = review_files.record_hash(staging["record"])
            staging["record"] = scrub(staging["record"])
            draft = staging.get("review")
            if isinstance(draft, dict) and isinstance(draft.get("draft"), dict):
                draft["draft"] = {k: text(v) if isinstance(v, str) else v for k, v in draft["draft"].items()}
                if draft.get("record") == was:
                    draft["record"] = review_files.record_hash(staging["record"])
            changed = changed or json.dumps(staging, sort_keys=True) != old
    return changed
