"""The pictures on the review screen: a document's pages, and the part of a page where a row is printed.

Split from review.py, which re-exports those that something uses."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from pathlib import Path

from diagnoser import pictures
from diagnoser.checks import to_number
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory
from diagnoser.pages import IMAGE, LINE_KINDS
from diagnoser.review_files import load, verified_path
from diagnoser.review_words import PAGE_DPI, _tables


def page_sizes(cfg, doc_id: str, dpi: int = PAGE_DPI) -> dict[int, tuple[int, int]]:
    """Page number -> the width and height `page_png` draws it at, in pixels, so Review keeps each picture's room before it
    arrives and nothing below it moves then. {} when the file can't be read; its pictures then take their room as they come."""
    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory, sha256_file

    def pixels(w: float, h: float) -> tuple[int, int]:
        return round(w * dpi / 72), round(h * dpi / 72)

    if cfg is None or not cfg.data_root:
        return {}
    try:
        entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
        if entry is None or entry.kind != IMAGE:
            doc = _open_checked_pdf(cfg, doc_id)
            if doc is None:
                return {}
            with doc:
                return {n: pixels(page.rect.width, page.rect.height) for n, page in enumerate(doc, 1)}
        base = cfg.raw_roots.get(entry.root)
        path = locate(base, entry.path) if base else None
        if path is None or sha256_file(path) != entry.sha256:
            return {}
        return {n: pixels(*size) for n, size in enumerate(pictures.page_sizes(path, entry.format), 1)}
    except Exception:  # noqa: BLE001  a locked, damaged or missing file: MuPDF's errors derive straight from Exception
        return {}


def page_png(cfg, doc_id: str, page: int, dpi: int = PAGE_DPI) -> bytes:
    """One page of the raw document as a PNG, rendered in memory; refuses a file that changed since the inventory."""
    from diagnoser.pdflib import pymupdf

    from diagnoser.extract import locate
    from diagnoser.inventory import Inventory, sha256_file

    entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    if entry is not None and entry.kind in LINE_KINDS:
        raise UserError(f"document {doc_id} has lines, not pages")
    base = cfg.raw_roots.get(entry.root) if entry else None
    path = locate(base, entry.path) if base else None
    if path is None or sha256_file(path) != entry.sha256:
        raise UserError(f"document {doc_id}'s file isn't where the inventory saw it")
    if entry.kind == IMAGE:
        with pictures.page_document(path, entry.format, page) as doc:
            return doc[0].get_pixmap(dpi=dpi).tobytes("png")
    with pymupdf.open(path) as doc:
        if not 1 <= page <= doc.page_count:
            raise UserError(f"document {doc_id} has no page {page}")
        return doc[page - 1].get_pixmap(dpi=dpi).tobytes("png")


def pages_shown(cfg, doc_id: str, wanted: Iterable[int]) -> set[int]:
    """Which of these pages `page_png` can show now: the file is the one the inventory saw, and each page was really drawn, very
    small. The file is read once, however many pages are asked about."""
    from diagnoser.extract import locate

    out: set[int] = set()
    try:
        entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
        if entry is not None and entry.kind == IMAGE:
            base = cfg.raw_roots.get(entry.root)
            path = locate(base, entry.path) if base else None
            if path is None or hashlib.sha256(path.read_bytes()).hexdigest() != entry.sha256:
                return out
            for n in wanted:
                try:
                    with pictures.page_document(path, entry.format, n) as doc:
                        doc[0].get_pixmap(dpi=_TINY_DPI)
                    out.add(n)
                except Exception:  # noqa: BLE001  this page only
                    continue
            return out
        doc = _open_checked_pdf(cfg, doc_id)
        if doc is None:
            return out
        with doc:
            for n in wanted:
                if 1 <= n <= doc.page_count:
                    try:
                        doc[n - 1].get_pixmap(dpi=_TINY_DPI)
                        out.add(n)
                    except Exception:  # noqa: BLE001
                        continue
    except Exception:  # noqa: BLE001  a locked, damaged or missing file: MuPDF's errors derive straight from Exception
        return out
    return out


_TINY_DPI = 9
CROP_DPI = 150
_CROP_TOKEN = re.compile(r"[a-z0-9]+")


def _row_crop_terms(table: str, row: dict) -> tuple[str, str]:
    """`(primary_text, secondary_text)` used to locate a row on its PDF page."""
    if table == "lab_results":
        return str(row.get("analyte_raw") or ""), str(row.get("value_raw") or "")
    if table == "measurements":
        return str(row.get("name") or ""), str(row.get("value_raw") or "")
    if table == "conditions":
        return str(row.get("label") or ""), ""
    if table == "allergies":
        return str(row.get("substance") or ""), str(row.get("reaction") or "")
    if table == "med_mentions":
        return str(row.get("name_raw") or ""), str(row.get("dose_raw") or "")
    if table == "immunizations":
        return str(row.get("vaccine") or ""), ""
    if table == "procedures":
        return str(row.get("name") or ""), ""
    if table == "family_history":
        return str(row.get("condition") or ""), str(row.get("relation") or "")
    if table == "questionnaires":
        return str(row.get("instrument") or ""), str(row.get("score_raw") or "")
    if table == "cultures":
        return str(row.get("organism") or row.get("result") or ""), str(row.get("growth") or "")
    if table == "susceptibilities":
        return str(row.get("antibiotic") or ""), str(row.get("value_raw") or row.get("result") or "")
    if table == "imaging_studies":
        return str(row.get("region") or row.get("modality") or ""), str(row.get("impression") or "")
    if table == "symptoms":
        return str(row.get("title") or ""), ""
    if table == "ideas":
        return str(row.get("label") or ""), ""
    return str(row.get("text") or ""), ""


def _locate_row_band(words: list, primary: str, secondary: str) -> tuple[float, float] | None:
    """Locate the printed row matching `primary` (and optionally `secondary`), returning `(y0, y1)` or None."""
    from diagnoser.checks import rows as group_rows

    p_tokens = [t for t in _CROP_TOKEN.findall(primary.casefold()) if len(t) >= 2]
    if not p_tokens:
        p_tokens = _CROP_TOKEN.findall(primary.casefold())
    if not p_tokens or not words:
        return None
    p_set = set(p_tokens)
    s_tokens = _CROP_TOKEN.findall(secondary.casefold())
    s_num = to_number(secondary) if secondary else None
    need = max(1, (len(p_set) + 1) // 2)

    best: tuple[tuple[int, int, int, int], tuple[float, float]] | None = None
    for row_words in group_rows(words):
        texts = [w.text.casefold() for w in row_words]
        row_tokens = set()
        for t in texts:
            row_tokens.update(_CROP_TOKEN.findall(t))
        matched = len(p_set & row_tokens)
        if matched < need:
            continue
        sec_hit = 0
        if s_tokens and any(st in row_tokens for st in s_tokens):
            sec_hit = 1
        elif s_num is not None and any(to_number(t) == s_num for t in texts):
            sec_hit = 1
        all_primary = 1 if matched == len(p_set) else 0
        score = (all_primary, matched, sec_hit, -len(row_words))
        band = (min(w.box[1] for w in row_words), max(w.box[3] for w in row_words))
        if best is None or score > best[0]:
            best = (score, band)
    return best[1] if best is not None else None


def _lines_with(words: list, text: str) -> int:
    """How many printed lines have every word of `text`."""
    from diagnoser.checks import rows as group_rows

    want = set(_CROP_TOKEN.findall(text.casefold()))
    return sum(1 for row in group_rows(words) if want and want <= {t for w in row for t in _CROP_TOKEN.findall(w.text.casefold())})


def _open_checked_pdf(cfg, doc_id: str):
    """A document's PDF, opened from the very bytes that were checked against the inventory's hash, so the file is read
    once and can't change between the check and the picture. None when there is no such PDF, or it changed."""
    from diagnoser.extract import locate
    from diagnoser.pdflib import pymupdf

    entry = Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
    if entry is None or entry.kind != "pdf":
        return None
    base = cfg.raw_roots.get(entry.root)
    path = locate(base, entry.path) if base else None
    if path is None:
        return None
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != entry.sha256:
        return None
    return pymupdf.open(stream=data, filetype="pdf")


def _boxes_in(doc, flagged_rows: list[tuple[str, int, int, dict]], alone: bool = False) -> dict[tuple[str, int], tuple[float, float, float, float]]:
    """The clip rect `(x0, y0, x1, y1)` of each row that can be found on its page of an open PDF. `alone`: only where one line
    of the page has all its words, so the picture can't be of another line that says the same ("No diabetes")."""
    from diagnoser.ocr import Word

    boxes: dict[tuple[str, int], tuple[float, float, float, float]] = {}
    page_cache: dict[int, tuple[object, list[Word]]] = {}
    for table, idx, page_num, row in flagged_rows:
        if not isinstance(page_num, int) or not (1 <= page_num <= doc.page_count):
            continue
        if page_num not in page_cache:
            page = doc[page_num - 1]
            words = [Word(w[4], 1.0, (w[0], w[1], w[2], w[3])) for w in page.get_text("words")]
            page_cache[page_num] = (page.rect, words)
        rect, words = page_cache[page_num]
        primary, secondary = _row_crop_terms(table, row)
        band = None if alone and _lines_with(words, primary) != 1 else _locate_row_band(words, primary, secondary)
        if band is None:
            continue
        y0, y1 = band
        pad = max(36.0, 2.5 * (y1 - y0))
        above = max(144.0, 10 * (y1 - y0)) if alone else pad  # and as far as the heading of a short list, such as "Family history"
        top, bottom = max(float(rect.y0), y0 - above), min(float(rect.y1), y1 + pad)
        if bottom > top:  # on a page stored turned, a row can be placed off the page as shown: no picture then
            boxes[(table, idx)] = (float(rect.x0), top, float(rect.x1), bottom)
    return boxes


def row_crop_boxes(
    cfg, doc_id: str, flagged_rows: list[tuple[str, int, int, dict]], alone: bool = False
) -> dict[tuple[str, int], tuple[float, float, float, float]]:
    """Compute PDF clip rects `(x0, y0, x1, y1)` for flagged rows, opening the PDF once. Returns `{}` on error."""
    if not flagged_rows or cfg is None or cfg.data_root is None:
        return {}
    try:
        doc = _open_checked_pdf(cfg, doc_id)
        if doc is None:
            return {}
        with doc:
            return _boxes_in(doc, flagged_rows, alone)
    except Exception:
        return {}


def crop_urls(cfg, profile: str, doc_id: str, rows: list[tuple[str, int, dict]]) -> dict[tuple[str, int], str]:
    """(table, position) -> the address of a row's picture, for the rows that can be found on their page."""
    boxes = row_crop_boxes(cfg, doc_id, [(table, i, row.get("page"), row) for table, i, row in rows])
    return {(table, i): f"/review/{profile}/{doc_id}/crop/{table}/{i}.png" for table, i in boxes}


def row_crop_png(cfg, root: Path, profile: str, doc_id: str, table: str, index: int, dpi: int = CROP_DPI) -> bytes:
    """Render one row's cropped PNG band in memory; raises UserError when missing or unlocatable.

    `index` is a place in the verified document, or on Review's screen while the document waits there."""
    from diagnoser import trust

    if table not in _tables():
        raise UserError("unknown table")
    rows = vrec = None
    vp = verified_path(root, profile, doc_id)
    if vp.is_file():
        try:
            vrec = json.loads(vp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            vrec = None
        if isinstance(vrec, dict) and trust.is_auto_read_doc(vrec):
            rows = vrec.get(table) or []
    if rows is None:
        try:
            rows = load(root, profile, doc_id)["record"].get(table) or []
        except UserError:  # nothing of it is open on Review
            if not isinstance(vrec, dict):
                raise
            rows = vrec.get(table) or []
    if not (0 <= index < len(rows)):
        raise UserError("row not found")
    row = rows[index]
    page_num = row.get("page")
    if not isinstance(page_num, int) or page_num < 1:
        raise UserError("row has no page number")
    return found_crop_png(cfg, doc_id, (table, index, page_num, row), dpi)


def found_crop_png(cfg, doc_id: str, spec: tuple[str, int, int, dict], dpi: int = CROP_DPI, alone: bool = False) -> bytes:
    """The PNG band of a row, (table, index, page, row), where its page prints it; raises UserError when that can't be found."""
    from diagnoser.pdflib import pymupdf

    table, index, page_num, _row = spec
    doc = _open_checked_pdf(cfg, doc_id)
    if doc is None:
        raise UserError(f"document {doc_id}'s file isn't a PDF where the inventory saw it")
    with doc:
        box = _boxes_in(doc, [spec], alone).get((table, index))
        if box is None:
            raise UserError("that row couldn't be located on the page")
        return doc[page_num - 1].get_pixmap(dpi=dpi, clip=pymupdf.Rect(*box)).tobytes("png")
