"""What a checked paper says about a medicine and the list doesn't, asked plainly (medquestions.py): after Verify and on
Medications. Every person, medicine list and paper here is made up."""

from __future__ import annotations

import html
import re
from types import SimpleNamespace

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import dosetext, events, extract, inventory, issues, medications, reconcile, regimen, safety_drafts
from diagnoser import safety_rules as sf
from diagnoser.fixtures import SSN
from diagnoser.inventory import sha256_file
from diagnoser.serve.app import ServeState, create_app
from diagnoser.transcribe import FakeTranscriber

PORT = 8779
ORIGIN = f"http://127.0.0.1:{PORT}"
MET, FAM = "it-00000000000000a1", "it-00000000000000a2"
DAY = "2026-02-20"
ISSUE = "is-00000000000000a1"
KINDS = (*regimen.EVENT_KINDS, reconcile.ANSWERED)


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _put(fx, kind, ts, **f):
    events.append(fx.data_root, "pa", "desktop", events.new(kind, ts, **f))


def _item(fx, item_id, name, start="2026-01-05", dose=500, freq=None, stop=None):
    n = int(item_id[-2:], 16) % 60
    _put(fx, regimen.ADDED, f"2026-01-01T09:{n:02d}:00Z", item_id=item_id, name=name, item_kind="rx", ingredients=[name])
    if start:
        _put(fx, regimen.STARTED, f"2026-01-01T09:{n:02d}:01Z", item_id=item_id, date=start, precision="day", dose_amount=dose,
             dose_unit="mg" if dose else None, frequency=freq)
    if stop:
        _put(fx, regimen.STOPPED, f"2026-01-01T09:{n:02d}:02Z", item_id=item_id, date=stop, precision="day")


@pytest.fixture
def paper(fx):
    """`paper(*mentions)` stages a clinic note; `.verify()` checks it on Review as a person does."""
    client = _client(fx)
    confirm_settings(fx)
    made = []

    def make(*mentions, day=DAY):
        n = len(made)
        path = fx.cfg.raw_roots["pa1"] / "notes" / f"clinic{n}.md"
        path.parent.mkdir(exist_ok=True)
        path.write_text(f"# Clinic note {n}\nDate: {day}\n" + "\n".join(
            f"{m['name']} {m.get('dose') or ''} {m.get('sig') or ''}" for m in mentions) + "\n", encoding="utf-8", newline="\n")
        inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
        sha = sha256_file(path)
        rows = {"doc_type": "visit_note", "doc_date": day,
                "med_mentions": [{"line": i + 3, "name_raw": m["name"], "dose_raw": m.get("dose"), "sig_raw": m.get("sig"),
                                  "context": m.get("context", "med_list")} for i, m in enumerate(mentions)]}
        rep = extract.run_extract(fx.cfg, FakeTranscriber({sha: rows}), [sha[:16]])
        assert rep.staged == 1, rep.problems
        url = f"/review/pa/{sha[:16]}"
        made.append(url)

        def verify():
            page = client.get(url).text
            token = re.search(r'name="drawn_from" value="([^"]*)"', page)[1]
            r = client.post(url, data={"action": "verify", "authored_by": "provider", "drawn_from": token}, headers={"Origin": ORIGIN})
            assert r.status_code == 303, re.findall(r'role="alert">(.*?)</p>', r.text)
            return r.headers["location"]

        return SimpleNamespace(url=url, doc_id=sha[:16], verify=verify)

    make.fx, make.client = fx, client
    return make


def _form(page, action):
    """The fields a form of the page would send, as it is filled in."""
    body = next(f for f in re.findall(r"<form.*?</form>", page, re.S) if f'name="action" value="{action}"' in f)
    out = {}
    for tag in re.findall(r"<input[^>]*>", body):
        name, value = re.search(r'name="([^"]*)"', tag), re.search(r'value="([^"]*)"', tag)
        if name and 'type="checkbox"' not in tag:
            out[name[1]] = html.unescape(value[1]) if value else ""
    for name, options in re.findall(r'<select[^>]*name="([^"]*)"[^>]*>(.*?)</select>', body, re.S):
        chosen = re.search(r'value="([^"]*)" selected', options) or re.search(r'value="([^"]*)"', options)
        out[name] = chosen[1] if chosen else ""
    return out


def _send(paper, address, form, **changes):
    return paper.client.post(address, data=form | changes, headers={"Origin": ORIGIN})


def _log(fx):
    return medications.load(fx.data_root, "pa")


def _text(page):
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())


# ---- after Verify ------------------------------------------------------------------------------------------------


def test_a_new_dose_is_asked_right_after_verify_with_the_papers_date(paper):
    fx = paper.fx
    _item(fx, MET, "Metformin 500 mg", freq={"per_day": 2})
    doc = paper({"name": "Metformin", "dose": "1000 mg", "sig": "twice a day"})
    at = doc.verify()
    assert at == f"{doc.url}/medicines?was=verified"  # no medicine's name in the address
    before = events.read(fx.data_root, KINDS)
    page = paper.client.get(at).text
    assert ("This paper, dated 2026-02-20, says Metformin is 1000 mg twice a day. Your list says 500 mg twice a day. Is that your new dose?"
            in _text(page))
    for said in ("Yes, update my list", "No, keep my list", "Decide later"):
        assert said in page
    assert events.read(fx.data_root, KINDS) == before  # asking changes nothing
    form = _form(page, "reconcile_update")
    assert (form["date"], form["dose_amount"], form["dose_unit"], form["frequency"]) == (DAY, "1000", "mg", "twice a day")
    r = _send(paper, at, form)
    assert r.status_code == 303
    log = _log(fx)
    assert [(p["start_date"], p["stop_date"], p["dose_amount"]) for p in log.periods] == [("2026-01-05", DAY, 500.0), (DAY, None, 1000.0)]
    assert len(log.items) == 1  # changed, never listed twice
    (ev,) = [e for _, e in events.read(fx.data_root, (reconcile.ANSWERED,), "pa")]
    assert (ev["action"], ev["item_id"]) == ("update", MET)
    onward = paper.client.get(r.headers["location"])
    assert onward.status_code == 303 and onward.headers["location"].startswith("/review")  # asked once, then on
    assert "msg=rec_updated" in onward.headers["location"]
    assert "Metformin</strong>" not in paper.client.get("/medications?profile=pa").text.split('id="reconcile"')[1].split("</section>")[0]


def test_an_edited_date_is_kept_and_an_empty_one_is_never_today(paper):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    form = _form(paper.client.get(at).text, "reconcile_update")
    before = events.read(paper.fx.data_root, KINDS)
    r = _send(paper, at, form, date="", dose_amount="850")
    assert r.status_code == 422 and "give the date" in r.text and 'value="850"' in r.text  # what was typed stays
    assert events.read(paper.fx.data_root, KINDS) == before
    assert _send(paper, at, form, date="", date_partial="2026-02").status_code == 303
    assert _log(paper.fx).open[MET]["start_date"] == "2026-02"


def test_no_keeps_the_list_and_isnt_asked_again(paper, run):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    r = _send(paper, at, _form(paper.client.get(at).text, "reconcile_dismiss"))
    assert r.status_code == 303 and "msg=rec_dismissed" in r.headers["location"]
    assert [p["dose_amount"] for p in _log(paper.fx).periods] == [500.0]
    assert run(paper.fx.ctx, "rebuild")[0] == 0
    assert reconcile.open_rows(paper.fx.ctx.cache_db, paper.fx.data_root, "pa") == []


def test_decide_later_writes_nothing_and_leaves_it_on_home_and_medications(paper):
    _item(paper.fx, MET, "Metformin")
    _item(paper.fx, FAM, "Famotidine", dose=20)
    at = paper({"name": "Metformin", "dose": "1000 mg"}, {"name": "Famotidine", "dose": "40 mg"}).verify()
    page = paper.client.get(at).text
    assert "1 more question after this one" in _text(page)
    before = events.read(paper.fx.data_root, KINDS)
    later = html.unescape(re.search(r'href="([^"]*)">Decide later', page)[1])
    second = paper.client.get(later).text
    first_title, second_title = (re.search(r'<section id="medicine-question">\s*<h2>(.*?)</h2>', p)[1] for p in (page, second))
    assert {first_title, second_title} == {"Metformin", "Famotidine"}
    last = html.unescape(re.search(r'href="([^"]*)">Decide later', second)[1])
    assert paper.client.get(last).status_code == 303
    assert events.read(paper.fx.data_root, KINDS) == before
    assert "2 questions about your medicines to answer" in paper.client.get("/?profile=pa").text
    assert paper.client.get("/medications?profile=pa").text.count('value="reconcile_update"') == 2


def test_a_paper_that_agrees_asks_nothing(paper):
    _item(paper.fx, MET, "Metformin 500 mg", freq={"per_day": 2})
    assert "/medicines" not in paper({"name": "metformin", "dose": "500 mg", "sig": "twice daily"}).verify()


def test_a_stop_is_asked_with_the_papers_date(paper):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "context": "stopped"}).verify()
    page = paper.client.get(at).text
    assert "says Metformin was stopped. Your list says you still take it. Have you stopped it?" in _text(page)
    assert "The first day you no longer took it" in page
    form = _form(page, "reconcile_update")
    assert form["date"] == DAY
    assert _send(paper, at, form, stop_reason="cough").status_code == 303
    (p,) = _log(paper.fx).periods
    assert (p["stop_date"], p["stop_reason"]) == (DAY, "cough") and MET not in _log(paper.fx).open


def test_a_new_medicine_is_asked_and_goes_on_the_current_list(paper):
    at = paper({"name": "Famotidine 20 mg", "sig": "once daily", "context": "started"}).verify()
    page = paper.client.get(at).text
    assert "says you started Famotidine, 20 mg once a day. It isn’t on your list. Do you take it now?" in _text(page)
    form = _form(page, "reconcile_add")
    assert (form["name"], form["dose_amount"], form["dose_unit"], form["date"], form["item_kind"]) == ("Famotidine", "20", "mg", DAY, "")
    assert _send(paper, at, form).status_code == 422  # what kind it is, the paper doesn't say
    assert _send(paper, at, form, item_kind="otc").status_code == 303
    log = _log(paper.fx)
    assert [(log.items[k]["name_entered"], p["start_date"], p["dose_amount"]) for k, p in log.open.items()] == [("Famotidine", DAY, 20.0)]


def test_a_paper_that_only_lists_a_medicine_gives_no_start_date(paper):
    at = paper({"name": "Famotidine", "dose": "20 mg"}).verify()
    form = _form(paper.client.get(at).text, "reconcile_add")
    assert form["date"] == ""
    assert _send(paper, at, form, item_kind="otc").status_code == 303
    (p,) = _log(paper.fx).open.values()
    assert (p["start_date"], p["start_precision"]) == (None, "unknown")  # taken now, since a day nobody knows


def test_a_stopped_medicine_that_isnt_listed_is_added_as_past(paper):
    at = paper({"name": "Famotidine", "context": "stopped"}).verify()
    page = paper.client.get(at).text
    assert "Do you want to add it as a medicine you took before?" in page
    form = _form(page, "reconcile_add")
    assert _send(paper, at, form, item_kind="otc").status_code == 303
    log = _log(paper.fx)
    assert not log.open and [p["stop_date"] for p in log.periods] == [DAY]


@pytest.mark.parametrize("name", ["Metformin 1000 mg", "metformin 1000", "METFORMIN HCL 1000 mg tablet"])
def test_another_strength_is_never_offered_as_a_second_medicine(paper, name):
    _item(paper.fx, MET, "Metformin 500 mg")
    page = paper.client.get(paper({"name": name, "dose": "1000 mg"}).verify()).text
    assert 'value="reconcile_update"' in page and 'value="reconcile_add"' not in page


def test_a_dose_the_list_lacks_is_asked(paper):
    _item(paper.fx, FAM, "lisinopril 10", dose=None)
    at = paper({"name": "Lisinopril", "dose": "5 mg"}).verify()
    page = paper.client.get(at).text
    assert "says Lisinopril is 5 mg. Your list doesn’t give a dose for it. Is that the dose you take now?" in _text(page)


def test_a_medicine_listed_but_not_started_or_stopped_is_asked_about(paper):
    _item(paper.fx, MET, "Metformin", start=None)
    _item(paper.fx, FAM, "Famotidine", dose=20, stop="2026-02-01")
    at = paper({"name": "Metformin", "dose": "500 mg"}, {"name": "Famotidine", "dose": "20 mg"}).verify()
    both = _text(paper.client.get(at).text) + _text(paper.client.get(at + "&later=1").text)
    assert "doesn’t say that you take it. Do you take it now?" in both
    assert "Your list says you stopped it (2026-02-01). Are you taking it again now?" in both
    form = _form(paper.client.get(at).text, "reconcile_update")
    assert form["date"] == ""  # the paper only lists it
    assert _send(paper, at, form).status_code == 303
    assert len(_log(paper.fx).open) == 1


def test_an_earlier_start_is_asked_and_corrects_the_date(paper):
    _item(paper.fx, MET, "Metformin", start="2026-02-25")
    at = paper({"name": "Metformin", "dose": "500 mg", "context": "started"}).verify()
    page = paper.client.get(at).text
    assert "Your list says you started it later, on 2026-02-25. Did you start it earlier than your list says?" in _text(page)
    assert _send(paper, at, _form(page, "reconcile_update")).status_code == 303
    assert [p["start_date"] for p in _log(paper.fx).periods] == [DAY]


def test_a_dose_before_the_latest_change_has_no_yes(paper):
    _item(paper.fx, MET, "Metformin")
    _put(paper.fx, regimen.CHANGED, "2026-03-02T09:00:00Z", item_id=MET, date="2026-03-01", precision="day", dose_amount=850, dose_unit="mg")
    page = paper.client.get(paper({"name": "Metformin", "dose": "1000 mg"}).verify()).text
    assert "For that day, your list says 500 mg." in _text(page)
    assert 'value="reconcile_update"' not in page and "Keep my list as it is" in page and f"#med-{MET}" in page


def test_a_dose_the_paper_leaves_unclear_is_left_empty(paper):
    _item(paper.fx, MET, "Metformin")
    page = paper.client.get(paper({"name": "Metformin", "dose": "750-1000 mg", "sig": "daily"}).verify()).text
    form = _form(page, "reconcile_update")
    assert (form["dose_amount"], form["dose_unit"], form["frequency"]) == ("", "", "")
    assert "750-1000 mg, daily" in page


def test_how_often_differing_alone_is_asked(paper):
    _item(paper.fx, MET, "Metformin", freq={"per_day": 1})
    page = paper.client.get(paper({"name": "Metformin", "dose": "500 mg", "sig": "twice a day"}).verify()).text
    assert "says Metformin is 500 mg twice a day. Your list says 500 mg once a day." in _text(page)


def test_two_papers_that_say_the_same_are_one_question(paper):
    _item(paper.fx, MET, "Metformin")
    paper({"name": "Metformin", "dose": "1000 mg"}, day="2026-02-01").verify()
    at = paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    page = paper.client.get("/medications?profile=pa").text
    assert page.count('value="reconcile_update"') == 1 and "dated 2026-02-20" in page
    _send(paper, at.split("/medicines")[0].replace("/review", "/medications").rsplit("/", 1)[0], _form(page, "reconcile_dismiss"))
    assert reconcile.open_rows(paper.fx.ctx.cache_db, paper.fx.data_root, "pa") == []


def test_a_question_that_changed_or_was_sent_twice_writes_nothing_more(paper):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "dose": "1000 mg"}).verify()
    form = _form(paper.client.get(at).text, "reconcile_update")
    before = events.read(paper.fx.data_root, KINDS)
    assert _send(paper, at, form, asked="stop").status_code == 422
    assert events.read(paper.fx.data_root, KINDS) == before
    assert _send(paper, at, form).status_code == 303
    after = events.read(paper.fx.data_root, KINDS)
    assert _send(paper, at, form).status_code == 303
    assert events.read(paper.fx.data_root, KINDS) == after


def test_an_identifier_typed_into_an_answer_is_refused_and_not_shown_again(paper):
    _item(paper.fx, MET, "Metformin")
    at = paper({"name": "Metformin", "context": "stopped"}).verify()
    r = _send(paper, at, _form(paper.client.get(at).text, "reconcile_update"), stop_reason=f"see {SSN}")
    assert SSN not in r.text and MET in _log(paper.fx).open


def test_a_failed_refresh_after_verify_goes_on_as_before(paper, monkeypatch):
    from diagnoser import rebuild
    from diagnoser.errors import UserError

    _item(paper.fx, MET, "Metformin")
    doc = paper({"name": "Metformin", "dose": "1000 mg"})

    def refuse(*a, **k):
        raise UserError("not now")

    monkeypatch.setattr(rebuild, "run_rebuild", refuse)
    assert "/medicines" not in doc.verify()


# ---- red flags ---------------------------------------------------------------------------------------------------


def _rule(fx, rule_id="sr-fq-start"):
    d = next(d for d in safety_drafts.DRAFTS if d.draft_id == rule_id)
    r = safety_drafts.resolve(d, {c.choice_id: c.options[0].option_id for c in d.choices}, {}, False)
    _put(fx, issues.REPORTED, "2025-12-01T12:00:00Z", issue_id=ISSUE, issue="Zindle")
    _put(fx, sf.ACCEPTED, "2026-01-01T12:00:00Z", **r)
    _put(fx, issues.CHECKIN, "2026-01-05T12:00:00Z", issue_id=ISSUE, local_date="2026-01-05", signs=["tendon_new"])


def _hits(fx):
    return [h["rule_id"] for h in issues.load(fx.data_root, "pa").open_hits("pa")]


def test_a_yes_to_a_new_medicine_raises_its_red_flag_and_says_so(paper):
    _rule(paper.fx)
    at = paper({"name": "Ciprofloxacin", "dose": "500 mg", "context": "started"}).verify()
    assert _hits(paper.fx) == []  # a paper alone raises nothing: the person hasn't said they take it
    r = _send(paper, at, _form(paper.client.get(at).text, "reconcile_add"), item_kind="rx")
    assert _hits(paper.fx) == ["sr-fq-start.start"] and "msg=rec_added_flag" in r.headers["location"]


def test_a_yes_to_taking_a_listed_medicine_raises_its_red_flag_and_a_no_doesnt(paper):
    _rule(paper.fx)
    _item(paper.fx, MET, "Ciprofloxacin", start=None)
    at = paper({"name": "Ciprofloxacin", "dose": "500 mg"}).verify()
    r = _send(paper, at, _form(paper.client.get(at).text, "reconcile_update"))
    assert _hits(paper.fx) == ["sr-fq-start.start"] and "msg=rec_updated_flag" in r.headers["location"]


@pytest.mark.parametrize("action,context", [("reconcile_update", "stopped"), ("reconcile_update", "med_list"), ("reconcile_dismiss", "stopped")])
def test_answers_leave_a_raised_red_flag_and_add_none(paper, action, context):
    _rule(paper.fx)
    _put(paper.fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MET, name="Ciprofloxacin", item_kind="rx", ingredients=[])
    _put(paper.fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MET, date="2026-01-06", precision="day", dose_amount=500, dose_unit="mg")
    assert _hits(paper.fx) == ["sr-fq-start.start"]
    at = paper({"name": "Ciprofloxacin", "context": context, **({"dose": "250 mg"} if context != "stopped" else {})}).verify()
    r = _send(paper, at, _form(paper.client.get(at).text, action))
    assert r.status_code == 303 and "_flag" not in r.headers["location"]
    assert _hits(paper.fx) == ["sr-fq-start.start"]


def _rename(paper, item, name):
    return _send(paper, "/medications/pa", {"action": "rename", "item_id": item, "name": name})


def test_a_corrected_name_keeps_the_red_flag_it_raised(paper):
    _rule(paper.fx)
    _put(paper.fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MET, name="Ciprofloxacin 250 mg", item_kind="rx", ingredients=["Ciprofloxacin 250 mg"])
    _put(paper.fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MET, date="2026-01-06", precision="day")
    assert _hits(paper.fx) == ["sr-fq-start.start"]
    assert "msg=med_renamed" in _rename(paper, MET, "Zindlefloxin").headers["location"]
    assert _hits(paper.fx) == ["sr-fq-start.start"]
    item = _log(paper.fx).items[MET]
    assert item["former_names"] == ["Ciprofloxacin 250 mg"] and item["rxcui_ingredients"][0]["aka"] == ["Ciprofloxacin 250 mg"]


def test_a_corrected_name_raises_what_the_wrong_one_hid(paper):
    _rule(paper.fx)
    _put(paper.fx, regimen.ADDED, "2026-01-06T09:00:00Z", item_id=MET, name="Ciproflxacin", item_kind="rx", ingredients=["Ciproflxacin"])
    _put(paper.fx, regimen.STARTED, "2026-01-06T09:00:01Z", item_id=MET, date="2026-01-06", precision="day")
    assert _hits(paper.fx) == []
    assert "msg=med_renamed_flag" in _rename(paper, MET, "Ciprofloxacin").headers["location"]
    assert _hits(paper.fx) == ["sr-fq-start.start"]


def test_another_medicines_corrected_name_raises_nothing(paper):
    _rule(paper.fx)
    _item(paper.fx, MET, "Metformin 500 mg", start="2026-01-06")
    assert "_flag" not in _rename(paper, MET, "Metformin").headers["location"]
    assert _hits(paper.fx) == []


# ---- a corrected name --------------------------------------------------------------------------------------------


def test_a_corrected_name_keeps_the_history_and_still_matches_the_papers(paper, run):
    fx = paper.fx
    _item(fx, MET, "Metformin 500 mg")
    paper({"name": "Metformin", "dose": "500 mg"}).verify()
    before = _log(fx).periods
    assert _rename(paper, MET, "Glucoform").status_code == 303
    log = _log(fx)
    assert log.items[MET]["name_entered"] == "Glucoform" and log.periods == before
    assert run(fx.ctx, "rebuild")[0] == 0
    assert reconcile.open_rows(fx.ctx.cache_db, fx.data_root, "pa") == []  # the earlier name still finds it
    page = paper.client.get("/medications?profile=pa").text
    assert "Earlier name: Metformin 500 mg." in page


@pytest.mark.parametrize("name,why", [("", "give the item a name"), ("Metformin", "already its name"), ("famotidine", "already has that name"),
                                      (f"Metformin {SSN}", "an identifier is in what you typed")])
def test_a_name_that_cant_be_used_is_refused(paper, name, why):
    _item(paper.fx, MET, "Metformin")
    _item(paper.fx, FAM, "Famotidine", dose=20)
    r = _rename(paper, MET, name)
    assert r.status_code == 422 and why in r.text and SSN not in r.text
    assert _log(paper.fx).items[MET]["name_entered"] == "Metformin"


# ---- adding by hand ----------------------------------------------------------------------------------------------


def _add(paper, **form):
    return _send(paper, "/medications/pa", {"action": "add", "item_kind": "rx"} | form)


def test_the_add_form_asks_whether_it_is_taken_now(paper):
    page = paper.client.get("/medications?profile=pa").text
    form = page.split('id="add"')[1]
    assert "Are you taking this now?" in form and re.search(r'name="taking_now" value="yes" required', form)
    assert "dose not given" in form.split('name="dose_amount"')[0]  # what leaving it empty costs


def test_one_taken_now_is_on_the_current_list_even_with_no_date_or_dose(paper):
    assert _add(paper, name="Atorvastatin", taking_now="yes").status_code == 303
    (p,) = _log(paper.fx).open.values()
    assert (p["start_date"], p["start_precision"], p["dose_amount"]) == (None, "unknown", None)
    page = paper.client.get("/medications?profile=pa").text
    assert "Nothing is being taken" not in page and "not marked as taken" not in page


def test_one_taken_before_is_past_and_one_not_begun_is_named_as_not_taken(paper):
    assert _add(paper, name="Atorvastatin", taking_now="past").status_code == 303
    log = _log(paper.fx)
    assert not log.open and [(p["stop_date"], p["stop_precision"]) for p in log.periods] == [(None, "unknown")]
    assert _add(paper, name="Famotidine", taking_now="no").status_code == 303
    assert "On your list, but not marked as taken: Famotidine" in _text(paper.client.get("/medications?profile=pa").text)


@pytest.mark.parametrize("form,why", [
    ({"taking_now": "yes", "stop_date": "2026-02-01"}, "you take it now, but also"),
    ({"taking_now": "yes", "plan_from_1": "2020-01-01", "plan_to_1": "2020-01-05"}, "have ended"),
    ({"taking_now": "no", "date": "2026-02-01"}, "started it, but gave"),
    ({"taking_now": "no", "dose_amount": "5", "dose_unit": "mg"}, "a dose is saved with its start"),
])
def test_answers_that_dont_fit_together_are_refused_and_kept_on_the_form(paper, form, why):
    r = _add(paper, name="Atorvastatin", **form)
    assert r.status_code == 422 and why in _text(r.text) and 'value="Atorvastatin"' in r.text
    assert not _log(paper.fx).items


def test_a_strength_in_the_name_is_offered_as_the_dose_never_saved_silently(paper):
    r = _add(paper, name="Famotidine 20 mg", taking_now="yes")
    assert r.status_code == 422 and "holds a strength: 20 mg. Is that the dose you take each time?" in _text(r.text)
    assert not _log(paper.fx).items
    said = {"name": "Famotidine 20 mg", "strength_asked": "Famotidine 20 mg", "taking_now": "yes"}
    assert _add(paper, **said, name_strength="yes").status_code == 303
    (item,), (p,) = _log(paper.fx).items.values(), _log(paper.fx).open.values()
    assert (item["name_entered"], p["dose_amount"], p["dose_unit"]) == ("Famotidine", 20.0, "mg")


def test_a_strength_that_isnt_the_dose_leaves_the_name_as_typed(paper):
    assert _add(paper, name="Famotidine 20 mg", taking_now="yes", strength_asked="Famotidine 20 mg", name_strength="no").status_code == 303
    (item,), (p,) = _log(paper.fx).items.values(), _log(paper.fx).open.values()
    assert (item["name_entered"], p["dose_amount"]) == ("Famotidine 20 mg", None)


def test_a_yes_about_one_name_doesnt_count_for_another(paper):
    r = _add(paper, name="Famotidine 40 mg", taking_now="yes", strength_asked="Famotidine 20 mg", name_strength="yes")
    assert r.status_code == 422 and not _log(paper.fx).items


def test_the_stop_date_says_what_it_means(paper):
    _item(paper.fx, MET, "Metformin")
    page = paper.client.get("/medications?profile=pa").text
    assert "Last taken before" not in page
    stop = page.split('value="stop"')[1].split("</form>")[0]
    assert "Date you stopped" in stop and "The first day you no longer took it" in stop


# ---- what a text says outright -----------------------------------------------------------------------------------


@pytest.mark.parametrize("name,parts", [
    ("Famotidine 20 mg", ("Famotidine", "20", "mg")), ("lisinopril 10", ("lisinopril", "10", "")), ("Omega 3", ("Omega 3", "", "")),
    ("Vitamin B12", ("Vitamin B12", "", "")), ("Vitamin D3 1,000 IU", ("Vitamin D3", "1000", "IU")), ("Percocet 5/325 mg", ("Percocet", "", "")),
    ("Insulin glargine 100 units/mL", ("Insulin glargine", "", "")), ("5 mg", ("5 mg", "", "")),
])
def test_a_name_and_its_strength(name, parts):
    assert dosetext.split_name(name) == parts


@pytest.mark.parametrize("dose,sig,amount,often", [
    ("1000 mg", "twice a day", ("1000", "mg"), {"per_day": 2}), ("88 mcg", "once daily", ("88", "mcg"), {"per_day": 1}),
    ("500 mg", "take 2 tablets twice daily", ("", ""), {"per_day": 2}), ("10-20 mg", None, ("", ""), None),
    ("5 mg", "daily", ("5", "mg"), None), ("5 mg", "every 8 hours", ("5", "mg"), None), ("20 mg", "as needed, up to twice a day", ("20", "mg"), None),
])
def test_only_what_is_stated_outright_is_filled_in(dose, sig, amount, often):
    assert (dosetext.stated(dose, sig), dosetext.often(dose, sig)) == (amount, often)


def test_the_same_medicine_picker_starts_empty_so_one_press_never_links_another_medicine(paper):
    _item(paper.fx, FAM, "Famotidine")
    page = paper.client.get(paper({"name": "Lisinopril", "dose": "10 mg", "context": "started"}).verify()).text
    picker = page.split('name="item_id"')[1].split("</select>")[0]
    assert picker.startswith(' required><option value="">Choose one</option>') and "selected" not in picker


def test_a_corrected_name_keeps_the_earlier_one_even_with_no_ingredient_listed():
    log = regimen.Log()
    log.apply("pa", {"kind": regimen.ADDED, "item_id": MET, "name": "Metfromin", "item_kind": "rx"})
    log.apply("pa", {"kind": regimen.RENAMED, "item_id": MET, "name": "Metformin", "ingredients": ["Metformin"]})
    item = log.items[MET]
    assert item["former_names"] == ["Metfromin"]
    assert item["rxcui_ingredients"] == [{"name": "Metformin", "rxcui": None, "aka": ["Metfromin"]}]


def test_a_start_after_the_name_was_corrected_still_raises_the_earlier_names_red_flag(paper):
    _rule(paper.fx)
    _item(paper.fx, MET, "Ciprofloxacin", start=None)
    _put(paper.fx, regimen.RENAMED, "2026-01-06T09:00:00Z", item_id=MET, name="Zindlefloxin", ingredients=["Zindlefloxin"])
    assert _hits(paper.fx) == []
    _put(paper.fx, regimen.STARTED, "2026-01-07T09:00:00Z", item_id=MET, date="2026-01-07", precision="day")
    assert _hits(paper.fx) == ["sr-fq-start.start"]
