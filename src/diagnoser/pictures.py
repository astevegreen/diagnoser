"""Photos and scan images as pages (PLAN §6.4): the one place the package opens an image file.

An image is read like a page of a scanned PDF: one page per picture, or per page of a TIFF fax or scan. Before any
other code sees it, a page is made from its pixels alone:

- the camera's rotation is applied, transparency is put on white, and the pixels are drawn onto a fresh PDF page in
  memory. The original bytes stay in the file, and with them the place, device, time, comment, colour profile and
  thumbnail a photo carries: nothing copies them on;
- only the decoder of the format the file's first bytes name may run, and a picture's size is read from its header and
  refused above `MAX_PIXELS` before anything is decoded. Pillow's and libheif's own limits stay on;
- the page is about a sheet of paper, so the fixed resolutions of `extract` (200 dpi to the transcriber, 300 dpi to
  the local engine) and of the review screen give sensible sizes for a phone photo as for a scan.

HEIC and HEIF need `pillow-heif`. Errors carry fixed words: Pillow's own quote the file's path.
"""

from __future__ import annotations

import contextlib
import io
import warnings
from collections.abc import Iterator
from pathlib import Path

from PIL import Image, ImageOps

from diagnoser.errors import UserError

warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)  # `MAX_PIXELS` refuses these sizes, in plain words

MAX_PIXELS = 89_000_000  # just under Pillow's own warning; a 48-megapixel phone photo passes
MAX_PAGES = 500  # of one TIFF
LONG_SIDE_PT = 1008.0  # a page is at most 14 inches long: 2800 pixels at the 200 dpi the transcriber gets
SCREEN_DPI = 96.0  # a picture that doesn't say its resolution, or says one no scanner has
SMALL_SIDE_PX, SMALL_QUALITY = 2800, 88  # the page appended to a brief

# Pillow's names for the formats `pages.sniff` tells apart by their first bytes.
_FORMATS = {
    "jpg": ("JPEG", "MPO"), "png": ("PNG",), "tif": ("TIFF",), "heic": ("HEIF", "AVIF"),
    "gif": ("GIF",), "bmp": ("BMP",), "webp": ("WEBP",),
}
_SIDEWAYS = (5, 6, 7, 8)  # EXIF orientations that swap width and height
_ORIENTATION, _SUBFILE = 0x0112, 254

UNREADABLE = "the picture can't be opened; open it on this computer and save it again as JPG or PDF"
TOO_LARGE = f"the picture is over {MAX_PIXELS // 1_000_000} megapixels; save a smaller copy of it as JPG"
TOO_MANY = "the picture file holds over {} pages; split it"


class PictureError(UserError):
    """The picture can't be used; the words are fixed and name no file."""

    def __init__(self, message: str, *, too_large: bool = False):
        super().__init__(message)
        self.too_large = too_large


@contextlib.contextmanager
def _opened(path: Path, fmt: str) -> Iterator[Image.Image]:
    names = _FORMATS.get(fmt)
    if names is None:
        raise PictureError(UNREADABLE)
    try:
        if fmt == "heic":
            from pillow_heif import register_heif_opener

            register_heif_opener(thumbnails=False, depth_images=False, aux_images=False)
        with Image.open(path, formats=names) as img:
            yield img
    except PictureError:
        raise
    except (Image.DecompressionBombError, MemoryError):
        raise PictureError(TOO_LARGE, too_large=True) from None
    except Exception:  # a decoder can raise nearly anything on a damaged file, and its words quote the path
        raise PictureError(UNREADABLE) from None


def _check_size(img: Image.Image) -> None:
    w, h = img.size
    if w < 1 or h < 1:
        raise PictureError(UNREADABLE)
    if w * h > MAX_PIXELS:
        raise PictureError(TOO_LARGE, too_large=True)


def _frames(img: Image.Image, fmt: str) -> list[int]:
    """The frames that are pages: every one of a TIFF but its reduced copies, every picture of a HEIC, else the first.

    A phone JPEG's or a GIF's further frames are a depth map, a brightness map or an animation, never a page."""
    if fmt not in ("tif", "heic"):
        _check_size(img)
        return [img.tell()]
    out: list[int] = []
    n = 0
    while True:
        try:
            img.seek(n)
        except EOFError:
            break
        if n >= MAX_PAGES:
            raise PictureError(TOO_MANY.format(MAX_PAGES), too_large=True)
        if not (fmt == "tif" and int(img.tag_v2.get(_SUBFILE, 0) or 0) & 1):
            _check_size(img)
            out.append(n)
        n += 1
    if not out:
        raise PictureError(UNREADABLE)
    return out


def page_count(path: Path, fmt: str) -> int:
    """How many pages the picture has, from its headers alone; no pixel is decoded."""
    with _opened(path, fmt) as img:
        return len(_frames(img, fmt))


def _dpi(img: Image.Image) -> tuple[float, float]:
    """The resolution the file gives, per axis (a fax's differ), or the screen's when it gives none a scanner would."""
    try:
        x, y = (float(v) for v in img.info["dpi"])
        if 90 <= x <= 2400 and 90 <= y <= 2400 and 0.4 <= x / y <= 2.5:
            return x, y
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        pass
    return SCREEN_DPI, SCREEN_DPI


def _turned(img: Image.Image) -> bool:
    """Whether the camera's rotation swaps width and height."""
    try:
        return img.getexif().get(_ORIENTATION) in _SIDEWAYS
    except Exception:  # a damaged EXIF block doesn't make the picture unreadable
        return False


_PNG_TEXT = (b"tEXt", b"zTXt", b"iTXt")


def _png_turned(img: Image.Image) -> bool:
    """`_turned` for a PNG, from its chunks alone. Pillow looks for an EXIF block after the pixels by decoding them all, so
    here the chunks are walked instead, skipping the pixels. Only a text chunk after them, where Pillow also looks for the
    rotation, is left to Pillow."""
    fp = img.fp
    if fp is None:
        return _turned(img)
    at, exif, after_pixels = fp.tell(), None, False
    try:
        fp.seek(8)
        while head := fp.read(8):
            if len(head) < 8:
                break
            size, kind = int.from_bytes(head[:4], "big"), head[4:]
            if kind == b"IEND":
                break
            if kind == b"eXIf" and exif is None:
                exif = fp.read(size)
                fp.seek(4, 1)
                continue
            if kind == b"IDAT":
                after_pixels = True
            elif after_pixels and kind in _PNG_TEXT:
                return _turned(img)
            fp.seek(size + 4, 1)
    except (OSError, ValueError):
        exif = None
    finally:
        fp.seek(at)
    try:
        if exif is not None:
            img.info["exif"] = b"Exif\x00\x00" + exif  # as Pillow keeps it once decoded
        return Image.Image.getexif(img).get(_ORIENTATION) in _SIDEWAYS  # without PNG's own, which decodes
    except Exception:
        return False


def _sideways(img: Image.Image, fmt: str) -> tuple[bool, bool]:
    """(whether the rotation swaps width and height, whether `img.size` is already upright). Pillow turns a TIFF's size
    only for the rotation in its own tag, never for one said only in XMP."""
    turned = _png_turned(img) if fmt == "png" else _turned(img)
    if fmt == "tif":
        return turned, turned and img.tag_v2.get(_ORIENTATION) in _SIDEWAYS
    return turned, False


def _points(w: int, h: int, dpi: tuple[float, float]) -> tuple[float, float]:
    """The page's size in points for an upright picture of this many pixels, at most `LONG_SIDE_PT` long."""
    wide, high = w * 72 / dpi[0], h * 72 / dpi[1]
    scale = min(1.0, LONG_SIDE_PT / max(wide, high))
    return max(wide * scale, 1.0), max(high * scale, 1.0)


def page_sizes(path: Path, fmt: str) -> list[tuple[float, float]]:
    """The size in points of every page, the same as `load_page` gives, from the headers alone: no pixel is decoded."""
    out = []
    with _opened(path, fmt) as img:
        for n in _frames(img, fmt):
            img.seek(n)
            (w, h), (x_dpi, y_dpi) = img.size, _dpi(img)
            turned, upright = _sideways(img, fmt)
            if turned:
                x_dpi, y_dpi = y_dpi, x_dpi
                if not upright:
                    w, h = h, w
            out.append(_points(w, h, (x_dpi, y_dpi)))
    return out


def _plain(img: Image.Image) -> Image.Image:
    """The pixels as RGB on white, 16-bit greys brought down to 8 rather than clipped to white, with nothing attached."""
    if img.mode.startswith("I;16"):
        img = img.convert("I").point(lambda v: v * (1 / 256)).convert("L")
    elif img.mode in ("I", "F"):  # any range of values: the darkest becomes black, the lightest white
        low, high = img.getextrema()
        scale = 255.0 / ((high - low) or 1)
        img = img.convert("F").point(lambda v: v * scale + (-low * scale)).convert("L")
    if img.has_transparency_data:
        rgba = img.convert("RGBA")
        img = Image.new("RGB", rgba.size, (255, 255, 255))
        img.paste(rgba, mask=rgba.getchannel("A"))
    img = img.convert("RGB")
    img.info = {}  # Pillow writes a comment or a colour profile it finds here into the next file
    return img


def load_page(path: Path, fmt: str, page: int) -> tuple[Image.Image, tuple[float, float]]:
    """(the page's pixels, upright; its size in points). `page` counts from 1."""
    with _opened(path, fmt) as img:
        frames = _frames(img, fmt)
        if not 1 <= page <= len(frames):
            raise PictureError(f"the picture has no page {page}")
        img.seek(frames[page - 1])
        x_dpi, y_dpi = _dpi(img)
        turned = _turned(img)
        img.load()
        try:
            upright = ImageOps.exif_transpose(img)
        except Exception:
            upright = img
        if turned:
            x_dpi, y_dpi = y_dpi, x_dpi
        plain = _plain(upright)
    return plain, _points(plain.width, plain.height, (x_dpi, y_dpi))


def page_document(path: Path, fmt: str, page: int, *, small: bool = False):
    """One page of the picture as a PyMuPDF document of one PDF page, in memory. `small` compresses it, for a brief."""
    from diagnoser.pdflib import pymupdf

    pixels, (w, h) = load_page(path, fmt, page)
    doc = pymupdf.open()
    try:
        sheet = doc.new_page(width=w, height=h)
        if small:
            pixels.thumbnail((SMALL_SIDE_PX, SMALL_SIDE_PX))
            data = io.BytesIO()
            pixels.save(data, "JPEG", quality=SMALL_QUALITY)
            sheet.insert_image(sheet.rect, stream=data.getvalue(), keep_proportion=False)
        else:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pixels.width, pixels.height, pixels.tobytes(), False)
            sheet.insert_image(sheet.rect, pixmap=pix, keep_proportion=False)
    except Exception:
        doc.close()
        raise PictureError(UNREADABLE) from None
    return doc
