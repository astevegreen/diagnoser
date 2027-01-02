"""What was sent: one entry in the log for each request to Gemini that holds a paper.

- `record` writes it right before the request goes, after the last check (`sending.recheck`), so a crash can't lose it. When
  it can't be written, nothing is sent. An entry therefore says that a request was about to go: it may have failed.
- A request that is tried again is another entry. A reply kept from before sends nothing, so it writes nothing.
- It holds the paper's id, its pages, whether they went as pictures or as text, the model, and which reading it was. Never a
  file's name, nor any of its text.
- It is written under the person the paper was with then. The page (serve/sent.py) looks through everybody's log and names
  the person the paper is with now, so one that was moved is neither lost nor shown under the wrong name.
- Agents have no use for it, and see nothing of it (`query.ROWS_LEFT_OUT`, `brief.cache_state`).

The reading test and `extract --probe` send invented pages only, so they aren't listed.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from diagnoser import events
from diagnoser.errors import UserError
from diagnoser.layout import iter_files

KIND = "paper_sent"
KINDS = (KIND,)
SERVICE = "gemini"
FIRST, SECOND_LOOK, SECOND_MODEL = "first", "second_look", "second_model"  # which reading
NOT_WRITTEN = "it couldn't be added to the list of what was sent, so it wasn't sent; check that the Diagnoser folder opens, then try again"

SERVICES = {SERVICE: "Google's Gemini"}
READINGS = {FIRST: "First reading", SECOND_LOOK: "Second look, at pages that scanned badly", SECOND_MODEL: "Second model"}
MASKED = "As text, with the names on your privacy list masked"


def record(root: Path, profile: str, machine: str, doc_id: str, model: str, request, reading: str = FIRST) -> None:
    """Write down that `request` (`transcribe.TranscribeRequest`) is about to go. A UserError when that can't be done: then it
    must not go."""
    pictures = [p.page for p in request.pages if p.image is not None]
    texts = [p.page for p in request.pages if p.image is None]
    lines = request.text.count("\n") + 1 if request.text is not None else None
    event = events.new(KIND, doc_id=doc_id, service=SERVICE, model=model, reading=reading,
                       pictures=pictures or None, texts=texts or None, lines=lines)
    try:
        events.append(root, profile, machine, event)
    except OSError:
        raise UserError(NOT_WRITTEN) from None



def _entries(root: Path, machine: str, since: str) -> dict[str, str] | None:
    """entry id -> paper, for what this computer wrote down from the day `since` on; None when that can't be read whole."""
    def refuse(exc: OSError) -> None:
        raise exc

    found: dict[str, str] = {}
    base = root / "events"
    try:
        if not root.is_dir():  # Drive isn't running, say: an empty list would be a guess
            return None
        for _rel, path in iter_files(base, onerror=refuse) if base.exists() else ():
            name = path.name.removesuffix(".jsonl")
            if name == path.name or name[:-11] != machine or name[-10:] < since:
                continue
            for _seq, status, ev in events.scan(path.read_bytes()):
                if status != events.OK or not isinstance(ev, dict):
                    return None
                if ev.get("kind") == KIND:
                    found[str(ev.get("id"))] = str(ev.get("doc_id"))
    except OSError:
        return None
    return found


def said(papers: int | None) -> str:
    """What a run sent, for the box that says it failed; None when that isn't known. An entry is written just before its
    request goes, so it says no more than "sent or about to be sent"."""
    if papers is None:
        return "Whether a paper was sent, and may have been charged, isn't known: the list couldn't be read. Look at the page What was sent."
    if not papers:
        return "No paper was sent this time, so nothing was charged."
    return f"{papers} paper{' was' if papers == 1 else 's were'} sent or about to be sent, and may have been charged. See the page What was sent."


@contextmanager
def told(root: Path, machine: str) -> Iterator[None]:
    """Around a run that may send papers: whatever stops it carries what the run sent, for `after`."""
    since = events.now()[:10]
    before = _entries(root, machine, since)
    try:
        yield
    except Exception as exc:
        now = _entries(root, machine, since) if before is not None else None
        exc.papers_sent = said(None if now is None else len({doc for key, doc in now.items() if key not in before}))
        raise


def after(exc: Exception) -> str:
    """What `told` found for this failure, to stand after its reason; "" for one from before anything could be sent."""
    text = getattr(exc, "papers_sent", "")
    return f" {text}" if text else ""


def _numbers(value) -> list[int]:
    return sorted({n for n in value if isinstance(n, int) and not isinstance(n, bool)}) if isinstance(value, list) else []


def _in_short(numbers: list[int]) -> str:
    """Page numbers in short: "1 to 3, 5"."""
    runs: list[list[int]] = []
    for n in numbers:
        if runs and n == runs[-1][1] + 1:
            runs[-1][1] = n
        else:
            runs.append([n, n])
    return ", ".join(str(a) if a == b else f"{a}, {b}" if b == a + 1 else f"{a} to {b}" for a, b in runs)


def went(ev: dict) -> tuple[str, str]:
    """(which pages, how they went), for the page."""
    pictures, texts, lines = _numbers(ev.get("pictures")), _numbers(ev.get("texts")), ev.get("lines")
    if isinstance(lines, int) and not isinstance(lines, bool):
        return f"{lines:,} line{'' if lines == 1 else 's'} of text", MASKED
    said = _in_short(sorted({*pictures, *texts})) or "Not known"
    if pictures and texts:
        return said, f"Page {_in_short(pictures)} as a picture, page {_in_short(texts)} as text with the names on your privacy list masked"
    if texts:
        return said, MASKED
    return said, "As a picture, with any name printed on it" if pictures else "Not known"
