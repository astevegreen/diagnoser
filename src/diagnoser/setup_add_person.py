"""Adding a person, and saying whose papers a folder holds: what is written to private/profiles.toml for them."""

from __future__ import annotations

import json
import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

from diagnoser import date_order, inventory, scrub
from diagnoser.config import MachineConfig
from diagnoser.dates import is_ahead, normalize_compact_date, not_yet
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text
from diagnoser.setup_people import (
    _DATE_RE, HeaderNotFound, _clean_lines, _order_field, _sex_field, identities_hash, save_identities,
)


_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


class ProfileAddedError(UserError):
    """The profile was written but its privacy list entry was not."""

    def __init__(self, token: str) -> None:
        super().__init__(
            "The new person was added, but their privacy list couldn't be started. "
            "Fill it in under Privacy list; don't add them again."
        )
        self.token = token


def next_profile_token(existing: set[str]) -> str:
    """The first unused token in pa, pb, ... pz, then p1, p2, ..."""
    for c in "abcdefghijklmnopqrstuvwxyz":
        if f"p{c}" not in existing:
            return f"p{c}"
    n = 1
    while f"p{n}" in existing:
        n += 1
    return f"p{n}"


def header_problem(root: Path, token: str) -> str | None:
    """What `HeaderNotFound` says of this person's section in profiles.toml now, or None when its line is as it should be."""
    try:
        lines = (root / "private" / "profiles.toml").read_bytes().decode("utf-8").splitlines(keepends=True)
    except (OSError, UnicodeDecodeError):
        return None
    if any(ln.strip() == f"[profiles.{token}]" for ln in lines):
        return None
    return str(HeaderNotFound(lines, token))


def _set_list(lines: list[str], owner: str, key: str, values: list[str], eol: str) -> None:
    """Write `key = [...]` into one person's section of profiles.toml, over the line or lines that hold it now."""
    header = f"[profiles.{owner}]"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        raise HeaderNotFound(lines, owner)
    is_key = re.compile(rf"^\s*{re.escape(key)}\s*=")
    at = next((i for i in range(start + 1, len(lines)) if is_key.match(lines[i]) or lines[i].lstrip().startswith("[")), None)
    new_line = f"{key} = {json.dumps(values)}{eol}"
    if at is None or not is_key.match(lines[at]):
        if not lines[start].endswith(("\n", "\r")):
            lines[start] += eol
        lines.insert(start + 1, new_line)
        return
    for end in range(at + 1, len(lines) + 1):  # a list written over several lines is replaced whole
        try:
            tomllib.loads("".join(lines[at:end]))
        except tomllib.TOMLDecodeError:
            continue
        lines[at:end] = [new_line]
        return
    raise UserError("Your profile settings file couldn't be read.")


def give_folder(root: Path, cfg: MachineConfig, folder: str, people: list[str]) -> None:
    """Say whose papers are in a papers folder that is nobody's yet: the same `raw_roots` list "Add person" writes.
    With more than one person it is a shared folder, and each file is asked about on Inventory."""
    path = root / "private" / "profiles.toml"
    inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
    if folder not in cfg.raw_roots and folder not in {e.root for e in inv.entries.values()}:
        raise UserError("Pick a papers folder from the list.")
    if inventory.root_owners(root).get(folder):
        raise UserError("Somebody already said whose papers are in that folder.")
    try:
        text = path.read_bytes().decode("utf-8") if path.exists() else ""
        profiles = tomllib.loads(text).get("profiles") or {}
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("Your profile settings file couldn't be read.") from None
    people = sorted(set(people))
    if not people or any(p not in profiles for p in people):
        raise UserError("Tick whose papers are in that folder.")
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    want = {}
    for p in people:
        now = profiles[p].get("raw_roots", [])
        want[p] = [*(r for r in (now if isinstance(now, list) else []) if isinstance(r, str)), folder]
        _set_list(lines, p, "raw_roots", want[p], "\n")
    added = {p: {"raw_roots": want[p]} for p in people}
    # One person was ticked and nobody else: that is the word that only their papers go in there. Somebody who is the only
    # person here was never asked, so whoever is added later has the question put (`inventory.Owners.nobody_said`).
    if len(people) == 1 and len(profiles) > 1:
        now = profiles[people[0]].get(inventory.ONE_PERSONS, [])
        own = [*(r for r in (now if isinstance(now, list) else []) if isinstance(r, str)), folder]
        _set_list(lines, people[0], inventory.ONE_PERSONS, own, "\n")
        added[people[0]][inventory.ONE_PERSONS] = own
    new_text = "".join(lines)
    try:
        after = tomllib.loads(new_text)["profiles"]
    except (tomllib.TOMLDecodeError, KeyError):
        after = None
    if after != {p: (v | added.get(p, {})) for p, v in profiles.items()}:
        raise UserError("The new profile settings were not valid; nothing was saved.")
    atomic_write_text(path, new_text)


def one_persons_folder(root: Path, folder: str) -> str:
    """Say that a papers folder holds nobody's papers but those of the one person who listed it, so that its papers aren't
    asked about one by one (`inventory.Owners.nobody_said`). Returns whose it is."""
    path = root / "private" / "profiles.toml"
    owner = inventory.root_owners(root).nobody_said.get(folder)
    if owner is None:
        raise UserError("Whose papers are in that folder is already settled.")
    try:
        text = path.read_bytes().decode("utf-8")
        profiles = tomllib.loads(text)["profiles"]
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, KeyError):
        raise UserError("Your profile settings file couldn't be read.") from None
    now = profiles[owner].get(inventory.ONE_PERSONS, [])
    want = [*(r for r in (now if isinstance(now, list) else []) if isinstance(r, str)), folder]
    lines = text.replace("\r\n", "\n").splitlines(keepends=True)
    _set_list(lines, owner, inventory.ONE_PERSONS, want, "\n")
    new_text = "".join(lines)
    try:
        after = tomllib.loads(new_text)["profiles"]
    except (tomllib.TOMLDecodeError, KeyError):
        after = None
    if after != {p: (v | {inventory.ONE_PERSONS: want} if p == owner else v) for p, v in profiles.items()}:
        raise UserError("The new profile settings were not valid; nothing was saved.")
    atomic_write_text(path, new_text)
    return owner


def add_profile(root: Path, cfg: MachineConfig, form: Any) -> str:
    """Append a new person to private/profiles.toml and return its token.

    `form` maps field names to a string, or to a list of strings for the
    repeated checkboxes `raw_roots` and `logged_by`. The new person logs for
    themself; each profile ticked under `logged_by` may also log for them on
    the phone Form. The privacy list gets an empty entry for the new token.
    """
    def one(key: str) -> str:
        v = form.get(key, "")
        return (v[0] if v else "") if isinstance(v, list) else str(v or "")

    def many(key: str) -> list[str]:
        v = form.get(key, [])
        return [str(x) for x in v] if isinstance(v, list) else ([str(v)] if v else [])

    display_name = one("display_name").strip()
    if not display_name:
        raise UserError("Enter a display name for the new person.")

    birth_raw = normalize_compact_date(one("birth_date")) or ""
    if birth_raw:
        if not _DATE_RE.fullmatch(birth_raw):
            raise UserError("Birth date must be in YYYY-MM-DD format (for example, 1980-05-14).")
        try:
            date.fromisoformat(birth_raw)
        except ValueError:
            raise UserError("That birth date isn't a real calendar date.") from None
        if is_ahead(birth_raw):
            raise UserError(f"{not_yet(birth_raw)}. Check the birth date.")

    sex = _sex_field(one("sex"))
    order = _order_field(one("date_order"))

    emails = _clean_lines(one("emails"))
    bad = [e for e in emails if not _EMAIL_RE.fullmatch(e)]
    if bad:
        raise UserError("Each phone Form email must be a full email address with an @ and a domain, one per line.")

    roots = sorted(set(many("raw_roots")))
    unknown_roots = [r for r in roots if r not in cfg.raw_roots]
    if unknown_roots:
        raise UserError("Pick records folders from the list; one of them isn't set up on this machine.")

    path = root / "private" / "profiles.toml"
    try:
        text = path.read_text(encoding="utf-8") if path.exists() else ""
        data = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("Your profile settings file couldn't be read.") from None
    all_profiles = data.get("profiles") or {}
    if not isinstance(all_profiles, dict):
        raise UserError("Your profile settings file couldn't be read.")

    taken = {
        str(e).strip().lower()
        for entry in all_profiles.values() if isinstance(entry, dict)
        for e in (entry.get("emails") or []) if isinstance(e, str)
    }
    if any(e.lower() in taken for e in emails):
        raise UserError(
            "One of those emails already belongs to someone else's profile. Each person needs their own "
            "phone Form email; tick them under who may log instead."
        )

    logged_by = sorted(set(many("logged_by")))
    if any(t not in all_profiles for t in logged_by):
        raise UserError("Pick who may log for this person from the list of existing people.")

    token = next_profile_token(set(all_profiles))
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)

    # Let each ticked profile log for the new one: rewrite its can_log_for line.
    for owner in logged_by:
        current = all_profiles[owner].get("can_log_for", [owner]) if isinstance(all_profiles[owner], dict) else [owner]
        allowed = [t for t in current if isinstance(t, str)] if isinstance(current, list) else [owner]
        if token not in allowed:
            allowed.append(token)
        _set_list(lines, owner, "can_log_for", allowed, eol)

    section = [
        f"[profiles.{token}]",
        f"display_name = {json.dumps(display_name, ensure_ascii=False)}",
    ]
    if birth_raw:
        section.append(f"birth_date = {birth_raw}")
    if sex:
        section.append(f"sex = {json.dumps(sex)}")
    if order:
        section.append(f"{date_order.SETTING_KEY} = {json.dumps(order)}")
    section += [
        f"raw_roots = {json.dumps(roots)}",
        f"emails = {json.dumps(emails, ensure_ascii=False)}",
        f"can_log_for = {json.dumps([token])}",
    ]
    head = "".join(lines)
    if head and not head.endswith(("\n", "\r")):
        head += eol
    if head.strip():
        head += eol
    new_text = head + eol.join(section) + eol
    try:
        parsed = tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        raise UserError("The new profile settings were not valid; nothing was saved.") from None
    if token not in (parsed.get("profiles") or {}):
        raise UserError("The new profile settings were not valid; nothing was saved.")

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, new_text)

    try:
        ids = root / "private" / "identities.json"
        known = scrub.load_identities(ids).get("profiles", {}) if ids.exists() else {}
        if token not in known:
            save_identities(root, token, {"list_hash": identities_hash({})})
    except (OSError, UserError) as exc:
        # The person is saved; only their empty privacy list entry is missing, and
        # the privacy list form lists them anyway. Retrying would add them twice.
        raise ProfileAddedError(token) from exc
    return token
