"""A second model for auto-read: its setting, when a run asks it, what it may promote, and the pair's reading test (v2 plan 3.2)."""

from __future__ import annotations

import copy
import html
import json
import re
import sqlite3
from dataclasses import replace
from types import SimpleNamespace

import pytest

from diagnoser import (
    cli, date_settle, events, extract, inventory, keystore, reading_testset, review_form, review_mask,
    review_preview, review_save, review_screen, rowkey, sending, setup_papers, setup_people, setup_reading,
    setup_reading_test, textdoc, transcribe, trust,
)
from diagnoser.config import ConfigError, MachineConfig, same_model
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.pdflib import pymupdf
from diagnoser.rebuild import run_rebuild
from diagnoser.transcribe import READER, SECOND_READER_SLOT, FakeTranscriber, GeminiError
from test_auto_read_setup import _start, tfx  # noqa: F401  (a fixture)
from conftest import confirm_settings
from test_reading_testset import _perfect, _reader
from test_setup_task_failures import fake_keyring  # noqa: F401  (a fixture)
from test_trust_consumers import POST, _client, _reviewed_seed

FIRST, SECOND = transcribe.DEFAULT_MODEL, "gemini-test-second"
REPLY = {
    "doc_type": "lab_report", "doc_date": "03/14/2026", "facility": "SynthLab",
    "lab_results": [
        {"page": 1, "analyte": "Glucose", "value": "91", "unit": "mg/dL", "ref_range": "70-99", "collected_at": "03/14/2026"},
        {"page": 1, "analyte": "Ferritin", "value": "45", "unit": "ng/mL", "collected_at": "03/14/2026"},
    ],
}


def _lab_pdf(path, name="Ferritin   45   ng/mL", day="03/14/2026") -> None:
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        for i, line in enumerate(("SynthLab", "Patient: Quillon Testperson", f"Collected: {day}", "Glucose   91   mg/dL   70-99", name)):
            page.insert_text((40, 72 + 22 * i), line, fontsize=10)
        doc.save(path)


def _qualify(root, second=None, passed=True) -> None:
    pair = {"second_reader": READER, "second_model": second} if second else {}
    trust.record_qualification(root, reader=READER, model=FIRST, prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION,
                               passed=passed, test_set=reading_testset.TEST_SET, **pair)


@pytest.fixture
def lab(fx):
    """One lab report, inventoried, holding a row with a range and one without; the lab reviewed before; both models passed."""
    path = fx.files["digital"].with_name("synthetic-ferritin.pdf")
    _lab_pdf(path)
    fx.files["ferritin"] = path
    _reviewed_seed(fx.data_root)
    _qualify(fx.data_root)
    _qualify(fx.data_root, SECOND)
    cfg = fx.ctx.load()
    cfg.auto_read_digital_labs, cfg.second_model = True, SECOND
    fx.ctx.save(cfg)
    fx.cfg = fx.ctx.load()
    inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
    return fx


def _doc(fx) -> str:
    return sha256_file(fx.files["ferritin"])[:16]


def _model(fx, reply=REPLY, model=FIRST) -> FakeTranscriber:
    return FakeTranscriber({sha256_file(fx.files["ferritin"]): reply}, model=model)


def _read(fx, second, cfg=None, first=None, **kw):
    return extract.run_extract(cfg or fx.cfg, first or _model(fx), [_doc(fx)], second_transcriber=second, **kw)


def _verified(fx) -> dict | None:
    path = fx.data_root / "verified" / "pa" / f"{_doc(fx)}.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def _staging(fx) -> dict:
    return json.loads((fx.data_root / "staging" / "pa" / f"{_doc(fx)}.json").read_text(encoding="utf-8"))


def _loaded(fx) -> list[tuple[str, str]]:
    """The document's rows that count, after a rebuild."""
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    try:
        return conn.execute("SELECT analyte_raw, trust FROM lab_results WHERE doc_id = ? ORDER BY analyte_raw", (_doc(fx),)).fetchall()
    finally:
        conn.close()


GLUCOSE, FERRITIN = ("Glucose", trust.AUTO_READ), ("Ferritin", trust.AUTO_READ)


# ---- the setting --------------------------------------------------------------------------


def test_the_second_model_is_empty_by_default_and_checked():
    assert MachineConfig().second_model == "" and MachineConfig.from_toml(MachineConfig().to_toml()).second_model == ""
    assert MachineConfig.from_toml(MachineConfig(second_model=SECOND).to_toml()).second_model == SECOND
    for bad in ('"claude-something"', '"gemini-"', '"gemini-x y"', '"models/gemini-x"', "3"):
        with pytest.raises(ConfigError, match="second_model"):
            MachineConfig.from_toml(f"[extract]\nsecond_model = {bad}\n")
    same = MachineConfig.from_toml(f'[extract]\nsecond_model = "{FIRST}"\n')  # an update may move the app to it: still starts
    assert transcribe.second_model(same) == "" and cli.make_second_transcriber(same) is None
    assert cli.make_second_transcriber(MachineConfig()) is None
    assert cli.make_second_transcriber(MachineConfig(second_model=SECOND)).model == SECOND


def test_setup_saves_the_second_model_and_refuses_a_wrong_one(fx):
    _state, client = _client(fx)
    page = html.unescape(client.get("/setup").text)
    assert 'name="second_model" value=""' in page and "all its pages go a second time" in page and "costs more" in page
    for bad, said in ((FIRST, "already reads with"), ("another-model", "another Gemini model")):
        r = client.post("/setup/auto-read", data={"second_model": bad, "auto_read_digital_labs": "on"}, headers=POST)
        assert r.status_code == 422 and said in html.unescape(r.text)
        assert fx.ctx.load().second_model == "" and not fx.ctx.load().auto_read_digital_labs
    _qualify(fx.data_root)
    r = client.post("/setup/auto-read", data={"second_model": f" {SECOND.title()} ", "auto_read_digital_labs": "on"}, headers=POST)
    assert r.headers["location"] == "/setup?msg=auto_read_second_untested#auto-read" and fx.ctx.load().second_model == SECOND
    assert "nothing is sent to the second model yet" in client.get("/setup?msg=auto_read_second_untested").text
    assert 'id="second-model-waiting"' in client.get("/setup").text
    _qualify(fx.data_root, SECOND)
    assert 'id="second-model-waiting"' not in client.get("/setup").text
    client.post("/setup/auto-read", data={"auto_read_digital_labs": "on"}, headers=POST)  # a form without the box leaves it
    assert fx.ctx.load().second_model == SECOND
    client.post("/setup/auto-read", data={"second_model": "", "auto_read_digital_labs": "on"}, headers=POST)
    assert fx.ctx.load().second_model == ""
    cfg = fx.ctx.load()  # an update moved the app to the owner's second model: auto-read can still be switched off
    cfg.second_model = FIRST
    fx.ctx.save(cfg)
    assert "isn't used as a second one" in html.unescape(client.get("/setup").text)
    client.post("/setup/auto-read", data={"second_model": FIRST}, headers=POST)
    assert not fx.ctx.load().auto_read_digital_labs


# ---- what agreeing means ------------------------------------------------------------------


def _rec(*rows, **doc) -> dict:
    return {"doc_type": "lab_report", "doc_date": "2026-03-14", "facility": "SynthLab", "lab_results": list(rows)} | doc


def _row(name="Ferritin", value=45.0, **more) -> dict:
    return {"page": 1, "analyte_raw": name, "value_raw": f"{value:g}", "value_num": value, "unit_raw": "ng/mL"} | more


def test_rows_agree_by_what_they_say_wherever_they_stand():
    first = _rec(_row(), _row("Iron", 80.0))
    assert trust.agreed_rows(first, _rec(_row("IRON", 80.0), _row(" ferritin", collected_at="2026-03-14"))) == [["lab_results", 0], ["lab_results", 1]]


@pytest.mark.parametrize("second", [
    _rec(),
    _rec(_row(value=54.0)),
    _rec(_row(unit_raw="NG/mL")),
    _rec(_row(unit_raw=None)),
    _rec(_row(page=2)),
    _rec(_row(ref_high=300.0, ref_text="<300")),
    _rec(_row(comparator="<")),
    _rec(_row(flag="H")),
    _rec(_row(specimen="Urine")),
    _rec(_row(collected_at="2026-03-13")),
    _rec(_row(), doc_date="2026-03-13"),
    _rec(_row(), _row(value=54.0)),
    _rec(_row(), _row()),
    _rec(_row(), facility="Another Lab"),
    _rec(_row(), doc_type="letter"),
    {"doc_type": "lab_report", "facility": "SynthLab", "measurements": [_row()]},
])
def test_any_difference_is_no_agreement(second):
    assert trust.agreed_rows(_rec(_row()), second) == []


# ---- a run --------------------------------------------------------------------------------


def test_a_row_without_a_range_counts_once_the_second_model_reads_it_alike(lab):
    swapped = REPLY | {"lab_results": REPLY["lab_results"][::-1]}
    first, second = _model(lab), _model(lab, swapped, SECOND)
    rep = _read(lab, second, first=first)
    assert (rep.auto_read, rep.second_read, rep.second_failed) == (1, 1, 0), rep.problems
    [asked], [again] = first.calls, second.calls
    assert again == asked and again.hint is None and again.media_resolution is None  # what the pair was tested on
    reading = _verified(lab)["reading"]
    assert (reading["second_reader"], reading["second_model"]) == (READER, SECOND)
    assert reading["second_reader_agreed"] == [["lab_results", 0], ["lab_results", 1]]
    assert _loaded(lab) == [FERRITIN, GLUCOSE]
    kept = _staging(lab)["transcripts"]
    assert (kept["main"]["model"], kept[SECOND_READER_SLOT]["model"]) == (FIRST, SECOND)
    assert "1 document(s) also read by the second model." in "\n".join(extract.summary(rep))


def _day_first(lab) -> dict:
    """The lab's report with its dates printed day first, as its owner says they usually are, and a reply that copies them."""
    path = lab.data_root / "private" / "profiles.toml"
    path.write_text(path.read_text(encoding="utf-8").replace("[profiles.pa]\n", '[profiles.pa]\ndate_order = "day_first"\n', 1), encoding="utf-8")
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        for i, line in enumerate(("SynthLab", "Collected: 05/03/2025", "Glucose   91   mg/dL   70-99", "Ferritin   45   ng/mL")):
            page.insert_text((40, 72 + 22 * i), line, fontsize=10)
        doc.save(lab.files["ferritin"])
    inventory.write(lab.cfg, inventory.scan(lab.cfg).inventory)
    return _printed("05/03/2025")


def _printed(*days) -> dict:
    """REPLY with these dates: the document's, then each row's when they differ."""
    days = days if len(days) > 1 else days * 3
    return REPLY | {"doc_date": days[0], "lab_results": [r | {"collected_at": d} for r, d in zip(REPLY["lab_results"], days[1:], strict=True)]}


def test_two_right_readers_agree_on_a_report_that_prints_days_first(lab):
    reply = _day_first(lab)
    _read(lab, _model(lab, reply, SECOND), first=_model(lab, reply))
    rec = _verified(lab)
    assert {r["collected_at"] for r in rec["lab_results"]} == {"2025-03-05"} and rec["date_order"] == "day_first"
    assert rec["reading"]["second_reader_agreed"] == [["lab_results", 0], ["lab_results", 1]]
    assert _loaded(lab) == [FERRITIN, GLUCOSE]


@pytest.mark.parametrize("other", ["03/05/2025", "2025-05-03", "14/03/2025"])
def test_readers_who_copy_another_date_dont_agree_on_that_row(lab, other):
    reply = _day_first(lab)
    _read(lab, _model(lab, _printed("05/03/2025", "05/03/2025", other), SECOND), first=_model(lab, reply))
    rec = _verified(lab)
    assert rec["reading"]["second_reader_agreed"] == [["lab_results", 0]] and rec["date_order"] == "day_first"
    assert _loaded(lab) == [GLUCOSE]


def test_a_second_run_uses_both_kept_replies(lab):
    _read(lab, _model(lab, model=SECOND))
    (lab.data_root / "verified" / "pa" / f"{_doc(lab)}.json").unlink()
    first, second = _model(lab), _model(lab, model=SECOND)
    assert _read(lab, second, first=first).auto_read == 1 and first.calls == second.calls == []


def test_a_different_value_leaves_the_row_held(lab):
    reply = copy.deepcopy(REPLY)
    reply["lab_results"][1]["value"] = "54"
    rep = _read(lab, _model(lab, reply, SECOND))
    assert (rep.auto_read, rep.second_read) == (1, 1)
    assert _verified(lab)["reading"]["second_reader_agreed"] == [["lab_results", 0]] and _loaded(lab) == [GLUCOSE]


def test_a_row_with_a_range_the_models_read_differently_waits_too(lab):
    reply = copy.deepcopy(REPLY)
    reply["lab_results"][0]["value"] = "97"
    rep = _read(lab, _model(lab, reply, SECOND))
    assert rep.auto_read == 1 and _loaded(lab) == [FERRITIN]


@pytest.mark.parametrize("second_model", ["", SECOND])
def test_a_poor_scan_page_is_still_read_twice_by_the_first_model_only(lab, second_model):
    """The same model's second look at a poor page, which shares nothing with the second model but the word."""
    path = lab.files["ferritin"]
    with pymupdf.open(path) as doc:
        picture = doc[0].get_pixmap(dpi=150).tobytes("png")
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        page.insert_image(page.rect, stream=picture)
        path.unlink()
        doc.save(path)
    inventory.write(lab.cfg, inventory.scan(lab.cfg).inventory)

    class Unreadable:
        name = "fake"

        def version(self):
            return "1"

        def read(self, png):
            return []

    first, second = _model(lab), _model(lab, model=SECOND)
    rep = _read(lab, second if second_model else None, cfg=replace(lab.cfg, second_model=second_model), first=first, engine=Unreadable())
    assert (rep.staged, rep.skipped, rep.poor_pages, rep.auto_read) == (1, {}, 1, 0), rep.problems
    assert len(first.calls) == 2 and second.calls == []


@pytest.mark.parametrize("change", ["no model", "auto-read off", "pair not tested", "pair failed", "first failed"])
def test_nothing_is_sent_twice_until_everything_is_in_place(lab, change):
    cfg = lab.cfg
    if change == "no model":
        cfg = replace(cfg, second_model="")
    elif change == "auto-read off":
        cfg = replace(cfg, auto_read_digital_labs=False)
    elif change == "pair not tested":
        cfg = replace(cfg, second_model="gemini-test-third")
    elif change == "pair failed":
        _qualify(lab.data_root, SECOND, passed=False)
    else:
        _qualify(lab.data_root, passed=False)
    plan = extract.dry_run(cfg, FIRST, [_doc(lab)])
    assert (plan.pages, plan.second_pages, plan.second_model) == (1, 0, "")
    second = _model(lab, model=cfg.second_model or SECOND)
    rep = _read(lab, second, cfg=cfg)
    assert rep.staged == 1 and second.calls == [] and (rep.second_read, rep.second_failed) == (0, 0)
    assert SECOND_READER_SLOT not in _staging(lab)["transcripts"]
    assert "second_model" not in ((_verified(lab) or {}).get("reading") or {})


@pytest.mark.parametrize("change", ["every row has a range", "a check holds the row", "lab never reviewed", "result in words"])
def test_a_document_the_second_model_cant_help_isnt_sent_to_it(lab, change):
    reply = copy.deepcopy(REPLY)
    if change == "every row has a range":
        reply["lab_results"][1]["ref_range"] = "20-300"
    elif change == "a check holds the row":
        reply["lab_results"][1]["value"] = "4500"
    elif change == "result in words":
        reply["lab_results"][1]["value"] = "Negative"
    else:
        (lab.data_root / "verified" / "pa" / "0000111122223333.json").unlink()
    second = _model(lab, reply, SECOND)
    rep = _read(lab, second, first=_model(lab, reply))
    assert rep.staged == 1 and second.calls == []


class _Failing:
    model = SECOND

    def __init__(self, exc):
        self.exc, self.calls = exc, 0

    def transcribe(self, request):
        self.calls += 1
        raise self.exc


@pytest.mark.parametrize("exc", [
    GeminiError("quota", transcribe.QUOTA_REACHED, 429), GeminiError("slow", "timeout"), transcribe.RejectedReply("cut off", "{"),
    UserError("refused"), RuntimeError("boom"), transcribe.Cancelled(),
])
def test_a_second_call_that_fails_loses_nothing(lab, exc):
    second = _Failing(exc)
    rep = _read(lab, second)
    assert (rep.staged, rep.auto_read, rep.skipped, rep.stopped, second.calls) == (1, 1, {}, "", 1)
    assert "second_model" not in _verified(lab)["reading"] and _loaded(lab) == [GLUCOSE]
    if isinstance(exc, transcribe.Cancelled):
        assert rep.cancelled and rep.second_failed == 0
    else:
        assert rep.second_failed == 1 and "wait in Review" in "\n".join(extract.summary(rep)) and any("second model" in p for p in rep.problems)


def test_a_used_up_quota_isnt_asked_again_in_the_same_run():
    reader, rep = extract.SecondReader(_Failing(GeminiError("quota", transcribe.QUOTA_REACHED, 429)), off=True), extract.ExtractReport()
    assert reader.read(None, None, "d", rep) is None and rep.second_failed == 1 and reader.transcriber.calls == 0


def test_a_reply_that_breaks_the_contract_is_kept_and_holds_the_row(lab):
    rep = _read(lab, _model(lab, {"lab_results": "nonsense"}, SECOND))
    assert (rep.auto_read, rep.second_failed) == (1, 1) and _loaded(lab) == [GLUCOSE]
    assert transcribe.REJECTED + SECOND_READER_SLOT in _staging(lab)["transcripts"]


def test_the_owners_word_is_read_again_before_the_second_call(lab):
    """The author changes while the first model reads: the document isn't sent again, and nothing on it counts unseen."""
    first, second = _model(lab), _model(lab, model=SECOND)
    staged = extract.stage

    def stage_then_change(*a, **k):
        out = staged(*a, **k)
        sending.set_authors(lab.data_root, {_doc(lab): "self"})
        return out

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(extract, "stage", stage_then_change)
        rep = _read(lab, second, first=first)
    assert second.calls == [] and rep.staged == 1 and rep.auto_read == 0 and _verified(lab) is None
    assert _staging(lab)["status"] == "staged" and any("not sent again" in p for p in rep.problems)


def test_work_begun_on_review_meanwhile_is_left_alone(lab):
    second = _model(lab, model=SECOND)
    reply = second.transcribe
    path = lab.data_root / "staging" / "pa" / f"{_doc(lab)}.json"

    def read_while_the_owner_types(request):
        path.write_text(json.dumps(_staging(lab) | {"draft": {"note": "typed"}}), encoding="utf-8")
        return reply(request)

    second.transcribe = read_while_the_owner_types
    assert _read(lab, second).auto_read == 0 and _verified(lab) is None
    assert _staging(lab)["draft"] == {"note": "typed"} and _staging(lab)["status"] == "staged"


def test_a_report_that_comes_to_review_meanwhile_and_proves_the_labs_other_order_stops_it(lab):
    reply = _day_first(lab)
    second = _model(lab, reply, SECOND)
    answer = second.transcribe

    def read_while_another_comes_in(request):
        other = {"doc_id": "e" * 16, "profile": "pa", "status": "staged", "record": {"facility": "SynthLab"},
                 "date_order": {"order": "month_first", "basis": "proof", "hold": False, "proof": ["month_first"]}}
        (lab.data_root / "staging" / "pa" / f"{'e' * 16}.json").write_text(json.dumps(other), encoding="utf-8")
        return answer(request)

    second.transcribe = read_while_another_comes_in
    assert _read(lab, second, first=_model(lab, reply)).auto_read == 0 and _verified(lab) is None


# ---- what it costs, before a run ----------------------------------------------------------


def test_the_estimate_counts_the_second_call(lab):
    plan = extract.dry_run(lab.cfg, FIRST, [_doc(lab)])
    assert (plan.pages, plan.second_pages, plan.estimate) == (2, 1, extract.estimate(2))
    assert "Up to 1 of those pages may go to the second model (gemini-test-second)" in "\n".join(extract.dry_run_lines(plan))
    whole = extract.dry_run(lab.cfg, FIRST)
    _, preview = setup_papers.select_extract_candidates(lab.cfg)
    assert (preview.pages, preview.second_pages) == (whole.pages, whole.second_pages) and whole.pages > whole.second_pages >= 1
    ids, batch = setup_papers.select_extract_candidates(lab.cfg, file_type="pdf", batch_limit=2)
    part = extract.dry_run(lab.cfg, FIRST, ids)
    assert (batch.pages, batch.second_pages) == (part.pages, part.second_pages)
    small = replace(lab.cfg, extract_page_ceiling=1)  # one page fits, but not twice: the run asks first
    assert extract.dry_run(small, FIRST, [_doc(lab)]).over and not extract.dry_run(replace(small, second_model=""), FIRST, [_doc(lab)]).over


def test_the_extract_page_and_its_run_use_the_second_model(lab, monkeypatch, fake_keyring):  # noqa: F811
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
    state, client = _client(lab)
    page = html.unescape(client.get("/setup/run/extract").text)
    _, preview = setup_papers.select_extract_candidates(lab.cfg)
    assert f"Up to {preview.second_pages} of those pages may go to your second model" in page and preview.estimate in page
    second = _model(lab, model=SECOND)
    monkeypatch.setattr(cli, "make_second_transcriber", lambda cfg: second)
    with pytest.raises(setup_reading.NotAllRead, match="1 of 8 papers was read, and 7 were not") as stop:  # the fake has a reply for one PDF
        setup_reading.run_extract_action(state, lab.cfg, _model(lab), file_type="pdf")
    said = str(stop.value)
    assert "also read by the second model" in said and len(second.calls) == 1 and _loaded(lab) == [FERRITIN, GLUCOSE]


def test_the_cli_names_the_second_model_before_it_sends(lab, run, monkeypatch):
    confirm_settings(lab)
    second = _model(lab, model=SECOND)
    monkeypatch.setattr(cli, "make_transcriber", lambda: _model(lab))
    monkeypatch.setattr(cli, "make_second_transcriber", lambda cfg: second)
    code, out, err = run(lab.ctx, "extract", _doc(lab))
    assert code == 0, err
    assert "Sending 2 page(s) to Gemini" in out and "Up to 1 of those pages" in out and len(second.calls) == 1


def test_demo_mode_never_makes_the_second_model(lab, monkeypatch):
    monkeypatch.setattr(cli, "make_second_transcriber", lambda cfg: pytest.fail("made in demo mode"))
    state, _ = _client(lab)
    state.mode = "fixtures"
    with pytest.raises(UserError, match="Demo mode"):
        setup_reading.run_extract_action(state, lab.cfg, file_type="pdf")
    with pytest.raises(setup_reading.NotAllRead, match="1 of 8 papers was read"):  # it ran: the fake has a reply for one PDF
        setup_reading.run_extract_action(state, lab.cfg, _model(lab), file_type="pdf")


# ---- the pair's reading test --------------------------------------------------------------


@pytest.fixture
def pfx(tfx, monkeypatch):  # noqa: F811
    cfg = tfx.ctx.load()
    cfg.second_model = SECOND
    tfx.ctx.save(cfg)

    def use(first, second):
        first.model, second.model = FIRST, SECOND
        monkeypatch.setattr(cli, "make_transcriber", lambda: first)
        monkeypatch.setattr(cli, "make_second_transcriber", lambda _cfg: second)
        return first, second

    tfx.use = use
    return tfx


def _verdicts(fx) -> dict:
    return {e.get("second_model"): e["passed"] for e in trust.load_qualifications(fx.data_root)}


def test_the_test_covers_both_models_and_says_what_both_cost(pfx):
    first, second = pfx.use(_reader(_perfect()), _reader(_perfect()))
    _state, client = _client(pfx)
    page = html.unescape(client.get("/setup").text)
    assert f"{2 * reading_testset.PAGES} pages go to Gemini, {extract.estimate(2 * reading_testset.PAGES)}" in page
    assert f"{reading_testset.PAGES} pages to each of the two models" in page and 'id="reading-test-pair"' in page
    done = _start(client)
    assert done["status"] == "completed", done
    assert len(first.calls) == len(second.calls) == len(reading_testset.CASES)
    assert _verdicts(pfx) == {None: True, SECOND: True}
    assert client.get("/setup").text.count("<strong>passed</strong> on") == 2


def test_a_second_model_that_fails_leaves_the_firsts_own_pass(pfx):
    replies = _perfect()
    replies["single_date_panel"]["lab_results"].pop()
    pfx.use(_reader(_perfect()), _reader(replies))
    _state, client = _client(pfx)
    done = _start(client)
    assert _verdicts(pfx) == {None: True, SECOND: False} and "the second model isn't used" in html.unescape(json.dumps(done))
    pfx.use(_reader(replies), _reader(_perfect()))
    _start(client)
    assert _verdicts(pfx) == {None: False, SECOND: False}


def test_a_wrong_model_name_is_said_and_keeps_nothing(pfx):
    first, _ = pfx.use(_reader(_perfect()), _Failing(GeminiError("x", "request", 404)))
    _state, client = _client(pfx)
    body = json.dumps(_start(client))
    assert f"reading with {SECOND}: check that model's name" in body and len(first.calls) == 1
    assert trust.load_qualifications(pfx.data_root) == []


def test_a_test_started_from_a_page_that_named_another_cost_is_refused(pfx):
    first, second = pfx.use(_reader(_perfect()), _reader(_perfect()))
    _state, client = _client(pfx)
    r = client.post("/setup/tasks/reading-test", data={"second_model": ""}, headers=POST)
    assert r.status_code == 422 and "second model changed" in html.unescape(r.text) and first.calls == second.calls == []


# ---- one model under two names ------------------------------------------------------------

RELEASES = [
    FIRST, f"{FIRST}-001", f"{FIRST}-latest", f"{FIRST}-preview", f"{FIRST}-preview-12-2026", f"{FIRST}-20261201", f"{FIRST}-exp-1206",
    f"{FIRST}-preview-dec-2026", f"{FIRST}.v2", f"{FIRST}-rc1", "gemini-4.0-hydrogen", "gemini-4-preview-hydrogen",
    f"{FIRST}-december-2026", f"{FIRST}-sept-2026", f"{FIRST}-nightly", "gemini-hydrogen-latest", "gemini-hydrogen", "gemini-exp-1206", "gemini-latest",
]


@pytest.mark.parametrize("name", RELEASES)
def test_another_name_for_the_first_model_is_never_a_second_opinion(name, lab):
    assert same_model(name, FIRST) and same_model(FIRST, name) and same_model(f"models/{name}", FIRST)
    cfg = replace(lab.cfg, second_model=name)  # as if typed into machine.toml by hand
    assert transcribe.second_model(cfg) == "" and cli.make_second_transcriber(cfg) is None
    with pytest.raises(UserError, match="already reads with"):
        setup_reading_test.parse_second_model(name)
    _qualify(lab.data_root, name)  # even with a pass on file
    assert extract.pair_ready(cfg, FIRST) == "" and not trust.is_qualified(
        trust.load_qualifications(lab.data_root), reader=READER, model=FIRST, prompt_version=PROMPT_VERSION,
        checks_version=trust.CHECKS_VERSION, second_reader=READER, second_model=name)


@pytest.mark.parametrize("name", [SECOND, "gemini-4-hydrogen-lite", "gemini-4-hydrogen-8b", "gemini-3-hydrogen", "gemini-4.5-hydrogen", "gemini-4-helium-preview"])
def test_a_different_model_still_is(name):
    assert not same_model(name, FIRST) and setup_reading_test.parse_second_model(name) == name


def test_no_name_is_no_model():
    assert not same_model("", "") and not same_model(None, FIRST) and not same_model(FIRST, None)


def test_a_document_that_names_one_model_twice_isnt_promoted(lab):
    _read(lab, _model(lab, model=SECOND))
    path = lab.data_root / "verified" / "pa" / f"{_doc(lab)}.json"
    rec = _verified(lab)
    rec["reading"]["second_model"] = f"{FIRST}-latest"
    path.write_text(json.dumps(rec), encoding="utf-8")
    _qualify(lab.data_root, f"{FIRST}-latest")
    assert _loaded(lab) == [GLUCOSE]


def _answering(reader, version):
    reader.answered_by = version
    return reader


def test_gemini_saying_who_answered_is_kept_and_compared(lab):
    first, second = _answering(_model(lab), f"{FIRST}-001"), _answering(_model(lab, model=SECOND), f"{FIRST}-002")
    rep = _read(lab, second, first=first)
    assert (rep.auto_read, rep.second_read, rep.second_failed, rep.second_same) == (1, 0, 0, True) and _loaded(lab) == [GLUCOSE]
    assert "Name a different model" in "\n".join(extract.summary(rep)) and any("same model" in p for p in rep.problems)
    kept = _staging(lab)["transcripts"]
    assert [kept[s]["model_version"] for s in ("main", SECOND_READER_SLOT)] == [f"{FIRST}-001", f"{FIRST}-002"]
    (lab.data_root / "verified" / "pa" / f"{_doc(lab)}.json").unlink()
    again = _read(lab, _model(lab, model=SECOND))  # from the kept replies: still one model
    assert again.second_same and again.second_read == 0 and _loaded(lab) == [GLUCOSE]


def test_two_versions_of_two_models_are_two_readers(lab):
    rep = _read(lab, _answering(_model(lab, model=SECOND), f"{SECOND}-001"), first=_answering(_model(lab), f"{FIRST}-001"))
    assert (rep.second_read, rep.second_same) == (1, False) and _loaded(lab) == [FERRITIN, GLUCOSE]


def test_one_model_under_two_names_is_asked_only_once_in_a_run():
    reader, rep = extract.SecondReader(_Failing(UserError("asked")), same=True), extract.ExtractReport()
    assert reader.read(None, None, "d", rep) is None and rep.second_failed == 0 and reader.transcriber.calls == 0


def test_gemini_reports_its_version():
    def client(**more):
        return SimpleNamespace(models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text="{}", **more)))

    request = transcribe.TranscribeRequest("0" * 64, ())
    reader = transcribe.GeminiTranscriber(SECOND, client=client(model_version=f"{SECOND}-001"))
    reader.transcribe(request)
    assert reader.answered_by == f"{SECOND}-001"
    reader._client = client()
    reader.transcribe(request)
    assert reader.answered_by == ""


def test_the_reading_test_stops_when_one_model_answers_for_both(pfx):
    first, second = pfx.use(_answering(_reader(_perfect()), f"{FIRST}-001"), _answering(_reader(_perfect()), FIRST))
    _state, client = _client(pfx)
    body = html.unescape(json.dumps(_start(client)))
    assert "Name a different model under Second model" in body and len(first.calls) == len(second.calls) == 1
    assert trust.load_qualifications(pfx.data_root) == []


# ---- never more than the page showed ------------------------------------------------------


def _hidden(page: str) -> dict:
    return {n: re.search(rf'name="{n}" value="([^"]*)"', page).group(1) for n in ("shown_pages", "shown_files", "shown_second_model")}


@pytest.fixture
def opened(lab, monkeypatch, fake_keyring):  # noqa: F811
    """The New papers page's button, and the two models it would call."""
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
    lab.first, lab.second = _model(lab), _model(lab, model=SECOND)
    monkeypatch.setattr(cli, "make_transcriber", lambda: lab.first)
    monkeypatch.setattr(cli, "make_second_transcriber", lambda cfg: lab.second)
    _state, lab.client = _client(lab)
    lab.open = lambda: _hidden(lab.client.get("/setup/run/extract").text)
    return lab


def _second_off(fx, name="") -> None:
    cfg = fx.ctx.load()
    cfg.second_model = name
    fx.ctx.save(cfg)


@pytest.mark.parametrize("path", ["/setup/tasks/extract", "/setup/run/extract"])
def test_a_page_left_open_sends_no_more_than_it_showed(opened, path):
    _second_off(opened)
    shown = opened.open()
    assert shown["shown_second_model"] == ""
    _second_off(opened, SECOND)  # set in another tab: the lab reports now go twice
    now = extract.dry_run(opened.ctx.load(), FIRST)
    r = opened.client.post(path, data={"file_type": "all"} | shown, headers=POST)
    said = html.unescape(r.text)
    assert r.status_code == 422 and f"would now send up to {now.pages} pages, {now.estimate}" in said
    assert f"had shown {shown['shown_pages']} pages in all, and not that model" in said and "Check this batch's pages" in said
    assert opened.first.calls == opened.second.calls == []
    # a smaller batch fits in the count, but its second model was never shown
    r = opened.client.post(path, data={"file_type": "pdf", "batch_limit": "3"} | shown, headers=POST)
    assert r.status_code == 422 and "not that model" in html.unescape(r.text) and opened.first.calls == []


def test_new_files_since_the_page_was_opened_ask_again(opened):
    state, _ = _client(opened)
    plan = extract.dry_run(opened.cfg, FIRST)
    fewer = setup_reading.ShownPages(plan.pages - 1, SECOND)
    with pytest.raises(setup_reading.PagesChanged, match=f"up to {plan.pages} pages") as exc:  # the run checks too, not only the route
        setup_reading.run_extract_action(state, opened.cfg, opened.first, shown=fewer)
    assert opened.first.calls == [] and exc.value.href.startswith("/setup/run/extract?file_type=all")


def test_a_page_that_still_holds_starts_any_batch_it_covers(opened):
    shown = opened.open()
    files = setup_papers.preview_extract(opened.cfg).shown_files
    assert shown == {"shown_pages": str(extract.dry_run(opened.cfg, FIRST).pages), "shown_files": files, "shown_second_model": SECOND}
    r = opened.client.post("/setup/run/extract", data={"file_type": "pdf"} | shown, headers=POST)
    assert "1 of 8 papers was read" in r.text and "Nothing was sent" not in r.text  # it started: the fake has a reply for one PDF
    assert opened.first.calls and len(opened.second.calls) == 1


def test_a_garbled_count_counts_as_none_shown():
    assert setup_reading.parse_shown(None, None) == setup_reading.ShownPages(0, "")  # and with no files, nothing starts
    assert setup_reading.parse_shown("x", None) == setup_reading.ShownPages(0, "")


def test_a_document_that_becomes_a_clinics_during_the_run_isnt_sent(lab):
    """It was to go as masked text to one model, not as its picture, nor to two. The terminal's run holds that too."""
    doc = _doc(lab)
    sending.set_authors(lab.data_root, {doc: "self"})
    private = lab.data_root / "private"
    entry = inventory.Inventory.load_or_empty(private / "inventory.json").entries[doc]
    masker = textdoc.Masker.from_identities(private / "identities.json", personal=True)
    sending.decide(lab.data_root, doc, "send", sending.outgoing(lab.files["ferritin"], entry, masker).mark)
    first, second = _model(lab), _model(lab, model=SECOND)
    assert extract.dry_run(lab.cfg, FIRST, [doc]).second_pages == 0
    refresh = extract.Batch.refresh

    def changed(self, doc_id):
        sending.set_authors(lab.data_root, {doc: "provider"})
        return refresh(self, doc_id)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(extract.Batch, "refresh", changed)
        rep = _read(lab, second, first=first)
    assert (rep.staged, rep.skipped) == (0, {sending.CHANGED_MEANWHILE: 1})
    assert first.calls == second.calls == []


# ---- what the two read differently, on Review ---------------------------------------------


def _changed(row=None, extra=None, drop=None, **doc) -> dict:
    """REPLY as the second model gives it: `row` is (position, changes)."""
    reply = copy.deepcopy(REPLY) | doc
    if row:
        reply["lab_results"][row[0]] |= row[1]
    if extra is not None:
        reply["lab_results"].append({"page": 1, "analyte": "Iron", "value": "80", "unit": "ug/dL", "collected_at": "03/14/2026"} | extra)
    if drop is not None:
        reply["lab_results"].pop(drop)
    return reply


def _page(fx) -> str:
    _state, client = _client(fx)
    r = client.get(f"/review/pa/{_doc(fx)}")
    assert r.status_code == 200
    return html.unescape(r.text)


def _screen(fx) -> dict:
    return review_screen.screen(fx.data_root, "pa", _doc(fx), cfg=fx.cfg)


def _reopen(fx) -> None:
    """Open the document from its verified file alone."""
    (fx.data_root / "staging" / "pa" / f"{_doc(fx)}.json").unlink()
    review_save.reopen(fx.data_root, "pa", _doc(fx), "desktop")


def test_a_row_the_models_read_differently_is_shown_with_both_values(lab):
    _read(lab, _model(lab, _changed(row=(0, {"value": "19"})), SECOND))
    said = "the second model read this row differently: Glucose 19 mg/dL, range 70-99, collected on 14 Mar 2026"
    seen = _screen(lab)
    glucose, ferritin = seen["labs"]
    assert glucose["checks"] == [said] and glucose["values"]["value_raw"] == "91"  # the first model's value stays the draft
    assert ferritin["checks"] == [] and seen["folded"]["lab_results"]["rows"] == "1" and seen["second_notes"] == []
    page = _page(lab)
    assert said in page and page.index(said) < page.index('id="other-lab_results"')
    assert _loaded(lab) == [FERRITIN]
    _reopen(lab)
    again = _screen(lab)
    assert [r["checks"] for r in again["labs"]] == [[said], []] and said in _page(lab)


def test_the_comparison_is_kept_when_no_row_counts(lab):
    reply = _changed(row=(0, {"value": "19"}))
    reply["lab_results"][1]["value"] = "54"
    rep = _read(lab, _model(lab, reply, SECOND))
    assert rep.auto_read == 0 and _verified(lab) is None and _staging(lab)["status"] == "staged"
    assert [len(r["checks"]) for r in _screen(lab)["labs"]] == [1, 1] and "Ferritin 54 ng/mL" in _page(lab)
    _read(lab, _model(lab, reply, SECOND))  # a second run says it once
    assert [len(r["checks"]) for r in _screen(lab)["labs"]] == [1, 1]
    assert sum(c["kind"] == trust.SECOND_DIFFERS for c in _staging(lab)["checks"]) == 2


def test_a_row_only_the_first_model_found_is_shown(lab):
    _read(lab, _model(lab, _changed(drop=1), SECOND))
    assert [r["checks"] for r in _screen(lab)["labs"]] == [[], ["the second model didn't find this row on the page"]]
    assert _loaded(lab) == [GLUCOSE]


def test_a_row_only_the_second_model_found_is_named_and_holds_no_other(lab):
    _read(lab, _model(lab, _changed(extra={}), SECOND))
    assert _loaded(lab) == [FERRITIN, GLUCOSE]  # those two were read alike
    note = "a result that isn't below, on page 1: Iron 80 ug/dL, collected on 14 Mar 2026"
    assert _screen(lab)["second_notes"] == [note] and [r["checks"] for r in _screen(lab)["labs"]] == [[], []]
    assert note in _page(lab)
    _reopen(lab)
    assert _screen(lab)["second_notes"] == [note]


def test_another_laboratory_or_kind_is_said_and_marks_no_row(lab):
    _read(lab, _model(lab, _changed(facility="OtherLab", doc_type="imaging_report"), SECOND))
    seen = _screen(lab)
    assert seen["second_notes"][0] == "the laboratory as OtherLab" and seen["second_notes"][1].startswith("the kind of document as ")
    assert [r["checks"] for r in seen["labs"]] == [[], []] and _loaded(lab) == []


@pytest.mark.parametrize("second", ["alike", "failed", "none"])
def test_nothing_is_said_when_there_is_nothing_to_compare(lab, second):
    reader = {"alike": _model(lab, model=SECOND), "failed": _Failing(GeminiError("slow", "timeout")), "none": None}[second]
    _read(lab, reader)
    assert _screen(lab)["second_notes"] == [] and "second model" not in _page(lab)
    assert not any(c["kind"].startswith("second_model") for c in _staging(lab)["checks"])


def test_verifying_keeps_the_first_models_value_and_drops_the_comparison(lab):
    _read(lab, _model(lab, _changed(row=(0, {"value": "19"})), SECOND))
    event = review_save.verify(lab.data_root, "pa", _doc(lab), {}, "desktop")
    rec = _verified(lab)
    assert rec["lab_results"][0]["value_num"] == 91 and "reading" not in rec and "19 mg" not in json.dumps(rec)
    assert event["unchecked_rows"] == 1  # Ferritin alone: the conflict was a warning


def test_what_the_second_model_read_is_masked_like_the_row(lab):
    """At the reading, and later when the owner masks another word; an agent's view never holds it."""
    from diagnoser.scrub import Scrubber

    scrub = Scrubber.from_identities(lab.data_root / "private" / "identities.json")
    listed = "Quillon Testperson"
    assert scrub.survivors(listed)
    _read(lab, _model(lab, _changed(row=(0, {"ref_range": f"70-99 {listed}", "value": "19"}), extra={"analyte": listed}, facility="SynthLab"), SECOND))
    page = _page(lab).split("<main", 1)[-1]
    for own in (f'<p class="muted">{listed} ·', f"Add it to {listed}'s privacy list"):  # whose paper it is, in the page's own words
        assert page.count(own) == 1
        page = page.replace(own, "")
    for text in (json.dumps(_staging(lab)["checks"]), json.dumps(_verified(lab)), page):
        assert listed not in text
    assert "19 mg/dL" in _screen(lab)["labs"][0]["checks"][0]
    checks = [{"kind": trust.SECOND_DIFFERS, "table": "lab_results", "index": 0, "page": 1, "second": {"lab_results": [
        {"page": 1, "analyte_raw": "Glucose", "value_raw": "19", "value_num": 19.0, "ref_text": "see Zebulon"}]}}]
    path = lab.data_root / "verified" / "pa" / f"{_doc(lab)}.json"
    rec = _verified(lab)
    rec["reading"]["checks"] = checks
    path.write_text(json.dumps(rec), encoding="utf-8")
    spath = lab.data_root / "staging" / "pa" / f"{_doc(lab)}.json"
    spath.write_text(json.dumps(_staging(lab) | {"checks": checks}), encoding="utf-8")
    counted = _loaded(lab)
    review_mask.mask_and_rescrub(lab.data_root, "pa", "Zebulon", "names", "desktop")
    assert _loaded(lab) == counted == [FERRITIN] and not _verified(lab).get("verified_at")  # masking checks no value
    assert "Glucose 19" in _screen(lab)["labs"][0]["checks"][0]
    assert "Zebulon" not in json.dumps(_staging(lab)["checks"]) and "Zebulon" not in json.dumps(_verified(lab))
    seen = review_preview._project_verified_for_ai(_verified(lab), "pa", _doc(lab), {}, None, Scrubber.from_identities(lab.data_root / "private" / "identities.json"))
    assert "19" not in json.dumps(seen.get("lab_results"))


def test_a_deleted_staging_file_is_no_second_opinion(tmp_path):
    path = tmp_path / "d.json"
    path.write_text(json.dumps({"transcripts": {SECOND_READER_SLOT: {"model": SECOND}}}), encoding="utf-8")
    assert transcribe.read_by_one_model(path) is False


@pytest.mark.parametrize("opened", [False, True])
def test_masking_a_row_away_leaves_an_automatic_reading_one(lab, opened):
    """The row goes, what the reading says of the others follows them, and nothing becomes checked by a person."""
    first, reply = copy.deepcopy(REPLY), copy.deepcopy(REPLY)
    for r in (first, reply):
        r["lab_results"].insert(0, {"page": 1, "analyte": "Zebulon", "value": "7", "unit": "mg/dL", "ref_range": "1-9", "collected_at": "03/14/2026"})
    reply["lab_results"][2]["value"] = "54"
    _read(lab, _model(lab, reply, SECOND), first=_model(lab, first))
    assert _loaded(lab) == [GLUCOSE]
    if opened:
        review_save.reopen(lab.data_root, "pa", _doc(lab), "desktop")
    keys = rowkey.keys(_verified(lab), "lab_results")
    review_form.save_draft(lab.data_root, "pa", _doc(lab), {"lab-2-flag": "H"})
    review_mask.mask_and_rescrub(lab.data_root, "pa", "Zebulon", "names", "desktop")
    rec = _verified(lab)
    assert [r["analyte_raw"] for r in rec["lab_results"]] == ["Glucose", "Ferritin"] and not rec.get("verified_at")
    assert rec["reading"]["second_reader_agreed"] == [["lab_results", 0]]
    assert [c["index"] for c in rec["reading"]["checks"] if c["kind"] == trust.SECOND_DIFFERS] == [1]
    assert _loaded(lab) == [GLUCOSE]
    glucose, ferritin = _screen(lab)["labs"]  # the rows Review shows stand where the file has them, conflict and draft included
    assert glucose["checks"] == [] and "Ferritin 54" in ferritin["checks"][0] and ferritin["values"]["flag"] == "H"
    review_save.verify(lab.data_root, "pa", _doc(lab), {}, "desktop")
    done = _verified(lab)
    history = rowkey.lineage([ev for _who, ev in events.read(lab.data_root, (rowkey.REVISED,), "pa")])[_doc(lab)]
    traced = [rowkey.trace(k, "lab_results", history, rowkey.stamp(done)) for k in keys]
    assert traced == [None, *rowkey.prints(done["lab_results"])]  # a decision about a row still finds that row


# ---- a document whose dates can be read both ways (date_order.py) ----------------------------


MONTH, DAY = "month_first", "day_first"


def _order(fx, order) -> list[str]:
    """Save the person's date setting; the documents that were read automatically because of it."""
    read: list[str] = []
    setup_people.save_profile(fx.data_root, "pa", {"display_name": "Person", "date_order": order}, fx.cfg, read)
    return read


def _dated(day="05/03/2025", rows=(), **doc) -> dict:
    """REPLY with every date `day`, but for the rows given as (position, date)."""
    reply = copy.deepcopy(REPLY) | {"doc_date": day} | doc
    for i, row in enumerate(reply["lab_results"]):
        row["collected_at"] = dict(rows).get(i, day)
    return reply


@pytest.fixture
def either(lab):
    """The report prints 05/03/2025, and the person's papers are month first."""
    _lab_pdf(lab.files["ferritin"], day="05/03/2025")
    inventory.write(lab.cfg, inventory.scan(lab.cfg).inventory)
    assert _order(lab, MONTH) == []
    return lab


def _both(fx, reply, first=None):
    return _read(fx, _model(fx, reply, SECOND), first=_model(fx, first or _dated()))


@pytest.mark.parametrize(("order", "day"), [(MONTH, "2025-05-03"), (DAY, "2025-03-05")])
def test_both_models_dates_are_read_in_the_documents_order(either, order, day):
    _order(either, order)
    _both(either, _dated())
    assert _loaded(either) == [FERRITIN, GLUCOSE]
    assert {r["collected_at"] for r in _verified(either)["lab_results"]} == {day}


def test_a_date_read_differently_holds_its_row_like_any_other_field(either):
    _both(either, _dated(rows=[(1, "05/04/2025")]))
    assert _loaded(either) == [GLUCOSE]
    glucose, ferritin = _screen(either)["labs"]
    assert glucose["checks"] == [] and ferritin["checks"] == ["the second model read this row differently: Ferritin 45 ng/mL, collected on 4 May 2025"]


def test_the_documents_own_date_read_differently_is_said(either):
    same = [(0, "05/03/2025"), (1, "05/03/2025")]
    _both(either, _dated("05/04/2025", rows=same))
    assert _screen(either)["second_notes"] == ["the document's date as 4 May 2025"] and _loaded(either) == [FERRITIN, GLUCOSE]


def test_what_the_second_model_read_turns_with_the_documents_dates(either):
    _both(either, _dated("05/04/2025"))
    assert _verified(either) is None
    assert _order(either, DAY) == []
    seen = _screen(either)
    assert {r["values"]["collected_at"] for r in seen["labs"]} == {"2025-03-05"}
    assert all(r["checks"][0].endswith("collected on 5 Apr 2025") for r in seen["labs"]) and seen["second_notes"] == ["the document's date as 5 Apr 2025"]
    review_form.apply_date_order(either.data_root, "pa", _doc(either), {"date_order": DAY}, MONTH)
    assert all(r["checks"][0].endswith("collected on 4 May 2025") for r in _screen(either)["labs"])


@pytest.mark.parametrize("reply", [
    _dated(facility="OtherLab"),  # nothing of it was compared, and no row says so
    _dated("05/04/2025"),
    _dated(rows=[(1, "05/04/2025")], facility="OtherLab"),
], ids=["laboratory", "dates", "both"])
@pytest.mark.parametrize("press", [False, True])
def test_an_order_settled_later_never_reads_what_the_models_disagree_on(either, reply, press):
    """The second model isn't asked again then, so a row with a printed range would count on the first one's word."""
    _both(either, reply)
    assert _verified(either) is None and any(c["kind"].startswith("second_model_") for c in _staging(either)["checks"])
    assert _order(either, "") == [] and _staging(either)["date_order"]["hold"]
    assert (date_settle.switch(either.data_root, "pa", _doc(either), DAY, either.cfg) if press else _order(either, DAY)) == []
    assert _verified(either) is None and _staging(either)["status"] == "staged"


def test_reading_it_again_while_the_order_is_unsettled_doesnt_lose_the_disagreement(either):
    reply = _dated(facility="OtherLab")
    _both(either, reply)
    _order(either, "")
    _both(either, reply)
    assert _staging(either)["date_order"]["hold"] and not any(c["kind"].startswith("second_model_") for c in _staging(either)["checks"])
    assert _order(either, DAY) == [] and _verified(either) is None


def test_a_row_masked_away_from_the_second_reading_loses_its_date_too(either):
    from diagnoser import date_order

    reply = _dated("05/04/2025")
    reply["lab_results"].append({"page": 1, "analyte": "Zebulon", "value": "7", "unit": "mg/dL", "collected_at": "05/04/2025"})
    _both(either, reply)
    review_mask.mask_and_rescrub(either.data_root, "pa", "Zebulon", "names", "desktop")
    for staging in (_staging(either), date_order.reread(_staging(either), DAY)):
        [row] = next(c for c in staging["checks"] if c["kind"] == trust.SECOND_ALSO)["second"]["lab_results"]
        assert not {"analyte_raw", "collected_at", "date_read"} & set(row)


def test_an_order_settled_later_still_reads_one_nobody_disagreed_on(either):
    _order(either, "")
    assert _both(either, _dated()).auto_read == 0 and _staging(either)["date_order"]["hold"]
    assert _order(either, DAY) == [_doc(either)] and _loaded(either) == [GLUCOSE]  # the other row waits for a second reading


@pytest.mark.parametrize("opened", [False, True])
def test_masking_a_row_away_moves_the_dates_read_once(either, opened):
    first = _dated()
    for n, name in enumerate(("Zebulon", "Sodium")):
        first["lab_results"].insert(n, {"page": 1, "analyte": name, "value": "7", "unit": "mg/dL", "ref_range": "1-9", "collected_at": "05/03/2025"})
    _both(either, first, first)
    if opened:
        review_save.reopen(either.data_root, "pa", _doc(either), "desktop")
    before = [r["i"] for r in _staging(either)["date_reads"] if r["table"] == "lab_results"]
    review_mask.mask_and_rescrub(either.data_root, "pa", "Zebulon", "names", "desktop")
    after = [r["i"] for r in _staging(either)["date_reads"] if r["table"] == "lab_results"]
    assert (before, after) == ([0, 1, 2, 3], [0, 1, 2])
