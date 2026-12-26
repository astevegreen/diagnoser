"""A refused form comes back with what was typed still in it, and a quick note's "saved" is where the eye is, on synthetic data only."""

import re
from datetime import date, timedelta
from html import unescape
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, issues, medications, setup_page
from diagnoser.dates import day_words
from diagnoser.serve.app import ServeState, create_app
from diagnoser.serve.refill import HERE, MARK, refill

PORT = 8803
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
AHEAD = (date.today() + timedelta(days=3)).isoformat()
TODAY = date.today().isoformat()


@pytest.fixture
def c(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


class _Shown(HTMLParser):
    """The form that a page marks as the refused one: what each of its boxes would send, and whether it is folded away."""

    def __init__(self, page):
        super().__init__()
        self.open_details, self.forms, self.form, self.select, self.area = [], [], None, None, None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "details":
            self.open_details.append("open" in a)
        elif tag == "form":
            self.form = {"values": {}, "here": False, "seen": all(self.open_details)}
            self.forms.append(self.form)
        elif self.form is None:
            return
        elif a.get("id") == HERE:
            self.form["here"] = True
        elif tag == "input" and (a.get("type") not in ("checkbox", "radio") or "checked" in a):
            self.form["values"][a.get("name")] = a.get("value") or ""
        elif tag == "select":
            self.select = a["name"]
        elif tag == "option" and "selected" in a:
            self.form["values"][self.select] = a.get("value")
        elif tag == "textarea":
            self.area = a["name"]
            self.form["values"][self.area] = ""

    def handle_data(self, data):
        if self.area:
            self.form["values"][self.area] += data

    def handle_endtag(self, tag):
        if tag == "details":
            self.open_details.pop()
        elif tag == "form":
            self.form = None
        elif tag == "textarea":
            self.area = None


def _refused(client, url, **data):
    """The refused form as the answer shows it. The one thing that is refused is the date ahead of today."""
    r = client.post(url, data=data, headers=POST)
    html = unescape(r.text)
    assert r.status_code == 422 and f"{day_words(AHEAD)} hasn't come yet" in html
    assert f'<a href="#{HERE}">' in r.text and r.text.count(f'id="{HERE}"') == 1 and MARK not in r.text
    (form,) = [f for f in _Shown(r.text).forms if f["here"]]
    assert form["seen"]
    assert form["values"] == form["values"] | data
    return form["values"]


def _issue(c, fx, title="Knee ache"):
    assert c.post("/issues/pa", data={"action": "create", "title": title}, headers=POST).status_code == 303
    return next(i for (_p, i), item in issues.load(fx.data_root, "pa").issues.items() if item["title"] == title)


def _medicine(c, fx, **more):
    r = c.post("/medications/pa", data={"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2024-03-06"} | more, headers=POST)
    assert r.status_code == 303
    return next(iter(medications.load(fx.data_root, "pa").items))


def test_a_new_issue_keeps_everything_typed(fx, c):
    _refused(c, "/issues/pa", action="create", title='Ache "behind" <b>the</b> knee & calf', body_site="left knee", onset=AHEAD,
             notes="since the long walk")
    assert not issues.load(fx.data_root, "pa").issues


def test_an_edited_and_a_closed_issue_keep_what_was_typed_and_only_theirs(fx, c):
    other, one = _issue(c, fx, "Sore elbow"), _issue(c, fx)
    got = _refused(c, "/issues/pa", action="update", issue_id=one, title="Knee ache at night", onset=AHEAD, notes="worse in the cold")
    assert got["issue_id"] == one
    _refused(c, "/issues/pa", action="close", issue_id=one, reason="gone for a month", ended=AHEAD)
    page = c.post("/issues/pa", data={"action": "close", "issue_id": one, "reason": "gone for a month", "ended": AHEAD}, headers=POST).text
    assert page.count('value="gone for a month"') == 1 and f'id="close-{other}-reason"' in page


def test_a_check_in_keeps_everything_typed(fx, c):
    one = _issue(c, fx)
    _issue(c, fx, "Sore elbow")
    got = _refused(c, "/issues/pa", action="checkin", issue_id=one, checkin_date=AHEAD, severity="7", character="burning", triggers="stairs",
                   helped="ice", notes="could not sleep")
    assert "severity_omit" not in got
    got = _refused(c, "/issues/pa", action="checkin", issue_id=one, checkin_date=AHEAD, severity="0", severity_omit="1", character="burning")
    assert got["severity_omit"] == "1"


def test_an_issue_started_from_a_paper_keeps_its_tie_to_the_paper(fx, c):
    _refused(c, "/issues/pa", action="create", symptom_doc="d" * 16, symptom_key="synthetic-key", title="Cough", onset="2024-01-01", over="1", ended=AHEAD)


def test_a_medicines_forms_keep_everything_typed(fx, c):
    item = _medicine(c, fx, taking_now="yes")
    _refused(c, "/medications/pa", action="stop", item_id=item, date=AHEAD, stop_reason="made me dizzy", side_effect="yes")
    _refused(c, "/medications/pa", action="change", item_id=item, date=AHEAD, dose_amount="20", dose_unit="mg", frequency="every two weeks",
             frequency_text="with food", notes="after a test")
    _refused(c, "/medications/pa", action="fix_start", item_id=item, date=AHEAD)
    assert c.post("/medications/pa", data={"action": "stop", "item_id": item, "date": "2024-06-01"}, headers=POST).status_code == 303
    _refused(c, "/medications/pa", action="start", item_id=item, date=AHEAD, dose_amount="40", dose_unit="mg", reason="it came back")
    _refused(c, "/medications/pa", action="add", name="Exampleject", item_kind="otc", taking_now="past", date="2024-01-01", stop_date=AHEAD,
             stop_reason="finished", reason="headache")


def test_a_medicines_refused_form_never_shows_an_identifier_again(fx, c):
    item = _medicine(c, fx, taking_now="yes")
    r = c.post("/medications/pa", data={"action": "stop", "item_id": item, "date": "2024-06-01", "stop_reason": "call 212-555-0177"}, headers=POST)
    assert r.status_code == 422 and "212-555-0177" not in r.text and HERE not in r.text


def test_a_home_reading_keeps_everything_typed(fx, c):
    typed = {"action": "save", "sign": "blood-pressure", "systolic": "128", "diastolic": "82", "date": AHEAD, "time": "19:30", "device": "Examplecuff"}
    r = c.post("/trends/pa/reading", data=typed, headers=POST)
    assert r.status_code == 422 and "hasn't come yet" in unescape(r.text)
    (form,) = [f for f in _Shown(r.text).forms if "systolic" in f["values"]]
    assert form["values"] == form["values"] | typed


def test_a_birth_date_ahead_keeps_the_rest_of_the_form(fx, c):
    _refused(c, "/setup/profiles", profile="pa", display_name="Quillon Again", birth_date=AHEAD, date_order="day_first", garmin="on")
    _refused(c, "/setup/profiles/add", display_name="Zindle Again", birth_date=AHEAD, date_order="month_first", emails="zindle@example.com", logged_by="pa")
    assert "Zindle Again" not in c.get("/setup").text


def test_refill_leaves_a_page_without_that_form_alone():
    page = f'<p>No.{MARK}</p><form action="/a"><input type="hidden" name="id" value="1"><input type="password" name="k"><input name="t"></form>'
    assert refill(page, "/b", {"id": "1", "t": "x"}) == page.replace(MARK, "")
    assert refill(page, "/a", {"id": "2", "t": "x"}) == page.replace(MARK, "")
    assert refill(page, "/a", {}) == page.replace(MARK, "")
    got = refill(page, "/a", {"id": "1", "t": 'x"><script>', "k": "secret"})
    assert "secret" not in got and "<script>" not in got and 'value="x&quot;&gt;&lt;script&gt;"' in got


# ---- the quick note on Home ----------------------------------------------------------------


@pytest.mark.parametrize("new", [True, False])
def test_what_a_quick_note_saved_is_said_at_its_box(fx, c, new):
    issue = "new" if new else _issue(c, fx)
    r = c.post("/home/quick-note/pa", data={"action": "confirm", "issue_id": issue, "title": "Sore elbow", "notes": "sore today", "checkin_date": TODAY},
               headers=POST)
    assert r.status_code == 303 and r.headers["location"].endswith("#home-quick-note")
    html = c.get(r.headers["location"]).text
    said = "Saved: a new issue, with your note" if new else "Check-in saved."
    top, box = html.split('id="home-quick-note"', 1)
    assert said not in top and html.count(said) == 1
    said_at = box.index(said)
    assert said_at < box.index("home-note-text")
    if not new:
        assert said_at < box.index("Undo this check-in") < box.index("home-note-text")
    assert html.index("home-quick-note") and "Overview" in top  # other messages still stand at the top
    assert "Settings confirmed" not in box.split("</article>", 1)[0]


# A page of 1280 x 800 at 100, 150 and 200%, with the app's own large text: what the person sees where the page opens.
ZOOMS = [(1280, 800, ""), (853, 533, ""), (853, 533, "xlarge"), (640, 400, "xlarge")]


@pytest.mark.skipif(brief.find_edge() is None, reason="needs Microsoft Edge")
@pytest.mark.slow
@pytest.mark.parametrize(("width", "height", "size"), ZOOMS)
def test_the_saved_line_and_the_undo_button_are_in_sight_where_the_page_opens(fx, c, tmp_path, width, height, size):
    import subprocess

    issue = _issue(c, fx)
    r = c.post("/home/quick-note/pa", data={"action": "confirm", "issue_id": issue, "notes": "sore today", "checkin_date": TODAY}, headers=POST)
    if size:
        c.cookies.set("diagnoser_text_size", size)
    html = c.get(r.headers["location"]).text
    css = c.get("/static/app.css").text
    html = re.sub(r'<link[^>]+app\.css[^>]*>', lambda _m: f"<style>{css}</style>", html)
    assert "<style>" in html
    # A frame is the size asked for; a headless window is never narrower than about 500 px and loses its frame's height.
    (tmp_path / "home.html").write_text(html, encoding="utf-8")
    (tmp_path / "look.html").write_text(f"""<iframe id="f" src="home.html#home-quick-note" style="border:0;width:{width}px;height:{height}px"></iframe>
<pre id="out"></pre><script>
document.getElementById("f").onload = function () {{ setTimeout(function () {{
  var d = document.getElementById("f").contentDocument, w = document.getElementById("f").contentWindow;
  var at = function (e) {{ var b = e.getBoundingClientRect(); return [Math.round(b.top), Math.round(b.bottom)]; }};
  document.getElementById("out").textContent = "SEEN " + JSON.stringify([w.innerWidth, w.innerHeight, at(d.querySelector(".page-head")), at(d.getElementById("home-note-saved")),
    at(d.querySelector("#home-quick-note .undo-bar button"))]) + " END"; }}, 300); }};
</script>""", encoding="utf-8")
    out = subprocess.run([str(brief.find_edge()), "--headless", "--disable-gpu", "--no-first-run", "--allow-file-access-from-files", "--window-size=1400,1000",
                          f"--user-data-dir={tmp_path / 'edge'}", "--virtual-time-budget=5000", "--dump-dom", (tmp_path / "look.html").as_uri()],
                         capture_output=True, timeout=120, encoding="utf-8", errors="replace").stdout
    import json

    w, h, top, line, button = json.loads(re.search(r"SEEN (\[.*?\]) END", out).group(1))
    assert (w, h) == (width, height) and top[1] < 0, (w, h, top)  # the top of the page, where the line stood, is out of sight
    assert 0 <= line[0] and line[1] <= h, (line, h)
    assert 0 <= button[0] and button[1] <= h, (button, h)


def test_save_profile_still_refuses_what_the_form_kept(fx):
    from diagnoser.errors import UserError

    with pytest.raises(UserError, match="hasn't come yet"):
        setup_page.save_profile(fx.data_root, "pa", {"display_name": "Test", "birth_date": AHEAD}, fx.cfg)
