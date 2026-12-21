"""What the last rebuild left out of the database or couldn't settle: where, and what to do about it.

`rebuild` writes one `skipped_data` row per place, so the cache says exactly what it is missing. The page reads the
rows on every view (one small read) and shows a warning until a rebuild finds nothing to report; `rebuild` prints
the same notices. Places are data-root-relative (profile token, month, machine and day, or an import folder's own
name), never the content of a line or a file name from an export.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE skipped_data (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('event_line', 'import_folder', 'phone_copy')),
    place TEXT NOT NULL
);
"""
EVENT_LINE, IMPORT_FOLDER, PHONE_COPY = "event_line", "import_folder", "phone_copy"
COUNTS = ("events_interrupted", "import_folders_skipped", "phone_copies_differ")  # rebuild's counts, not records
GLUED_NOTE = "keep the event at the end of the line; delete only the part before it"
SHOWN = 5  # places the terminal lists

# kind -> (what happened, what to do), in the order they show
_TEXTS = {
    EVENT_LINE: (
        "Skipped {n} event line(s) that can't be read in full, so what they recorded is missing here.",
        "The events around them are kept. A write may have been cut short (a crash or a full disk), the line may have been "
        "edited by hand, or Google Drive may still be syncing the file. If Drive is still syncing, wait until it has finished. "
        "Otherwise open the file in the data folder at that line: correct the typo, or delete the line if it was cut off "
        "(except where it says to keep the event at the end of the line). Then press Update database on Setup.",
    ),
    IMPORT_FOLDER: (
        "Skipped {n} Garmin or wearable import folder(s) that can't be read, so their readings are missing here or come from an earlier import.",
        "Everything else is loaded, and nothing was deleted. If Google Drive is still syncing, wait until it has finished. "
        "Then press Import inbox & Garmin on Setup, which reads each folder's archived original again, and then Update database. "
        "Where the original isn't in the folder, or the extract stays empty, put that export or file in the inbox first.",
    ),
    PHONE_COPY: (
        "Found {n} second copy(ies) of an archived phone response whose contents differ from the first.",
        "Both files are kept, and at most one answer is counted. Google Drive may still be syncing, so wait until it has finished. "
        "If they still differ, compare the copy with the file of the same name without the number, correct the entry on the page "
        "if the wrong answer was counted, and delete the copy you don't need. Then press Update database on Setup.",
    ),
}


@dataclass(frozen=True)
class Notice:
    text: str
    places: list[str]
    todo: str

    kind: str = ""

    def line(self) -> str:
        """The terminal's version. A phone copy's place holds its response ID, which stays on the page and in the logs."""
        if self.kind == PHONE_COPY:
            return f"{self.text} The page and `uv run diagnoser doctor`'s log say where. {self.todo}"
        more = f"; and {len(self.places) - SHOWN} more" if len(self.places) > SHOWN else ""
        return f"{self.text} {'; '.join(self.places[:SHOWN])}{more}. {self.todo}"


def store(conn: sqlite3.Connection, rows: Iterable[tuple[str, str]]) -> None:
    conn.executemany("INSERT INTO skipped_data (kind, place) VALUES (?, ?)", rows)


def notices(db: Path) -> list[Notice]:
    """What the cache at `db` says is missing; none when there is no cache, it can't be read, or it is from before the table."""
    if not db.exists():
        return []
    try:
        conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        try:
            rows = conn.execute("SELECT kind, place FROM skipped_data ORDER BY id").fetchall()
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        return []
    out = []
    for kind, (text, todo) in _TEXTS.items():
        places = [p for k, p in rows if k == kind]
        if places:
            out.append(Notice(text.format(n=len(places)), places, todo, kind))
    return out
