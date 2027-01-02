"""Reports that waited only for the order of their dates (`date_order.py`), once that order is known (owner, 25 Dec 2026).

The order becomes known when the person's setting changes, when a verified report teaches the lab's order, or when a
person presses the switch on Review. The report then goes through the decision `extract` makes right after reading one,
with every other gate as it stands now. Nothing is sent to a model: the reading is the one already paid for, so a row
that needs a second model's word still waits for a person.

A document a person has begun to review is left alone, and with auto-read off this does nothing.

A report checked before the privacy list or a birth date changed, or by a version that didn't check its medicines, has its
checks made again first, from its original file on this computer and the reply kept for it (`extract.redo_from_kept`).

One that still waits keeps why in its staging file (`waits_for`, a key of `WAITS`) when Review would show no reason
otherwise; those of `AGAIN` are decided on again when what held them may have gone (`decide_again`)."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Container, Iterable
from pathlib import Path

from diagnoser import date_order
from diagnoser.paths import atomic_write_text

_DATED = {"lab_results": "collected_at", "measurements": "measured_at"}  # the tables that can be read automatically

# Why a report waits for a person when nothing else on Review says so (`waits_for`), and what Review says of it.
UNREADABLE, ORDER_CHANGED, DISMISSED, AUTO_READ_OFF, NOT_QUALIFIED, NOT_RECHECKED = (
    "files_unreadable", "order_changed", "doubt_dismissed", "auto_read_off", "not_qualified", "not_rechecked")
WAITS = {
    UNREADABLE: "This report waits for a person because another of this person's files couldn't be opened when it was "
                "checked; it may have been syncing. The next Extract run decides again, or check it here.",
    ORDER_CHANGED: "While this report was read, another report from the same lab changed what is known about the order of "
                   "its dates, so it waits for a person. The next Extract run decides again, or check it here.",
    DISMISSED: "Another report from this lab, which read its dates the other way round, was dismissed. A dismissal can be "
               "undone, so this report waits for a person: check its dates.",
    AUTO_READ_OFF: "The order of this report's dates was settled while auto-read was off, so it waits for a person. "
                   "Turning auto-read on decides again.",
    NOT_QUALIFIED: "The order of this report's dates was settled before the model that read it passed the reading test, "
                   "so it waits for a person. It is decided again when that model passes.",
    NOT_RECHECKED: "The privacy list or a birth date changed after this report was read, or it was read before medicines "
                   "were checked against the paper, and its checks couldn't be made again on this computer: its file is "
                   "gone or changed, or no reply is kept for it. It waits for a person. The next Extract run tries again.",
}
AGAIN = frozenset({UNREADABLE, ORDER_CHANGED, AUTO_READ_OFF, NOT_QUALIFIED, NOT_RECHECKED})  # decided on again (`decide_again`)


def known_people(root: Path) -> str:
    """A digest of what the checks of a page go by besides the page: the privacy list, and everybody's birth date. Kept in
    the staging file (`checked_with`): once it differs, the order and the name checks would have to be made again on the page."""
    try:
        listed = (root / "private" / "identities.json").read_bytes()
    except FileNotFoundError:
        listed = b""
    try:
        people = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8")).get("profiles") or {}
        born = sorted((who, str(p.get("birth_date") or ""), str(p.get("birth_year") or "")) for who, p in people.items() if isinstance(p, dict))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, AttributeError):
        born = []
    return hashlib.sha256(listed + json.dumps(born).encode()).hexdigest()


def rework(root: Path, profile: str, cfg=None, why: str | None = None) -> list[str]:
    """Work out the waiting documents' dates again (`date_order.rework`), and read automatically those that were held only
    for their order. Returns these, and the person's others that `decide_again` read. Without `cfg`, or with auto-read
    off, only the dates are worked out; `why` (a key of `WAITS`) is then kept in each that no longer waits for its order."""
    lifted: list[str] = []
    date_order.rework(root, profile, lifted)
    read = [doc_id for doc_id in lifted if decide(root, profile, doc_id, cfg)]
    if cfg is None and why:
        for doc_id in lifted:
            note(root, profile, doc_id, why)
    return read + decide_again(root, cfg, (profile,), but=lifted)


def decide_again(root: Path, cfg, profiles: Container[str] | None = None, but: Iterable[str] = ()) -> list[str]:
    """Decide again on the waiting documents whose reason (`AGAIN`) may have gone: a file opened, auto-read went on, a
    model passed. Returns those read automatically. Nothing is sent to a model; with auto-read off nothing is done."""
    from diagnoser.layout import DOC_ID, PROFILE

    if cfg is None or not getattr(cfg, "auto_read_digital_labs", False):
        return []
    skip, out = set(but), []
    for path in sorted((root / "staging").glob("*/*.json")):
        profile, doc_id = path.parent.name, path.stem
        if doc_id in skip or (profiles is not None and profile not in profiles) or not (re.fullmatch(PROFILE, profile) and re.fullmatch(DOC_ID, doc_id)):
            continue
        try:
            text = path.read_text(encoding="utf-8")
            staging = json.loads(text) if '"waits_for"' in text else None
        except (OSError, ValueError):
            continue
        if isinstance(staging, dict) and staging.get("waits_for") in AGAIN and decide(root, profile, doc_id, cfg):
            out.append(doc_id)
    return out


def note(root: Path, profile: str, doc_id: str, why: str | None) -> None:
    """Keep why a waiting document waits (a key of `WAITS`) in its staging file, or take it out with None. Only in a file
    nobody has begun to review; one that can't be written keeps what it said."""
    staging = _waiting(root, profile, doc_id)
    if staging is None or staging.get("waits_for") == why:
        return
    if why is None:
        staging.pop("waits_for", None)
    else:
        staging["waits_for"] = why
    try:
        atomic_write_text(root / "staging" / profile / f"{doc_id}.json", json.dumps(staging, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError:
        pass


def waits(staging: dict) -> str:
    """What Review says of why a waiting document waits, when nothing else says so; "" when nothing is kept."""
    if (date_order.of(staging) or {}).get("hold"):  # it waits for its order, and the page says so
        return ""
    return WAITS.get(str(staging.get("waits_for") or ""), "")


def switch(root: Path, profile: str, doc_id: str, order: str, cfg) -> list[str]:
    """A person said the order of a held document and nothing else about it. Returns the documents read automatically
    because of it, this one first; none when it still needs a person. Then the order isn't written, though a document
    checked again from its file (`_decide`) keeps its new checks."""
    staging = _waiting(root, profile, doc_id)
    fact = staging.get("date_order") if staging else None
    if not isinstance(fact, dict) or not fact.get("hold") or order not in date_order.ORDERS:
        return []
    said = date_order.reread(staging, order)
    said |= {"date_order": said["date_order"] | {"basis": date_order.PERSON, "hold": False}}
    if not decide(root, profile, doc_id, cfg, said):
        return []
    return [doc_id, *rework(root, profile, cfg)]  # it teaches the lab's order, as a verified one does


def _waiting(root: Path, profile: str, doc_id: str) -> dict | None:
    """The staging file of a document nobody has begun to review; None for any other."""
    try:
        staging = json.loads((root / "staging" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    fresh = isinstance(staging, dict) and staging.get("status") == "staged" and not staging.get("review")
    return staging if fresh and isinstance(staging.get("record"), dict) else None


def decide(root: Path, profile: str, doc_id: str, cfg, staging: dict | None = None) -> bool:
    """Whether a document whose order is settled was read automatically now. `staging` is the file as it would be with the
    order a person gave; it is written only when the answer is yes. Without it, why the document still waits is kept in
    its file (`note`) when Review would show no reason otherwise."""
    why: list[str] = []
    done = _decide(root, profile, doc_id, cfg, staging, why, redone=False)
    if not done and staging is None and cfg is not None and why != [_KEPT]:
        note(root, profile, doc_id, why[-1] if why else None)
    return done


_KEPT = ""  # what `_decide` says when the run that checked the document again kept why it waits


def _decide(root: Path, profile: str, doc_id: str, cfg, staging: dict | None, why: list[str], *, redone: bool) -> bool:
    from diagnoser import extract, review_files, trust, whose_paper
    from diagnoser.contract import PROMPT_VERSION
    from diagnoser.errors import UserError
    from diagnoser.inventory import Inventory, profile_of, root_owners
    from diagnoser.scrub import Scrubber
    from diagnoser.transcribe import READER, SECOND_READER_SLOT

    if cfg is None or (now := _waiting(root, profile, doc_id)) is None:
        return False
    if not getattr(cfg, "auto_read_digital_labs", False):
        why.append(AUTO_READ_OFF)
        return False
    if review_files.open_reading(now):  # results read from a local note: the owner always checks those (note_reading.py)
        return False
    if whose_paper.question(now) or now.get("filed_by_hand") or not now.get(whose_paper.CHECKED):
        return False  # it may be somebody else's, a person moved it here, or it was read before names were compared: a person looks
    staging = now if staging is None else staging
    fact, record = staging.get("date_order"), staging["record"]
    version, _, model = str(record.get("extractor_version") or "").partition("+")
    # Read with the prompt and checks of today: anything older is read again, not judged by rules it never met.
    if not isinstance(fact, dict) or fact.get("hold") or version != PROMPT_VERSION or not model or staging.get("checks_version") != trust.CHECKS_VERSION:
        return False
    if not _dates_moved_together(staging):
        return False
    # What a second model said of it was weighed in the run that asked for it. Nothing of that is asked for again here,
    # so a report the two read differently in any way waits for a person. So does one with a second model's reply and no
    # comparison: reading the document again while its order was unsettled drops what the two were found to differ on.
    if SECOND_READER_SLOT in (staging.get("transcripts") or {}) or any(isinstance(c, dict) and str(c.get("kind")).startswith("second_model_") for c in staging.get("checks") or []):
        return False
    try:
        # A birth date or a name the page was never checked for, or a check its version didn't make: all are made again
        # from the original file and the reply kept for it, and that run decides for itself.
        if staging.get("checked_with") != known_people(root) or not extract.all_checks_ran(staging):
            if redone:  # checked again from its file a moment ago, and still not with today's names: a person looks
                return False
            if not extract.redo_from_kept(cfg, doc_id, model):
                why.append(NOT_RECHECKED)
                return False
            fresh = _waiting(root, profile, doc_id)
            if fresh is None:  # read automatically, or a person has opened it meanwhile
                return _read_automatically(root, profile, doc_id)
            fact = fresh.get("date_order")
            if staging is now or not isinstance(fact, dict) or fact.get("order") not in date_order.ORDERS:
                why.append(_KEPT)  # that run decided, and kept why it waits
                return False
            said = date_order.reread(fresh, staging["date_order"]["order"])  # the order the person gave, onto the new checks
            said |= {"date_order": said["date_order"] | {"basis": date_order.PERSON, "hold": False}}
            # Every gate again, on the file as it was just checked: whose paper it may be among them.
            return _decide(root, profile, doc_id, cfg, said, why, redone=True)
        if not trust.is_qualified(trust.load_qualifications(root), reader=READER, model=model, prompt_version=PROMPT_VERSION,
                                  checks_version=trust.CHECKS_VERSION):
            why.append(NOT_QUALIFIED)
            return False
        entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
        if (entry is None or entry.left_out or entry.kept_as_note or entry.sha256 != staging.get("sha256")
                or entry.author != record.get("authored_by") or profile_of(entry, root_owners(root)) != profile):
            return False  # the owner has said something else about it since
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
        return extract._maybe_auto_read(
            root, profile, doc_id, root / "staging" / profile / f"{doc_id}.json", staging=staging, model=model,
            unread=staging.get("unread_rows") or [], candidates=staging.get("candidate_dates") or [],
            wrong=staging.get("wrong_person") or [], scrub=scrub, machine=str(getattr(cfg, "machine_id", "desktop")), why=why)
    except (UserError, OSError):
        return False  # it waits on Review, as before


def _read_automatically(root: Path, profile: str, doc_id: str) -> bool:
    try:
        staging = json.loads((root / "staging" / profile / f"{doc_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(staging, dict) and staging.get("status") == "auto_read" and (root / "verified" / profile / f"{doc_id}.json").exists()


def _dates_moved_together(staging: dict) -> bool:
    """Whether the checks of the dates still hold. They were made in the order the document was first read in (`read_as`). In
    the other order they say the same of dates that were turned with the page's own, and nothing of one the reader gave
    as a day: "2025-05-03" for a printed 05/03/2025 matched only while the page was read month first."""
    fact, record = staging["date_order"], staging["record"]
    if fact.get("read_as") == fact.get("order"):
        return True
    turned = {(r.get("table"), r.get("i"), r.get("field")): r.get("iso") for r in staging.get("date_reads") or [] if isinstance(r, dict)}
    held = [("record", None, "doc_date", record), *(
        (t, i, f, row) for t, f in _DATED.items() for i, row in enumerate(record.get(t) or []))]
    return all(turned.get((t, i, f)) == item[f] for t, i, f, item in held if item.get(f))
