"""Reading the extract a Garmin or wearable import left in its folder, when it may be old, damaged or too new.

The extract (`garmin.json`, `daily.json`) is derived from the original archived beside it, so one this code can't
read is skipped and reported, and the next import writes it again from that original. An extract from newer code is
never skipped or written over: it refuses (`Newer`), because the fix is to update this machine.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from diagnoser import versioning
from diagnoser.errors import UserError
from diagnoser.layout import is_junk

OK, OLDER, DAMAGED, EMPTY, WAITING, MISSING = "ok", "older", "damaged", "empty", "waiting", "missing"
WHY = {
    OLDER: "written by an older version of Diagnoser",
    DAMAGED: "its extract is damaged or only half synced",
    EMPTY: "its extract is empty",
    WAITING: "its extract can't be opened right now",
    MISSING: "it has no extract",
}
NO_ORIGINAL = "the original file isn't in the folder"
_VERSION = re.compile(r'"version":\s*(\d+)')


SHOWS_VERSION = 20  # bytes: more than `{ "version": N,` takes


class Newer(UserError):
    """An extract that newer code wrote."""


@dataclass(frozen=True)
class Extract:
    state: str
    data: dict  # what was read: whole when `state` is OK, as found when OLDER, else empty


def read(path: Path, current: int, sound: Callable[[dict], bool], what: str) -> Extract:
    """The extract at `path`, or why it can't be used; raises `Newer`. `what` names the import in that message."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Extract(MISSING, {})  # as an empty one: not written over until the original is imported again
    except OSError:
        return Extract(WAITING, {})
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:  # not UTF-8 or not JSON: a version it still shows says whether newer code wrote it
        seen = [int(v) for v in _VERSION.findall(raw.decode("utf-8", "replace"))]
        _refuse_newer(max(seen, default=None), current, what)
        # `dump` puts the version first, so what is left of a newer extract shows it. Too little left to show one may be
        # newer code's file still syncing: that is not written over unless the owner imports the original again.
        return Extract(DAMAGED if seen or len(raw.strip(b"\x00 \r\n\t")) >= SHOWS_VERSION else EMPTY, {})
    if not isinstance(data, dict):
        return Extract(DAMAGED, {})
    found = data.get("version")
    if isinstance(found, bool) or not isinstance(found, (int, float)):
        return Extract(DAMAGED, {})
    _refuse_newer(found, current, what)
    if found < current:
        return Extract(OLDER, data)
    return Extract(OK, data) if sound(data) else Extract(DAMAGED, {})


def _refuse_newer(found, current: int, what: str) -> None:
    if found is not None and found > current:
        raise Newer(versioning.extract_version_message(what, int(found), current))


def dump(data: dict) -> str:
    """An extract as its file holds it: the version first, so a file cut short still says which code wrote it."""
    rest = json.loads(json.dumps({k: v for k, v in data.items() if k != "version"}, sort_keys=True))
    return json.dumps({"version": data["version"], **rest}, indent=1, ensure_ascii=False) + "\n"


def number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def originals(folder: Path, own: tuple[str, ...]) -> list[Path]:
    """The archived files beside the extract; `own` are the names of the files the importer writes itself."""
    stems = tuple(Path(n).stem for n in own)
    copy = re.compile(rf"(?:{'|'.join(map(re.escape, stems))}) \(\d+\)(?:\.json)?")  # Drive's copies of our own files
    return [f for f in sorted(folder.iterdir())
            if f.is_file() and f.name not in own and not copy.fullmatch(f.name) and not is_junk(f.name) and not f.name.endswith(".tmp")]


def original_of(folder: Path, own: tuple[str, ...], sha256: Callable[[Path], str]) -> Path | None:
    """The whole original this folder was made for: its hash starts with the digits that end the folder's name."""
    return next((f for f in originals(folder, own) if sha256(f)[:8] == folder.name[-8:]), None)


def holds_import(folder: Path) -> bool:
    """Whether the folder holds anything of an import: its extract, or (the extract deleted or not synced yet) the
    original or our other files. One that can't be listed counts, so it is reported."""
    try:
        return any(f.is_file() and not is_junk(f.name) and not f.name.endswith(".tmp") for f in folder.iterdir())
    except OSError:
        return True


def place(folder: Path, state: str, own: tuple[str, ...]) -> str:
    """How a skipped folder reads in a notice: `imports/<profile>/<source>/<folder> (why)`."""
    why = WHY[state]
    try:
        if not originals(folder, own):
            why += f"; {NO_ORIGINAL}"
    except OSError:
        pass
    return f"imports/{folder.parent.parent.name}/{folder.parent.name}/{folder.name} ({why})"


def summary(repaired: int, skipped: list[str]) -> str:
    """The import summary's ending, "" when every folder was readable."""
    out = f" Read {repaired} import folder(s) again from the archived original." if repaired else ""
    if skipped:
        out += f" Skipped {len(skipped)} import folder(s): {'; '.join(skipped)}."
    return out
