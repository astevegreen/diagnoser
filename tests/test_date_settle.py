"""Reports that waited only for the order of their dates are read automatically once it is known (date_settle.py)."""

from __future__ import annotations

import json
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    date_settle, events, extract, reading_testset, review_files, review_form, review_queue, review_save,
    review_words, sending, setup_people, trust,
)
from diagnoser.contract import PROMPT_VERSION
from diagnoser.date_order import DAY_FIRST, MONTH_FIRST
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from test_date_order import MARCH, MAY, ORIGIN, PORT, _day, reports  # noqa: F401  (a fixture)

SAVED = {"display_name": "Person", "date_order": DAY_FIRST}


@pytest.fixture
def held(reports, monkeypatch):  # noqa: F811
    """A report of a lab a person has checked before, held only because its dates can be read both ways."""
    reports.verify(reports.add("2025-03-01"))
    reports.doc, reports.patch = reports.add(), monkeypatch
    assert reports.staged(reports.doc)["date_order"]["hold"] and reports.verified(reports.doc) is None

    monkeypatch.setattr(extract, "transcribe_cached", _kept_only)
    return reports


def _kept_only(transcriber, request, *a, **k):
    """`transcribe_cached` with a reader that fails the test if it is asked: a kept reply is still used."""
    from diagnoser import transcribe

    class Refuse:
        model = transcriber.model

        def transcribe(self, request):
            raise AssertionError("a model was asked")

    kept = isinstance(transcriber, extract.KeptReplies)  # that one refuses by itself, unpaid
    return transcribe.transcribe_cached(transcriber if kept else Refuse(), request, *a, **k)


def _rewrite(reports, doc, **new):  # noqa: F811
    path = review_files.staging_path(reports.root, "pa", doc)
    path.write_text(json.dumps(reports.staged(doc) | new), encoding="utf-8")


def _save(reports, order=DAY_FIRST) -> list[str]:  # noqa: F811
    read: list[str] = []
    setup_people.save_profile(reports.root, "pa", SAVED | {"date_order": order}, reports.fx.cfg, read)
    return read


@pytest.mark.parametrize(("order", "days"), [(DAY_FIRST, MARCH), (MONTH_FIRST, MAY)])
def test_a_saved_setting_reads_the_report_that_waited_for_it(held, order, days):
    assert _save(held, order) == [held.doc]
    rec = held.verified(held.doc)
    assert _day(rec) == days and rec["reading"] and not rec.get("verified_at")
    assert (rec["date_order"], rec["date_order_basis"]) == (order, "setting") and held.staged(held.doc)["status"] == "auto_read"
    assert (held.root / "verified" / "pa" / f"{held.doc}.json").exists() and not review_queue.queue(held.root, auto_read=True)


def test_a_verified_report_that_teaches_the_labs_order_reads_the_others(held):
    waiting = _second(held)
    review_save.verify(held.root, "pa", held.doc, held.form(held.doc), "desktop", cfg=held.fx.cfg)
    rec = held.verified(waiting)
    assert (rec["doc_date"], rec["date_order_basis"]) == ("2025-06-04", "lab") and rec["reading"]


def _second(held) -> str:
    """Another report of the lab, waiting for the same reason: the first one's staging, under its own document."""
    with pytest.MonkeyPatch.context() as m:
        from diagnoser import transcribe
        m.setattr(extract, "transcribe_cached", transcribe.transcribe_cached)
        doc = held.add("06/04/2025")
    assert held.verified(doc) is None
    return doc


# ---- every other gate -----------------------------------------------------------------------


def _off(r):
    r.fx.cfg.auto_read_digital_labs = False


def _draft(r):
    review_form.save_draft(r.root, "pa", r.doc, r.form(r.doc))


def _unqualified(r):
    trust.record_qualification(r.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=False)


def _new_checks(r):
    _rewrite(r, r.doc, checks_version="checks-v1")


def _before_the_unit_check(r):
    _rewrite(r, r.doc, checks_version="checks-v3")


def _old_prompt(r):
    _rewrite(r, r.doc, record=r.staged(r.doc)["record"] | {"extractor_version": "older+fake"})


def _checked_row(r):
    _rewrite(r, r.doc, checks=[{"table": "lab_results", "index": i, "page": 1, "kind": "value_not_on_row"} for i in (0, 1)])


def _unread(r):
    _rewrite(r, r.doc, unread_rows=[{"page": 1, "count": 1}])


def _wrong(r):
    _rewrite(r, r.doc, wrong_person=["pb"])


def _several_dates(r):
    fact = r.staged(r.doc)["date_order"]
    both = {MONTH_FIRST: ["2025-05-03", "2025-06-03"], DAY_FIRST: ["2025-03-05", "2025-03-06"]}
    _rewrite(r, r.doc, candidate_dates=both[MONTH_FIRST], date_order=fact | {"offered": both})


def _read_from_a_note(r):
    """Results read out of a document kept as a local note (note_reading.py): the owner checks those, whatever the dates say."""
    _rewrite(r, r.doc, reading={"at": "2025-06-01T09:00:00Z", "machine": "desktop", "before": {}, "carried": 1, "saw": {}})


def _hold_file(r, path):
    """A file that is there and can't be opened, as one held by a sync program."""
    real = type(path).read_text
    r.patch.setattr(type(path), "read_text", lambda self, *a, **k: (_ for _ in ()).throw(PermissionError(13, "held")) if self == path else real(self, *a, **k))


def _a_verified_file_held(r):
    """It may be the one that says the lab prints the other order."""
    path = r.root / "verified" / "pa" / f"{'e' * 16}.json"
    path.write_text("{}", encoding="utf-8")
    _hold_file(r, path)


def _a_waiting_file_held(r):
    """It may prove the lab's other order."""
    path = r.root / "staging" / "pa" / f"{'e' * 16}.json"
    path.write_text("{}", encoding="utf-8")
    _hold_file(r, path)


def _an_event_file_held(r):
    """It may hold the "Wrong value" that stopped the lab."""
    r.patch.setattr(events, "read_counted", lambda *a, **k: ([], 1))


def _another_author(r):
    assert sending.set_authors(r.root, {r.doc: "ai"}) == 1


def _dismissed(r):
    review_save.dismiss(r.root, "pa", r.doc, "desktop")


def _new_lab(r):
    _rewrite(r, r.doc, record=r.staged(r.doc)["record"] | {"facility": "Another Lab"})


def _no_range(r):
    record = r.staged(r.doc)["record"]
    rows = [{k: v for k, v in row.items() if not k.startswith("ref_")} for row in record["lab_results"]]
    _rewrite(r, r.doc, record=record | {"lab_results": rows})


def _name_never_compared(r):
    """Read by a version that didn't look at the name printed on it: nobody would be told if it were somebody else's."""
    staging = r.staged(r.doc)
    del staging["name_looked_at"]
    review_files.staging_path(r.root, "pa", r.doc).write_text(json.dumps(staging), encoding="utf-8")


def _moved_here_by_hand(r):
    _rewrite(r, r.doc, filed_by_hand=True)


def _checked_for_another(r):
    path = r.root / "verified" / "pb" / f"{r.doc}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")


def _name_listed_since(r):
    path = r.root / "private" / "identities.json"
    people = json.loads(path.read_text(encoding="utf-8"))
    people["profiles"]["pb"]["names"].append("Quillon Testperson")
    path.write_text(json.dumps(people), encoding="utf-8")


def _never_said(r):
    staging = r.staged(r.doc)
    del staging["checked_with"]
    review_files.staging_path(r.root, "pa", r.doc).write_text(json.dumps(staging), encoding="utf-8")


@pytest.mark.parametrize("gate", [_name_never_compared, _moved_here_by_hand, _checked_for_another, _off, _draft, _unqualified, _new_checks, _before_the_unit_check, _old_prompt, _checked_row, _unread, _wrong, _several_dates,
                                  _read_from_a_note, _a_verified_file_held, _a_waiting_file_held, _an_event_file_held, _another_author, _dismissed, _new_lab, _no_range])
def test_every_other_gate_still_holds_it(held, gate):
    gate(held)
    assert _save(held) == [] and held.verified(held.doc) is None
    assert held.staged(held.doc)["status"] != "auto_read"


@pytest.mark.parametrize("change", [_name_listed_since, _never_said])
def test_a_report_checked_before_the_privacy_list_changed_is_checked_again_from_its_file(held, change):
    """The name check and the order are made again on the original file, with the reply kept for it: no model is asked."""
    change(held)
    assert _save(held) == [held.doc]
    staging = held.staged(held.doc)
    assert staging["status"] == "auto_read" and staging["checked_with"] == date_settle.known_people(held.root)
    assert held.verified(held.doc)["reading"] and "waits_for" not in staging


def test_a_birth_date_saved_with_the_setting_is_looked_for_on_the_page_again(held):
    """The page may print that birth date, which would prove its order: a new look at the page tells."""
    read: list[str] = []
    setup_people.save_profile(held.root, "pa", SAVED | {"date_order": MONTH_FIRST, "birth_date": "1980-07-04"}, held.fx.cfg, read)
    assert read == [held.doc] and _day(held.verified(held.doc)) == MAY


def test_a_switch_on_a_report_checked_before_a_name_was_listed_keeps_the_order_the_person_gave(held):
    _name_listed_since(held)
    assert date_settle.switch(held.root, "pa", held.doc, DAY_FIRST, held.fx.cfg)[0] == held.doc
    rec = held.verified(held.doc)
    assert _day(rec) == MARCH and rec["date_order_basis"] == "person"


def test_a_switch_waits_when_the_new_check_asks_whose_paper_it_is(held, monkeypatch):
    """The person gave the order only: a doubt the new check raises about whose paper it is still waits for a person."""
    from diagnoser import whose_paper

    _name_listed_since(held)
    redo = extract.redo_from_kept

    def doubted(cfg, doc_id, model):
        done = redo(cfg, doc_id, model)
        staging = held.staged(doc_id)  # the page now prints a birth date that isn't this person's
        staging[whose_paper.FIELD] = {"why": [whose_paper.BIRTH_DATE], "like": [], "key": "k"}
        review_files.staging_path(held.root, "pa", doc_id).write_text(json.dumps(staging), encoding="utf-8")
        return done

    monkeypatch.setattr(extract, "redo_from_kept", doubted)
    assert date_settle.switch(held.root, "pa", held.doc, DAY_FIRST, held.fx.cfg) == []
    assert held.verified(held.doc) is None and held.staged(held.doc)["status"] == "staged"


@pytest.mark.parametrize("why", ["changed", "gone", "no reply"])
def test_a_report_that_cant_be_checked_again_waits_and_says_why(held, why):
    _name_listed_since(held)
    entry = json.loads((held.root / "private" / "inventory.json").read_text(encoding="utf-8"))
    if why == "no reply":
        staging = held.staged(held.doc)
        del staging["transcripts"]
        review_files.staging_path(held.root, "pa", held.doc).write_text(json.dumps(staging), encoding="utf-8")
    else:
        path = _original(held)
        path.write_bytes(path.read_bytes() + b"\n%changed") if why == "changed" else path.unlink()
    assert entry and _save(held) == [] and held.verified(held.doc) is None
    staging = held.staged(held.doc)
    assert staging["waits_for"] == date_settle.NOT_RECHECKED and staging["status"] == "staged"
    assert date_settle.WAITS[date_settle.NOT_RECHECKED] in held.screen(held.doc)["doc_checks"]


def _original(r):
    from diagnoser.inventory import Inventory

    entry = Inventory.load_or_empty(r.root / "private" / "inventory.json").entries[r.doc]
    return extract.locate(r.fx.cfg.raw_roots[entry.root], entry.path)


def test_a_staging_file_that_cant_be_written_leaves_nothing_behind(held, monkeypatch):
    before, write = held.staged(held.doc), extract.atomic_write_text

    def refuse(path, text):
        if "staging" in path.parts:
            raise PermissionError("locked")
        write(path, text)

    monkeypatch.setattr(extract, "atomic_write_text", refuse)
    assert date_settle.switch(held.root, "pa", held.doc, DAY_FIRST, held.fx.cfg) == []
    assert held.verified(held.doc) is None and held.staged(held.doc) == before


def test_auto_read_off_only_works_the_dates_out_again(held):
    _off(held)
    _save(held)
    assert _day(held.staged(held.doc)["record"]) == MARCH and held.staged(held.doc)["status"] == "staged"


def test_a_day_the_reader_gave_isnt_vouched_for_in_the_other_order(held):
    """The page prints 05/03/2025 and the reader gave one row's as 2025-05-03, which was only right month first."""
    staging = held.staged(held.doc)
    reads = [r for r in staging["date_reads"] if r["i"] != 1]
    _rewrite(held, held.doc, date_reads=reads)
    assert _save(held) == [] and held.verified(held.doc) is None
    assert _save(held, "") == []
    assert _save(held, MONTH_FIRST) == [held.doc]


def test_a_report_held_for_something_else_isnt_looked_at_again(held):
    _rewrite(held, held.doc, date_order=held.staged(held.doc)["date_order"] | {"hold": False, "basis": "setting"})
    assert _save(held) == [] and held.verified(held.doc) is None


# ---- the switch on Review ---------------------------------------------------------------------


class _Posted(HTMLParser):
    """What a browser posts of Review's form before anybody has typed."""

    def __init__(self, page: str):
        super().__init__()
        self.data, self.select, self.area = {}, None, None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "input" and a.get("name") and (a.get("type") not in ("checkbox", "radio") or "checked" in a):
            self.data[a["name"]] = a.get("value") or ("on" if a.get("type") == "checkbox" else "")
        elif tag == "select":
            self.select = a.get("name")
        elif tag == "option" and self.select and ("selected" in a or self.select not in self.data):
            self.data[self.select] = a.get("value") or ""
        elif tag == "textarea":
            self.area = a.get("name")
            self.data[self.area] = ""

    def handle_endtag(self, tag):
        self.select = None if tag == "select" else self.select
        self.area = None if tag == "textarea" else self.area

    def handle_data(self, data):
        if self.area:
            self.data[self.area] += data


def _client(r) -> TestClient:
    r.fx.ctx.save(r.fx.cfg)
    return TestClient(create_app(ServeState(ctx=r.fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _press(r, client, order=DAY_FIRST, **typed) -> str:
    page = client.get(f"/review/pa/{r.doc}").text
    form = _Posted(page[page.index(f'action="/review/pa/{r.doc}"'):]).data | {"action": f"read_{order}"} | typed
    got = client.post(f"/review/pa/{r.doc}", data=form, headers={"origin": ORIGIN})
    assert got.status_code == 303, got.text
    return got.headers["location"]


@pytest.mark.parametrize(("order", "days"), [(DAY_FIRST, MARCH), (MONTH_FIRST, MAY)])
def test_one_press_on_the_page_reads_it_and_teaches_the_lab(held, order, days):
    waiting = _second(held)
    assert _press(held, _client(held), order) == "/review?msg=order_auto_read"
    rec = held.verified(held.doc)
    assert _day(rec) == days and (rec["date_order"], rec["date_order_basis"]) == (order, "person") and rec["reading"]
    assert held.verified(waiting)["date_order_basis"] == "lab"


@pytest.mark.parametrize("typed", [{"lab-0-value_raw": "92"}, {"lab-0-drop": "on"}, {"doc_date": "2025-05-04"}, {"checked-lab_results": "on"}])
def test_a_press_beside_other_changes_is_a_review(held, typed):
    assert _press(held, _client(held), **typed).endswith("msg=order_applied")
    assert held.verified(held.doc) is None and held.staged(held.doc)["review"]


def test_a_press_on_a_report_another_gate_holds_is_a_review(held):
    _unread(held)
    assert _press(held, _client(held)).endswith("msg=order_applied")
    staging = held.staged(held.doc)
    assert held.verified(held.doc) is None and staging["review"] and _day(staging["record"]) == MAY  # the reading itself stays


def test_a_press_that_leaves_a_row_for_a_person_opens_the_document_again(held):
    _rewrite(held, held.doc, checks=[{"table": "lab_results", "index": 0, "page": 1, "kind": "value_not_on_row"}])
    assert _press(held, _client(held)) == f"/review/pa/{held.doc}?msg=order_auto_read_part"
    assert held.verified(held.doc)["reading"]


def test_a_switch_writes_nothing_for_a_document_that_isnt_held(held):
    assert date_settle.switch(held.root, "pa", held.doc, "sideways", held.fx.cfg) == []
    assert date_settle.switch(held.root, "pa", "f" * 16, DAY_FIRST, held.fx.cfg) == []


# ---- Setup --------------------------------------------------------------------------------------


def test_setup_says_how_many_reports_it_read(held):
    client = _client(held)
    client.post("/setup/profiles", data=SAVED | {"profile": "pa"}, headers={"origin": ORIGIN})
    assert held.verified(held.doc)["reading"]
    assert "1 report that waited only for the order of its dates was read automatically" in client.get("/setup").text


def test_a_new_person_can_be_given_the_order_their_papers_use(held):
    client = _client(held)
    assert 'id="add-date-order"' in client.get("/setup").text
    for order in (DAY_FIRST, ""):
        client.post("/setup/profiles/add", data={"display_name": "Quillon", "date_order": order}, headers={"origin": ORIGIN})
    text = (held.root / "private" / "profiles.toml").read_text(encoding="utf-8")
    assert text.count("date_order") == 1 and 'date_order = "day_first"' in text
    assert client.post("/setup/profiles/add", data={"display_name": "Quillon", "date_order": "sideways"}, headers={"origin": ORIGIN}).status_code == 422


# ---- a file rebuilt from the verified one -------------------------------------------------------


def test_a_lost_staging_file_keeps_the_order(held):
    _save(held)
    review_files.staging_path(held.root, "pa", held.doc).unlink()
    staging = review_files._staging_from_verified(held.root, "pa", held.doc)
    assert staging["record"]["date_order"] == DAY_FIRST
    review_form.save_draft(held.root, "pa", held.doc, held.form(held.doc))
    rec = held.verify(held.doc)
    assert _day(rec) == MARCH and (rec["date_order"], rec["date_order_basis"]) == (DAY_FIRST, "setting")


def test_the_page_says_that_the_order_was_in_doubt():
    assert "month first or day first" in review_words.DOC_CHECK_LABELS["date_order_unsure"]


# ---- a pair's reading test ----------------------------------------------------------------------


def test_the_second_readers_dates_are_judged_in_the_firsts_order():
    """The case prints days first and shows it only through its own dates, so both readers get the order of the page."""
    case = next(c for c in reading_testset.CASES if c.id == "day_first_date")
    request, words = reading_testset._request(case, PROMPT_VERSION)
    reply = {"doc_type": "lab_report", "facility": case.facility, "doc_date": case.doc_dates[0], "lab_results": list(case.truth), "measurements": []}
    assert reading_testset._judge(case, reply, request, words, reply) == ([], [], [])
    bad = reply | {"lab_results": [case.truth[0] | {"collected_at": "2025-01-02"}, *case.truth[1:]]}
    silent, caught, _ = reading_testset._judge(case, bad, request, words, reply)
    assert silent or caught
