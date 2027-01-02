"""Setup's forms for the people already added: "About each person" and the privacy list."""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from datetime import date
from pathlib import Path
from typing import Any

from diagnoser import date_order, date_settle, genome, layout, scrub, set_ranges
from diagnoser.config import MachineConfig
from diagnoser.dates import is_ahead, normalize_compact_date, normalize_valid_compact_date, not_yet
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text


_PROFILE_RE = re.compile(layout.PROFILE)
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_MANAGED_PROFILE_KEYS = ("display_name", "birth_date", "sex", "garmin", "genome_sample", "date_order")
_MANAGED_KEY_RE = re.compile(r"^\s*(?:display_name|birth_date|sex|garmin|genome_sample|date_order)\s*=")
_SEX_KEY_RE = re.compile(r"^\s*sex\s*=")
_ORDER_KEY_RE = re.compile(r"^\s*date_order\s*=")

IDENTITY_FIELD_META: tuple[tuple[str, str, str], ...] = (
    (
        "names",
        "Names",
        "Full names, former names, and nicknames (one per line). Matching ignores upper/lowercase and word order (each 3+ letter word matches on its own), so you don't need \"Last, First\" or uppercase variants.",
    ),
    (
        "identifiers",
        "ID numbers",
        "Medical record numbers, SSN, policy, or member IDs (one per line). IDs with 7+ digits ignore spaces, dashes, and punctuation; built-in detectors also catch SSNs and labelled IDs (MRN, Acct, Member ID, Policy).",
    ),
    (
        "phones",
        "Phone numbers",
        "Mobile, home, or work phone numbers (one per line). 10-digit US numbers ignore spaces, dashes, parentheses, and a leading +1; a built-in phone detector also catches formatted phone numbers.",
    ),
    (
        "addresses",
        "Addresses",
        "Street addresses or past addresses (one per line). Built-in detectors also catch common street addresses and state + ZIP codes.",
    ),
    (
        "emails",
        "Email addresses",
        "Personal or work email addresses (one per line). A built-in email shape detector also catches email addresses automatically.",
    ),
)


def _load_profiles_raw(root: Path) -> tuple[dict[str, dict[str, Any]], str | None]:
    path = root / "private" / "profiles.toml"
    if not path.exists():
        return {}, None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}, "Your profile settings file couldn't be read."
    raw = data.get("profiles")
    if raw is None:
        return {}, None
    if not isinstance(raw, dict):
        return {}, "Your profile settings file has an unexpected format."
    out: dict[str, dict[str, Any]] = {}
    for tok, entry in sorted(raw.items()):
        if isinstance(entry, dict):
            out[tok] = entry
    return out, None


def _birth_date_str(value: Any) -> str:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        return normalize_valid_compact_date(value.strip()) or ""
    return ""


def _sex_field(value: Any) -> str:
    """The Setup form's `sex`: one of `set_ranges.SEXES`, or "" for not set."""
    sex = str(value or "").strip().casefold()
    if sex and sex not in set_ranges.SEXES:
        raise UserError("Sex must be female, male or not set.")
    return sex


def _sex_other(entry: dict[str, Any]) -> str:
    """A `sex` value written by hand that isn't one of `set_ranges.SEXES` (so nothing reads it), else ""."""
    raw = entry.get("sex")
    if raw in (None, "") or set_ranges.sex_of(entry):
        return ""
    return str(raw).strip()[:40]


def _load_identities_raw(root: Path) -> tuple[dict[str, dict[str, list[str]]], str | None]:
    path = root / "private" / "identities.json"
    if not path.exists():
        return {}, None
    try:
        data = scrub.load_identities(path)
    except UserError as exc:
        return {}, str(exc)
    return data.get("profiles", {}), None


def _clean_lines(raw: str) -> list[str]:
    """Split text into non-empty stripped lines, deduplicated while preserving order."""
    out: list[str] = []
    seen: set[str] = set()
    for line in (raw or "").splitlines():
        item = line.strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def identities_hash(entry: dict[str, Any]) -> str:
    """A short hash of one profile's privacy-list fields, as the form renders them."""
    canon = json.dumps({f: list(entry.get(f, [])) for f in scrub.FIELDS}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:16]


def keep_typed(forms: list[dict[str, Any]], profile: str, form: dict[str, str]) -> None:
    """Put a refused save's typed fields on that profile's form, where they differ from the saved list."""
    for person in forms:
        if person["token"] == profile:
            person["typed"] = {
                f: form[f]
                for f in scrub.FIELDS
                if f in form and _clean_lines(form[f]) != _clean_lines(person["entries"][f])
            }


class EmptiesFields(UserError):
    """A save that would leave a field with saved entries empty, and wasn't confirmed. `counts`: field to how many."""

    def __init__(self, counts: dict[str, int]):
        super().__init__("Nothing was saved yet: this save would leave a box with saved entries empty.")
        self.counts = counts


def ask_to_empty(forms: list[dict[str, Any]], profile: str, form: dict[str, str], counts: dict[str, int]) -> None:
    """Re-show that profile's form holding what was typed, with the control that confirms emptying those fields.

    The form keeps the hash it was sent with, so confirming is refused if the list has changed since."""
    for person in forms:
        if person["token"] == profile:
            person["entries"] = {f: form.get(f, "") for f in scrub.FIELDS}
            person["list_hash"] = form["list_hash"]
            labels = {key: label for key, label, _ in IDENTITY_FIELD_META}
            person["emptying"] = [(f, labels[f], n) for f, n in counts.items()]


def save_identities(root: Path, profile: str, form: dict[str, str]) -> int:
    """Update one profile's 5 scrub.FIELDS in private/identities.json atomically.

    The form must carry `list_hash` (the hash of this profile's list as the form was rendered). A save with
    no hash, or one that no longer matches the file's list, is refused with nothing written: a name added
    since would be dropped. A save that would empty a field with saved entries raises `EmptiesFields`, with nothing
    written, unless `confirm_empty` (space-separated field names) names that field. Returns how many saved entries
    the save removed."""
    if not _PROFILE_RE.fullmatch(profile or ""):
        raise UserError("Invalid profile token.")

    path = root / "private" / "identities.json"
    if path.exists():
        data = scrub.load_identities(path)
    else:
        data = {"version": 1, "profiles": {}}

    profiles_map = dict(data.get("profiles", {}))
    existing = dict(profiles_map.get(profile, {}))
    if form.get("list_hash") != identities_hash(existing):
        raise UserError(
            "The privacy list changed since you opened this page (for example by \"Mask this everywhere\", "
            "or on your other computer). Nothing was saved. The boxes below show the list as it is now, with "
            "what you typed under them: copy your change across and save again."
        )
    updated: dict[str, Any] = {k: v for k, v in existing.items() if k not in scrub.FIELDS}
    removed, emptied = 0, {}
    confirmed = form.get("confirm_empty", "").split()
    for f in scrub.FIELDS:
        updated[f] = _clean_lines(form.get(f, ""))
        saved = _clean_lines("\n".join(existing.get(f, [])))
        removed += len(set(saved) - set(updated[f]))
        if saved and not updated[f]:
            emptied[f] = len(saved)
    if set(emptied) - set(confirmed):  # asked again about every emptied field, so one confirmation covers them all
        raise EmptiesFields(emptied)

    profiles_map[profile] = updated
    new_data = dict(data)
    new_data["profiles"] = profiles_map

    # Validate shape before writing
    payload = json.dumps(new_data, indent=2, ensure_ascii=False) + "\n"
    parsed = json.loads(payload)
    if not isinstance(parsed.get("profiles"), dict):
        raise UserError("Could not build a valid privacy list.")

    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, payload)

    # Re-validate after save
    scrub.load_identities(path)
    return removed


def _order_field(raw: str | None) -> str:
    """How a person's papers usually write dates, as a form gives it: "" for Not set."""
    order = (raw or "").strip()
    if order and order not in date_order.ORDERS:
        raise UserError("Pick month first, day first or Not set for how dates are usually written.")
    return order


def save_profile(root: Path, profile: str, form: dict[str, str], cfg: MachineConfig | None = None, read: list[str] | None = None) -> bool:
    """Update display_name, birth_date, sex, garmin, genome_sample and date_order in private/profiles.toml.

    A form without a `sex` or a `date_order` field leaves the file's as it is. A changed `date_order` also works out
    again the dates of the documents still waiting, never of a verified one;
    with `cfg`, those that waited only for that are read automatically where it is on, and `read` takes them. Returns whether the birth date or the sex changed:
    My set range reads them at the next rebuild."""
    if not _PROFILE_RE.fullmatch(profile or ""):
        raise UserError("Invalid profile token.")

    display_name = (form.get("display_name") or "").strip()
    if not display_name:
        raise UserError("Enter a display name for this profile.")

    birth_raw = normalize_compact_date(form.get("birth_date")) or ""
    if birth_raw:
        if not _DATE_RE.fullmatch(birth_raw):
            raise UserError("Birth date must be in YYYY-MM-DD format (for example, 1980-05-14).")
        try:
            date.fromisoformat(birth_raw)
        except ValueError:
            raise UserError("That birth date isn't a real calendar date.") from None
        if is_ahead(birth_raw):
            raise UserError(f"{not_yet(birth_raw)}. Check the birth date.")

    sex_given = "sex" in form
    sex = _sex_field(form.get("sex"))
    order_given = "date_order" in form
    order = _order_field(form.get("date_order"))

    garmin_checked = str(form.get("garmin") or "").strip().lower() in ("on", "true", "1", "yes")

    sample = (form.get("genome_sample") or "").strip()
    if sample and (not genome._PLAIN.fullmatch(sample) or sample in (".", "..")):
        raise UserError("Genome sample must be a plain folder name (no slashes or dots).")

    path = root / "private" / "profiles.toml"
    try:
        text = path.read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        raise UserError("Your profile settings file couldn't be read.") from None

    all_profiles = data.get("profiles") or {}
    if profile not in all_profiles:
        raise UserError(f"Profile {profile} isn't in your profile settings file.")
    entry = all_profiles[profile] if isinstance(all_profiles[profile], dict) else {}
    old_birth, old_sex = _birth_date_str(entry.get("birth_date")), set_ranges.sex_of(entry) or ""

    if garmin_checked:
        other_garmin = [
            tok for tok, entry in sorted(all_profiles.items())
            if tok != profile and isinstance(entry, dict) and entry.get("garmin") is True
        ]
        if other_garmin:
            raise UserError(
                f"Only one profile can own Garmin exports (currently {', '.join(other_garmin)}). "
                "Uncheck Garmin on that profile first."
            )

    lines = text.splitlines(keepends=True)
    header = f"[profiles.{profile}]"
    start = next((i for i, ln in enumerate(lines) if ln.strip() == header), None)
    if start is None:
        raise HeaderNotFound(lines, profile)
    end = next((i for i in range(start + 1, len(lines)) if lines[i].lstrip().startswith("[")), len(lines))

    eol = "\r\n" if lines[start].endswith("\r\n") else "\n"
    body = [ln for ln in lines[start + 1 : end] if not _MANAGED_KEY_RE.match(ln)
            or (not sex_given and _SEX_KEY_RE.match(ln)) or (not order_given and _ORDER_KEY_RE.match(ln))]

    insert_lines = [f"display_name = {json.dumps(display_name, ensure_ascii=False)}{eol}"]
    if birth_raw:
        insert_lines.append(f"birth_date = {birth_raw}{eol}")
    if sex_given and sex:
        insert_lines.append(f"sex = {json.dumps(sex)}{eol}")
    if order_given and order:
        insert_lines.append(f"{date_order.SETTING_KEY} = {json.dumps(order)}{eol}")
    if garmin_checked:
        insert_lines.append(f"garmin = true{eol}")
    if sample:
        insert_lines.append(f"genome_sample = {json.dumps(sample, ensure_ascii=False)}{eol}")

    at = len(body)
    while at > 0 and not body[at - 1].strip():
        at -= 1
    if at > 0 and not body[at - 1].endswith(("\n", "\r")):
        body[at - 1] += eol
    body[at:at] = insert_lines

    new_text = "".join([*lines[: start + 1], *body, *lines[end:]])
    try:
        tomllib.loads(new_text)
    except tomllib.TOMLDecodeError:
        raise UserError("Updated profile settings were not valid; nothing was saved.") from None

    atomic_write_text(path, new_text)
    if order_given and (order or None) != date_order.setting_of(entry):
        try:
            done = date_settle.rework(root, profile, cfg)
            if read is not None:
                read += done
        except OSError:
            pass  # the setting is saved; a document that couldn't be written keeps the order its page gives
    return birth_raw != old_birth or (sex_given and sex != old_sex)


class HeaderNotFound(UserError):
    """A person's section in profiles.toml doesn't start with a line that reads exactly `[profiles.<token>]`: the file was
    edited by hand, and Diagnoser writes into a section only by that line. The message names the line to correct."""

    def __init__(self, lines: list[str], token: str) -> None:
        header = f"[profiles.{token}]"
        loose = re.compile(rf"^\s*\[\s*[\"']?profiles[\"']?\s*\.\s*[\"']?{re.escape(token)}[\"']?\s*\]")
        found = next((ln.strip() for ln in lines if loose.match(ln)), None)
        where = "Your profile settings file (private\\profiles.toml in the data folder)"
        if found:
            said = (f"{where} has the line {found} where it should read exactly {header}, with nothing else on the line. "
                    "Correct that line there, then try again. Nothing was saved.")
        else:
            said = (f"{where} has no line that reads exactly {header}, so Diagnoser can't tell where this person's settings start. "
                    f"If the line is spelled otherwise there, correct it to {header}, then try again. Nothing was saved.")
        super().__init__(said)
        self.token = token
