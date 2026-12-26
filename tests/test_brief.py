"""The doctor brief (PLAN §6 M4): assembly from the cache, the HTML, the one-page PDF and the appendix."""

import json
import os
from datetime import date, timedelta
from pathlib import Path

import pymupdf
import pytest
from conftest import confirm_settings

from diagnoser import brief, brief_agent, events, history_form, issues, regimen, trends
from diagnoser.dates import day_words
from diagnoser.errors import UserError
from diagnoser.fixtures import write_demo_history
from diagnoser.inventory import sha256_file
from diagnoser.rebuild import run_rebuild

TODAY = "2026-11-30"
COMPUTED = "computed: outside printed range"  # the owner's wording, 2 Dec 2026
STATIN, VITD = "it-00000000000000a1", "it-00000000000000b2"
HOSTILE = '<script>alert("x")</script>'


def _ev(fx, kind, ts, profile="pa", **fields):
    events.append(fx.data_root, profile, "desktop", events.new(kind, ts, **fields))


def _log(fx):
    """A statin started then stopped, and vitamin D since some time in 2019 (still taken)."""
    _ev(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=STATIN, name="Examplestatin", item_kind="rx", ingredients=["examplestatin"])
    _ev(fx, regimen.STARTED, "2026-01-01T09:01:00Z", item_id=STATIN, date="2024-01-10", precision="day", dose_amount=10, dose_unit="mg",
        frequency={"per_day": 1}, source="self")
    _ev(fx, regimen.STOPPED, "2026-01-01T09:02:00Z", item_id=STATIN, date="2024-09", precision="month")
    _ev(fx, regimen.ADDED, "2026-01-01T09:03:00Z", item_id=VITD, name="Vitamin D3", item_kind="supplement", ingredients=["cholecalciferol"])
    _ev(fx, regimen.STARTED, "2026-01-01T09:04:00Z", item_id=VITD, date="2019", precision="year", dose_amount=1000, dose_unit="IU",
        frequency={"per_day": 1})


def _verified(fx, doc_id, profile="pa", **lists):
    folder = fx.data_root / "verified" / profile
    folder.mkdir(parents=True, exist_ok=True)
    doc = {"doc_id": doc_id, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1,
           "revision": 1, "machine": "desktop", "verified_at": "2025-05-02T12:00:00Z", **lists}
    (folder / f"{doc_id}.json").write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


def _lab(name, value, lo=None, hi=None, flag=None, day="2025-05-01"):
    row = {"page": 1, "collected_at": day, "analyte_raw": name, "value_raw": str(value), "value_num": float(value), "unit_raw": "U/L"}
    if lo is not None:
        row["ref_low"] = lo
    if hi is not None:
        row["ref_high"] = hi
    if flag:
        row["flag"] = flag
    return row


@pytest.fixture
def bfx(fx):
    write_demo_history(fx)
    _log(fx)
    run_rebuild(fx.ctx, fx.cfg)
    return fx


def _assemble(fx, profile="pa", **kw):
    conn = trends.open_cache(fx.ctx.cache_db)
    conn.row_factory = None
    try:
        return brief.assemble(conn, profile, TODAY, **kw)
    finally:
        conn.close()


def _fake_pdf(html_path, pdf_path, edge=None, timeout=None):
    """Stands in for headless Edge: a one-page PDF."""
    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "brief", fontsize=11)
    doc.save(pdf_path)
    doc.close()


def _vendor(fx):
    return sha256_file(fx.files["digital"])[:16]


# ---- assembly ----------------------------------------------------------------------------


def test_sections_come_in_plan_order_from_the_cache(bfx):
    b = _assemble(bfx)
    assert b["order"] == list(brief.SECTIONS) == list(b["sections"])
    s = b["sections"]

    labs = s["labs"]["rows"]
    assert [r["name"] for r in labs] == ["LDL cholesterol"]  # flagged H; A1c and TSH are within their ranges
    ldl = labs[0]
    assert (ldl["day"], ldl["value"], ldl["flag"], ldl["range"], ldl["cite"]) == ("2025-03-14", "112", "H", "<100", "A1")
    assert ldl["prior"] == ["3.1 mmol/L (2023-09-12)", "104 mg/dL (2024-03-15)"]
    assert s["labs"]["baseline_band"] is None
    assert brief.TITLES["labs"] == "Abnormal labs"  # no drift rule, so the heading must not claim one

    assert [(r["name"], r["dose"], r["since"]) for r in s["medications"]["rows"]] == [("Vitamin D3", "1000 IU once a day", "2019")]
    assert s["issues"] == {"rows": [], "more": 0, "available": True, "placeholder": False}  # M2b's tables, no issues yet
    assert s["allergies"]["rows"] == [] and s["allergies"]["negatives"]["available"] is True
    assert s["possibilities"] == {"rows": [], "more": 0, "available": True, "placeholder": False}  # none marked "considering"
    assert s["questions"]["placeholder"] and s["questions"]["rows"] == []

    loops = s["open_loops"]["rows"]
    assert [r["due_by"] for r in loops] == ["2024-09-15", "2025-06-14"]
    assert b["cited"] == [{"label": "A1", "doc_id": _vendor(bfx), "page": 1}, {"label": "A2", "doc_id": "d000000000000003", "page": 1}]
    assert [r["cite"] for r in loops] == ["A2", "A1"]


def test_a_result_outside_its_printed_range_is_listed_without_a_flag(fx):
    _verified(fx, "e000000000000001", lab_results=[_lab("Enzyme X", 500, 30, 400), _lab("Enzyme Y", 20, 30, 400, flag="N"),
                                                   _lab("Enzyme Z", 50, 30, 400)])
    run_rebuild(fx.ctx, fx.cfg)
    rows = {r["name"]: r for r in _assemble(fx)["sections"]["labs"]["rows"]}
    assert rows["Enzyme X"]["flag"] == COMPUTED
    assert rows["Enzyme Y"]["flag"] == COMPUTED  # "N" isn't a flag, but 20 is below 30
    assert "Enzyme Z" not in rows


def test_a_range_printed_with_its_unit_still_lists_the_result(fx):
    from diagnoser.extract import to_record
    from diagnoser.scrub import Scrubber
    from diagnoser.contract import Extraction

    rows = [
        {"page": 1, "analyte": "Glucose", "value": "104", "unit": "mg/dL", "ref_range": "65-99 mg/dL", "collected_at": "2025-05-01"},
        {"page": 1, "analyte": "Enzyme P", "value": ".62", "unit": "U/L", "ref_range": "<.50", "collected_at": "2025-05-01"},
        {"page": 1, "analyte": "Enzyme Q", "value": "0.2", "unit": "%", "ref_range": "0.0-0.4%", "collected_at": "2025-05-01"},
    ]
    record = to_record(Extraction.model_validate({"doc_type": "lab_report", "lab_results": rows}), Scrubber([]))
    _verified(fx, "e000000000000001", lab_results=record["lab_results"])
    run_rebuild(fx.ctx, fx.cfg)
    listed = {r["name"]: (r["value"], r["flag"]) for r in _assemble(fx)["sections"]["labs"]["rows"]}
    assert listed["Glucose"] == ("104", COMPUTED) and listed["Enzyme P"] == (".62", COMPUTED)
    assert "Enzyme Q" not in listed


def test_a_value_with_a_comparator_is_listed_only_when_it_must_be_outside_its_range(fx):
    _verified(fx, "e000000000000001", lab_results=[
        _lab("Enzyme C", 5, 10, 20) | {"value_raw": "<5", "comparator": "<"},
        _lab("Enzyme D", 1000, 0, 400) | {"value_raw": ">1000", "comparator": ">"},
        _lab("Enzyme E", 15, 10, 20) | {"value_raw": "<15", "comparator": "<"},  # could be 12
        _lab("Enzyme F", 5, 10, 20) | {"value_raw": ">5", "comparator": ">"},  # could be 15
    ])
    run_rebuild(fx.ctx, fx.cfg)
    listed = {r["name"]: (r["value"], r["flag"]) for r in _assemble(fx)["sections"]["labs"]["rows"] if r["name"].startswith("Enzyme")}
    assert listed == {"Enzyme C":("<5", COMPUTED), "Enzyme D": (">1000", COMPUTED)}


def _row(**kw):
    base = dict.fromkeys(("comparator", "value_std", "ref_low_std", "ref_high_std", "value_num", "ref_low", "ref_high"))
    return base | kw


def test_standard_units_decide_when_both_are_known():
    # Outside the printed range, inside the standard one (as a unit mix-up would leave it): standard wins.
    assert not brief._outside(_row(value_num=5.5, ref_low=1, ref_high=5, value_std=99, ref_low_std=70, ref_high_std=100))
    # And the reverse.
    assert brief._outside(_row(value_num=3, ref_low=1, ref_high=5, value_std=120, ref_low_std=70, ref_high_std=100))
    # Without standard bounds, the printed ones are used.
    assert brief._outside(_row(value_num=5.5, ref_low=1, ref_high=5, value_std=99))
    assert brief._outside(_row(value_num=5.5, comparator=">", ref_high=5))
    assert not brief._outside(_row(value_num=5.5, comparator="<", ref_high=5))
    assert not brief._outside(_row(value_num=5.5, comparator="ad", ref_high=5))  # a FHIR comparator with no known meaning here
    assert brief._outside(_row(value_num=5, comparator=">", ref_high=5)) and not brief._outside(_row(value_num=5, comparator=">=", ref_high=5))


@pytest.mark.parametrize("flag", ["H", "L", "HH", "LL", "A", "AA", "POS", "High", "low", "Abnormal", "Critical-High", "H*", " h "])
def test_known_abnormal_flags_count(flag):
    assert brief._flagged(flag)


@pytest.mark.parametrize("flag", [None, "", "N", "Normal", "NEG", "Negative", "ND", "Not detected", "nonreactive", "see note"])
def test_other_flags_do_not(flag):
    assert not brief._flagged(flag)


def test_flags_decide_through_the_pipeline(fx):
    _verified(fx, "e000000000000001", lab_results=[_lab("Enzyme N", 25, 10, 40, flag="Normal"), _lab("Enzyme G", 25, 10, 40, flag="NEG"),
                                                   _lab("Enzyme D", 25, 10, 40, flag="ND"), _lab("Enzyme H", 25, 10, 40, flag="H"),
                                                   _lab("Enzyme L", 25, 10, 40, flag="L")])
    run_rebuild(fx.ctx, fx.cfg)
    rows = {r["name"]: r["flag"] for r in _assemble(fx)["sections"]["labs"]["rows"]}
    assert {k: v for k, v in rows.items() if k.startswith("Enzyme")} == {"Enzyme H": "H", "Enzyme L": "L"}


def test_an_undated_result_takes_its_documents_date(fx):
    _verified(fx, "e000000000000001", lab_results=[_lab("Enzyme U", 500, 30, 400, day="2025-01-01")])
    undated = _lab("Enzyme U", 100, 30, 400)
    del undated["collected_at"]
    _verified(fx, "e000000000000002", lab_results=[undated])  # its document is dated 2025-05-01, so it is the latest
    run_rebuild(fx.ctx, fx.cfg)
    assert "Enzyme U" not in {r["name"] for r in _assemble(fx)["sections"]["labs"]["rows"]}


def test_only_the_latest_result_of_a_test_counts(fx):
    _verified(fx, "e000000000000001", lab_results=[_lab("Enzyme X", 500, 30, 400, day="2025-01-01"), _lab("Enzyme X", 100, 30, 400)])
    run_rebuild(fx.ctx, fx.cfg)
    assert "Enzyme X" not in {r["name"] for r in _assemble(fx)["sections"]["labs"]["rows"]}


def test_sections_are_capped_and_count_the_rest(fx):
    _verified(fx, "e000000000000001", lab_results=[_lab(f"Enzyme {i:02d}", 500, 30, 400) for i in range(brief.LIMITS["labs"] + 3)])
    run_rebuild(fx.ctx, fx.cfg)
    labs = _assemble(fx)["sections"]["labs"]
    assert (len(labs["rows"]), labs["more"]) == (brief.LIMITS["labs"], 4)  # and the fixture's flagged LDL


def test_open_loops_leave_out_follow_ups_closed_since_the_rebuild(bfx):
    rows = _assemble(bfx, closed={("d000000000000003", 0)})["sections"]["open_loops"]["rows"]
    assert [r["due_by"] for r in rows] == ["2025-06-14"]


def test_the_open_loops_hook_takes_the_scanners_shape(bfx):
    calls = []

    def scanner(conn, profile, today, closed):
        calls.append((profile, today, closed))
        return [{"text": "Scanner loop", "due_by": None, "doc_id": _vendor(bfx), "page": 1, "extra": "kept out"}]

    rows = _assemble(bfx, open_loops=scanner, closed={("x", 0)})["sections"]["open_loops"]["rows"]
    assert calls == [("pa", TODAY, {("x", 0)})]
    assert rows == [{"text": "Scanner loop", "due_by": None, "doc_id": _vendor(bfx), "page": 1, "line": None, "line_end": None,
                     "cite": "A1"}]


def test_render_takes_open_loops_from_the_scanner(bfx, monkeypatch):
    from diagnoser import followups

    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    calls, real = [], followups.open_loops

    def spy(conn, profile, today, closed=frozenset()):
        calls.append((profile, today))
        return real(conn, profile, today, closed)

    monkeypatch.setattr(followups, "open_loops", spy)
    path, _ = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert calls == [("pa", TODAY)]
    rows = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]["open_loops"]["rows"]
    # The scanner's entries hold no text; the text and page are read from the follow-up rows.
    assert [(r["text"], r["page"], r["cite"]) for r in rows] == [
        ("Repeat the lipid panel in six months.", 1, "A2"), ("Repeat lipid panel in 3 months", 1, "A1"),
    ]


def test_render_reads_closures_from_the_event_files(bfx, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    _ev(bfx, "follow_up_closed", "2026-02-01T09:00:00Z", doc_id="d000000000000003", row=0, status="closed")
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert n["open_loops"] == 1
    data = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))
    assert [r["due_by"] for r in data["sections"]["open_loops"]["rows"]] == ["2025-06-14"]


def test_an_unknown_or_malformed_profile_is_refused(bfx):
    with pytest.raises(UserError, match="no profile with that token; if it was added since, run Update database on Setup"):
        _assemble(bfx, "zz")
    with pytest.raises(UserError, match="profile token"):
        brief.export_dir(bfx.data_root, "../pa", TODAY)


def test_with_no_cache_the_refusal_names_the_setup_button(tmp_path):
    with pytest.raises(UserError, match=r"no cache yet; run Update database on Setup \(or `uv run diagnoser rebuild`\)"):
        brief.current(tmp_path, tmp_path / "missing.db", "pa", TODAY)


# ---- the HTML -----------------------------------------------------------------------------


def test_the_html_escapes_hostile_strings(fx):
    _ev(fx, regimen.ADDED, "2026-01-01T09:00:00Z", item_id=VITD, name=HOSTILE, item_kind="supplement")
    _ev(fx, regimen.STARTED, "2026-01-01T09:01:00Z", item_id=VITD, date="2020", precision="year", dose_unit="<b>mg</b>")
    _verified(fx, "e000000000000001", lab_results=[_lab('<img src=x onerror="alert(1)">', 500, 30, 400)],
              follow_ups=[{"page": 1, "text": "</td></tr></table><script>bad()</script>"}])
    run_rebuild(fx.ctx, fx.cfg)
    html = brief.render_html(_assemble(fx))
    assert "<script>" not in html and "<img" not in html and "<b>mg" not in html
    assert "&lt;script&gt;alert(&#34;x&#34;)&lt;/script&gt;" in html
    assert "&lt;img src=x onerror=&#34;alert(1)&#34;&gt;" in html
    assert "default-src 'none'" in html  # the page may load nothing


def test_an_empty_profile_renders(fx, monkeypatch):
    run_rebuild(fx.ctx, fx.cfg)
    b = _assemble(fx, "pb")
    assert all(not b["sections"][k]["rows"] for k in brief.SECTIONS) and b["cited"] == []
    html = brief.render_html(b)
    for title in brief.TITLES.values():
        assert title in html
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    path, n = brief.render(fx.cfg, fx.ctx.cache_db, "pb", TODAY)
    assert (n["brief_pages"], n["appended"], n["not_found"]) == (1, 0, 0)
    with pymupdf.open(path) as doc:
        assert doc.page_count == 1


# ---- the PDF and the appendix ---------------------------------------------------------


def test_the_appendix_is_the_cited_pages(bfx, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert path == bfx.data_root / "exports" / "pa" / f"{TODAY}-brief" / "brief.pdf"
    assert {p.name for p in path.parent.iterdir()} == {"brief.pdf", "brief.html", "brief.json"}
    # Two pages are cited; the earlier report was never inventoried, so it has no original to append.
    assert (n["cited"], n["appended"], n["not_found"]) == (2, 1, 1)
    with pymupdf.open(path) as doc:
        assert doc.page_count == 1 + n["appended"]
        text = doc[1].get_text()
    assert f"A1  {_vendor(bfx)} p.1" in text
    assert "Hemoglobin A1c" in text  # the original page itself


def test_a_changed_original_is_not_appended(bfx, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((72, 72), "changed since the inventory", fontsize=11)
        doc.save(bfx.files["digital"])
    _, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert (n["appended"], n["not_found"]) == (0, 2)


def _cite_inventoried(fx, key, doc_id_out):
    """Inventory fixture file `key` and cite its page 1 from an allergy in a verified document."""
    from diagnoser.inventory import Inventory

    inv_path = fx.data_root / "private" / "inventory.json"
    inv = Inventory.load_or_empty(inv_path)
    entry = inv.add("pa1", fx.files[key].relative_to(fx.cfg.raw_roots["pa1"]).as_posix(), sha256_file(fx.files[key]))
    inv_path.write_text(inv.to_json(), encoding="utf-8")
    _verified(fx, entry.doc_id, allergies=[{"substance": "Synthetic allergen", "basis": "clinician", "page": 1}])
    doc_id_out.append(entry.doc_id)


def test_an_encrypted_original_is_counted_not_fatal(bfx, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    ids = []
    _cite_inventoried(bfx, "encrypted", ids)
    run_rebuild(bfx.ctx, bfx.cfg)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert ids[0] in {c["doc_id"] for c in json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["cited"]}
    assert (n["cited"], n["appended"], n["not_found"]) == (3, 1, 2)
    with pymupdf.open(path) as doc:
        assert doc.page_count == 2


def test_an_original_that_fails_to_insert_is_counted_not_fatal(bfx, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    real = brief._source_page

    def broken(cfg, inventory, doc_id, page):
        if doc_id == _vendor(bfx):
            raise RuntimeError("cannot convert")
        return real(cfg, inventory, doc_id, page)

    monkeypatch.setattr(brief, "_source_page", broken)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert (n["appended"], n["not_found"]) == (0, 2)
    with pymupdf.open(path) as doc:
        assert doc.page_count == 1


def test_an_edge_timeout_kills_the_whole_process_tree(tmp_path, monkeypatch):
    import subprocess

    class FakeProc:
        pid = 4242
        killed = False

        def wait(self, timeout=None):
            if not self.killed:
                raise subprocess.TimeoutExpired("msedge", timeout)
            return 1

        def kill(self):
            self.killed = True

    proc, ran, profiles = FakeProc(), [], []
    monkeypatch.setattr(brief, "kill_profile", profiles.append)  # a second process isn't in the first one's tree
    monkeypatch.setattr(brief.subprocess, "Popen", lambda cmd, **kw: proc)
    monkeypatch.setattr(brief.subprocess, "run", lambda cmd, **kw: ran.append(cmd))
    monkeypatch.setattr(brief.sys, "platform", "win32")
    html = tmp_path / "b.html"
    html.write_text("<p>x</p>", encoding="utf-8")
    with pytest.raises(UserError, match="within 5 seconds"):
        brief.html_to_pdf(html, tmp_path / "b.pdf", edge=tmp_path / "msedge.exe", timeout=5)
    assert ran == [["taskkill", "/T", "/F", "/PID", "4242"]]
    assert proc.killed
    assert [Path(p).name.startswith("diagnoser-edge-") for p in profiles] == [True]


def test_only_the_edge_processes_of_the_throwaway_profile_are_ended(monkeypatch):
    ran = []
    monkeypatch.setattr(brief.sys, "platform", "win32")
    monkeypatch.setattr(brief.subprocess, "run", lambda cmd, **kw: ran.append((cmd, kw["env"]["DIAGNOSER_EDGE_PROFILE"])))
    brief.kill_profile(Path("somewhere") / "diagnoser-edge-a1b2")
    brief.kill_profile(Path("somewhere"))  # not one of ours: every other Edge window would match a broad name
    (cmd, name), = ran
    assert name == "diagnoser-edge-a1b2"
    assert "Name='msedge.exe'" in cmd[-1] and "CommandLine.Contains($env:DIAGNOSER_EDGE_PROFILE)" in cmd[-1]


def _handed_off(tmp_path, monkeypatch, steps):
    """Edge whose first process exits 0 at once; `steps` then run one per poll, given the PDF path and the profile.
    The profiles whose processes were ended are collected in `_handed_off.ended`."""
    _handed_off.ended = []
    monkeypatch.setattr(brief, "kill_profile", _handed_off.ended.append)
    class Gone:
        pid, returncode = 4242, 0

        def wait(self, timeout=None):
            return 0

    profile = []

    def popen(cmd, **kw):
        profile.append(Path(next(a for a in cmd if a.startswith("--user-data-dir=")).split("=", 1)[1]))
        return Gone()

    clock, left = [0.0], list(steps)

    def sleep(seconds):
        clock[0] += seconds
        if left:
            left.pop(0)(tmp_path / "b.pdf", profile[0])

    monkeypatch.setattr(brief.subprocess, "Popen", popen)
    monkeypatch.setattr(brief.time, "sleep", sleep)
    monkeypatch.setattr(brief.time, "monotonic", lambda: clock[0])
    html = tmp_path / "b.html"
    html.write_text("<p>x</p>", encoding="utf-8")
    return lambda: brief.html_to_pdf(html, tmp_path / "b.pdf", edge=tmp_path / "msedge.exe", timeout=60), clock


def test_the_pdf_is_awaited_when_edge_hands_off_to_another_process(tmp_path, monkeypatch):
    seen = []
    go, _clock = _handed_off(tmp_path, monkeypatch, [
        lambda pdf, prof: (prof / "lockfile").write_bytes(b""),
        lambda pdf, prof: pdf.write_bytes(b"%PDF-1.4 half"),
        lambda pdf, prof: pdf.write_bytes(b"%PDF-1.4 whole %%EOF"),
        lambda pdf, prof: seen.append(prof.is_dir()),  # the profile stays until the browser has left it
        lambda pdf, prof: (prof / "lockfile").unlink(),
    ])
    go()
    assert seen == [True]
    assert _handed_off.ended == []  # it left by itself


def test_a_handed_off_browser_that_leaves_no_pdf_fails_without_the_full_wait(tmp_path, monkeypatch):
    go, clock = _handed_off(tmp_path, monkeypatch, [
        lambda pdf, prof: (prof / "lockfile").write_bytes(b""),
        lambda pdf, prof: pdf.write_bytes(b"%PDF-1.4 half"),
        lambda pdf, prof: (prof / "lockfile").unlink(),
    ])
    with pytest.raises(UserError, match="didn't write"):
        go()
    assert clock[0] < 5


def test_a_handed_off_browser_that_never_starts_stops_at_the_timeout(tmp_path, monkeypatch):
    go, clock = _handed_off(tmp_path, monkeypatch, [])
    with pytest.raises(UserError, match="didn't write"):
        go()
    assert 60 <= clock[0] < 61


def test_a_browser_that_lingers_after_the_pdf_is_waited_for_only_briefly(tmp_path, monkeypatch):
    go, clock = _handed_off(tmp_path, monkeypatch, [
        lambda pdf, prof: ((prof / "lockfile").write_bytes(b""), pdf.write_bytes(b"%PDF-1.4 whole %%EOF")),
    ])
    go()
    assert brief.EDGE_EXIT_WAIT <= clock[0] < brief.EDGE_EXIT_WAIT + 1
    assert len(_handed_off.ended) == 1


def test_a_handed_off_browser_that_hangs_is_ended_at_the_timeout(tmp_path, monkeypatch):
    go, clock = _handed_off(tmp_path, monkeypatch, [lambda pdf, prof: (prof / "lockfile").write_bytes(b"")])
    with pytest.raises(UserError, match="didn't write"):
        go()
    assert 60 <= clock[0] < 61 and len(_handed_off.ended) == 1


def test_a_pdf_still_held_open_keeps_the_clean_error(bfx, monkeypatch):
    def held(html_path, pdf_path, edge=None, timeout=None):
        pdf_path.write_bytes(b"%PDF-1.4 half")
        raise UserError("Edge didn't write the brief's PDF")

    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self.suffix == ".tmp":
            raise PermissionError(13, "in use")
        real(self, missing_ok)

    monkeypatch.setattr(brief, "html_to_pdf", held)
    monkeypatch.setattr(Path, "unlink", unlink)
    with pytest.raises(UserError, match="didn't write"):
        brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)


def test_missing_edge_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setattr(brief, "find_edge", lambda: None)
    html = tmp_path / "b.html"
    html.write_text("<p>x</p>", encoding="utf-8")
    with pytest.raises(UserError) as exc:
        brief.html_to_pdf(html, tmp_path / "b.pdf")
    assert "Edge wasn't found" in str(exc.value) and str(tmp_path) not in str(exc.value)


def _stuff(fx, meds=6):
    """More of everything than the page shows, with long names, so the caps are what keeps it to one page; the current
    medicines and allergies, which all print, are few enough for one page."""
    long = "Extended-release combination supplement with an unusually long printed name"
    for i in range(meds):
        item = f"it-{i:016x}"
        _ev(fx, regimen.ADDED, f"2026-01-01T09:{i:02d}:00Z", item_id=item, name=f"{long} {i}", item_kind="supplement")
        _ev(fx, regimen.STARTED, f"2026-01-01T10:{i:02d}:00Z", item_id=item, date="2021-03", precision="month", dose_amount=500,
            dose_unit="mg", frequency={"per_day": 2, "text": "with food, morning and evening"})
    _verified(fx, "e000000000000001",
              lab_results=[_lab(f"{long} test {i:02d}", 500, 30, 400) for i in range(brief.LIMITS["labs"] + 5)],
              allergies=[{"substance": f"{long} {i}", "reaction": "rash and swelling of the hands", "severity": "moderate",
                          "basis": "clinician", "page": 1} for i in range(5)],
              follow_ups=[{"page": 1, "text": f"{long}: repeat in three months and compare with the earlier result {i}",
                           "due_by": f"2026-0{1 + i % 9}-01"} for i in range(brief.LIMITS["open_loops"] + 4)])
    # A later report that may answer the two loops printed at the tightest fit, so both print their second line.
    _verified(fx, "e000000000000002", doc_date="2025-08-01", lab_results=[_lab("Lipid panel", 5)])


LONG_DETAIL = ("a synthetic detail the owner typed " * 10)[:issues.TEXT_MAX]  # the longest the Issues page takes


def _later_tables(fx, n=1):
    """Rows in the issue and `exclusions` tables, added to the built cache with `n` rows each."""
    import sqlite3

    conn = sqlite3.connect(fx.ctx.cache_db)
    for i in range(n):
        conn.execute("INSERT INTO issues (issue_id, profile_id, title, body_site, onset, status, source) "
                     "VALUES (?, 1, ?, 'left zindle, lateral side', '2025-01-10', 'active', 'page')",
                     (f"is-{i}", f"Synthetic issue with a long descriptive title {i}"))
        conn.executemany("INSERT INTO issue_checkins (profile_id, issue_id, ts, severity_0_10, source) VALUES (1, ?, ?, ?, 'page')",
                         [(f"is-{i}", f"2025-0{m}-01", m) for m in range(1, 8)])
        # The other profile's check-ins under the same id never reach this profile's trajectory.
        conn.execute("INSERT INTO issue_checkins (profile_id, issue_id, ts, severity_0_10, source) VALUES (2, ?, '2025-09-01', 0, 'page')",
                     (f"is-{i}",))
        conn.execute("INSERT INTO exclusions (excl_id, profile_id, scope, match_label, reason, basis, doc_id, page, stated_at, active) "
                     "VALUES (?, 1, 'condition', ?, 'Synthetic reason', 'test_result', ?, 1, '2025-02-01', 1)",
                     (f"ex-{i}", f"Synthetic negative {i}", _vendor(fx)))
        # Every question an issue without a body system asks, answered, with a typed detail where one is asked for.
        conn.executemany(
            "INSERT INTO issue_answers (profile_id, issue_id, key, question, answer, detail, answered_at, source, term) "
            "VALUES (1, ?, ?, ?, ?, ?, '2025-01-11T09:00:00Z', 'history', ?)",
            [(f"is-{i}", q.key, q.text, "yes" if q.choices == history_form.YES_NO else q.choices[0],
              LONG_DETAIL if q.detail else None, q.term) for q in history_form.COMMON])
    conn.execute("INSERT INTO issues (issue_id, profile_id, title, onset, status, source) VALUES ('is-x', 1, 'Closed one', '2020-01-01', 'closed', 'page')")
    conn.execute("INSERT INTO exclusions (excl_id, profile_id, issue_id, scope, match_label, reason, basis, stated_at, active) "
                 "VALUES ('ex-x', 1, 'is-0', 'condition', 'Issue-only', 'Synthetic reason', 'test_result', '2025-02-01', 1)")
    conn.commit()
    conn.close()


def test_issues_and_negatives_are_read_once_their_tables_exist(bfx):
    _later_tables(bfx)
    s = _assemble(bfx)["sections"]
    assert [(r["title"], r["severities"]) for r in s["issues"]["rows"]] == [("Synthetic issue with a long descriptive title 0", [3, 4, 5, 6, 7])]
    neg = s["allergies"]["negatives"]
    assert neg["available"] and [(r["match_label"], r["cite"]) for r in neg["rows"]] == [("Synthetic negative 0", "A1")]


def test_a_negative_is_printed_on_the_local_day_it_was_stated(bfx, monkeypatch):
    """A ruling's `stated_at` is its event's UTC stamp: one made on an evening west of UTC prints as that evening's day."""
    import sqlite3
    from datetime import timedelta, timezone

    from diagnoser import dates

    _later_tables(bfx)
    conn = sqlite3.connect(bfx.ctx.cache_db)
    conn.execute("UPDATE exclusions SET stated_at = '2025-02-01T02:00:00Z' WHERE excl_id = 'ex-0'")
    conn.commit()
    conn.close()
    monkeypatch.setattr(dates, "LOCAL_ZONE", timezone(timedelta(hours=-5)))
    html = brief.render_html(_assemble(bfx))
    assert "<td>Synthetic negative 0</td><td>31 Jan 2025</td>" in html and "2025-02-01T" not in html


HISTORY_ISSUE = "is-00000000000000d1"


def _history(fx):
    """A joint issue whose history holds a choice, a yes with its detail, noes, a "not sure", and another system's question."""
    _ev(fx, issues.REPORTED, "2026-02-01T09:00:00Z", issue_id=HISTORY_ISSUE, issue="Sore zindle", onset="2026-01", body_system="msk")
    _ev(fx, issues.ANSWERED, "2026-02-01T09:05:00Z", issue_id=HISTORY_ISSUE, answers={
        "side": {"question": "Which side is it on?", "answer": "left"},
        "spread": {"question": "Does it spread to, or move to, anywhere else?", "answer": "yes", "detail": "down the shin"},
        "night": {"question": "Does it wake you at night?", "answer": "no"},
        "fever": {"question": "Have you had a fever, chills or sweats with it?", "answer": history_form.NOT_SURE},
        "msk_swelling": {"question": "Is there swelling?", "answer": "no"},
        "skin_itch": {"question": "Is it itchy?", "answer": "yes"},  # the joint system doesn't ask it
    })
    run_rebuild(fx.ctx, fx.cfg)


def test_history_answers_print_under_their_issue(bfx):
    _history(bfx)
    [row] = [r for r in _assemble(bfx)["sections"]["issues"]["rows"] if r["issue_id"] == HISTORY_ISSUE]
    assert row["history"] == {
        "choices": [{"label": "laterality", "answer": "left", "detail": None}],
        "yes": [{"label": "radiation", "detail": "down the shin"}],
        "no": [{"label": "nocturnal symptoms", "detail": None}, {"label": "swelling or effusion", "detail": None}],
        "not_sure": [{"label": "constitutional symptoms", "detail": None}],
        "more": 0,
    }
    html = brief.render_html(_assemble(bfx))
    assert ('<tr class="history"><td colspan="5" class="full"><b>History:</b> laterality: left &middot; Yes: radiation (down the shin) '
            "&middot; No: nocturnal symptoms; swelling or effusion &middot; Not sure: constitutional symptoms</td></tr>") in html
    assert "pruritus" not in html  # a question the system doesn't ask


def test_history_answers_are_capped_in_the_pages_order(bfx):
    _history(bfx)
    [row] = [r for r in _assemble(bfx, limits={"history": 2})["sections"]["issues"]["rows"] if r["issue_id"] == HISTORY_ISSUE]
    assert (row["history"]["choices"], row["history"]["no"], row["history"]["more"]) == (
        [{"label": "laterality", "answer": "left", "detail": None}], [], 3)
    assert row["history"]["not_sure"] == []  # it never takes a known answer's place
    assert "+3 more not shown" in brief.render_html(_assemble(bfx, limits={"history": 2}))


def test_a_cache_without_answers_prints_its_issues_without_a_history(bfx):
    import sqlite3

    _history(bfx)
    conn = sqlite3.connect(bfx.ctx.cache_db)
    conn.execute("DROP TABLE issue_answers")
    conn.commit()
    conn.close()
    s = _assemble(bfx)["sections"]["issues"]
    assert [r["title"] for r in s["rows"]] == ["Sore zindle"] and "History:" not in brief.render_html(_assemble(bfx))


def test_a_cache_without_body_systems_reads_the_common_questions(bfx):
    import sqlite3

    _history(bfx)
    conn = sqlite3.connect(bfx.ctx.cache_db)
    conn.execute("ALTER TABLE issues DROP COLUMN body_system")
    conn.commit()
    conn.close()
    [row] = [r for r in _assemble(bfx)["sections"]["issues"]["rows"] if r["issue_id"] == HISTORY_ISSUE]
    assert row["history"]["no"] == [{"label": "nocturnal symptoms", "detail": None}]  # the joint question is left out


def test_a_hostile_history_detail_is_escaped(bfx):
    _history(bfx)
    _ev(bfx, issues.ANSWERED, "2026-02-02T09:00:00Z", issue_id=HISTORY_ISSUE,
        answers={"start_event": {"question": "Did anything happen?", "answer": "yes", "detail": HOSTILE}})
    run_rebuild(bfx.ctx, bfx.cfg)
    html = brief.render_html(_assemble(bfx))
    assert HOSTILE not in html and "&lt;script&gt;" in html


# Skipped where Edge is absent, except on CI (GitHub sets CI=true), whose Windows runner has Edge: there a
# missing Edge fails the run instead of silently dropping the one-page checks.
NEEDS_EDGE = pytest.mark.skipif(
    brief.find_edge() is None and not os.environ.get("CI"), reason="Microsoft Edge isn't installed, so the PDF can't be printed here"
)


@NEEDS_EDGE
@pytest.mark.slow
def test_the_brief_prints_to_one_page_with_edge(bfx):
    _stuff(bfx, meds=3)
    run_rebuild(bfx.ctx, bfx.cfg)
    _later_tables(bfx, n=8)
    brief_agent.draft(bfx.data_root, bfx.ctx.cache_db, "pa", [("Is it worth asking " * 12)[:195] + f" {i}?" for i in range(5)], TODAY)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert n["brief_pages"] == 1
    with pymupdf.open(path) as doc:
        assert doc.page_count == 1 + n["appended"]
        first = doc[0].get_text()
    assert brief.TITLES["open_loops"] in first and "more not shown" in first and "History:" in first
    data = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))
    loops = data["sections"]["open_loops"]["rows"]
    assert loops and all(r.get("answer") for r in loops) and first.count("A later report may answer this") == len(loops)
    flat = "".join(first.split())
    for r in data["sections"]["medications"]["rows"]:  # printed whole, wrapped or not
        assert "".join(r["dose"].split()) in flat and "".join(r["name"].split()) in flat


LONG_DOSE = "with food, half in the morning and half in the evening, skipped on travel days; " * 2 + "END OF DOSE"


def _long_doses(fx, n=12):
    for i in range(n):
        item = f"it-{i + 100:016x}"
        _ev(fx, regimen.ADDED, f"2026-01-03T09:{i:02d}:00Z", item_id=item, name=f"Aaa item {i}", item_kind="supplement")
        _ev(fx, regimen.STARTED, f"2026-01-03T10:{i:02d}:00Z", item_id=item, date="2021", precision="year", dose_amount=i + 1,
            dose_unit="drop", frequency={"per_day": 2, "text": LONG_DOSE})
    run_rebuild(fx.ctx, fx.cfg)


@NEEDS_EDGE
@pytest.mark.slow
def test_long_doses_wrap_and_print_whole_on_as_many_pages_as_they_need_with_edge(bfx):
    _stuff(bfx)
    _long_doses(bfx)
    _later_tables(bfx, n=8)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    with pymupdf.open(path) as doc:
        flat = "".join("".join(doc[i].get_text() for i in range(n["brief_pages"])).split())
    rows = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]["medications"]["rows"]
    assert len(rows) == 19 and flat.count("ENDOFDOSE") == 12  # 6 and vitamin D beside them
    assert all("".join(r["dose"].split()) in flat for r in rows)


def test_what_wraps_on_the_brief_is_what_must_never_be_cut(bfx):
    """An issue's name and place, a medicine's name and dose, a test's name and flag, and a line still to be done."""
    _long_doses(bfx, n=1)
    html = brief.render_html(_assemble(bfx))
    assert f'<td class="full">1 drop twice a day, {LONG_DOSE}</td>' in html and '<td class="full">Aaa item 0</td>' in html
    s = _assemble(bfx)["sections"]
    assert html.count('class="full"') == 2 * len(s["issues"]["rows"]) + 2 * len(s["medications"]["rows"]) + 2 * len(s["labs"]["rows"]) + len(s["open_loops"]["rows"])


@NEEDS_EDGE
@pytest.mark.slow
def test_the_computed_marker_prints_whole_on_one_page_with_edge(bfx):
    _stuff(bfx)
    _verified(bfx, "e000000000000002", lab_results=[_lab("Aaa computed", 500, 30, 400), _lab("Aaa printed", 500, 30, 400, flag="Critical-High")])
    run_rebuild(bfx.ctx, bfx.cfg)
    _later_tables(bfx, n=8)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert n["brief_pages"] == 1
    with pymupdf.open(path) as doc:
        flat = "".join(doc[0].get_text().split())
    rows = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]["labs"]["rows"]
    assert [r["flag"] for r in rows if r["name"].startswith("Aaa")] == [COMPUTED, "Critical-High"] and "Critical-High" in flat
    computed = [r for r in rows if r["flag"] == COMPUTED]
    assert flat.count("".join(COMPUTED.split())) == len(computed)
    assert all(day_words(r["day"]).replace(" ", "") in flat for r in rows if r["day"])  # the narrower Date column still holds a whole date


def _pages_pdf(counts, sizes):
    """Stands in for Edge, printing the next number of pages in `counts` each time and noting the type size."""
    import re

    left = list(counts)

    def fake(html_path, pdf_path, edge=None, timeout=None):
        sizes.append(re.search(r"font: ([\d.]+)pt/1.2", html_path.read_text(encoding="utf-8")).group(1))
        with pymupdf.open() as doc:
            for _ in range(left.pop(0)):
                doc.new_page()
            doc.save(pdf_path)

    return fake


def test_render_tightens_until_one_page(bfx, monkeypatch):
    _verified(bfx, "e000000000000001", lab_results=[_lab(f"Enzyme {i:02d}", 500, 30, 400) for i in range(9)])
    run_rebuild(bfx.ctx, bfx.cfg)
    sizes = []
    monkeypatch.setattr(brief, "html_to_pdf", _pages_pdf([2, 2, 2, 1], sizes))
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert sizes == ["8", "7.5", "7", "7"] and n["brief_pages"] == 1
    labs = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]["labs"]
    assert (len(labs["rows"]), labs["more"]) == (6, 4)  # the saved input is what was printed, the rest counted
    assert n["labs"] == 10 and {p.name for p in path.parent.iterdir()} == {"brief.pdf", "brief.html", "brief.json"}


def test_a_brief_no_step_fits_is_the_normal_one_again_and_says_how_long_it_is(bfx, monkeypatch):
    _verified(bfx, "e000000000000001", lab_results=[_lab(f"Enzyme {i:02d}", 500, 30, 400) for i in range(9)])
    run_rebuild(bfx.ctx, bfx.cfg)
    sizes = []
    monkeypatch.setattr(brief, "html_to_pdf", _pages_pdf([2] * len(brief.FITS), sizes))
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    assert n["brief_pages"] == 2 and sizes == ["8", "7.5", "7", "7", "6.5", "6.5", "8"]  # a step with nothing to cut isn't printed
    labs = json.loads((path.parent / brief.INPUT).read_text(encoding="utf-8"))["sections"]["labs"]
    assert (len(labs["rows"]), labs["more"]) == (brief.LIMITS["labs"], 2)  # cutting them further gained nothing
    assert "+2 more not shown" in (path.parent / brief.HTML).read_text(encoding="utf-8")
    assert "2 brief page(s)" in brief.summary("pa", n)


def test_each_step_cuts_more_until_the_last_which_is_the_normal_brief():
    caps = [brief.LIMITS | extra for _, extra in brief.FITS[:-1]]
    for key in brief.LIMITS:
        assert [c[key] for c in caps] == sorted((c[key] for c in caps), reverse=True)
    assert brief.FITS[-1] == brief.FITS[0] == (8, {})


# ---- the CLI ----------------------------------------------------------------------------


def test_cli_render_prints_counts_and_the_path_token_only(bfx, run, monkeypatch):
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, "brief", "render", "pa")
    assert code == 0, err
    assert "Rendered the brief for profile pa: 1 lab result(s)" in out
    assert "1 cited page(s) or document lines appended" in out
    assert "Saved to <data root>" in out and "exports" in out
    low = (out + err).lower()
    for s in bfx.planted:
        assert s.lower() not in low
    assert str(bfx.base).lower() not in low and str(bfx.base).replace("\\", "/").lower() not in low


@pytest.mark.parametrize("argv", [["brief", "render"], ["brief", "render", "pa", "pb"], ["brief", "render", "../pa"]])
def test_cli_render_needs_one_profile_token(bfx, run, argv):
    confirm_settings(bfx)
    code, out, err = run(bfx.ctx, *argv)
    assert code == 2 and "profile token" in err


def test_cli_render_refuses_until_settings_are_confirmed(bfx, run):
    code, out, err = run(bfx.ctx, "brief", "render", "pa")
    assert code == 3 and "model-training" in err


# ---- name, date of birth and label (owner, 1 Dec 2026) ----------------------------------------


def _profiles(fx, pa_extra: str) -> None:
    path = fx.data_root / "private" / "profiles.toml"
    text = path.read_text(encoding="utf-8").replace("[profiles.pb]", "", 1)
    head, _, tail = text.partition("\n\n")
    path.write_text(head + "\n" + pa_extra + "\n\n[profiles.pb]" + tail, encoding="utf-8")


def test_render_fills_name_and_birth_date_into_the_page_only(bfx, monkeypatch):
    from diagnoser.fixtures import OWNER

    _profiles(bfx, "birth_date = 1979-04-17")
    monkeypatch.setattr(brief, "html_to_pdf", _fake_pdf)
    path, _ = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    html = (path.parent / brief.HTML).read_text(encoding="utf-8")
    assert f"<span>{OWNER}</span>" in html and "<span class=\"dob\">17 Apr 1979</span>" in html
    data = (path.parent / brief.INPUT).read_text(encoding="utf-8")
    assert OWNER not in data and "1979-04-17" not in data  # brief.json never holds them


def test_brief_name_wins_and_a_bad_birth_date_stays_blank(bfx):
    _profiles(bfx, 'brief_name = "Quillon  Q.  Testperson"\nbirth_date = "1979-02-30"')
    assert brief.identity(bfx.data_root, "pa") == {"name": "Quillon Q. Testperson"}


def test_no_profiles_file_leaves_both_lines_blank(fx):
    (fx.data_root / "private" / "profiles.toml").unlink()
    assert brief.identity(fx.data_root, "pa") == {}


def test_the_page_says_not_medical_advice_and_blanks_without_identity(bfx):
    html = brief.render_html(_assemble(bfx))
    assert "Prepared by the patient &middot; not medical advice" in html
    assert "Name: <span>\u00a0</span>" in html and "Date of birth: <span class=\"dob\">\u00a0</span>" in html


def test_a_hostile_name_is_escaped(bfx):
    html = brief.render_html(_assemble(bfx), {"name": HOSTILE})
    assert "<script>" not in html and "&lt;script&gt;" in html


def test_a_medication_change_the_cache_lacks_stops_the_brief_until_rebuild(bfx):
    from diagnoser import regimen

    brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY)
    _ev(bfx, regimen.ADDED, "2026-11-20T10:00:00Z", item_id="it-000000c4", name="Newmycin", item_kind="rx", ingredients=["Newmycin"])
    with pytest.raises(UserError, match="latest entries"):
        brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY)
    brief.current(bfx.data_root, bfx.ctx.cache_db, "pb", TODAY)  # the other profile's brief isn't held up
    run_rebuild(bfx.ctx, bfx.cfg)
    assert brief.current(bfx.data_root, bfx.ctx.cache_db, "pa", TODAY)


def test_uncoded_results_of_one_name_are_a_row_per_specimen(bfx):
    def sample(name, value, specimen, month):
        row = _lab(name, value, 30, 400, day=f"2025-{month:02d}-01")
        return row | ({"specimen": specimen} if specimen else {})

    _verified(bfx, "e000000000000002", lab_results=[
        sample("Frobnite", 500, "Urine", 1), sample("Frobnite", 600, "Blood", 2),
        sample("Frobnite", 700, "Urine", 3), sample("Frobnite", 800, "Whole blood", 4),
        sample("Quindle", 510, "Urine", 1), sample("Quindle", 610, None, 2),  # urine never takes an unnamed one in
        sample("Gorbel", 520, "Serum", 1), sample("Gorbel", 620, None, 2),  # blood does, as before
    ])
    run_rebuild(bfx.ctx, bfx.cfg)
    rows = [r for r in _assemble(bfx)["sections"]["labs"]["rows"] if r["name"] in ("Frobnite", "Quindle", "Gorbel")]
    got = {(r["name"], r["value"]): (r["specimen"], [p.split()[0] for p in r["prior"]]) for r in rows}
    assert got == {
        ("Frobnite", "700"): ("Urine", ["500"]), ("Frobnite", "800"): ("Whole blood", ["600"]),
        ("Quindle", "510"): ("Urine", []), ("Quindle", "610"): (None, []),
        ("Gorbel", "620"): (None, ["520"]),
    }


def test_rows_of_one_printed_name_show_their_specimen_when_it_differs(bfx):
    _verified(bfx, "e000000000000001", lab_results=[
        _lab("Zindle", 500, 30, 400) | {"specimen": "Urine", "loinc": "2350-7"},
        _lab("Zindle", 600, 30, 400) | {"specimen": "Serum", "loinc": "2345-7"},
        _lab("Zindle", 700, 30, 400) | {"loinc": "14749-6"},
        _lab("Plimsol", 800, 30, 400) | {"specimen": "Serum"},
    ])
    run_rebuild(bfx.ctx, bfx.cfg)
    b = _assemble(bfx)
    rows = {(r["name"], r["value"]): r["specimen"] for r in b["sections"]["labs"]["rows"] if r["name"] in ("Zindle", "Plimsol")}
    assert rows == {("Zindle", "500"): "Urine", ("Zindle", "600"): "Serum", ("Zindle", "700"): None, ("Plimsol", "800"): None}
    page = brief.render_html(b)
    assert "Zindle (Urine)" in page and "Zindle (Serum)" in page and "Plimsol (" not in page


def _planned_course(fx) -> str:
    """One item taken only inside planned dates that hold `TODAY`; returns the last one."""
    item, last = "it-00000000000000aa", (date.fromisoformat(TODAY) + timedelta(days=20)).isoformat()
    _ev(fx, regimen.ADDED, "2026-01-04T09:00:00Z", item_id=item, name="Aaa planned course", item_kind="rx")
    _ev(fx, regimen.STARTED, "2026-01-04T10:00:00Z", item_id=item, date="2026-01-04", precision="day")
    _ev(fx, regimen.PLANNED, "2026-01-04T11:00:00Z", item_id=item, ranges=[{"from": "2026-01-04", "to": last}])
    run_rebuild(fx.ctx, fx.cfg)
    return last


def test_a_planned_courses_last_day_is_on_the_brief(bfx):
    last = _planned_course(bfx)
    b = _assemble(bfx)
    rows = {r["name"]: r["until"] for r in b["sections"]["medications"]["rows"]}
    assert rows == {"Aaa planned course": last, "Vitamin D3": None}
    assert f"<td>4 Jan 2026<br>until {day_words(last)}</td>" in brief.render_html(b)


@NEEDS_EDGE
@pytest.mark.slow
def test_a_planned_last_day_prints_whole_with_edge(bfx):
    """On a brief so full that it runs on to more sheets, because no test's name and no line still to be done is cut for a page."""
    _stuff(bfx)
    last = _planned_course(bfx)
    _later_tables(bfx, n=8)
    path, n = brief.render(bfx.cfg, bfx.ctx.cache_db, "pa", TODAY)
    with pymupdf.open(path) as doc:
        flat = "".join("".join(doc[i].get_text() for i in range(n["brief_pages"])).split())
    assert f"until{day_words(last)}".replace(" ", "") in flat
