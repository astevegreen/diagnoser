"""Reading a machine-readable record's text (PLAN §6.4).

A BOM decides UTF-8 or UTF-16; otherwise strict UTF-8; otherwise Windows-1252.
Never `errors="replace"`: a byte that none of these decodes makes the file
unreadable rather than silently changed. The text is then NFC-normalized, and
CRLF and lone CR become LF before lines are counted, so a line number means the
same thing whichever system wrote the file.
"""

from __future__ import annotations

import codecs
import unicodedata
from pathlib import Path

_BLOCK = 1 << 20
UTF8_BOM = b"\xef\xbb\xbf"
_UTF16_BOMS = (b"\xff\xfe", b"\xfe\xff")
_UTF32_LE_BOM = b"\xff\xfe\x00\x00"

UTF8, UTF16, CP1252 = "utf-8", "utf-16", "cp1252"


def has_utf16_bom(head: bytes) -> bool:
    """UTF-16 text is full of NUL bytes, so this is checked before NULs mark a file as binary."""
    return head[:2] in _UTF16_BOMS and not head.startswith(_UTF32_LE_BOM)


def decode(data: bytes) -> tuple[str, str]:
    """(text, encoding). Raises UnicodeDecodeError when no allowed encoding fits."""
    if data.startswith(UTF8_BOM):
        return data[len(UTF8_BOM):].decode(UTF8), UTF8
    if has_utf16_bom(data):
        return data.decode(UTF16), UTF16  # the codec reads the BOM's byte order and drops it
    try:
        return data.decode(UTF8), UTF8
    except UnicodeDecodeError:
        return data.decode(CP1252), CP1252


def normalize(text: str) -> str:
    """NFC, with CRLF and lone CR turned into LF."""
    return unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")


class Binary(ValueError):
    """A NUL byte in a file without a UTF-16 BOM: not text, whatever its name says."""


def _stream_lines(path: Path, codec: str, nul_is_binary: bool) -> int:
    decoder = codecs.getincrementaldecoder(codec)(errors="strict")
    breaks, last, held = 0, "", ""
    with open(path, "rb") as fh:
        while True:
            block = fh.read(_BLOCK)
            if nul_is_binary and b"\x00" in block:
                raise Binary(path.name)
            t = held + decoder.decode(block, final=not block)
            held = ""
            if block and t.endswith("\r"):  # a CRLF may straddle two blocks
                t, held = t[:-1], "\r"
            if t:
                t = t.replace("\r\n", "\n").replace("\r", "\n")
                breaks += t.count("\n")
                last = t[-1]
            if not block:
                break
    return breaks + (1 if last and last != "\n" else 0)


def count_file_lines(path: Path) -> int:
    """`count_lines` of the file's decoded text, read in blocks so a large export needs little memory.

    Raises `Binary` for a NUL byte outside UTF-16 and UnicodeDecodeError when no allowed encoding fits.
    """
    with open(path, "rb") as fh:
        head = fh.read(4)
    if head.startswith(UTF8_BOM):
        return _stream_lines(path, "utf-8-sig", True)
    if has_utf16_bom(head):
        return _stream_lines(path, UTF16, False)
    try:
        return _stream_lines(path, UTF8, True)
    except UnicodeDecodeError:
        return _stream_lines(path, CP1252, True)


def count_lines(text: str) -> int:
    """Lines after `normalize`; a final line break doesn't start another line."""
    t = normalize(text)
    if not t:
        return 0
    return t.count("\n") + (0 if t.endswith("\n") else 1)
