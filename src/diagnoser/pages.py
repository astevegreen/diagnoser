"""What a raw file is, and what kind each of its pages is (PLAN §6 M1.0, §3).

File kinds come from the first bytes, not the extension: `pdf`, `image` or
`other`. A machine-readable record (PLAN §6.4) is the one exception: a file
whose bytes are no PDF or image, hold no NUL byte (unless a UTF-16 BOM starts
them) and whose extension is `.csv` or `.tsv` is `tabular`, and `.md`,
`.markdown`, `.txt`, `.html` or `.htm` is `text`, and so is a `.docx` that is a
zip archive or a locked Word file. It has lines instead of pages; a Word file's
and a web page's are the ones their converter makes (doclines.py).

An image's pages are counted from its headers (pictures.py): each is a `scan`.

PDF pages are classified with PyMuPDF's draw log, which lists text,
images and paths in drawing order:

- `digital`: visible text, which goes to the text-layer path (M1.2);
- `scan`: the page is an image (or only drawings) with no usable text;
- `scan_with_text_layer`: an image with an invisible text layer, such as a
  scanner's OCR. It goes to the scan path (M1.3) like any scan, because that
  layer is someone else's OCR and isn't trusted;
- `blank`: nothing on the page.

Text drawn under an image that covers it counts as invisible, like render
mode 3. A page whose image covers most of it but that also has plenty of
visible text on top is `digital`: lab reports often print on a full-page
letterhead image.

Errors from PyMuPDF quote the file's full path, so callers never print them:
`classify_file` returns a problem label instead.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from diagnoser.errors import UserError
from diagnoser.textfile import Binary, count_file_lines, has_utf16_bom

# c2 added `tabular` and `text`; c3 adds Word files and web pages, and opens pictures with pictures.py, HEIC ones too.
# A PDF, table or text file already classified stays as it is; `inventory.scan` re-reads `REREAD_KINDS` only.
CLASSIFIER_VERSION = "c3"

PDF, IMAGE, OTHER = "pdf", "image", "other"
TABULAR, TEXT = "tabular", "text"
LINE_KINDS = (TABULAR, TEXT)  # documents that have lines, not pages
PAGE_FILE_KINDS = (PDF, IMAGE)
DOCUMENT_KINDS = (*PAGE_FILE_KINDS, *LINE_KINDS)
REREAD_KINDS = (OTHER, IMAGE)
LINE_FORMATS = {"csv": TABULAR, "tsv": TABULAR, "md": TEXT, "markdown": TEXT, "txt": TEXT, "html": TEXT, "htm": TEXT}
DOCX = "docx"
_DOCX_MAGIC = (b"PK\x03\x04", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")  # a zip archive; the container of a locked file
WEB_ASSET_FORMATS = frozenset({"js", "mjs", "css", "map", "woff", "woff2", "ttf", "otf", "eot", "ico", "svg"})


def is_web_asset(kind: str | None, fmt: str | None) -> bool:
    return kind not in DOCUMENT_KINDS and (fmt or "") in WEB_ASSET_FORMATS

DIGITAL, SCAN, SCAN_TEXT, BLANK = "digital", "scan", "scan_with_text_layer", "blank"
PAGE_KINDS = (DIGITAL, SCAN, SCAN_TEXT, BLANK)

# Problems, as labels safe to print.
ENCRYPTED, UNREADABLE = "encrypted", "unreadable"
TOO_LARGE = "too large"  # a picture over the pixel or page cap (pictures.py): the file is fine

# Thresholds (fractions of the page area, character counts).
IMAGE_PAGE = 0.5  # an image covering this much of the page makes it image-first
IMAGE_SOME = 0.1  # below this an image is a logo or a stamp
COVERED = 0.9  # text under a later image that covers this much of it is hidden
TEMPLATE_TEXT = 60  # visible characters on an image-first page that make it digital
HIDDEN_LAYER = 10  # invisible characters that make a scan a scan with a text layer
DRAWING_OPS = 50  # path operations that make a text-less, image-less page a scan
_GRID = 32

_TEXT_VISIBLE = ("fill-text", "stroke-text")
_TEXT_HIDDEN = ("ignore-text", "clip-text", "clip-stroke-text")
_IMAGES = ("fill-image", "fill-imgmask")
_PATHS = ("fill-path", "stroke-path")

_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"II*\x00", "tif"),
    (b"MM\x00*", "tif"),
    (b"GIF87a", "gif"),
    (b"GIF89a", "gif"),
    (b"BM", "bmp"),
)
_HEIF_BRANDS = (b"heic", b"heix", b"hevc", b"heim", b"heis", b"mif1", b"msf1", b"avif")


def sniff(path: Path) -> tuple[str, str]:
    """(kind, format): kind is pdf, image, tabular, text or other; format is a short lowercase label."""
    with open(path, "rb") as fh:
        head = fh.read(1024)
    if b"%PDF-" in head:
        return "pdf", "pdf"
    for magic, fmt in _IMAGE_MAGIC:
        if head.startswith(magic) and (fmt != "bmp" or head[6:10] == b"\0\0\0\0"):  # a text may start with "BMI"
            return "image", fmt
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image", "webp"
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return "image", "heic"
    ext = path.suffix.lower().lstrip(".")
    fmt = ext if ext.isalnum() and len(ext) <= 8 else "none"
    if fmt in LINE_FORMATS and (has_utf16_bom(head) or b"\x00" not in head):
        return LINE_FORMATS[fmt], fmt
    if fmt == DOCX and head.startswith(_DOCX_MAGIC):
        return TEXT, DOCX
    return OTHER, fmt


@dataclass
class FileInfo:
    kind: str
    format: str
    pages: int | None = None
    page_kinds: list[str] = field(default_factory=list)
    problem: str | None = None
    lines: int | None = None  # a tabular or text document's line count

    @property
    def source_kind(self) -> str | None:
        return source_kind(self.kind, self.page_kinds)


def source_kind(kind: str, page_kinds: list[str]) -> str | None:
    """The document's route: digital, scan, scan_with_text_layer, mixed, tabular, text, or None."""
    if kind in LINE_KINDS:
        return kind
    if kind not in PAGE_FILE_KINDS:
        return None
    kinds = {k for k in page_kinds if k != BLANK}
    if not kinds:
        return BLANK if page_kinds else None
    if len(kinds) == 1:
        return kinds.pop()
    return "mixed"


def _area(r) -> float:
    return max(0.0, r[2] - r[0]) * max(0.0, r[3] - r[1])


def _overlap(a, b) -> float:
    return _area((max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])))


def _coverage(page_rect, rects) -> float:
    """The fraction of the page covered by the union of `rects`, on a coarse grid."""
    if not rects:
        return 0.0
    x0, y0, x1, y1 = page_rect
    w, h = (x1 - x0) / _GRID, (y1 - y0) / _GRID
    if w <= 0 or h <= 0:
        return 0.0
    hit = 0
    for i in range(_GRID):
        cx = x0 + (i + 0.5) * w
        for j in range(_GRID):
            cy = y0 + (j + 0.5) * h
            if any(r[0] <= cx <= r[2] and r[1] <= cy <= r[3] for r in rects):
                hit += 1
    return hit / (_GRID * _GRID)


def classify_page(page) -> str:
    rect = tuple(page.rect)
    log = [(t, tuple(r)) for t, r in page.get_bboxlog()]
    images = [(i, r) for i, (t, r) in enumerate(log) if t in _IMAGES]
    paths = sum(1 for t, _ in log if t in _PATHS)

    def covered(seq: int, bbox) -> bool:
        a = _area(bbox)
        return a > 0 and any(j > seq and _overlap(bbox, r) >= COVERED * a for j, r in images)

    visible = hidden = 0
    for span in page.get_texttrace():
        n = sum(1 for c in span["chars"] if chr(c[0]).strip())
        if not n:
            continue
        kind = log[span["seqno"]][0] if 0 <= span["seqno"] < len(log) else ""
        if span["type"] == 3 or kind in _TEXT_HIDDEN or covered(span["seqno"], tuple(span["bbox"])):
            hidden += n
        else:
            visible += n

    image_cov = _coverage(rect, [r for _, r in images])
    if image_cov >= IMAGE_PAGE:
        if visible >= TEMPLATE_TEXT and visible > hidden:
            return DIGITAL
        return SCAN_TEXT if hidden >= HIDDEN_LAYER else SCAN
    if visible:
        return DIGITAL
    if hidden >= HIDDEN_LAYER:
        return SCAN_TEXT
    if image_cov >= IMAGE_SOME or paths >= DRAWING_OPS:
        return SCAN
    return BLANK


def classify_file(path: Path, kind: str, fmt: str) -> FileInfo:
    """Count and classify the pages of a PDF or image, or a text file's lines. Never raises for a bad file."""
    info = FileInfo(kind, fmt)
    if kind == IMAGE:
        from diagnoser import pictures

        try:
            info.pages = pictures.page_count(path, fmt)
            info.page_kinds = [SCAN] * info.pages
        except (pictures.PictureError, OSError) as exc:
            info.problem = TOO_LARGE if getattr(exc, "too_large", False) else UNREADABLE
        return info
    if kind in LINE_KINDS:
        from diagnoser import doclines, textdoc

        try:
            info.lines = len(textdoc.read_document(path, fmt).lines) if fmt in doclines.VERSIONS else count_file_lines(path)
        except Binary:  # a NUL past the first block: not text after all
            info.kind = OTHER
        except UserError as exc:  # too long or empty is no fault of the file: `extract` says so when it comes to it
            info.problem = getattr(exc, "problem", None)
        except (OSError, UnicodeDecodeError):  # no allowed encoding fits: never guessed with replacements
            info.problem = UNREADABLE
        return info
    if kind not in PAGE_FILE_KINDS:
        return info
    from diagnoser.pdflib import pymupdf

    try:
        doc = pymupdf.open(path)
    except Exception:  # PyMuPDF's errors quote the path; only a label leaves here
        info.problem = UNREADABLE
        return info
    try:
        if doc.needs_pass:
            info.problem = ENCRYPTED
            return info
        if doc.page_count == 0:  # PyMuPDF repairs some broken files into empty ones
            info.problem = UNREADABLE
            return info
        info.pages = doc.page_count
        info.page_kinds = [classify_page(page) for page in doc]
    except Exception:
        info.problem = UNREADABLE
        info.pages, info.page_kinds = None, []
    finally:
        doc.close()
    return info
