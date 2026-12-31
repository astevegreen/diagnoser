"""The local OCR engine for scans (PLAN §3): RapidOCR, which the owner picked in M1.0's benchmark.

In M1.3 it reads the numbers on a scan as an independent check on Gemini. It runs in this process
with network connections refused (`no_network`); the wheel ships its models, so nothing is
downloaded. Its words are real data: callers print counts only (PLAN §4.5).
"""

from __future__ import annotations

import contextlib
import math
import re
import socket
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator

DPI = 300  # pages are rendered at this resolution before they are read

# A number as a lab report prints it: an optional comparison sign, digits, decimal or
# thousands separators, an optional percent sign. "(4.0-5.6)" holds two numbers.
NUMBER = re.compile(r"[<>≤≥]?\d+(?:[.,]\d+)*%?")

Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in page-image pixels


# A line box shorter than this, or less than twice as long as it is tall, gives too coarse an angle to read a skew from.
MIN_LINE_PX = 100.0


@dataclass(frozen=True)
class Word:
    text: str
    conf: float
    box: Box  # upright: a word on a crooked scan gets the box around its tilted quad
    angle: float | None = None  # degrees its printed line falls to the right (y grows down); None when not known


class RapidOCREngine:
    name = "rapidocr"

    def __init__(self) -> None:
        self._ocr = None

    @staticmethod
    def installed() -> str | None:
        """The installed version, or None; cheap enough for doctor."""
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version("rapidocr")
        except PackageNotFoundError:
            return None

    def version(self) -> str:
        return self.installed() or "?"

    def read(self, png: Path | bytes) -> list[Word]:
        """The words on a page image, as a file or as PNG bytes (a real page stays off the disk)."""
        if self._ocr is None:
            from rapidocr import RapidOCR

            # max_side_len keeps a 300 dpi A4 page from being shrunk.
            self._ocr = RapidOCR(params={
                "Global.log_level": "error", "Global.return_word_box": True, "Global.max_side_len": 4000,
            })
        return rapid_words(self._ocr(png if isinstance(png, bytes) else str(png)))


def _quad_box(quad) -> Box:
    xs, ys = [float(p[0]) for p in quad], [float(p[1]) for p in quad]
    return (min(xs), min(ys), max(xs), max(ys))


def line_angle(quad) -> float | None:
    """How many degrees a line box's long edges fall to the right (y grows down the page), or None
    for a box too short or too square to tell, or one standing on end (a margin stamp)."""
    try:
        (x0, y0), (x1, y1), (x2, y2), (x3, y3) = [(float(p[0]), float(p[1])) for p in quad]
    except (TypeError, ValueError, IndexError):
        return None
    along = (x1 - x0 + x2 - x3, y1 - y0 + y2 - y3)  # the top and bottom edges, summed
    across = (x3 - x0 + x2 - x1, y3 - y0 + y2 - y1)  # the two sides
    if math.hypot(*along) < math.hypot(*across):
        along, across = across, along
    length, height = math.hypot(*along) / 2, math.hypot(*across) / 2
    if length < MIN_LINE_PX or length < 2 * height:
        return None
    deg = math.degrees(math.atan2(along[1], along[0]))
    deg = deg - 180 if deg > 90 else deg + 180 if deg <= -90 else deg
    return None if abs(deg) > 45 else deg


def rapid_words(res) -> list[Word]:
    """RapidOCR's word boxes, line by line; a line without usable word boxes (they can be
    empty tuples) counts as one word with the line's box. Each word keeps its line's angle:
    the engine maps its boxes back onto the page as scanned, skew and all."""
    def seq(name: str) -> list:  # numpy arrays have no truth value, so no `or ()`
        value = getattr(res, name, None)
        return [] if value is None else list(value)

    lines = list(zip(seq("boxes"), seq("txts"), seq("scores"), strict=False))
    per_line = seq("word_results")
    words: list[Word] = []
    for i in range(max(len(lines), len(per_line))):
        found = []
        angle = line_angle(lines[i][0]) if i < len(lines) else None
        for item in per_line[i] if i < len(per_line) else ():
            if isinstance(item, (tuple, list)) and len(item) == 3 and str(item[0]).strip() and len(item[2]) >= 2:
                found.append(Word(str(item[0]), float(item[1]), _quad_box(item[2]), angle))
        if not found and i < len(lines) and str(lines[i][1]).strip():
            quad, text, score = lines[i]
            found = [Word(str(text), float(score), _quad_box(quad), angle)]
        words += found
    return words


class NetworkBlocked(RuntimeError):
    pass


_net_lock = threading.Lock()
_net_refcount = 0
_net_saved: tuple | None = None
_net_local = threading.local()


def _thread_blocked() -> bool:
    return getattr(_net_local, "depth", 0) > 0


@contextlib.contextmanager
def no_network() -> Iterator[None]:
    """The engine runs on real pages offline: any socket connection on this thread fails."""
    global _net_refcount, _net_saved

    with _net_lock:
        if _net_refcount == 0:
            orig_connect = socket.socket.connect
            orig_connect_ex = socket.socket.connect_ex
            orig_create_connection = socket.create_connection
            orig_getaddrinfo = socket.getaddrinfo
            _net_saved = (orig_connect, orig_connect_ex, orig_create_connection, orig_getaddrinfo)

            def _guarded_connect(self, *args, **kwargs):
                if _thread_blocked():
                    raise NetworkBlocked("the OCR engine tried to use the network")
                return orig_connect(self, *args, **kwargs)

            def _guarded_connect_ex(self, *args, **kwargs):
                if _thread_blocked():
                    raise NetworkBlocked("the OCR engine tried to use the network")
                return orig_connect_ex(self, *args, **kwargs)

            def _guarded_create_connection(*args, **kwargs):
                if _thread_blocked():
                    raise NetworkBlocked("the OCR engine tried to use the network")
                return orig_create_connection(*args, **kwargs)

            def _guarded_getaddrinfo(*args, **kwargs):
                if _thread_blocked():
                    raise NetworkBlocked("the OCR engine tried to use the network")
                return orig_getaddrinfo(*args, **kwargs)

            socket.socket.connect = _guarded_connect  # type: ignore[method-assign]
            socket.socket.connect_ex = _guarded_connect_ex  # type: ignore[method-assign]
            socket.create_connection = _guarded_create_connection  # type: ignore[assignment]
            socket.getaddrinfo = _guarded_getaddrinfo  # type: ignore[assignment]
        _net_refcount += 1

    _net_local.depth = getattr(_net_local, "depth", 0) + 1
    try:
        yield
    finally:
        _net_local.depth = max(0, getattr(_net_local, "depth", 1) - 1)
        with _net_lock:
            _net_refcount -= 1
            if _net_refcount == 0 and _net_saved is not None:
                socket.socket.connect, socket.socket.connect_ex, socket.create_connection, socket.getaddrinfo = _net_saved  # type: ignore[method-assign]
                _net_saved = None


@dataclass(frozen=True)
class Number:
    text: str
    box: Box


def numbers(words: list[Word]) -> list[Number]:
    """Every number in the words, with its share of the word's box."""
    out = []
    for w in words:
        n = len(w.text)
        x0, y0, x1, y1 = w.box
        for m in NUMBER.finditer(w.text):
            a, b = m.start() / n, m.end() / n
            out.append(Number(m.group(), (x0 + (x1 - x0) * a, y0, x0 + (x1 - x0) * b, y1)))
    return out
