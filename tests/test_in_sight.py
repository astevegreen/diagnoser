"""What Home says after an action stands where the page opens, and a button that takes something back is large and stands apart.
Measured in Microsoft Edge on synthetic data only."""

import json
import re
import subprocess
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, inventory, issues, medications, reconcile
from diagnoser.fixtures import stage_review_demo
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8811
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
TODAY = date.today().isoformat()
NEEDS_EDGE = pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
# A page of 1280 x 800 at 100, 150 and 200%, with the app's own large text: what the person sees where the page opens.
ZOOMS = [(1280, 800, ""), (853, 533, ""), (853, 533, "xlarge"), (640, 400, "xlarge")]
TEMPLATES = Path(__file__).parents[1] / "src" / "diagnoser" / "serve" / "templates"


@pytest.fixture
def state(fx):
    return ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")


@pytest.fixture
def c(state):
    return TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)


def _post(c, to, **data):
    return c.post(to, data=data, headers=POST)


def _issue(c, fx, title="Left zindle pain"):
    _post(c, "/issues/pa", action="create", title=title)
    return next(i["issue_id"] for i in issues.load(fx.data_root, "pa").issues.values() if i["title"] == title)


def _measure(c, tmp_path, looks, script, width, height):
    """`script` (a function of a page's document) run in Edge on each page of `looks` ({name: (html, "#part")}), opened at that part."""
    css = c.get("/static/app.css").text
    frames = []
    for name, (html, part) in looks.items():
        html = re.sub(r"<link[^>]+app\.css[^>]*>", lambda _m: f"<style>{css}</style>", html)
        assert "<style>" in html
        (tmp_path / f"{name}.html").write_text(html, encoding="utf-8")
        # A frame is the size asked for; a headless window is never narrower than about 500 px and loses its frame's height.
        frames.append(f'<iframe id="{name}" src="{name}.html{part}" style="border:0;width:{width}px;height:{height}px"></iframe>')
    (tmp_path / "look.html").write_text(f"""{"".join(frames)}<pre id="out"></pre><script>
var look = {script};
window.onload = function () {{ setTimeout(function () {{
  var seen = {{}};
  document.querySelectorAll("iframe").forEach(function (f) {{ seen[f.id] = [f.contentWindow.innerWidth, f.contentWindow.innerHeight, look(f.contentDocument)]; }});
  document.getElementById("out").textContent = "SEEN " + JSON.stringify(seen) + " END"; }}, 300); }};
</script>""", encoding="utf-8")
    out = subprocess.run([str(brief.find_edge()), "--headless", "--disable-gpu", "--no-first-run", "--allow-file-access-from-files",
                          "--window-size=1400,1000", f"--user-data-dir={tmp_path / 'edge'}", "--virtual-time-budget=8000", "--dump-dom",
                          (tmp_path / "look.html").as_uri()], capture_output=True, timeout=120, encoding="utf-8", errors="replace").stdout
    seen = json.loads(re.search(r"SEEN (\{.*?\}) END", out).group(1))
    assert set(seen) == set(looks) and all(s[:2] == [width, height] for s in seen.values()), seen
    return {name: s[2] for name, s in seen.items()}


# ---- where Home says what was saved ----------------------------------------------------------


def _home(c, fx, state):
    """Each action on Home that ends on Home: {name: (its page, where the page opens, what it says)}."""
    out = {}

    def add(name, r, said):
        assert r.status_code == 303, (name, r.status_code)
        to = r.headers["location"]
        html = c.get(to).text
        assert html.count(said) == 1, (name, to)
        out[name] = (html, "#" + to.partition("#")[2] if "#" in to else "", said)

    issue = _issue(c, fx)
    _post(c, "/medications/pa", action="add", name="Examplestatin", item_kind="rx", date="2026-01-05")
    [now] = medications.page_model(fx.data_root, "pa")["current"]
    add("meds_confirmed", _post(c, "/medications/pa", action="confirm", return_to="home", shown=now["shown"], items=now["item"]["item_id"]),
        "Current list confirmed for today.")
    state.set_home_notice("fail", "Not saved: a synthetic reason.", "dash-medications")
    out["meds_refused"] = (c.get("/?profile=pa").text, "#dash-medications", "Not saved: a synthetic reason.")
    add("note", _post(c, "/home/quick-note/pa", action="confirm", issue_id=issue, notes="sore today", checkin_date=TODAY), "Check-in saved.")
    add("new_issue", _post(c, "/home/quick-note/pa", action="confirm", issue_id="new", title="Sore elbow", notes="sore today", checkin_date=TODAY),
        "Saved: a new issue, with your note")
    add("one_box", _post(c, "/settings/agent-data", claude_training_off="on"), "Tick both boxes")
    add("not_used", _post(c, "/settings/agent-data/not-used"), "Saved: you don")
    add("removed", _post(c, "/settings/agent-data/revoke"), "Confirmation removed.")
    add("genome", _post(c, "/settings/profile", profile="pa", genome_sample=""), ">Saved.<")
    state.set_home_notice("warn", "No new papers were found, in a synthetic sentence that is as long as the real one and names two folders.")
    out["scan"] = (c.get("/").text, "", "No new papers were found")
    return out


# The page's heading, each banner's words and place in the window, and the undo button's place.
SAID = """function (d) {
  var at = function (e) { var b = e.getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom)]; };
  var undo = d.querySelector("#home-quick-note .undo-bar button");
  return [at(d.querySelector(".page-head")), Array.from(d.querySelectorAll("main .banner:not(.fixtures)")).map(function (b) { return [b.textContent, at(b)]; }),
    undo && at(undo)]; }"""


@NEEDS_EDGE
@pytest.mark.slow
@pytest.mark.parametrize(("width", "height", "size"), ZOOMS)
def test_what_home_says_is_in_sight_where_the_page_opens(fx, c, state, tmp_path, width, height, size):
    if size:
        c.cookies.set("diagnoser_text_size", size)
    home = _home(c, fx, state)
    seen = _measure(c, tmp_path, {k: v[:2] for k, v in home.items()}, SAID, width, height)
    out = {}
    for name, (_head, banners, _undo) in seen.items():
        said = home[name][2].strip("<>")
        [line] = [at for text, at in banners if said in text]
        # At the card it was pressed on, the whole message; at the top of the page, below its heading, at least its first line.
        if line[0] < 0 or (line[1] if home[name][1] else line[0] + 48) > height:
            out[name] = line
    assert out == {}
    undo = seen["note"][2]
    assert 0 <= undo[0] and undo[1] <= height


# ---- buttons that take something back -------------------------------------------------------------

# Every one in sight once the page's folded parts are open: its words, height, and how far the nearest other control stands from it.
UNDO = """function (d) {
  var shown = function (e) { return e.checkVisibility(); }, box = function (e) { return e.getBoundingClientRect(); };
  var others = Array.from(d.querySelectorAll("main button, main a, main select, main textarea, main summary, main input:not([type=hidden])")).filter(shown);
  return Array.from(d.querySelectorAll("button.undo")).filter(shown).map(function (e) {
    var a = box(e), near = others.filter(function (o) { return o !== e; }).map(function (o) {
      var b = box(o); return [Math.round(Math.max(b.left - a.right, a.left - b.right, b.top - a.bottom, a.top - b.bottom)), o.outerHTML.slice(0, 90)]; });
    near.sort(function (x, y) { return x[0] - y[0]; });
    return [e.textContent.trim(), Math.round(a.height), near[0][0], near[0][1]]; }); }"""


def _undo_pages(c, fx):
    out = {}
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    stage_review_demo(fx)
    doc = sha256_file(fx.files["letterhead"])[:16]
    r = _post(c, f"/review/pa/{doc}/dismiss")
    out["review"] = c.get(r.headers["location"]).text
    issue = _issue(c, fx)
    checkin = {"action": "checkin", "issue_id": issue, "severity": "4"}
    _post(c, "/issues/pa", **checkin | {"severity": "5"})
    out["issues"] = c.get(_post(c, "/issues/pa", **checkin).headers["location"]).text
    out["home"] = c.get(_post(c, "/home/quick-note/pa", action="confirm", issue_id=issue, notes="sore today", checkin_date=TODAY).headers["location"]).text
    _post(c, "/medications/pa", action="add", name="Examplestatin", item_kind="rx", date="2026-01-05")
    [now] = medications.page_model(fx.data_root, "pa")["current"]
    for name in ("Exampleol", "Vitamin D3"):
        reconcile.name_units_iu(fx.data_root, "pa", "desktop", name, True)
    run_rebuild(fx.ctx, fx.cfg)
    out["medications"] = c.get(_post(c, "/medications/pa", action="stop", item_id=now["item"]["item_id"], date="2026-03-01").headers["location"]).text
    reading = {"action": "save", "sign": "blood-pressure", "systolic": "128", "diastolic": "82", "date": "2026-03-01", "time": "08:30"}
    out["trends"] = c.get(_post(c, "/trends/pa/reading", **reading).headers["location"]).text
    seen = re.search(r'name="seen" value="([0-9a-f]{16})"', c.get("/briefs?profile=pa").text)[1]
    _post(c, "/briefs/pa/allergies", action="none", seen=seen)
    out["briefs"] = c.get("/briefs?profile=pa").text
    return {k: (re.sub(r"<details( open)?", "<details open", v), "") for k, v in out.items()}


@NEEDS_EDGE
@pytest.mark.slow
@pytest.mark.parametrize(("width", "height"), [(1280, 800), (640, 800)])
def test_undo_buttons_are_large_and_stand_apart_on_every_page(fx, c, tmp_path, width, height):
    seen = _measure(c, tmp_path, _undo_pages(c, fx), UNDO, width, height)
    words = {name: [b[0] for b in buttons] for name, buttons in seen.items()}
    assert words["review"] == ["Undo", "Restore"] and words["home"] == ["Undo this check-in"] and words["briefs"] == ["Undo"], words
    assert words["trends"][0] == "Undo this reading" and words["issues"] == ["Undo this check-in", "Remove", "Remove"], words
    assert words["medications"] == ["Undo the stop", "Undo", "Undo", "That was a mistake", "That was a mistake"], words
    small = {name: [b for b in buttons if b[1] < 44 or b[2] < 8] for name, buttons in seen.items()}
    assert not any(small.values()), small


def test_every_button_that_takes_something_back_has_the_large_style():
    back = re.compile(r"^(Undo\b|Bring it back|Put back|Restore$|Reopen|Warn again|Not this test)")
    n = 0
    for path in TEMPLATES.glob("*.html"):
        for attrs, words in re.findall(r"<button\b((?:[^>\"]|\"[^\"]*\")*)>(.*?)</button>", path.read_text(encoding="utf-8"), re.S):
            if back.match(re.sub(r"\{[{%].*?[%}]\}", "", words).strip()):
                n += 1
                assert re.search(r'class="[^"]*\bundo\b', attrs), (path.name, words)
    assert n >= 14
