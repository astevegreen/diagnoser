"""The papers whose results the brief can't hold yet, so that it never reads as if there were none.

`waiting` counts, for one person: the papers in their folders that nobody has read, the ones read that nobody has
checked, the files that wait for the owner to say whose they are or whether a picture is a paper, and the files put
there or changed since the folders were last looked through. The last come from the folders' listing alone (names and
sizes; no file is opened), as the inventory can't know of them. What the owner left out, set aside or called no paper
isn't counted. Only counts leave this module: never a name or a path.
"""

from __future__ import annotations

from diagnoser import inventory, review_queue
from diagnoser.config import MachineConfig
from diagnoser.errors import UserError
from diagnoser.paths import rel_key

UNKNOWN = {"known": False, "unread": 0, "unchecked": 0, "unsorted": 0, "new_files": 0, "unreachable": False}


def waiting(cfg: MachineConfig | None, profile: str) -> dict:
    """{"known", "unread", "unchecked", "unsorted", "new_files", "unreachable"}. `known` is false when nothing could be
    counted; `unreachable` when one of the person's folders, or a part of it, couldn't be opened here."""
    if cfg is None or not cfg.data_root:
        return dict(UNKNOWN)
    root = cfg.data_root
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
        unchecked = sum(p == profile for p, _doc in review_queue.queue(root, auto_read=bool(cfg.auto_read_digital_labs)))
        read = {p.stem for p in (root / "verified").glob("*/*.json")}
        unread, unsorted = set(), set()
        for doc_id, e in inv.entries.items():
            if e.missing or e.left_out or doc_id in read:
                continue
            whose = inventory.profile_of(e, owners)
            mine = whose == profile or (whose is None and profile in owners.get(e.root, ()))
            if not mine or inventory.is_read(root, doc_id):
                continue
            if e.undecided_picture or (e.is_document and whose is None):
                unsorted.add(e.file_sha256)
            elif e.is_document:
                unread.add(e.file_sha256)
        new, unreachable = _since_the_look(cfg, inv, [t for t, who in owners.items() if profile in who])
    except (UserError, OSError, ValueError):
        return dict(UNKNOWN)
    return {"known": True, "unread": len(unread), "unchecked": unchecked, "unsorted": len(unsorted), "new_files": new, "unreachable": unreachable}


def _since_the_look(cfg: MachineConfig, inv: inventory.Inventory, tokens: list[str]) -> tuple[int, bool]:
    """(files in these folders that the inventory doesn't know as they are now, whether a part couldn't be opened)."""
    known = {place: e.size for e in [*(e for e in inv.entries.values() if e.part is None), *inv.long_texts.values()] if not e.missing
             for place in e.locations}
    new, seen = 0, inventory.ScanReport(inventory=inv, owners={})
    unreachable = False
    for token in tokens:
        base = cfg.raw_roots.get(token)
        if base is None or not base.is_dir():
            unreachable = True
            continue
        for rel, path in inventory._walk(base, token, seen, exclude=cfg.exclude, exclude_patterns=cfg.exclude_patterns):
            place = (token, rel_key(rel))
            if place not in known or (known[place] is not None and path.stat().st_size != known[place]):
                new += 1
    return new, unreachable or bool(seen.unreadable_files)


def lines(papers: dict | None) -> list[str]:
    """What the brief says of them, above its results; none when nothing waits, or for a brief made before they were counted."""
    if papers is None:
        return []
    if not papers["known"]:
        return ["Whether other papers still wait to be read isn't known here, so anything in them, such as a result, a medicine or an allergy, may be missing from this page."]
    out = []
    if n := papers["unread"]:
        out.append(f"{n} paper{_s(n)} in the folder {_have(n)}n't been read yet, so {_anything(n)} isn't on this page.")
    if n := papers["unchecked"]:
        out.append(f"{n} paper{_s(n)} {'was' if n == 1 else 'were'} read but not checked yet, so {_anything(n)} may be missing from this page.")
    if n := papers["unsorted"]:
        out.append(f"{n} file{_s(n)} in the folder {'waits' if n == 1 else 'wait'} for an answer (whose {'it is' if n == 1 else 'they are'}, "
                   f"or whether a picture is a paper), so {_anything(n)} isn't on this page.")
    if n := papers["new_files"]:
        out.append(f"{n} file{_s(n)} {'was' if n == 1 else 'were'} added or changed since the folder was last looked through, "
                   f"so {_anything(n)} may be missing from this page.")
    if papers["unreachable"]:
        out.append("A papers folder, or part of it, couldn't be opened when this was made, so more papers may be waiting than it says here.")
    return out


def _s(n: int) -> str:
    return "" if n == 1 else "s"


def _anything(n: int) -> str:
    """The owner's words (26 Dec 2026): a paper can name more than results."""
    return f"anything in {'it' if n == 1 else 'them'}, such as a result, a medicine or an allergy,"


def _have(n: int) -> str:
    return "has" if n == 1 else "have"
