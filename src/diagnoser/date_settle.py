"""Reports that waited only for the order of their dates (`date_order.py`), once that order is known (owner, 25 Dec 2026).

The order becomes known when the person's setting changes, when a verified report teaches the lab's order, or when a
person presses the switch on Review. The report then goes through the decision `extract` makes right after reading one,
with every other gate as it stands now. Nothing is sent to a model: the reading is the one already paid for, so a row
that needs a second model's word still waits for a person.

A document a person has begun to review is left alone, and with auto-read off this does nothing."""

from __future__ import annotations

import hashlib
import json
import tomllib
from pathlib import Path

from diagnoser import date_order

_DATED = {"lab_results": "collected_at", "measurements": "measured_at"}  # the tables that can be read automatically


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


def rework(root: Path, profile: str, cfg=None) -> list[str]:
    """Work out the waiting documents' dates again (`date_order.rework`), and read automatically those that were held only
    for their order. Returns these. Without `cfg`, or with auto-read off, only the dates are worked out."""
    lifted: list[str] = []
    date_order.rework(root, profile, lifted)
    return [doc_id for doc_id in lifted if decide(root, profile, doc_id, cfg)]


def switch(root: Path, profile: str, doc_id: str, order: str, cfg) -> list[str]:
    """A person said the order of a held document and nothing else about it. Returns the documents read automatically
    because of it, this one first; none when it still needs a person, and then nothing is written."""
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
    order a person gave; it is written only when the answer is yes."""
    from diagnoser import extract, review, trust, whose_paper
    from diagnoser.contract import PROMPT_VERSION
    from diagnoser.errors import UserError
    from diagnoser.inventory import Inventory, profile_of, root_owners
    from diagnoser.scrub import Scrubber
    from diagnoser.transcribe import SECOND_READER_SLOT

    if cfg is None or not getattr(cfg, "auto_read_digital_labs", False) or (now := _waiting(root, profile, doc_id)) is None:
        return False
    if review.open_reading(now):  # results read from a local note: the owner always checks those (note_reading.py)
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
        if staging.get("checked_with") != known_people(root):  # a birth date or a name the page was never checked for
            return False
        entry = Inventory.load_or_empty(root / "private" / "inventory.json").entries.get(doc_id)
        if (entry is None or entry.left_out or entry.kept_as_note or entry.sha256 != staging.get("sha256")
                or entry.author != record.get("authored_by") or profile_of(entry, root_owners(root)) != profile):
            return False  # the owner has said something else about it since
        scrub = Scrubber.from_identities(root / "private" / "identities.json")
        return extract._maybe_auto_read(
            root, profile, doc_id, root / "staging" / profile / f"{doc_id}.json", staging=staging, model=model,
            unread=staging.get("unread_rows") or [], candidates=staging.get("candidate_dates") or [],
            wrong=staging.get("wrong_person") or [], scrub=scrub, machine=str(getattr(cfg, "machine_id", "desktop")))
    except (UserError, OSError):
        return False  # it waits on Review, as before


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
