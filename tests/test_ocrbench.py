"""The local OCR benchmark (PLAN §6 M1.0): the owner picks scan pages on the page, `ocr-bench`
reads them with both engines offline and prints counts only, and the owner judges the spots."""

import json
import re
import socket

import pytest
from fastapi.testclient import TestClient

from diagnoser import ocrbench
from diagnoser.fixtures import INVENTORY_CASES, OWNER
from diagnoser.inventory import Inventory, scan, write
from diagnoser.ocrbench import NEITHER, NOTHING, PageResult, Results, Word, match, numbers, summarize

PORT = 54323
ORIGIN = f"http://127.0.0.1:{PORT}"


def W(text, x0, y0=100, h=40, cw=20):
    return Word(text, 0.9, (x0, y0, x0 + cw * len(text), y0 + h))


# Two fake engines reading the same lab page: they agree on AST and its range, read ALT
# differently, Tesseract misses LDL, and sees a "7" in a smudge.
RAPID = [W("Patient:", 100), W(OWNER, 300), W("AST", 100, 300), W("31", 300, 300), W("(10-40)", 500, 300),
         W("ALT", 100, 400), W("44", 300, 400), W("LDL", 100, 500), W("112", 300, 500)]
TESS = [W("AST", 100, 300), W("31", 300, 300), W("(10-40)", 500, 300), W("ALT", 100, 400), W("4.4", 300, 400), W("7", 1500, 600)]


def _page(rapid=RAPID, tess=TESS, doc_id="0123456789abcdef", page=1):
    return PageResult(doc_id, page, f"pages/{doc_id}-p{page}.png", 2480, 3508, {"rapidocr": 1.0, "tesseract": 2.0}, {},
                      {"rapidocr": list(rapid), "tesseract": list(tess)})


# ---- numbers, matching and scores -------------------------------------------------------


def test_numbers_keep_their_signs_and_ranges_split():
    found = numbers([W("(4.0-5.6)", 0), W("<100", 500), W("mg/dL", 800), W("5.4%", 1000), W("1,234", 1200)])
    assert [n.text for n in found] == ["4.0", "5.6", "<100", "5.4%", "1,234"]
    first = found[0].box
    assert 0 < first[0] < first[2] < 180 / 2  # the left part of "(4.0-5.6)"


def test_numbers_in_the_same_place_are_paired():
    a = numbers([W("31", 100), W("44", 100, 200)])
    b = numbers([W("31", 102), W("4", 100, 200), W("7", 900)])
    pairs = [(x.text if x else None, y.text if y else None) for x, y in match(a, b)]
    assert sorted(pairs, key=str) == sorted([("31", "31"), ("44", "4"), (None, "7")], key=str)


def test_agreements_count_and_disagreements_become_spots():
    agree, spots = _page().compare()
    assert agree == 3  # 31, 10, 40
    assert [(s.readings["rapidocr"], s.readings["tesseract"]) for s in spots] == [("44", "4.4"), ("112", None), (None, "7")]
    assert spots[1].choices == ["rapidocr", NEITHER, NOTHING]
    assert all(len(s.key) == 12 for s in spots) and len({s.key for s in spots}) == 3


def test_scores_follow_the_owners_verdicts():
    results = Results("2026-11-29T00:00:00+00:00", 300, {"rapidocr": "x", "tesseract": "y"}, [_page()])
    alt, ldl, smudge = results.spots()
    s = summarize(results, {alt.key: "rapidocr", ldl.key: "rapidocr"})
    assert (s.spots, s.judged) == (3, 2) and s.leader() is None  # one spot still open
    s = summarize(results, {alt.key: "rapidocr", ldl.key: "rapidocr", smudge.key: NOTHING})
    r, t = s.scores["rapidocr"], s.scores["tesseract"]
    assert (r.right, r.errors) == (5, 0)
    assert (t.right, t.misread, t.missed, t.extra) == (3, 1, 1, 1)
    assert s.truth == 5 and s.leader() == "rapidocr"
    assert (r.seconds_per_page, t.seconds_per_page) == (1.0, 2.0)
    s = summarize(results, {alt.key: NEITHER, ldl.key: "tesseract", smudge.key: "rapidocr"})  # not allowed: ignored
    assert s.judged == 1 and s.scores["rapidocr"].misread == 1 and s.scores["tesseract"].misread == 1


def test_results_round_trip_and_spot_keys_are_stable(tmp_path):
    results = Results("2026-11-29T00:00:00+00:00", 300, {"rapidocr": "x", "tesseract": "y"}, [_page()])
    path = tmp_path / "results.json"
    path.write_text(results.to_json(), encoding="utf-8")
    again = Results.load(path)
    assert [s.key for s in again.spots()] == [s.key for s in results.spots()]
    assert Results.load(tmp_path / "missing.json") is None


def test_tesseract_tsv_is_parsed_into_words():
    tsv = "\n".join([
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\ttop\twidth\theight\tconf\ttext",
        "1\t1\t0\t0\t0\t0\t0\t0\t2480\t3508\t-1\t",
        "5\t1\t1\t1\t1\t1\t300\t290\t60\t40\t96.5\t31",
        "5\t1\t1\t1\t1\t2\t400\t290\t60\t40\t-1\t ",
        "5\t1\t1\t1\t1\t3\t500\t290\t140\t40\t88\t(10-40)",
    ])
    assert ocrbench.parse_tesseract_tsv(tsv) == [
        Word("31", 0.965, (300.0, 290.0, 360.0, 330.0)), Word("(10-40)", 0.88, (500.0, 290.0, 640.0, 330.0)),
    ]


def test_rapidocr_lines_without_word_boxes_fall_back_to_the_line():
    from types import SimpleNamespace

    quad = [[100, 100], [300, 100], [300, 140], [100, 140]]
    res = SimpleNamespace(
        boxes=[quad, quad], txts=["AST 31", "12 Example Road"], scores=[0.9, 0.8],
        word_results=((("AST", 0.9, [[100, 100], [160, 100], [160, 140], [100, 140]]), ("31", 0.9, [[180, 100], [220, 100], [220, 140], [180, 140]])),
                      ((),)),
    )
    words = ocrbench.rapid_words(res)
    assert [w.text for w in words] == ["AST", "31", "12 Example Road"]
    assert words[2].box == (100.0, 100.0, 300.0, 140.0)


def test_the_network_is_blocked_while_the_engines_run():
    before = socket.create_connection
    with ocrbench.no_network():
        with pytest.raises(ocrbench.NetworkBlocked):
            socket.create_connection(("192.0.2.1", 9))
        with pytest.raises(ocrbench.NetworkBlocked):
            socket.socket().connect(("192.0.2.1", 9))
    assert socket.create_connection is before


# ---- the command -------------------------------------------------------------------------


class FakeEngine:
    def __init__(self, name, words, network=False):
        self.name, self.words, self.network = name, words, network
        self.read_pages = []

    def version(self):
        return "0-test"

    def read(self, png):
        assert png.is_file() and png.stat().st_size > 1000
        self.read_pages.append(png.name)
        if self.network:
            socket.create_connection(("192.0.2.1", 9))
        return list(self.words)


@pytest.fixture
def fakes(monkeypatch):
    engines = {"rapidocr": FakeEngine("rapidocr", RAPID), "tesseract": FakeEngine("tesseract", TESS)}
    for name, eng in engines.items():
        monkeypatch.setitem(ocrbench.ENGINE_FACTORIES, name, lambda eng=eng: eng)
    return engines


def _inventoried(fx):
    rep = scan(fx.cfg)
    write(fx.cfg, rep.inventory)
    return rep.inventory


def _choose_all(fx):
    inv = _inventoried(fx)
    pages = [(e.doc_id, n) for e, n, _ in ocrbench.candidates(inv)]
    ocrbench.save_selection(fx.ctx, pages)
    return inv, pages


def _assert_clean(fx, text):
    low = text.lower()
    for s in fx.planted:
        assert s.lower() not in low, f"planted string printed: {s!r}"
    assert str(fx.base).lower() not in low and str(fx.base).replace("\\", "/").lower() not in low


def test_only_scan_pages_are_candidates(fx):
    inv = _inventoried(fx)
    found = {(e.path, n, kind) for e, n, kind in ocrbench.candidates(inv)}
    expected_scans = {INVENTORY_CASES[k][1] for k in ("scan", "scan_text_layer", "ocr_under_image", "photo")}
    assert {p for p, n, _ in found} == expected_scans | {INVENTORY_CASES["packet"][1]}
    assert (INVENTORY_CASES["packet"][1], 2, "scan") in found  # page 2 of the packet only


def test_the_command_needs_the_owners_choice_first(fx, run):
    _inventoried(fx)
    code, out, err = run(fx.ctx, "ocr-bench")
    assert code == 2 and "no pages chosen yet" in err and "OCR benchmark screen" in err


def test_the_command_reads_the_pages_offline_and_prints_counts_only(fx, run, fakes):
    _choose_all(fx)
    code, out, err = run(fx.ctx, "ocr-bench")
    assert code == 0, err
    _assert_clean(fx, out + err)
    assert "OCR benchmark: 5 page(s) read at 300 dpi." in out
    assert "RapidOCR 0-test:" in out and "Tesseract 0-test:" in out
    assert "15 number(s) read the same by both; 15 spot(s) to judge, 0 already judged." in out
    bench = ocrbench.bench_dir(fx.ctx)
    results = ocrbench.load_results(fx.ctx)
    assert len(results.pages) == 5 and len(list((bench / "pages").glob("*.png"))) == 5
    assert all(abs(p.width - 2480) <= 2 for p in results.pages if p.width < p.height)  # A4 at 300 dpi
    assert OWNER in (bench / "results.json").read_text(encoding="utf-8")  # the words stay in app data
    assert len(fakes["rapidocr"].read_pages) == 5


def test_an_engine_that_reaches_for_the_network_fails_its_pages(fx, run, monkeypatch):
    eng = FakeEngine("tesseract", TESS, network=True)
    monkeypatch.setitem(ocrbench.ENGINE_FACTORIES, "rapidocr", lambda: FakeEngine("rapidocr", RAPID))
    monkeypatch.setitem(ocrbench.ENGINE_FACTORIES, "tesseract", lambda: eng)
    _choose_all(fx)
    code, out, err = run(fx.ctx, "ocr-bench")
    assert code == 0, err
    assert "Tesseract 0-test: no page read, 0 number(s) found, failed on 5 page(s)." in out
    page = ocrbench.load_results(fx.ctx).pages[0]
    assert page.errors["tesseract"].startswith("NetworkBlocked")


def test_pages_this_machine_cant_open_are_skipped(fx, run, fakes):
    inv, pages = _choose_all(fx)
    ocrbench.save_selection(fx.ctx, pages + [("fedcba9876543210", 1)])
    del fx.cfg.raw_roots["hh1"]
    fx.ctx.save(fx.cfg)
    code, out, err = run(fx.ctx, "ocr-bench")
    assert code == 0, err
    assert "4 page(s) read at 300 dpi, 1 skipped (not in the inventory), 1 skipped (not on this machine)." in out
    assert "Fewer than 5 pages" in out


def test_a_missing_tesseract_is_named_with_its_install_command(fx, run, monkeypatch):
    _choose_all(fx)
    monkeypatch.setattr(ocrbench, "tesseract_path", lambda: None)
    code, out, err = run(fx.ctx, "ocr-bench")
    assert code == 2 and "Tesseract isn't installed" in err and ocrbench.TESSERACT_INSTALL in err


def test_doctor_reports_the_engines(monkeypatch):
    from diagnoser import doctor

    checks = []
    monkeypatch.setattr(ocrbench, "engine_status", lambda: {"rapidocr": "3.10.0", "tesseract": None})
    doctor._check_ocr(checks)
    assert checks[0].status == "warn" and ocrbench.TESSERACT_INSTALL in checks[0].detail
    monkeypatch.setattr(ocrbench, "engine_status", lambda: {"rapidocr": "3.10.0", "tesseract": "installed"})
    doctor._check_ocr(checks)
    assert checks[1].status == "ok"


# ---- the page ------------------------------------------------------------------------------


@pytest.fixture
def client(fx):
    from diagnoser.serve.app import ServeState, create_app

    _inventoried(fx)
    state = ServeState(ctx=fx.ctx, port=PORT, mode="real")
    c = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    return state, c


def _signed_in(client):
    state, c = client
    assert c.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return c


def test_the_benchmark_page_needs_the_session(client):
    state, c = client
    assert c.get("/benchmark").status_code == 403
    assert c.post("/benchmark/pages", headers={"Origin": ORIGIN}).status_code == 403
    assert c.get("/benchmark/crop/0123456789ab.png").status_code == 403


def test_the_owner_chooses_pages_on_the_page(fx, client, monkeypatch):
    c = _signed_in(client)
    inv = Inventory.load(fx.data_root / "private" / "inventory.json")
    fields = [f"p-{e.doc_id}-{n}" for e, n, _ in ocrbench.candidates(inv)]
    page = c.get("/benchmark").text
    assert "Scanned referral.pdf" in page and all(f'name="{f}"' in page for f in fields)
    digital = inv.lookup(*INVENTORY_CASES["digital"][:2]).doc_id
    assert f"p-{digital}-1" not in page
    form = {f: "on" for f in fields} | {f"p-{digital}-1": "on", "p-../x-1": "on"}
    assert c.post("/benchmark/pages", data=form).status_code == 403  # no Origin
    r = c.post("/benchmark/pages", data=form, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/benchmark?msg=pages"
    assert len(ocrbench.load_selection(fx.ctx)) == 5  # the digital page and the bad field are ignored
    r = c.post("/benchmark/pages", data={fields[0]: "on"}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/benchmark?msg=fewpages"
    monkeypatch.setattr(ocrbench, "MAX_PAGES", 2)
    r = c.post("/benchmark/pages", data={f: "on" for f in fields}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/benchmark?msg=toomany" and len(ocrbench.load_selection(fx.ctx)) == 1


def test_the_owner_judges_the_spots_against_crops(fx, client, run, fakes):
    c = _signed_in(client)
    _choose_all(fx)
    assert run(fx.ctx, "ocr-bench")[0] == 0
    results = ocrbench.load_results(fx.ctx)
    spots = results.spots()
    page = c.get("/benchmark").text
    assert "Where the engines disagree" in page and "Judge every spot" in page
    crop = c.get(f"/benchmark/crop/{spots[0].key}.png")
    assert crop.status_code == 200 and crop.headers["content-type"] == "image/png" and crop.content[:4] == b"\x89PNG"
    assert c.get("/benchmark/crop/ffffffffffff.png").status_code == 404
    assert c.get("/benchmark/crop/..%2Fresults.json").status_code == 404
    first = results.pages[0]
    assert c.get(f"/benchmark/page/{first.doc_id}-p{first.page}.png").status_code == 200

    answers = {}
    for s in spots:
        answers[f"v-{s.key}"] = NOTHING if s.readings["rapidocr"] is None else "rapidocr"
    answers[f"v-{spots[1].key}"] = "tesseract"  # not a choice for a spot Tesseract has no reading at
    r = c.post("/benchmark/verdicts", data=answers | {"v-ffffffffffff": "rapidocr"}, headers={"Origin": ORIGIN})
    assert r.headers["location"] == "/benchmark?msg=judged#spots"
    saved = ocrbench.load_verdicts(fx.ctx)
    assert len(saved) == 14 and spots[1].key not in saved and "ffffffffffff" not in saved
    answers[f"v-{spots[1].key}"] = "rapidocr"
    c.post("/benchmark/verdicts", data=answers, headers={"Origin": ORIGIN})
    page = c.get("/benchmark").text
    assert "Fewer errors: <strong>RapidOCR</strong>" in page
    code, out, err = run(fx.ctx, "ocr-bench")  # a re-run reads the same, so the verdicts carry over
    assert "15 spot(s) to judge, 15 already judged." in out


# ---- the real engines, on synthetic pages ----------------------------------------------------


def _render_fixture(fx, key, tmp_path):
    import pymupdf

    token, rel, *_ = INVENTORY_CASES[key]
    png = tmp_path / f"{key}.png"
    with pymupdf.open(fx.cfg.raw_roots[token] / rel) as doc:
        doc[0].get_pixmap(dpi=300, colorspace=pymupdf.csGRAY).save(png)
    return png


@pytest.mark.skipif(ocrbench.RapidOCREngine.installed() is None, reason="RapidOCR not installed")
def test_rapidocr_reads_a_synthetic_scan_offline(fx, tmp_path):
    png = _render_fixture(fx, "scan_text_layer", tmp_path)
    with ocrbench.no_network():
        words = ocrbench.RapidOCREngine().read(png)
    found = {n.text for n in numbers(words)}
    assert {"5.4", "112", "<100", "2.1"} <= found


@pytest.mark.skipif(ocrbench.tesseract_path() is None, reason="Tesseract not installed")
def test_tesseract_reads_a_synthetic_scan(fx, tmp_path):
    png = _render_fixture(fx, "scan_text_layer", tmp_path)
    engine = ocrbench.TesseractEngine()
    words = engine.read(png)
    found = {n.text for n in numbers(words)}
    assert {"5.4", "112"} <= found
    assert re.fullmatch(r"\d+(\.\d+)+", engine.version())
