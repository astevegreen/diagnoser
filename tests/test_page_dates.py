"""Dates a person reads on a page carry the month as a word (`dates.day_words`): "6 Mar 2027", never "2027-03-06".

The walk follows every link of the demo from the sidebar's pages and reads what each page shows. A date in figures is right only
where it is what a person types or what the paper prints, and each such place is listed here with its reason.
"""

from __future__ import annotations

import re
from collections import deque
from html.parser import HTMLParser
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

from fastapi.testclient import TestClient

from diagnoser import dates
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve import upkeep
from diagnoser.serve.app import create_app
from diagnoser.serve.nav_pages import NAV_GROUPS
from diagnoser.serve.page_base import ServeState

PORT = 54352
ORIGIN = f"http://127.0.0.1:{PORT}"
ISO = re.compile(r"(?<![A-Za-z0-9-])(?:19|20)[0-9]{2}-(?:0[1-9]|1[0-2])(?:-[0-9]{2})?(?![A-Za-z0-9-])")
SPOKEN = ("aria-label", "alt", "title", "placeholder")  # read out or shown, though they are attributes
RIGHT = (
    re.compile(r"YYYY-MM-DD \(for example, [0-9-]+\)"),  # Setup's birth date box: how to type one
    re.compile(r"^Move \S.*\.[a-z]{3,4}$"),  # Inventory's tick box, named after its file
    re.compile(r"\b[a-z_]+/[0-9]+ \([^)]*\)"),  # Possibilities: the row an AI tool cited, as it recorded it
)
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
QUOTES = {"pre", "textarea", "script", "style", "code"}  # the paper's own lines, typed words, and names of files and settings (class "path" too)


def _in_figures(said: str) -> bool:
    for right in RIGHT:
        said = right.sub("", said)
    return bool(ISO.search(said))


class _Shown(HTMLParser):
    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str]] = []
        self.said: list[str] = []
        self.links: list[str] = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if not self._quoted():
            self.said += [a[k] for k in SPOKEN if a.get(k)]
        if tag not in VOID:
            self.stack.append((tag, a.get("class") or ""))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if data.strip() and not self._quoted():
            self.said.append(" ".join(data.split()))

    def _quoted(self) -> bool:
        return any(tag in QUOTES or {"paper-words", "path"} & set(cls.split()) for tag, cls in self.stack)


def _shape(url: str) -> str:
    """One page's kind: its address with each id, date and number left out, so a few of each kind are opened, not hundreds."""
    parts = urlsplit(url)
    path = re.sub(r"[0-9a-f]{12,}|[0-9]{4}-[0-9]{2}-[0-9]{2}|\d+", "*", parts.path)
    return path + "?" + "&".join(sorted(k for k, _ in parse_qsl(parts.query)))


def walk(tmp_path, each: int = 6) -> dict[str, list[str]]:
    """{address: [text with a date in figures]} over the demo's pages, with every page opened as a key."""
    fx = demo_fixtures(tmp_path / "demo")
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=True)
    todo = deque([path for _, items in NAV_GROUPS for path, _ in items] + [upkeep.PATH])
    seen: set[str] = set()
    kinds: dict[str, int] = {}
    out: dict[str, list[str]] = {}
    while todo:
        url = todo.popleft()
        if url in seen or kinds.get(_shape(url), 0) >= each:
            continue
        seen.add(url)
        kinds[_shape(url)] = kinds.get(_shape(url), 0) + 1
        r = c.get(url)
        if r.status_code != 200 or not r.headers.get("content-type", "").startswith("text/html"):
            continue
        page = _Shown(r.text)
        if "plotly" not in r.text.lower():  # a chart's own code and axis
            out[url] = [s for s in page.said if _in_figures(s)]
        for href in page.links:
            to = urlsplit(urljoin(ORIGIN + url, href))
            if f"{to.scheme}://{to.netloc}" == ORIGIN and not to.path.endswith((".png", ".pdf", ".zip")):
                todo.append(to.path + (f"?{urlencode(parse_qsl(to.query))}" if to.query else ""))
    return out


def test_the_demo_shows_no_date_in_figures(tmp_path):
    found = walk(tmp_path)
    assert len(found) > 40, "the walk opened too few pages to prove anything"
    assert {url: said for url, said in found.items() if said} == {}


def test_a_time_printed_beside_a_day_follows_it():
    assert dates.day_words("2025-03-14T08:15") == "14 Mar 2025 08:15"
    assert dates.day_words("2025-03-14T08:15:30") == "14 Mar 2025 08:15:30"
    assert dates.day_words("2025-03-14: normal") == "14 Mar 2025: normal"
    for left in ("2025-03-14T08:15:00Z", "2025-03-14T08:15+01:00", "scan-2025-03-14-a", "2025"):  # a stamp, a name, a bare year
        assert dates.day_words(left) == left
