"""A second model for auto-read: its setting, when a run asks it, what it may promote, and the pair's reading test (v2 plan 3.2)."""

from __future__ import annotations

import copy
import html
import json
import sqlite3
from dataclasses import replace

import pytest

from diagnoser import cli, extract, inventory, keystore, reading_testset, sending, setup_page, transcribe, trust
from diagnoser.config import ConfigError, MachineConfig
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


def _lab_pdf(path, name="Ferritin   45   ng/mL") -> None:
    with pymupdf.open() as doc:
        page = doc.new_page(width=612, height=792)
        for i, line in enumerate(("SynthLab", "Patient: Quillon Testperson", "Collected: 03/14/2026", "Glucose   91   mg/dL   70-99", name)):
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


# ---- what it costs, before a run ----------------------------------------------------------


def test_the_estimate_counts_the_second_call(lab):
    plan = extract.dry_run(lab.cfg, FIRST, [_doc(lab)])
    assert (plan.pages, plan.second_pages, plan.estimate) == (2, 1, extract.estimate(2))
    assert "Up to 1 of those pages may go to the second model (gemini-test-second)" in "\n".join(extract.dry_run_lines(plan))
    whole = extract.dry_run(lab.cfg, FIRST)
    _, preview = setup_page.select_extract_candidates(lab.cfg)
    assert (preview.pages, preview.second_pages) == (whole.pages, whole.second_pages) and whole.pages > whole.second_pages >= 1
    ids, batch = setup_page.select_extract_candidates(lab.cfg, file_type="pdf", batch_limit=2)
    part = extract.dry_run(lab.cfg, FIRST, ids)
    assert (batch.pages, batch.second_pages) == (part.pages, part.second_pages)
    small = replace(lab.cfg, extract_page_ceiling=1)  # one page fits, but not twice: the run asks first
    assert extract.dry_run(small, FIRST, [_doc(lab)]).over and not extract.dry_run(replace(small, second_model=""), FIRST, [_doc(lab)]).over


def test_the_extract_page_and_its_run_use_the_second_model(lab, monkeypatch, fake_keyring):  # noqa: F811
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: True)
    state, client = _client(lab)
    page = html.unescape(client.get("/setup/run/extract").text)
    _, preview = setup_page.select_extract_candidates(lab.cfg)
    assert f"Up to {preview.second_pages} of those pages may go to your second model" in page and preview.estimate in page
    second = _model(lab, model=SECOND)
    monkeypatch.setattr(cli, "make_second_transcriber", lambda cfg: second)
    said = setup_page.run_extract_action(state, lab.cfg, _model(lab), file_type="pdf")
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
        setup_page.run_extract_action(state, lab.cfg, file_type="pdf")
    setup_page.run_extract_action(state, lab.cfg, _model(lab), file_type="pdf")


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
