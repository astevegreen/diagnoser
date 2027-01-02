"""The guided tour (serve/tour.py, serve/tour_steps.toml, docs/tour.md).

The walk test does every step on the demo data the way a reader would: it opens the step's page, finds the
step's marker, and for a step that waits for an action clicks the link or submits the form inside the marker,
with the form's own values and the step's `fill`. When a page changes under the tour, it fails naming the step.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser.fixtures import demo_fixtures
from diagnoser.serve import page_base, tour, upkeep
from diagnoser.serve.app import create_app
from diagnoser.serve.nav_pages import NAV_GROUPS
from diagnoser.serve.page_base import CSP, PROFILE_COOKIE, ServeState

PORT = 54351
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
TEMPLATES = Path(page_base.__file__).parent / "templates"
NAV_PATHS = [path for _, items in NAV_GROUPS for path, _ in items]
MARKER = re.compile(r"""\btour\(\s*["']([a-z][a-z0-9-]*)["']\s*\)""")


# ---- a small reader of the page's markers, links and forms ----------------------------------------------------
class _Page(HTMLParser):
    """The markers on a page (`data-tour`), which are active, and each link and form with the markers around it."""

    VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}

    def __init__(self, html: str):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, str | None]] = []
        self.markers: list[str] = []
        self.active: list[str] = []
        self.links: list[tuple[set[str], str]] = []
        self.forms: list[dict] = []
        self._form: dict | None = None
        self._select: str | None = None
        self._textarea: str | None = None
        self.feed(html)

    def _open_markers(self) -> set[str]:
        return {m for _, m in self.stack if m}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        marker = a.get("data-tour")
        if marker:
            self.markers.append(marker)
            if "data-tour-active" in a:
                self.active.append(marker)
            if self._form is not None:
                self._form["markers"].add(marker)
        if tag not in self.VOID:
            self.stack.append((tag, marker))
        around = self._open_markers() | ({marker} if marker else set())
        if tag == "a" and a.get("href"):
            self.links.append((around, a["href"]))
        elif tag == "form":
            self._form = {"markers": set(around), "method": (a.get("method") or "get").upper(), "action": a.get("action") or "",
                          "fields": {}}
            self.forms.append(self._form)
        elif self._form is not None and a.get("name") and tag in ("input", "select", "textarea"):
            name, kind = a["name"], (a.get("type") or "text").lower()
            if tag == "select":
                self._select = name
                self._form["fields"].setdefault(name, [])
            elif tag == "textarea":
                self._textarea = name
                self._form["fields"].setdefault(name, [""])
            elif kind in ("checkbox", "radio"):
                if "checked" in a:
                    self._form["fields"].setdefault(name, []).append(a.get("value", "on"))
            elif kind not in ("submit", "button", "reset", "image", "file"):
                self._form["fields"].setdefault(name, []).append(a.get("value", ""))
        elif tag == "option" and self._form is not None and self._select:
            values = self._form["fields"][self._select]
            value = a.get("value", "")
            if "selected" in a:
                values[:] = [value]
            elif not values:
                values.append(value)

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        elif tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                break

    def handle_data(self, data):
        if self._form is not None and self._textarea:
            self._form["fields"][self._textarea] = [data]


def _client(fx, mode: str = "fixtures"):
    state = ServeState(ctx=fx.ctx, port=PORT, mode=mode)
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, c


def _act(c, walk: tour.Tour, step: tour.Step, page: _Page):
    """Do what the step asks: the first link or form inside its marker that makes the request it waits for."""
    wait = step.wait
    for around, href in page.links:
        if step.target in around and wait.method == "GET" and tour.matches(walk, wait, "GET", href.split("?")[0].split("#")[0]):
            return c.get(href)
    for form in page.forms:
        if step.target not in form["markers"] or form["method"] != wait.method:
            continue
        fields = {k: list(v) for k, v in form["fields"].items()}
        fields.update({k: [v] for k, v in step.fill})
        flat = {k: v[0] for k, v in fields.items() if v}
        if not tour.matches(walk, wait, wait.method, form["action"], flat):
            continue
        if wait.method == "GET":
            return c.get(form["action"], params=[(k, v) for k, vs in fields.items() for v in vs])
        return c.post(form["action"], data=fields, headers=POST)
    pytest.fail(f"step {step.key!r}: nothing inside the {step.target!r} marker on {step.page} makes the request it waits for")


def _title(html: str) -> str:
    m = re.search(r'<h2 class="tour-title"[^>]*>(.*?)</h2>', html)
    return m.group(1) if m else ""


# ---- the whole tour, step by step ------------------------------------------------------------------------------
def test_the_whole_tour_walks_on_the_demo_data(tmp_path):
    dfx = demo_fixtures(tmp_path)
    walk = tour.load()
    state, c = _client(dfx)
    r = c.post("/tour/start", headers=POST)
    assert r.status_code == 303 and r.headers["location"] == tour.step_url(walk, walk.steps[0])
    assert c.cookies.get(PROFILE_COOKIE) == walk.profile
    previous_done = ""
    for i, step in enumerate(walk.steps):
        assert state.tour is not None and state.tour.index == i, f"step {step.key!r}: the tour isn't on it"
        r = c.get(tour.step_url(walk, step))
        assert r.status_code == 200, f"step {step.key!r}: {step.page} answered {r.status_code}"
        assert r.headers["content-security-policy"] == tour.TOUR_CSP
        page = _Page(r.text)
        assert step.target in page.markers, f"step {step.key!r}: {step.page} has no marker {step.target!r}"
        assert page.active == [step.target], f"step {step.key!r}: highlighted {page.active}, not {step.target!r} alone"
        assert _title(r.text) == str(tour.rich(step.title)), f"step {step.key!r}: the panel shows another step"
        if previous_done:
            assert str(tour.rich(previous_done)) in r.text, f"step {step.key!r}: the line for the step before it is missing"
        if step.wait is None:
            r = c.post("/tour/next", data={"step": step.key}, headers=POST)
            assert r.status_code == 303
            previous_done = ""
        else:
            r = _act(c, walk, step, page)
            expected = (200,) if step.wait.method == "GET" else (302, 303)
            assert r.status_code in expected, f"step {step.key!r}: its action answered {r.status_code}: {r.text[-1500:]}"
            previous_done = step.done
        if i + 1 < len(walk.steps):
            assert state.tour is not None and state.tour.index == i + 1, f"step {step.key!r}: doing it didn't end it"
    assert state.tour is None and state.tour_finished
    r = c.get("/tour", params={"done": "1"})
    assert "the whole tour" in r.text and 'class="tour-panel"' not in r.text
    assert c.get("/").headers["content-security-policy"] == CSP  # the demo after the tour: no script again


# ---- the tour keeps up with the app ----------------------------------------------------------------------------
def _template_markers() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for path in TEMPLATES.glob("*.html"):
        for name in MARKER.findall(path.read_text(encoding="utf-8")):
            found.setdefault(name, []).append(path.name)
    return found


def test_every_sidebar_page_is_in_the_tour_or_skipped_with_a_reason():
    walk = tour.load()
    visited = {s.page for s in walk.steps} | {s.target[len("nav:"):] for s in walk.steps if s.target.startswith("nav:")}
    missing = [p for p in NAV_PATHS if p not in visited and p not in walk.skip]
    assert not missing, f"sidebar or Records & setup pages in neither the tour nor its [skip] list (tour_steps.toml): {missing}"
    stale = [p for p in walk.skip if p not in NAV_PATHS]
    assert not stale, f"[skip] lists pages that aren't in the sidebar any more: {stale}"
    both = [p for p in walk.skip if p in visited]
    assert not both, f"pages both in the tour and in [skip]: {both}"


def test_every_marker_in_a_template_is_a_step_target_and_back():
    walk = tour.load()
    targets = {s.target for s in walk.steps}
    markers = _template_markers()
    unused = sorted(set(markers) - targets)
    assert not unused, f"markers no step points at; remove them or add the step: {unused}"
    missing = sorted(t for t in targets if not t.startswith("nav:") and t not in markers)
    assert not missing, f"steps point at markers no template has: {missing}"
    bad_nav = sorted(t for t in targets if t.startswith("nav:") and t[len("nav:"):] not in (*NAV_PATHS, upkeep.PATH))
    assert not bad_nav, f"steps point at sidebar links that don't exist: {bad_nav}"


def test_the_setup_steps_follow_the_page_and_say_what_the_privacy_list_covers():
    steps = [s for s in tour.load().steps if s.page == "/setup" and not s.target.startswith("nav:")]
    on_page = MARKER.findall((TEMPLATES / "setup.html").read_text(encoding="utf-8"))
    assert [s.target for s in steps] == sorted((s.target for s in steps), key=on_page.index)
    privacy = " ".join(next(s for s in steps if s.target == "setup-privacy").text)
    assert "before any AI tool sees them" not in privacy
    assert "Gemini reader go as they are" in privacy


def test_the_steps_file_says_how_to_change_it_and_marks_medical_steps():
    text = tour.STEPS_FILE.read_text(encoding="utf-8")
    assert "docs/tour.md" in text
    walk = tour.load()
    assert all(s.text and s.title for s in walk.steps)
    # Steps on what a chart, a possibility or the brief shows carry `medical`, so their wording goes to the owner.
    for s in walk.steps:
        if s.page in ("/possibilities", "/briefs") and s.target not in ("sidebar",) and not s.target.startswith("nav:"):
            assert s.medical, f"step {s.key!r} on {s.page} should carry medical = true"


@pytest.mark.parametrize(("bad", "says"), [
    ({}, "profile"),
    ({"profile": "pa"}, "no steps"),
    ({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": []}]}, "has no steps"),
    ({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": [{"key": "x", "page": "issues", "target": "t", "title": "T", "text": "x"}]}]}, "page"),
    ({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": [{"key": "x", "page": "/", "target": "T!", "title": "T", "text": "x"}]}]}, "target"),
    ({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": [
        {"key": "x", "page": "/", "target": "t", "title": "T", "text": "x", "wait": {"method": "GET", "path": "/a"}}]}]}, "do"),
    ({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": [
        {"key": "x", "page": "/", "target": "t", "title": "T", "text": "x"},
        {"key": "x", "page": "/", "target": "t", "title": "T", "text": "x"}]}]}, "another step"),
    ({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": [
        {"key": "x", "page": "/", "target": "t", "title": "T", "text": "x", "colour": "red"}]}]}, "unknown key"),
])
def test_a_steps_file_that_doesnt_fit_names_what_is_wrong(bad, says):
    with pytest.raises(tour.StepsError, match=says):
        tour.parse(bad)


def test_step_text_keeps_paragraphs_and_bolds_only_what_it_marks():
    walk = tour.parse({"profile": "pa", "chapter": [{"key": "a", "title": "A", "step": [
        {"key": "x", "page": "/", "target": "t", "title": "T", "text": "One\nline.\n\nTwo <b>**Save**</b>."}]}]})
    assert walk.steps[0].text == ("One line.", "Two <b>**Save**</b>.")
    assert str(tour.rich(walk.steps[0].text[1])) == "Two &lt;b&gt;<strong>Save</strong>&lt;/b&gt;."


# ---- on the demo -----------------------------------------------------------------------------------------------
def test_a_refused_action_or_a_stale_button_doesnt_move_the_tour(tmp_path):
    dfx = demo_fixtures(tmp_path)
    walk = tour.load()
    state, c = _client(dfx)
    i = next(n for n, s in enumerate(walk.steps) if s.key == "checkin")
    c.post("/tour/start", headers=POST)
    state.tour.index = i
    r = c.post(f"/issues/{walk.profile}", data={"action": "checkin", "issue_id": "is-00000000000000a1", "checkin_date": "1999-01-01",
                                                "severity": "3"}, headers=POST)
    assert r.status_code == 422 and state.tour.index == i  # a check-in the page refuses doesn't end the step
    assert c.post("/tour/next", data={"step": "welcome"}, headers=POST).status_code == 303
    assert state.tour.index == i  # a panel left open on an earlier step moves nothing
    assert c.post("/tour/next", data={"step": "checkin"}, headers=POST).status_code == 303
    assert state.tour.index == i + 1  # Skip this step
    assert c.post("/tour/back", headers=POST).headers["location"] == tour.step_url(walk, walk.steps[i])
    assert state.tour.index == i
    r = c.get("/tour")
    assert f"The tour is at step {i + 1}" in r.text
    assert c.get("/tour/continue").headers["location"] == tour.step_url(walk, walk.steps[i])
    assert c.get("/tour/now").json() == {"step": i + 1}
    assert c.post("/tour/leave", headers=POST).headers["location"] == "/"
    assert state.tour is None and c.get("/tour/now").json() == {"step": 0}
    assert 'class="tour-panel"' not in c.get("/").text


def test_a_step_on_another_page_offers_to_go_there(fx):
    walk = tour.load()
    state, c = _client(fx)
    c.post("/tour/start", headers=POST)
    i = next(n for n, s in enumerate(walk.steps) if s.page == "/medications" and s.wait is None)
    state.tour.index = i
    r = c.get("/genome")
    assert "This step is on the <strong>Medications</strong> page." in r.text
    assert f'href="{tour.step_url(walk, walk.steps[i])}"' in r.text
    assert "data-tour-active" not in r.text


def test_starting_again_builds_fresh_demo_records(tmp_path):
    first = demo_fixtures(tmp_path / "first")
    state, c = _client(first)
    state.demo_base = tmp_path / "first"
    c.post("/tour/start", headers=POST)
    assert state.demo_base != tmp_path / "first" and state.demo_base.is_dir()
    assert not (tmp_path / "first").exists()
    assert state.ctx.cache_db.is_file() and str(state.ctx.cache_db).startswith(str(state.demo_base))
    tour.reset_demo(state)  # and again: the copy before is gone
    assert len([p for p in state.demo_base.parent.glob("diagnoser-fixtures-*")]) >= 1
    import shutil

    shutil.rmtree(state.demo_base, ignore_errors=True)


def test_the_script_is_served_with_the_hash_the_page_names(fx):
    state, c = _client(fx)
    c.post("/tour/start", headers=POST)
    r = c.get("/")
    assert f'integrity="{tour.script_integrity()}"' in r.text
    js = c.get("/static/tour.js")
    assert js.status_code == 200 and js.headers["content-type"].startswith("text/javascript")


def test_the_demo_offers_the_tour_until_it_starts(fx):
    state, c = _client(fx)
    r = c.get("/")
    assert "New here? Take the tour" in r.text and 'action="/tour/start"' in r.text
    assert 'href="/tour">Take the tour</a>' in r.text
    c.post("/tour/start", headers=POST)
    assert "New here?" not in c.get("/").text


# ---- the real page: an offer and a launch, never the panel ------------------------------------------------------
def test_the_real_page_offers_the_tour_once_per_profile(fx):
    state, c = _client(fx, "real")
    r = c.get("/", params={"profile": "pa"})
    assert "New here? Take the tour" in r.text and 'action="/tour/launch"' in r.text
    r = c.post("/tour/not-now", headers=POST)
    assert r.status_code == 303 and tour.OFFER_COOKIE in r.headers["set-cookie"]
    assert "New here?" not in c.get("/", params={"profile": "pa"}).text
    assert "New here? Take the tour" in c.get("/", params={"profile": "pb"}).text  # the other person's first time
    assert 'href="/tour">Take the tour</a>' in c.get("/").text  # the link stays


def test_take_the_tour_on_the_real_page_starts_the_demo_window(fx):
    state, c = _client(fx, "real")
    started = []
    state.launch_tour = lambda: started.append(1)
    r = c.get("/tour")
    assert 'action="/tour/launch"' in r.text and "Open the tour" in r.text
    r = c.post("/tour/launch", headers=POST)
    assert started == [1] and r.headers["location"] == "/?msg=tour_opening"
    assert "New here?" not in c.get("/").text

    def broken():
        raise OSError("C:/somewhere/pythonw.exe not found")

    state.launch_tour = broken
    r = c.post("/tour/launch", headers=POST)
    assert r.headers["location"] == "/?msg=tour_failed"
    assert "somewhere" not in c.get("/", params={"msg": "tour_failed"}).text


def test_without_a_launcher_the_real_page_says_whom_to_ask(fx):
    state, c = _client(fx, "real")
    html = c.get("/tour").text
    assert "Ask the person who set this up to start it." in html and "uv run" not in html


def test_the_real_page_never_runs_the_tour(fx):
    state, c = _client(fx, "real")
    r = c.post("/tour/start", headers=POST)
    assert r.headers["location"] == "/tour" and state.tour is None
    state.tour = tour.TourRun()  # even if something set it, a real page draws no panel and runs no script
    r = c.get("/")
    assert 'class="tour-panel"' not in r.text and "tour.js" not in r.text and "data-tour-active" not in r.text
    assert r.headers["content-security-policy"] == CSP
    for path in ("/tour/next", "/tour/back"):
        assert c.post(path, data={"step": "welcome"}, headers=POST).headers["location"] == "/tour"
    assert state.tour.index == 0
    assert c.get("/tour/now").json() == {"step": 0}


def test_tour_writes_need_the_page_origin(fx):
    state, c = _client(fx)
    assert c.post("/tour/start").status_code == 403
    assert state.tour is None


# ---- opening the window ----------------------------------------------------------------------------------------
def test_the_demo_window_can_open_at_the_tour(fx):
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    assert state.entry_url("/tour") == f"{ORIGIN}/tour"
    real = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    assert real.entry_url("/tour").startswith(f"{ORIGIN}/_auth?t=")  # the real page always opens Home
    assert tour.reopen_path("tour") == "/tour" and tour.reopen_path("//evil") == "/"
    opened = []
    state.opener = opened.append
    c = TestClient(create_app(state), base_url=ORIGIN)
    assert c.post("/_reopen", params={"to": "tour"}).status_code == 204
    import time

    for _ in range(100):
        if opened:
            break
        time.sleep(0.02)
    assert opened == [f"{ORIGIN}/tour"]


def test_the_tour_window_is_a_fixed_demo_command(fx, monkeypatch):
    from diagnoser.serve import launcher

    calls = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda argv, **kw: calls.append((argv, kw)))
    launcher.spawn_tour(fx.ctx)
    (argv, kw), = calls
    assert argv[1:] == ["-I", "-m", "diagnoser", "serve", "--fixtures", "--tour"]  # nothing from a request
    assert not kw.get("shell") and kw["cwd"] == str(fx.ctx.repo)


def test_serve_tour_needs_the_demo(fx, run):
    code, out, err = run(fx.ctx, "serve", "--tour")
    assert code != 0 and "--fixtures --tour" in out + err
