"""The tester's only way to the app: a screen, a mouse, a keyboard and their own folders, as an MCP server on stdio.

    python -m playtest.desk <world folder> <visit> <out folder> [--closed]

It starts the practice copy on the visit's day, opens it in a headless Edge, and answers each action with a picture.
Beside each action it logs what the tester never sees (page, a hash of its text, blocked requests, page errors) to
`<out>/actions.jsonl`, with the pictures in `<out>/shots/`. `--closed` is for the debrief: every tool says it is over.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import queue
import random
import re
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from playtest.marks import marks_on
from playtest.people import sitter
from playtest.records import PAPERS
from playtest.world import SHOWN, World

START_SECONDS = 60
RESTART_AFTER = 4  # actions on a paper being checked, before a computer that restarts does so
CLOSE_SECONDS = 5
SAVE_SECONDS = 15
REPO = Path(__file__).resolve().parents[1]

# Edge shows a finished download in a window of its own ("Downloads", edge://downloads-hub), which headless Edge can't close.
EDGE_ARGS = ["--disable-features=msDownloadsHub"]
_OWN_WINDOWS = ("edge:", "chrome:", "devtools:")  # the browser's own, not the program's: a tester never gets one
_NEW_WINDOW = "A new window opened in front of the one you were in."

_POINT = {"x": {"type": "integer"}, "y": {"type": "integer"}}
_NOTE = {"note": {"type": "string", "description": "What you are thinking, in your own words."}}


def _tool(name: str, about: str, props: dict | None = None, required: tuple[str, ...] = (), note: bool = True) -> dict:
    schema = {"type": "object", "properties": {**(props or {}), **(_NOTE if note else {})}, "required": list(required)}
    return {"name": name, "description": about, "inputSchema": schema}


TOOLS = [
    _tool("look", "See the screen."),
    _tool("click", "Click a point on the screen.", _POINT, ("x", "y")),
    _tool("hover", "Move the mouse over a point without clicking.", _POINT, ("x", "y")),
    _tool("scroll", "Turn the mouse wheel over a point. A positive amount goes down; 600 is most of a screen.",
          _POINT | {"amount": {"type": "integer"}}, ("x", "y", "amount")),
    _tool("type_text", "Type text into the box you clicked last.", {"text": {"type": "string"}}, ("text",)),
    _tool("press", 'Press a key or keys together, such as "Enter", "Tab", "Backspace" or "Control+A".', {"key": {"type": "string"}}, ("key",)),
    _tool("pick", "Choose a line from the drop-down list you just clicked, by its words.", {"line": {"type": "string"}}, ("line",)),
    _tool("my_files", 'See what is in one of your folders: "Documents", "Downloads" or "USB drive", or a folder inside, such as "Documents/Medical".',
          {"folder": {"type": "string"}}, ("folder",)),
    _tool("open_file", 'Look at one of your own files, such as "Documents/Medical/Letter.pdf".', {"file": {"type": "string"}}, ("file",)),
    _tool("close_window", "Close the window in front."),
    _tool("open_program", "Open the program from its icon on your desktop."),
    _tool("ask_for_help", "Turn to the person you would ask in real life.", {"question": {"type": "string"}}, ("question",)),
    _tool("note", "Think aloud without doing anything.", {"text": {"type": "string"}}, ("text",), note=False),
    _tool("done_for_today", "Stop for now; you would come back another day.",
          {"why": {"type": "string"}, "what_i_remember": {"type": "string", "description": "What you would really still remember weeks from now, about the program and what it showed you."}},
          ("why", "what_i_remember"), note=False),
    _tool("give_up", "Stop for good: you would not open this program again.", {"why": {"type": "string"}}, ("why",), note=False),
]
TOOL_NAMES = [t["name"] for t in TOOLS]

# The list behind a focused drop-down: a headless browser draws it outside the page, so its lines are told in words.
_LIST_JS = """() => { const e = document.activeElement;
  return e && e.tagName === 'SELECT' && !e.disabled ? [...e.options].filter(o => !o.disabled && !o.hidden).map(o => o.label.trim()) : null }"""
_STATE_JS = """() => ({ text: document.body ? document.body.innerText : '', title: document.title,
  values: [...document.querySelectorAll('input,select,textarea')].map(e => e.type === 'checkbox' || e.type === 'radio' ? e.checked
    : e.type === 'password' ? e.value.length : e.value).join('|'),
  focus: [...document.querySelectorAll('*')].indexOf(document.activeElement), 
  scroll: [...document.querySelectorAll('*')].map(e => Math.round(e.scrollTop + e.scrollLeft)).filter(Boolean).join() })"""

# Keys a real browser window answers itself, which a page driven from outside never gets.
_BACK, _CLOSE, _RELOAD = {"alt+arrowleft", "browserback"}, {"control+w", "alt+f4"}, {"f5", "control+r"}
_SHORTCUT_JS = """k => { const e = [...document.querySelectorAll('[accesskey]')].find(e => e.accessKey.toLowerCase() === k && e.offsetParent);
  if (e) e.matches('input:not([type=submit]):not([type=button]),select,textarea') ? e.focus() : e.click() }"""
_PRINT_JS = "window.print = () => alert('The print window opened')"  # `_print_window` shows it
_ARROW = ((0, 0), (0, 17), (4, 13), (7, 20), (10, 19), (7, 12), (12, 12))  # the mouse pointer, which a headless browser never draws


def text(words: str) -> dict:
    return {"type": "text", "text": words}


class Desk:
    """The open program and the tester's browser, for one visit."""

    def __init__(self, world: World, visit: int, out: Path):
        self.world, self.visit, self.out = world, visit, out
        self.seat = world.person.visits[visit].seat or world.person.seat
        self.hand = random.Random(f"{world.person.key} {visit}")  # the same slips every time
        self.step, self.over = 0, False
        self.proc: subprocess.Popen | None = None
        self.opened: queue.Queue = queue.Queue()
        self.pages: list = []
        self.events: list[str] = []  # what a person would notice and the picture doesn't show
        self.hidden: dict[str, list[str]] = {"blocked": [], "errors": [], "desk_errors": [], "slipped": []}
        self.trouble = set(world.person.visits[visit].trouble)
        self.printing = False  # the print window has just opened
        self.pointer: tuple[int, int] | None = None  # where the mouse is, in the pixels of the picture
        self.sat_down = time.monotonic()
        self.kept = ""  # the state of the preview kept last
        self.checking = 0  # actions so far on a paper being checked
        self.saving = 0  # downloads under way
        self.browser = self.context = self.play = None
        (out / "shots").mkdir(parents=True, exist_ok=True)

    # ---- the log -----------------------------------------------------------------
    def log(self, **entry) -> None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with open(self.out / "actions.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": stamp, "step": self.step, **entry}, ensure_ascii=False) + "\n")

    # ---- the program ---------------------------------------------------------------
    def start_program(self) -> None:
        """Open the program. When it is already running, the second start asks it for a new window, as the real one does."""
        running = self.proc is not None and self.proc.poll() is None
        now = self.world.start(self.visit) + timedelta(seconds=time.monotonic() - self.sat_down)  # a second start goes on from the first
        proc = subprocess.Popen(
            [sys.executable, "-m", "playtest.practice", str(self.world.base), now.isoformat()],
            cwd=REPO, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=open(self.out / "practice-errors.txt", "ab"),
            text=True, encoding="utf-8",
        )
        threading.Thread(target=self._read_windows, args=(proc,), daemon=True).start()
        if not running:
            self.proc = proc
        self._open_waiting(START_SECONDS)
        if not self.pages:
            raise RuntimeError("the practice copy did not start; see practice-errors.txt")

    def _read_windows(self, proc) -> None:
        for line in proc.stdout:
            try:
                self.opened.put(json.loads(line))
            except ValueError:
                pass

    def _open_waiting(self, seconds: float = 0) -> None:
        """Open each window the program asked for."""
        while True:
            try:
                window = self.opened.get(timeout=seconds) if seconds else self.opened.get_nowait()
            except queue.Empty:
                return
            seconds = 0
            self.context.new_page().goto(window["open"], wait_until="load")

    def open_browser(self) -> None:
        from playwright.sync_api import sync_playwright

        self.play = sync_playwright().start()
        self.browser = self.play.chromium.launch(channel="msedge", headless=True, args=EDGE_ARGS)
        seat = self.seat  # a zoomed page has fewer, larger pixels of its own in a picture of the same size
        self.context = self.browser.new_context(
            viewport={"width": round(seat.width / seat.zoom), "height": round(seat.height / seat.zoom)},
            device_scale_factor=seat.zoom, accept_downloads=True,
            storage_state=str(self.world.browser_state) if self.world.browser_state.is_file() else None)
        self.context.add_init_script(_PRINT_JS)
        self.context.route("**/*", self._route)
        self.context.on("page", self._new_page)
        self.start_program()

    def _route(self, route) -> None:
        url = route.request.url
        if urlsplit(url).hostname == "127.0.0.1" or url.startswith(("data:", "blob:")):
            route.continue_()
        else:
            self.hidden["blocked"].append(urlsplit(url).hostname or "")
            if route.request.is_navigation_request():
                self.events.append("The website didn't open: this computer isn't on the internet right now.")
            route.abort()

    def _new_page(self, page) -> None:
        if self.pages:
            self.events.append(_NEW_WINDOW)
        self.pages.append(page)
        page.on("close", lambda p: self.pages.remove(p) if p in self.pages else None)
        page.on("pageerror", lambda e: self.hidden["errors"].append(str(e)[:300]))
        page.on("dialog", self._dialog)
        page.on("download", self._download)

    def _put_away(self, page) -> None:
        """Take a window off the screen, whether or not the browser has finished with it."""
        if page in self.pages:
            self.pages.remove(page)

    def _shut(self, page) -> None:
        """Close a window as its X does. A plain `close()` waits for ever on a window the browser won't end, so this waits
        `CLOSE_SECONDS` and then goes on without it."""
        try:
            with page.expect_event("close", timeout=CLOSE_SECONDS * 1000):
                page.close(run_before_unload=True)
        except Exception as exc:
            self.hidden["desk_errors"].append(f"a window didn't close: {type(exc).__name__}: {str(exc)[:200]}")
        self._put_away(page)

    def _drop_own_windows(self) -> None:
        for page in [p for p in self.pages if p.url.startswith(_OWN_WINDOWS)]:
            self._put_away(page)
            if _NEW_WINDOW in self.events:
                self.events.remove(_NEW_WINDOW)

    def _dialog(self, dialog) -> None:
        if dialog.message == "The print window opened":
            self.printing = True
        else:
            self.events.append(f'A pop-up said: "{dialog.message}". You pressed OK.')
        dialog.accept()

    def _download(self, download) -> None:
        name = Path(download.suggested_filename).name
        self.saving += 1
        folder, first, n = self.world.home / "Downloads", Path(name), 0
        while (folder / name).exists():  # a second copy gets a number, as a browser gives it
            n += 1
            name = f"{first.stem} ({n}){first.suffix}"
        try:
            download.save_as(folder / name)
        except Exception as exc:
            self.hidden["desk_errors"].append(f"download: {type(exc).__name__}: {str(exc)[:200]}")
            self.events.append(f'The download of "{name}" didn\'t finish.')
            return
        finally:
            self.saving -= 1
        self.events.append(f'A file was saved in your Downloads folder: "{name}".')

    def _wait_for_downloads(self) -> None:
        """Let a download that has begun finish, so its message comes with the press that asked for it."""
        end = time.monotonic() + SAVE_SECONDS
        while self.saving and self.pages and time.monotonic() < end:
            self.pages[0].wait_for_timeout(200)

    def _keep_browser(self) -> None:
        """The browser's cookies and saved settings stay with the practice machine, so text size, appearance and a hidden
        tour card are still there at the next visit; the person picked is a session cookie and isn't kept. A cookie with no end date is dropped, as a browser drops it."""
        if self.context is not None:
            state = self.context.storage_state()
            state["cookies"] = [c for c in state["cookies"] if c.get("expires", -1) != -1]  # a real browser drops the rest when it closes
            self.world.browser_state.write_text(json.dumps(state), encoding="utf-8")

    def close(self) -> None:
        for end in (self._keep_browser, lambda: self.browser and self.browser.close(), lambda: self.play and self.play.stop()):
            try:
                end()
            except Exception:
                pass
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.browser = self.play = None

    # ---- what the tester sees --------------------------------------------------------
    def show(self, tool: str, args: dict, before: tuple[int, str] | None = None) -> list[dict]:
        self._open_waiting()
        self._drop_own_windows()
        self._restart()
        self.step += 1
        if self.step == self.seat.patience:
            self.events.append("You have been at this for a while. You are tired of it, and you would like to stop soon.")
        words = [text(w) for w in self.events]
        self.events = []
        if not self.pages:
            self.log(tool=tool, args=args, page=None)
            return [*words, text("No window is open. You see your desktop, with the Diagnoser icon on it.")]
        page, shot = self.pages[-1], f"shots/{self.step:04d}.jpg"
        image = page.screenshot(type="jpeg", quality=75, path=self.out / shot)
        state = self._state(page)
        at = urlsplit(page.url)
        paper = self._print_window(page, at.path) if self.printing else []
        self._keep_preview(page, at.path, state["hash"])
        self._keep_marks(page, at.path)
        self.log(tool=tool, args=args, shot=shot, page=at.path, windows=len(self.pages), title=state["title"], hash=state["hash"],
                 changed=before is None or bool(paper) or at.path.endswith(".pdf") or  # a PDF has no text to compare
                  before != (len(self.pages), state["hash"]), **{k: v for k, v in self.hidden.items() if v})
        (self.out / "pages.jsonl").open("a", encoding="utf-8").write(json.dumps({"step": self.step, "text": state["text"]}, ensure_ascii=False) + "\n")
        self.hidden = {"blocked": [], "errors": [], "desk_errors": [], "slipped": []}
        seen = self._as_seen(self._with_pointer(image))
        return [*words, *paper, {"type": "image", "data": base64.b64encode(seen).decode(), "mimeType": "image/jpeg"}]

    def _print_window(self, page, path: str) -> list[dict]:
        """The print window as a browser shows it: the sheets that will come out of the printer."""
        import pymupdf

        try:
            pdf = self.context.request.get(page.url).body() if path.endswith(".pdf") else page.pdf(prefer_css_page_size=True)
            with pymupdf.open(stream=pdf, filetype="pdf") as doc:
                count, sheets = len(doc), [doc[i].get_pixmap(dpi=80).tobytes("jpeg") for i in range(min(2, len(doc)))]
        except Exception as exc:
            self.hidden["desk_errors"].append(f"the print window has no picture: {type(exc).__name__}: {str(exc)[:200]}")
            return [text("The print window opened. You pressed Print, and your printer printed this page.")]
        first = f", the first {len(sheets)} of them here" if count > len(sheets) else ""
        return [text(f"The print window opened in front of the page and showed what will be printed: {count} sheet{'s' * (count != 1)}{first}. "
                     "You pressed Print, and your printer printed it. After that you see the screen again."),
                *({"type": "image", "data": base64.b64encode(self._as_seen(s)).decode(), "mimeType": "image/jpeg"} for s in sheets)]

    def _with_pointer(self, image: bytes) -> bytes:
        """The picture with the mouse pointer on it, so that a click that slipped can be seen to have slipped."""
        if self.pointer is None:
            return image
        from PIL import Image, ImageDraw

        out = io.BytesIO()
        with Image.open(io.BytesIO(image)) as picture:
            x, y = self.pointer
            ImageDraw.Draw(picture).polygon([(x + dx, y + dy) for dx, dy in _ARROW], fill="white", outline="black")
            picture.save(out, "JPEG", quality=80)
        return out.getvalue()

    def _keep_marks(self, page, path: str) -> None:
        """What the app points at on a paper being checked, for the report."""
        paper = re.fullmatch(r"/review/[^/]+/([0-9a-f]{16})", path)
        if not paper:
            return
        try:
            entry = {"step": self.step, "doc": paper.group(1), "marks": marks_on(page.content())}
        except Exception as exc:
            self.hidden["desk_errors"].append(f"the page's marks weren't kept: {type(exc).__name__}: {str(exc)[:200]}")
            return
        with open(self.out / "marks.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def _keep_preview(self, page, path: str, state: str) -> None:
        """A brief looked at or printed before it is saved is kept as its printed pages, for the doctor who reads it."""
        printed, self.printing = self.printing, False
        if not re.fullmatch(r"/briefs/[^/]+/preview", path) or not (printed or state != self.kept):
            return
        try:
            page.pdf(path=self.out / ("printed.pdf" if printed else "previewed.pdf"), prefer_css_page_size=True)
            self.kept = state
        except Exception as exc:
            self.hidden["desk_errors"].append(f"the preview wasn't kept: {type(exc).__name__}: {str(exc)[:200]}")

    def _restart(self) -> None:
        """The computer restarts on its own, once, a few actions into checking a paper."""
        if "restart" not in self.trouble or not self.pages:
            return
        self.checking += re.match(r"/review/.+/.+", urlsplit(self.pages[-1].url).path) is not None
        if self.checking < RESTART_AFTER:
            return
        self.trouble.discard("restart")
        self.log(tool="restart", page=urlsplit(self.pages[-1].url).path)
        self.proc.kill()
        self.proc.wait(10)
        for page in list(self.pages):
            page.close()
        self.events = ["The screen went black: the computer restarted by itself to finish an update. It is on again, and every window is closed."]

    def _as_seen(self, image: bytes) -> bytes:
        """The picture as this person's eyes get it; the one in `shots` stays sharp."""
        if not self.seat.blur:
            return image
        from PIL import Image, ImageFilter

        out = io.BytesIO()
        Image.open(io.BytesIO(image)).filter(ImageFilter.GaussianBlur(self.seat.blur)).save(out, "JPEG", quality=80)
        return out.getvalue()

    def _at(self, args: dict, click: bool = False) -> tuple[float, float]:
        """The point of the page under a point of the picture; a shaking hand may click beside it."""
        x, y = args["x"], args["y"]
        if click and self.hand.random() < self.seat.slips:
            dx, dy = (self.hand.choice((-1, 1)) * self.hand.randint(18, 40) for _ in range(2))
            x, y = min(max(x + dx, 0), self.seat.width - 1), min(max(y + dy, 0), self.seat.height - 1)
            self.hidden["slipped"].append(f"{x},{y}")
        self.pointer = (x, y)
        return x / self.seat.zoom, y / self.seat.zoom

    @staticmethod
    def _state(page) -> dict:
        for _ in range(3):  # a page that is just leaving can't be read
            try:
                s = page.evaluate(_STATE_JS)
                digest = hashlib.sha256(f"{page.url}|{s['text']}|{s['values']}|{s['focus']}|{s['scroll']}".encode("utf-8", "replace")).hexdigest()[:12]
                return {"title": s["title"], "text": s["text"], "hash": digest}
            except Exception:
                time.sleep(0.3)
        return {"title": "", "text": "", "hash": ""}

    def act(self, tool: str, args: dict, do) -> list[dict]:
        if not self.pages:
            return self.show(tool, args)
        page = self.pages[-1]
        before = (len(self.pages), self._state(page)["hash"])
        try:
            do(page)
            if page in self.pages and not page.is_closed():
                page.wait_for_timeout(400)
            self._wait_for_downloads()
            self._drop_own_windows()
            if self.pages:
                self.pages[-1].wait_for_load_state("load", timeout=15_000)
        except Exception as exc:  # a key name that doesn't exist, a page that closed under the click
            self.events.append("Nothing happened.")
            self.hidden["desk_errors"].append(f"{type(exc).__name__}: {str(exc)[:200]}")
        return self.show(tool, args, before)

    # ---- the tools ------------------------------------------------------------------
    def call(self, name: str, args: dict) -> list[dict]:
        if self.over:
            return [text("You have stopped for today. There is nothing more to do.")]
        if self.context is None:
            self.open_browser()
        note = str(args.pop("note", "") or "").strip() if name != "note" else ""
        if note:
            self.log(tool="note", text=note)
        return getattr(self, f"do_{name}")(args)

    def do_look(self, args):
        if self.pages:
            self.pages[-1].wait_for_timeout(1000)  # a moment passes
            self._wait_for_downloads()
        return self.show("look", args)

    def do_click(self, args):
        out = self.act("click", args, lambda p: p.mouse.click(*self._at(args, click=True)))
        if self.pages:
            try:
                options = self.pages[-1].evaluate(_LIST_JS)
            except Exception:
                options = None
            if options:
                out.insert(0, text("A list is open, with these lines:\n" + "\n".join(f"- {o}" for o in options[:80])))
        return out

    def do_hover(self, args):
        return self.act("hover", args, lambda p: p.mouse.move(*self._at(args)))

    def do_scroll(self, args):
        def roll(p):
            p.mouse.move(*self._at(args))
            p.mouse.wheel(0, args["amount"])

        return self.act("scroll", args, roll)

    def do_type_text(self, args):
        return self.act("type_text", args, lambda p: p.keyboard.type(args["text"]))

    def do_press(self, args):
        def tap(p):
            key = re.sub(r"\bCtrl\b", "Control", args["key"].strip(), flags=re.I)
            key = re.sub(r"\+(Left|Right|Up|Down)$", r"+Arrow\1", key)
            low = key.lower()
            if low in _BACK:
                p.go_back(wait_until="load")
            elif low in _RELOAD:
                p.reload(wait_until="load")
            elif low in _CLOSE:
                self._shut(p)
            elif low == "control+p":
                self.printing = True
            elif re.fullmatch(r"alt\+[a-z0-9]", low):
                p.evaluate(_SHORTCUT_JS, low[-1])
            else:
                p.keyboard.press(key)

        return self.act("press", args, tap)

    def do_pick(self, args):
        def choose(p):
            if p.evaluate(_LIST_JS) is None:
                self.events.append("No list is open. Click the box that has the list first.")
                return
            box = p.evaluate_handle("() => document.activeElement").as_element()
            lines = box.evaluate("e => [...e.options].map(o => o.disabled ? '' : o.label.trim().toLowerCase())")
            wanted = args["line"].strip().removeprefix("- ").lower()
            if wanted in lines:
                box.select_option(index=lines.index(wanted), timeout=2000)
            else:
                self.events.append("There is no such line in the list.")

        return self.act("pick", args, choose)

    def do_my_files(self, args):
        folder = self.world.shown(str(args["folder"]))
        self.step += 1
        self.log(tool="my_files", args=args, found=bool(folder and folder.is_dir()))
        if folder is None or not folder.is_dir():
            return [text("You don't have a folder by that name. You have: " + ", ".join(SHOWN) + ".")]
        names = sorted(f"{p.name}{' (folder)' if p.is_dir() else ''}" for p in folder.iterdir())
        return [text(f"{folder}\n" + ("\n".join(names) or "(empty)"))]

    def do_open_file(self, args):
        path = self.world.shown(str(args["file"]))
        self.step += 1
        self.log(tool="open_file", args=args, found=bool(path and path.is_file()))
        if path is None or not path.is_file():
            return [text("There is no file by that name there.")]
        if path.suffix.lower() == ".pdf":
            import pymupdf

            said = "You look at it, and put it away again."
            with pymupdf.open(path) as doc:
                if doc.needs_pass:  # the person knows it and types it
                    doc.authenticate(next(p.locked for p in PAPERS.values() if p.file_name == path.name and p.locked))
                    said = "It asks for its password. You type it, look at the paper, and put it away again."
                shown = [doc[i].get_pixmap(dpi=90).tobytes("png") for i in range(min(4, len(doc)))]
            return [text(said),
                    *({"type": "image", "data": base64.b64encode(b).decode(), "mimeType": "image/png"} for b in shown)]
        if path.suffix.lower() in (".jpg", ".heic"):
            from PIL import Image
            from pillow_heif import register_heif_opener

            register_heif_opener()
            photo = io.BytesIO()
            with Image.open(path) as image:
                image.thumbnail((1000, 1000))
                image.convert("RGB").save(photo, "JPEG", quality=80)
            return [text("You look at the photo, and put it away again."),
                    {"type": "image", "data": base64.b64encode(photo.getvalue()).decode(), "mimeType": "image/jpeg"}]
        if path.suffix.lower() in (".txt", ".md", ".csv", ".json", ".toml"):
            return [text(path.read_text(encoding="utf-8", errors="replace")[:4000])]
        return [text("The computer doesn't know how to open that file.")]

    def do_close_window(self, args):
        return self.act("close_window", args, self._shut)

    def do_open_program(self, args):
        self.start_program()
        return self.show("open_program", args)

    def do_ask_for_help(self, args):
        self.step += 1
        self.log(tool="ask_for_help", args=args)
        return [text(sitter(self.world.person, self.visit).helper)]

    def do_note(self, args):
        self.log(tool="note", text=args["text"])
        return [text("Go on.")]

    def do_done_for_today(self, args):
        self._end("done", args)
        return [text("You close the computer. You can stop now.")]

    def do_give_up(self, args):
        self._end("gave up", args)
        return [text("You close the program for good. You can stop now.")]

    def _end(self, how: str, args: dict) -> None:
        self.over = True
        self.log(tool="end", how=how, args=args)
        (self.out / "end.json").write_text(json.dumps({"how": how, **args}, ensure_ascii=False, indent=1), encoding="utf-8")
        self.close()


def printed(pdf: Path, most: int = 8) -> list[dict]:
    """A PDF as the pages somebody was handed."""
    import pymupdf

    with pymupdf.open(pdf) as doc:
        shown = [doc[i].get_pixmap(dpi=100).tobytes("png") for i in range(min(most, len(doc)))]
        more = len(doc) - len(shown)
    return [text(f"{len(shown)} printed pages" + (f", and {more} more behind them that you have no time for." if more else ".")),
            *({"type": "image", "data": base64.b64encode(b).decode(), "mimeType": "image/png"} for b in shown)]


def serve(call, lines, write) -> None:
    """The MCP messages a tester's session needs: initialize, tools/list and tools/call, one JSON object per line."""
    for line in lines:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if "id" not in msg:
            continue
        method, params = msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"), "capabilities": {"tools": {}},
                      "serverInfo": {"name": "desk", "version": "1.0.0"}}
        elif method == "tools/list":
            result = {"tools": TOOLS}
        elif method == "tools/call" and params.get("name") in TOOL_NAMES:
            try:
                result = {"content": call(params["name"], dict(params.get("arguments") or {}))}
            except KeyError as exc:
                result = {"content": [text(f"{exc} is missing.")], "isError": True}
            except Exception as exc:
                print(f"{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                result = {"content": [text("The screen froze for a moment. Try again.")], "isError": True}
        elif method == "ping":
            result = {}
        else:
            write({"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "not found"}})
            continue
        write({"jsonrpc": "2.0", "id": msg["id"], "result": result})


def main(argv: list[str]) -> int:
    closed, paper = "--closed" in argv, "--paper" in argv
    base, visit, out = (a for a in argv if a not in ("--closed", "--paper"))
    stdout = sys.stdout.buffer

    def write(msg: dict) -> None:
        stdout.write(json.dumps(msg).encode("utf-8") + b"\n")
        stdout.flush()

    lines = (raw.decode("utf-8", "replace") for raw in sys.stdin.buffer)
    if paper:  # somebody who holds a printed paper, and no computer
        pages = printed(Path(base))
        serve(lambda name, _args: pages if name == "look" else [text("You have only the printed pages. `look` shows them.")], lines, write)
        return 0
    if closed:
        serve(lambda _name, _args: [text("The program is closed.")], lines, write)
        return 0
    desk = Desk(World(Path(base)), int(visit), Path(out))
    try:
        serve(desk.call, lines, write)
    finally:
        desk.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
