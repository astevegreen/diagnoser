"""The local OCR benchmark (PLAN §3, §6 M1.0): Tesseract against RapidOCR, on 5–10 real scan pages.

Who does what:
- the owner picks the pages and judges the disagreements, on the page (owner-only, so no CLI form);
- `diagnoser ocr-bench` renders each page at 300 dpi, runs both engines on this machine, and
  prints counts only. RapidOCR runs in this process with network connections refused
  (`no_network`); Tesseract is a separate local program given a local image, which that block
  doesn't reach.

Page images, OCR words and verdicts stay in the app-data folder (`ocr-bench/`), which agents'
file tools are denied; nothing here goes to the repo, the data root or a log.

Scoring. In M1.3 the local engine reads the numbers on a scan as an independent check on
Gemini, so only numbers are scored. A number both engines read the same, in the same place,
counts as right for both. Every other number is a *spot*: the owner looks at a crop of the page
image and says which reading is right, that neither is, or that there's no number there. Each
engine's errors (misread, missed, or a number that isn't there) are the disagreements M1.3
would raise against a correct Gemini reading: the review load the benchmark is meant to show.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterator, Protocol

from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_bytes, atomic_write_text

VERSION = 1
DPI = 300
MIN_PAGES, MAX_PAGES = 5, 10
SCAN_KINDS = ("scan", "scan_with_text_layer")
ENGINES = ("rapidocr", "tesseract")
LABELS = {"rapidocr": "RapidOCR", "tesseract": "Tesseract"}
NEITHER, NOTHING = "neither", "nothing"  # verdicts besides an engine's name
TESSERACT_INSTALL = "winget install --id UB-Mannheim.TesseractOCR -e"

# A number as a lab report prints it: an optional comparison sign, digits, decimal or
# thousands separators, an optional percent sign. "(4.0-5.6)" holds two numbers.
NUMBER = re.compile(r"[<>≤≥]?\d+(?:[.,]\d+)*%?")
SPOT_KEY = r"[0-9a-f]{12}"


def bench_dir(ctx: Context) -> Path:
    return ctx.app_data / "ocr-bench"


# ---- engines -----------------------------------------------------------------------------


Box = tuple[float, float, float, float]  # x0, y0, x1, y1 in page-image pixels


@dataclass(frozen=True)
class Word:
    text: str
    conf: float
    box: Box


class Engine(Protocol):
    name: str

    def version(self) -> str: ...

    def read(self, png: Path) -> list[Word]: ...


class RapidOCREngine:
    name = "rapidocr"

    def __init__(self) -> None:
        self._ocr = None

    @staticmethod
    def installed() -> str | None:
        from importlib.metadata import PackageNotFoundError, version

        try:
            return version("rapidocr")
        except PackageNotFoundError:
            return None

    def version(self) -> str:
        return self.installed() or "?"

    def read(self, png: Path) -> list[Word]:
        if self._ocr is None:
            from rapidocr import RapidOCR

            # The wheel ships its models; max_side_len keeps a 300 dpi A4 page from being shrunk.
            self._ocr = RapidOCR(params={
                "Global.log_level": "error", "Global.return_word_box": True, "Global.max_side_len": 4000,
            })
        return rapid_words(self._ocr(str(png)))


def _quad_box(quad) -> Box:
    xs, ys = [float(p[0]) for p in quad], [float(p[1]) for p in quad]
    return (min(xs), min(ys), max(xs), max(ys))


def rapid_words(res) -> list[Word]:
    """RapidOCR's word boxes, line by line; a line without usable word boxes (they can be
    empty tuples) counts as one word with the line's box."""
    def seq(name: str) -> list:  # numpy arrays have no truth value, so no `or ()`
        value = getattr(res, name, None)
        return [] if value is None else list(value)

    lines = list(zip(seq("boxes"), seq("txts"), seq("scores")))
    per_line = seq("word_results")
    words: list[Word] = []
    for i in range(max(len(lines), len(per_line))):
        found = []
        for item in per_line[i] if i < len(per_line) else ():
            if isinstance(item, (tuple, list)) and len(item) == 3 and str(item[0]).strip() and len(item[2]) >= 2:
                found.append(Word(str(item[0]), float(item[1]), _quad_box(item[2])))
        if not found and i < len(lines) and str(lines[i][1]).strip():
            quad, text, score = lines[i]
            found = [Word(str(text), float(score), _quad_box(quad))]
        words += found
    return words


def tesseract_path() -> Path | None:
    """On PATH, or where the UB Mannheim installer puts it (it doesn't add itself to PATH)."""
    found = shutil.which("tesseract")
    if found:
        return Path(found)
    for env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        base = os.environ.get(env)
        for sub in ("Tesseract-OCR", "Programs/Tesseract-OCR"):
            if base and (Path(base) / sub / "tesseract.exe").is_file():
                return Path(base) / sub / "tesseract.exe"
    return None


def _no_window() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


class TesseractEngine:
    name = "tesseract"

    def __init__(self, exe: Path | None = None) -> None:
        self.exe = exe or tesseract_path()

    def version(self) -> str:
        if self.exe is None:
            return "?"
        try:
            run = subprocess.run([str(self.exe), "--version"], capture_output=True, timeout=30, creationflags=_no_window())
        except (OSError, subprocess.TimeoutExpired):
            return "?"
        # The first line reads "tesseract v5.4.0.20240606  leptonica-1.84.1"; keep the version only.
        first = (run.stdout or run.stderr).decode("utf-8", "replace").split()[:2]
        return first[1].lstrip("v") if len(first) == 2 and first[0] == "tesseract" else "?"

    def read(self, png: Path) -> list[Word]:
        if self.exe is None:
            raise RuntimeError("tesseract is not installed")
        run = subprocess.run(
            [str(self.exe), str(png), "stdout", "-l", "eng", "--dpi", str(DPI), "tsv"],
            capture_output=True, timeout=300, creationflags=_no_window(),
        )
        if run.returncode != 0:
            raise RuntimeError(f"tesseract exited with {run.returncode}")
        return parse_tesseract_tsv(run.stdout.decode("utf-8", "replace"))


def parse_tesseract_tsv(tsv: str) -> list[Word]:
    lines = tsv.splitlines()
    if not lines:
        return []
    head = lines[0].split("\t")
    col = {name: i for i, name in enumerate(head)}
    words = []
    for line in lines[1:]:
        cells = line.split("\t")
        if len(cells) < len(head) or cells[col["level"]] != "5":
            continue
        text = cells[col["text"]].strip()
        if not text:
            continue
        left, top, w, h = (float(cells[col[k]]) for k in ("left", "top", "width", "height"))
        conf = float(cells[col["conf"]])
        words.append(Word(text, max(conf, 0.0) / 100.0, (left, top, left + w, top + h)))
    return words


# Tests replace these with fakes.
ENGINE_FACTORIES: dict[str, Callable[[], Engine]] = {"rapidocr": RapidOCREngine, "tesseract": TesseractEngine}


def engine_status() -> dict[str, str | None]:
    """Each engine's version, or None when it isn't installed; cheap enough for doctor."""
    exe = tesseract_path()
    return {"rapidocr": RapidOCREngine.installed(), "tesseract": "installed" if exe else None}


class NetworkBlocked(RuntimeError):
    pass


@contextlib.contextmanager
def no_network() -> Iterator[None]:
    """The engines run on real pages offline: any socket connection in this process fails."""

    def refuse(*a, **k):
        raise NetworkBlocked("an OCR engine tried to use the network")

    saved = (socket.socket.connect, socket.socket.connect_ex, socket.create_connection, socket.getaddrinfo)
    socket.socket.connect = refuse  # type: ignore[method-assign]
    socket.socket.connect_ex = refuse  # type: ignore[method-assign]
    socket.create_connection = refuse  # type: ignore[assignment]
    socket.getaddrinfo = refuse  # type: ignore[assignment]
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex, socket.create_connection, socket.getaddrinfo = saved  # type: ignore[method-assign]


# ---- numbers, spots and scores ---------------------------------------------------------------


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


def _overlap(a: Box, b: Box) -> float:
    """Intersection over the smaller box, so a short number inside a longer one still matches."""
    ix = min(a[2], b[2]) - max(a[0], b[0])
    iy = min(a[3], b[3]) - max(a[1], b[1])
    if ix <= 0 or iy <= 0:
        return 0.0
    smaller = min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))
    return ix * iy / smaller if smaller > 0 else 0.0


def match(a: list[Number], b: list[Number], threshold: float = 0.3) -> list[tuple[Number | None, Number | None]]:
    """Pair numbers that sit in the same place, best overlap first; the rest stay unpaired."""
    pairs = sorted(
        ((_overlap(x.box, y.box), i, j) for i, x in enumerate(a) for j, y in enumerate(b)),
        key=lambda t: (-t[0], t[1], t[2]),
    )
    used_a: set[int] = set()
    used_b: set[int] = set()
    out: list[tuple[Number | None, Number | None]] = []
    for score, i, j in pairs:
        if score < threshold:
            break
        if i in used_a or j in used_b:
            continue
        used_a.add(i)
        used_b.add(j)
        out.append((a[i], b[j]))
    out += [(x, None) for i, x in enumerate(a) if i not in used_a]
    out += [(None, y) for j, y in enumerate(b) if j not in used_b]
    return sorted(out, key=lambda p: _reading_order((p[0] or p[1]).box))


def _reading_order(box: Box) -> tuple[int, float]:
    return (int(box[1] // 40), box[0])


def _union(*boxes: Box) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


@dataclass
class Spot:
    key: str
    doc_id: str
    page: int
    box: Box
    readings: dict[str, str | None]

    @property
    def choices(self) -> list[str]:
        return [e for e in ENGINES if self.readings.get(e) is not None] + [NEITHER, NOTHING]


@dataclass
class PageResult:
    doc_id: str
    page: int
    image: str  # relative to bench_dir
    width: int
    height: int
    seconds: dict[str, float] = field(default_factory=dict)
    errors: dict[str, str] = field(default_factory=dict)
    words: dict[str, list[Word]] = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "doc_id": self.doc_id, "page": self.page, "image": self.image, "width": self.width, "height": self.height,
            "seconds": self.seconds, "errors": self.errors,
            "words": {e: [[w.text, round(w.conf, 4), *(round(c, 1) for c in w.box)] for w in ws] for e, ws in self.words.items()},
        }

    @classmethod
    def from_json(cls, v: dict) -> "PageResult":
        words = {e: [Word(str(w[0]), float(w[1]), (float(w[2]), float(w[3]), float(w[4]), float(w[5]))) for w in ws]
                 for e, ws in v.get("words", {}).items()}
        return cls(str(v["doc_id"]), int(v["page"]), str(v["image"]), int(v["width"]), int(v["height"]),
                   {k: float(s) for k, s in v.get("seconds", {}).items()}, dict(v.get("errors", {})), words)

    def compare(self) -> tuple[int, list[Spot]]:
        """(numbers both engines agree on, the spots to judge)."""
        a = numbers(self.words.get(ENGINES[0], []))
        b = numbers(self.words.get(ENGINES[1], []))
        agree, spots = 0, []
        for x, y in match(a, b):
            if x is not None and y is not None and x.text == y.text:
                agree += 1
                continue
            box = _union(*(n.box for n in (x, y) if n is not None))
            readings = {ENGINES[0]: x.text if x else None, ENGINES[1]: y.text if y else None}
            spots.append(Spot(_spot_key(self.doc_id, self.page, box, readings), self.doc_id, self.page, box, readings))
        return agree, spots


def _spot_key(doc_id: str, page: int, box: Box, readings: dict[str, str | None]) -> str:
    """Stable across re-runs that read the same thing, so the owner's verdicts carry over."""
    coarse = tuple(int(c // 20) for c in box)
    raw = json.dumps([doc_id, page, coarse, [readings.get(e) for e in ENGINES]])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


@dataclass
class Results:
    run_at: str
    dpi: int
    versions: dict[str, str]
    pages: list[PageResult]

    def to_json(self) -> str:
        return json.dumps({
            "version": VERSION, "run_at": self.run_at, "dpi": self.dpi, "versions": self.versions,
            "pages": [p.to_json() for p in self.pages],
        }, indent=1, ensure_ascii=False) + "\n"

    @classmethod
    def load(cls, path: Path) -> "Results | None":
        try:
            v = json.loads(path.read_text(encoding="utf-8"))
            return cls(str(v["run_at"]), int(v["dpi"]), dict(v["versions"]), [PageResult.from_json(p) for p in v["pages"]])
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            return None

    def spots(self) -> list[Spot]:
        return [s for p in self.pages for s in p.compare()[1]]


@dataclass
class Score:
    engine: str
    seconds_per_page: float | None = None
    found: int = 0
    right: int = 0
    misread: int = 0
    missed: int = 0
    extra: int = 0
    failed_pages: int = 0

    @property
    def errors(self) -> int:
        return self.misread + self.missed + self.extra


@dataclass
class Summary:
    pages: int
    agree: int
    spots: int
    judged: int
    truth: int  # numbers really on the judged pages: agreed ones plus spots that hold one
    scores: dict[str, Score]

    @property
    def done(self) -> bool:
        return self.spots == self.judged

    def leader(self) -> str | None:
        """Fewer errors wins; on a tie, the faster engine. None while spots are unjudged."""
        if not self.done or not self.scores:
            return None
        ranked = sorted(self.scores.values(), key=lambda s: (s.failed_pages, s.errors, s.seconds_per_page or 0.0))
        return ranked[0].engine


def summarize(results: Results, verdicts: dict[str, str]) -> Summary:
    scores = {e: Score(e) for e in ENGINES}
    agree_total = spots_total = judged = truth = 0
    for p in results.pages:
        agree, spots = p.compare()
        agree_total += agree
        spots_total += len(spots)
        truth += agree
        for e in ENGINES:
            sc = scores[e]
            sc.found += len(numbers(p.words.get(e, [])))
            if e in p.errors:
                sc.failed_pages += 1
            sc.right += agree
        for s in spots:
            v = verdicts.get(s.key)
            if v not in s.choices:
                continue
            judged += 1
            if v != NOTHING:
                truth += 1
            for e in ENGINES:
                reading, sc = s.readings.get(e), scores[e]
                if v == e:
                    sc.right += 1
                elif v == NOTHING:
                    sc.extra += reading is not None
                elif reading is None:
                    sc.missed += 1
                else:
                    sc.misread += 1
    for e in ENGINES:
        times = [p.seconds[e] for p in results.pages if e in p.seconds and e not in p.errors]
        scores[e].seconds_per_page = sum(times) / len(times) if times else None
    return Summary(len(results.pages), agree_total, spots_total, judged, truth, scores)


# ---- the owner's choices (written by the page) ---------------------------------------------


def _read_json(path: Path) -> dict:
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return v if isinstance(v, dict) else {}


def load_selection(ctx: Context) -> list[tuple[str, int]]:
    pages = _read_json(bench_dir(ctx) / "selection.json").get("pages", [])
    out = []
    for p in pages if isinstance(pages, list) else []:
        try:
            out.append((str(p["doc_id"]), int(p["page"])))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def save_selection(ctx: Context, pages: list[tuple[str, int]]) -> None:
    data = {"version": VERSION, "pages": [{"doc_id": d, "page": n} for d, n in pages]}
    atomic_write_text(bench_dir(ctx) / "selection.json", json.dumps(data, indent=1) + "\n")


def load_verdicts(ctx: Context) -> dict[str, str]:
    v = _read_json(bench_dir(ctx) / "verdicts.json").get("verdicts", {})
    return {str(k): str(x) for k, x in v.items()} if isinstance(v, dict) else {}


def save_verdicts(ctx: Context, results: Results, choices: dict[str, str | None]) -> int:
    """Merge the page's verdicts; only known spots and allowed answers count. Returns the change count."""
    allowed = {s.key: s.choices for s in results.spots()}
    current = load_verdicts(ctx)
    changed = 0
    for key, v in choices.items():
        if key not in allowed or (v is not None and v not in allowed[key]):
            continue
        if current.get(key) != v:
            changed += 1
            if v is None:
                current.pop(key, None)
            else:
                current[key] = v
    if changed:
        atomic_write_text(bench_dir(ctx) / "verdicts.json", json.dumps({"version": VERSION, "verdicts": current}, indent=1) + "\n")
    return changed


def load_results(ctx: Context) -> Results | None:
    return Results.load(bench_dir(ctx) / "results.json")


def candidates(inv) -> list[tuple]:
    """(entry, page number, page kind) for every scan page the benchmark could use."""
    out = []
    for e in inv.entries.values():
        if e.missing or e.problem:
            continue
        for i, kind in enumerate(e.page_kinds, start=1):
            if kind in SCAN_KINDS:
                out.append((e, i, kind))
    return sorted(out, key=lambda t: (t[0].root, t[0].path, t[1]))


# ---- the run ---------------------------------------------------------------------------


@dataclass
class RunReport:
    results: Results
    skipped: dict[str, int] = field(default_factory=dict)  # reason -> pages

    def lines(self, verdicts: dict[str, str]) -> list[str]:
        s = summarize(self.results, verdicts)
        skipped = "".join(f", {n} skipped ({why})" for why, n in sorted(self.skipped.items()))
        out = [f"OCR benchmark: {s.pages} page(s) read at {self.results.dpi} dpi{skipped}."]
        for e in ENGINES:
            sc = s.scores[e]
            speed = f"{sc.seconds_per_page:.1f} s/page" if sc.seconds_per_page is not None else "no page read"
            failed = f", failed on {sc.failed_pages} page(s)" if sc.failed_pages else ""
            out.append(f"  {LABELS[e]} {self.results.versions.get(e, '?')}: {speed}, {sc.found} number(s) found{failed}.")
        out.append(f"  {s.agree} number(s) read the same by both; {s.spots} spot(s) to judge, {s.judged} already judged.")
        if s.pages < MIN_PAGES:
            out.append(f"  Fewer than {MIN_PAGES} pages: choose more on the page for a fairer result.")
        out.append("Judge the spots on the page's OCR benchmark screen (`uv run diagnoser serve`).")
        return out


def _render_page(path: Path, page: int, png: Path) -> tuple[int, int]:
    import pymupdf

    with pymupdf.open(path) as doc:
        if doc.needs_pass or not 1 <= page <= doc.page_count:
            raise UserError("page not available")
        pix = doc[page - 1].get_pixmap(dpi=DPI, colorspace=pymupdf.csGRAY)
        pix.set_dpi(DPI, DPI)
        atomic_write_bytes(png, pix.tobytes("png"))
        return pix.width, pix.height


def run(ctx: Context, cfg: MachineConfig, *, clock: Callable[[], float] = time.perf_counter) -> RunReport:
    from diagnoser import inventory

    selection = load_selection(ctx)
    if not selection:
        raise UserError(
            f"no pages chosen yet. Choose {MIN_PAGES}–{MAX_PAGES} scan pages on the page's OCR benchmark screen "
            "(`uv run diagnoser serve`), then run this again."
        )
    status = engine_status()
    if ENGINE_FACTORIES["tesseract"] is TesseractEngine and status["tesseract"] is None:
        raise UserError(f"Tesseract isn't installed. In your own terminal, run `{TESSERACT_INSTALL}`, then run this again.")
    if ENGINE_FACTORIES["rapidocr"] is RapidOCREngine and status["rapidocr"] is None:
        raise UserError("RapidOCR isn't installed. Run `uv sync`, then run this again.")
    if not cfg.data_root or not cfg.data_root.is_dir():
        raise UserError(inventory.MISSING_ROOT.replace("inventory refused", "ocr-bench refused"))
    inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")

    engines = {e: ENGINE_FACTORIES[e]() for e in ENGINES}
    pages_dir = bench_dir(ctx) / "pages"
    rep = RunReport(Results(datetime.now(timezone.utc).replace(microsecond=0).isoformat(), DPI,
                            {e: eng.version() for e, eng in engines.items()}, []))

    def skip(why: str) -> None:
        rep.skipped[why] = rep.skipped.get(why, 0) + 1

    for doc_id, page in selection[:MAX_PAGES]:
        e = inv.entries.get(doc_id)
        if e is None or e.missing:
            skip("not in the inventory")
            continue
        path = inventory.locate(cfg, e)
        if path is None:
            skip("not on this machine")
            continue
        name = f"{doc_id}-p{page}.png"
        png = pages_dir / name
        try:
            width, height = _render_page(path, page, png)
        except Exception:  # an unreadable page is a skipped page, never a crash
            skip("unreadable")
            continue
        result = PageResult(doc_id, page, f"pages/{name}", width, height)
        for key, eng in engines.items():
            t0 = clock()
            try:
                with no_network():
                    result.words[key] = eng.read(png)
            except Exception as exc:  # recorded for the page, which is the owner's view
                result.errors[key] = f"{type(exc).__name__}: {exc}"[:300]
                result.words[key] = []
            result.seconds[key] = round(clock() - t0, 3)
        rep.results.pages.append(result)

    if not rep.results.pages:
        raise UserError("none of the chosen pages could be read on this machine; choose others on the page.")
    keep = {p.image.split("/")[-1] for p in rep.results.pages}
    for old in pages_dir.glob("*.png"):
        if old.name not in keep:
            old.unlink(missing_ok=True)
    atomic_write_text(bench_dir(ctx) / "results.json", rep.results.to_json())
    return rep


# ---- page images ----------------------------------------------------------------------


def crop_png(ctx: Context, page: PageResult, box: Box, pad_x: int = 160, pad_y: int = 24) -> bytes | None:
    """The spot with some of its line around it, as PNG, from the image the engines read."""
    import pymupdf

    src_path = bench_dir(ctx) / page.image
    if not src_path.is_file():
        return None
    try:
        src = pymupdf.Pixmap(str(src_path))
    except Exception:  # a damaged image: no crop, never a crash
        return None
    ir = pymupdf.IRect(
        max(0, int(box[0]) - pad_x), max(0, int(box[1]) - pad_y),
        min(src.width, int(box[2]) + pad_x), min(src.height, int(box[3]) + pad_y),
    )
    if ir.is_empty:
        return None
    out = pymupdf.Pixmap(src.colorspace, ir, src.alpha)
    out.copy(src, ir)
    return out.tobytes("png")


def page_png(ctx: Context, page: PageResult) -> bytes | None:
    try:
        return (bench_dir(ctx) / page.image).read_bytes()
    except OSError:
        return None
