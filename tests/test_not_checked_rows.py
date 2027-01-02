"""Rows Review folds away: saved as "Not checked" unless the box under their list is ticked, and marked wherever they show. And the two
rules that used to take an unseen row for a person's word: a remembered fact, and a lab's first full review. Invented data."""

from __future__ import annotations

import json
import re
from datetime import date
from html.parser import HTMLParser

import pytest
from test_trust_consumers import POST, _auto_doc, _client, _lab, _qualify, _reviewed_seed, _write_json

from diagnoser import (
    body_scans, brief, dates, events, followups, ideas, issue_timeline, microbiome, possibilities, rebuild, records,
    review_facts, review_files, review_form, review_rulings, review_save, review_screen, review_trust, review_words,
    rowdrop_page, setup_page, test_numbers, trends, trust, vital_signs,
)
from diagnoser.errors import UserError
from diagnoser.serve import search

DOC = "aa00000000000001"
NOW = "2026-11-30T10:00:00Z"


def _measure(name: str, value: str, unit: str, kind: str = "vital_sign", **more) -> dict:
    num = None if "/" in value else float(value)
    return {k: v for k, v in {"page": 1, "kind": kind, "name": name, "value_raw": value, "value_num": num, "unit_raw": unit,
                              "measured_at": "2026-03-14"}.items() if v is not None} | more


def _staged(root, doc_id: str = DOC, *, checks=(), source_kind: str = "digital", authored_by: str = "provider", status: str = "staged", **tables) -> None:
    record = {"doc_type": "lab_report", "doc_date": "2026-03-14", "source_kind": source_kind, "authored_by": authored_by, "facility": "SynthLab"}
    record |= {"lines": 9} if source_kind == "text" else {"pages": 1}
    _write_json(root / "staging" / "pa" / f"{doc_id}.json", {
        "doc_id": doc_id, "profile": "pa", "sha256": "a" * 64, "status": status, "record": record | tables,
        "checks": [{"table": t, "index": i, "kind": k} for t, i, k in checks],
    })


def _form(model: dict, *, ticked: bool = False, **changes: str) -> dict[str, str]:
    """What the page posts, with the box under each folded list left empty unless `ticked`."""
    form = {"drawn_from": model["drawn_from"]} | {f: str(v) for f, v in model["doc"].items()}
    for lab in model["labs"]:
        form |= {f"lab-{lab['i']}-{f}": v for f, v in lab["values"].items()}
    for group in model["others"]:
        for row in group["rows"]:
            form |= {f"{group['prefix']}-{row['i']}-{f}": v for f, v in row["values"].items()}
            if row["said"] and row["said"]["value"]:
                form[f"{group['prefix']}-{row['i']}-{review_words.SAID}"] = row["said"]["value"]
    form |= {f"folded-{t}": f["rows"] for t, f in model["folded"].items()}
    form |= {f"checked-{t}": "on" for t, f in model["folded"].items() if ticked or f["checked"]}
    return form | {k.replace("_", "-", 2): v for k, v in changes.items()}


def _verify(root, doc_id: str = DOC, *, ticked: bool = False, now: str = NOW, **changes: str) -> tuple[dict, dict]:
    """(the verified record, its event), from the form the page would post."""
    ev = review_save.verify(root, "pa", doc_id, _form(review_screen.screen(root, "pa", doc_id), ticked=ticked, **changes), "desktop", now=now)
    return json.loads(review_files.verified_path(root, "pa", doc_id).read_text(encoding="utf-8")), ev


class _Page(HTMLParser):
    """The Review form exactly as a browser without scripts would post it, so a field the page never sends can't pass here."""

    def __init__(self, page: str) -> None:
        super().__init__()
        self.form: dict[str, str] = {}
        self._in_form, self._select, self._text = False, None, None
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form":
            self._in_form = a.get("action") == f"/review/pa/{DOC}"
        elif not self._in_form:
            return
        elif tag == "input" and a.get("name"):
            if a.get("type") not in ("checkbox", "radio") or "checked" in a:
                self.form[a["name"]] = a.get("value") or ("on" if a.get("type") == "checkbox" else "")
        elif tag == "select":
            self._select = a["name"]
        elif tag == "option" and self._select and (self._select not in self.form or "selected" in a):
            self.form[self._select] = a.get("value") or ""
        elif tag == "textarea":
            self._text = a["name"]
            self.form[self._text] = ""

    def handle_data(self, data):
        if self._text:
            self.form[self._text] += data

    def handle_endtag(self, tag):
        if tag == "form":
            self._in_form = False
        elif tag == "select":
            self._select = None
        elif tag == "textarea":
            self._text = None


def _three(root) -> None:
    """One doubtful result beside two with no warning, a blood pressure and a pulse."""
    _staged(root, lab_results=[_lab("Glucose", 92.0, flag=""), _lab("Ferritin", 12.0, loinc="2276-4", flag="", unit="ng/mL"), _lab("Sodium", 140.0, loinc="2951-2", flag="")],
            measurements=[_measure("Blood pressure", "128/82", "mmHg"), _measure("Pulse", "64", "bpm")],
            checks=[("lab_results", 1, "out_of_range")])


# ---- Review ---------------------------------------------------------------------------------------------------


def test_rows_nobody_ticked_are_saved_as_not_checked_and_left_out_of_the_silent_error_count(fx):
    _three(fx.data_root)
    rec, ev = _verify(fx.data_root)
    # The blood pressure is split in two on saving: both halves are as unseen as the row they came from.
    assert rec["not_checked"] == {"lab_results": [0, 2], "measurements": [0, 1, 2]} and len(rec["measurements"]) == 3
    # The ferritin was on screen, and being out of range is no reading check: it is the one row counted as looked at.
    assert (ev["skipped_rows"], ev["unchecked_rows"], ev["unchecked_edits"]) == (4, 1, 0)
    records.check_document(DOC, rec)


def test_ticking_the_boxes_counts_their_rows_as_checked(fx):
    _three(fx.data_root)
    rec, ev = _verify(fx.data_root, ticked=True)
    # A blood pressure isn't one number, so the counter leaves it out: the three results and the pulse.
    assert "not_checked" not in rec and ev["skipped_rows"] == 0 and ev["unchecked_rows"] == 4


def test_a_dropped_row_moves_the_not_checked_places_with_it(fx):
    _three(fx.data_root)
    rec, _ev = _verify(fx.data_root, lab_1_drop="on", meas_1_drop="on")
    assert [r["analyte_raw"] for r in rec["lab_results"]] == ["Glucose", "Sodium"]
    assert rec["not_checked"] == {"lab_results": [0, 1], "measurements": [0, 1]}


def test_a_row_the_person_changed_or_dropped_was_looked_at(fx):
    _three(fx.data_root)
    rec, ev = _verify(fx.data_root, lab_0_value_raw="93", meas_1_drop="on")
    assert rec["not_checked"] == {"lab_results": [2], "measurements": [0, 1]}
    assert (ev["skipped_rows"], ev["unchecked_rows"], ev["unchecked_edits"]) == (2, 3, 2)


@pytest.mark.parametrize("tick", [False, True])
def test_the_page_itself_posts_what_verify_needs(fx, tick):
    """Review runs no script, so the page's own fields must say which rows nobody checked."""
    _three(fx.data_root)
    _state, c = _client(fx)
    page = c.get(f"/review/pa/{DOC}")
    assert "<script" not in page.text and "script-src" not in page.headers["content-security-policy"]
    form = _Page(page.text).form
    assert "checked-lab_results" not in form and form["lab-0-value_raw"] == "92.0"
    if tick:
        form |= {"checked-lab_results": "on", "checked-measurements": "on"}
    assert c.post(f"/review/pa/{DOC}", data=form | {"action": "verify"}, headers=POST).status_code == 303
    rec = json.loads(review_files.verified_path(fx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    assert rec.get("not_checked") == (None if tick else {"lab_results": [0, 2], "measurements": [0, 1, 2]})


def test_the_page_says_what_folding_means_and_a_saved_draft_remembers_a_tick(fx):
    root = fx.data_root
    _three(root)
    _state, c = _client(fx)
    page = c.get(f"/review/pa/{DOC}").text
    assert '<input type="hidden" name="folded-lab_results" value="0,2">' in page
    assert '<input type="hidden" name="folded-measurements" value="0,1">' in page
    assert "4 other result(s) raised no warning" in page and "saved marked <strong>Not checked</strong>" in page
    everything = c.get(f"/review/pa/{DOC}?view=all").text
    assert everything.count('row(s) against the document</label>') == 2 and "are folded away" not in everything
    assert "checked-lab_results" not in _Page(everything).form  # showing every row isn't checking them
    form = _form(review_screen.screen(root, "pa", DOC)) | {"checked-lab_results": "on", "action": "save"}
    assert c.post(f"/review/pa/{DOC}", data=form, headers=POST).status_code == 303
    page = c.get(f"/review/pa/{DOC}").text
    assert '<details class="unflagged-rows" id="other-lab_results" open>' in page
    assert '<details class="unflagged-rows" id="other-measurements">' in page
    assert _Page(page).form["checked-lab_results"] == "on" and "checked-measurements" not in _Page(page).form


def test_opening_and_folding_the_rows_keeps_what_was_typed(fx):
    """Both were links that drew the page afresh, so a typed correction went back to the misread number without a word."""
    root = fx.data_root
    _three(root)
    _state, c = _client(fx)
    url = f"/review/pa/{DOC}"
    page = c.get(url).text
    assert 'value="draft_all"' in page and "?view=all" not in page
    r = c.post(url, data=_Page(page).form | {"lab-1-value_raw": "162", "action": "draft_all"}, headers=POST)
    assert r.status_code == 303 and r.headers["location"] == f"{url}?msg=draft&view=all#rows-shown"
    page = c.get(r.headers["location"]).text
    assert _Page(page).form["lab-1-value_raw"] == "162" and 'id="rows-shown"' in page
    assert '<details class="unflagged-rows" id="other-lab_results" open>' in page
    assert "checked-lab_results" not in _Page(page).form  # opening them isn't checking them
    r = c.post(url, data=_Page(page).form | {"lab-0-value_raw": "93.5", "action": "draft_doubtful"}, headers=POST)
    assert r.headers["location"] == f"{url}?msg=draft#rows-shown"
    page = c.get(r.headers["location"]).text
    form = _Page(page).form
    assert (form["lab-0-value_raw"], form["lab-1-value_raw"]) == ("93.5", "162")
    assert '<details class="unflagged-rows" id="other-lab_results">' in page
    assert not review_files.verified_path(root, "pa", DOC).exists()


def test_opening_the_rows_keeps_a_text_typed_to_mask_and_survives_a_failed_save(fx, monkeypatch):
    root = fx.data_root
    _three(root)
    _state, c = _client(fx)
    url = f"/review/pa/{DOC}"
    form = _Page(c.get(url).text).form | {"lab-1-value_raw": "162", "action": "draft_all"}
    opened = '<details class="unflagged-rows" id="other-lab_results" open>'
    page = c.post(url, data=form | {"term": "Zindle Quorn"}, headers=POST).text
    assert 'value="Zindle Quorn"' in page and "Nothing is masked yet" in page and opened in page

    def full(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(review_form, "save_draft", full)
    r = c.post(url, data=form | {"lab-1-value_raw": "163"}, headers=POST)
    assert r.status_code == 422 and _Page(r.text).form["lab-1-value_raw"] == "163" and opened in r.text


def test_a_row_of_words_is_never_folded(fx):
    root = fx.data_root
    _staged(root, lab_results=[_lab("Glucose", 92.0), _lab("Sodium", 140.0, loinc="2951-2")], checks=[("lab_results", 0, "out_of_range")],
            conditions=[{"page": 1, "label": "Asthma"}], allergies=[{"page": 1, "substance": "Almonds"}])
    assert set(review_screen.screen(root, "pa", DOC)["folded"]) == {"lab_results"}
    _state, c = _client(fx)
    page = c.get(f"/review/pa/{DOC}").text
    folded = "".join(re.findall(r'<details class="unflagged-rows".*?</details>', page, re.DOTALL))
    assert "Sodium" in folded and "Asthma" not in folded and "Almonds" not in folded and "Asthma" in page


def test_one_date_picked_for_all_rows_checks_none_of_them(fx):
    """"Use this date for all rows" writes the day into every row: the person looked at a date, not at the values."""
    root = fx.data_root
    _three(root)
    path = root / "staging" / "pa" / f"{DOC}.json"
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {"candidate_dates": ["2026-03-14", "2026-03-15"]}), encoding="utf-8")
    _state, c = _client(fx)
    form = _Page(c.get(f"/review/pa/{DOC}").text).form | {"action": "apply_date", "picked_doc_date": "2026-03-15"}
    assert "msg=date_applied" in c.post(f"/review/pa/{DOC}", data=form, headers=POST).headers["location"]
    form = _Page(c.get(f"/review/pa/{DOC}").text).form
    assert form["lab-0-collected_at"] == "2026-03-15"
    form |= {"lab-2-value_raw": "141.0", "over-lab-2": "typed:141.0"}  # this one the person did type over
    assert c.post(f"/review/pa/{DOC}", data=form | {"action": "verify"}, headers=POST).status_code == 303
    rec = json.loads(review_files.verified_path(root, "pa", DOC).read_text(encoding="utf-8"))
    assert [r["collected_at"] for r in rec["lab_results"]] == ["2026-03-15"] * 3
    assert rec["not_checked"] == {"lab_results": [0], "measurements": [0, 1, 2]}


def test_a_form_whose_document_cannot_be_read_comes_back_as_typed(fx):
    _three(fx.data_root)
    _state, c = _client(fx)
    form = _Page(c.get(f"/review/pa/{DOC}").text).form | {"lab-1-value_raw": "12.7", "checked-measurements": "on"}
    path = fx.data_root / "staging" / "pa" / f"{DOC}.json"
    kept = path.read_text(encoding="utf-8")
    path.write_text("{", encoding="utf-8")
    page = c.post(f"/review/pa/{DOC}", data=form | {"action": "verify"}, headers=POST)
    assert page.status_code == 422 and "The staging file couldn&#39;t be read" in page.text
    again = _Page(page.text).form
    assert again["lab-1-value_raw"] == "12.7"
    path.write_text(kept, encoding="utf-8")
    assert c.post(f"/review/pa/{DOC}", data=again | {"action": "verify", "over-lab-1": "typed:12.7"}, headers=POST).status_code == 303
    rec = json.loads(review_files.verified_path(fx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    assert rec["lab_results"][1]["value_raw"] == "12.7" and rec["not_checked"] == {"lab_results": [0, 2]}  # the measurements were ticked


def test_a_correction_shows_every_row_and_clears_the_mark(fx):
    root = fx.data_root
    _three(root)
    _verify(root)
    review_save.reopen(root, "pa", DOC, "desktop")
    assert review_screen.screen(root, "pa", DOC)["folded"] == {}
    rec, _ev = _verify(root, now="2026-12-01T10:00:00Z")
    assert rec["revision"] == 2 and "not_checked" not in rec


def test_a_form_cannot_name_rows_the_document_does_not_have(fx):
    _staged(fx.data_root, lab_results=[_lab("Glucose", 92.0)])
    form = _form(review_screen.screen(fx.data_root, "pa", DOC)) | {"folded-lab_results": "0,7,x,-1", "folded-conditions": "0"}
    review_save.verify(fx.data_root, "pa", DOC, form, "desktop", now=NOW)
    rec = json.loads(review_files.verified_path(fx.data_root, "pa", DOC).read_text(encoding="utf-8"))
    assert rec["not_checked"] == {"lab_results": [0]}


@pytest.mark.parametrize("bad", [[0], {"conditions": [0]}, {"lab_results": [1, 0]}, {"lab_results": [5]}, {"lab_results": [True]}, {"lab_results": "0"}])
def test_a_damaged_list_of_skipped_rows_is_refused(bad):
    with pytest.raises(UserError, match="not_checked"):
        records.check_document(DOC, {"doc_id": DOC, "lab_results": [_lab()], "not_checked": bad})


def test_setup_leaves_out_the_counts_made_before_skipped_rows_were_told_apart(fx):
    root = fx.data_root
    counted = {"kind": "document_verified", "doc_id": DOC, "unchecked_rows": 5, "unchecked_edits": 1, "rows_added": 2}
    events.append(root, "pa", "desktop", counted | {"id": "ev-0000000000000001", "ts": NOW})
    assert not any(setup_page.silent_error_summary(root).values())
    events.append(root, "pa", "desktop", counted | {"id": "ev-0000000000000002", "ts": NOW, "skipped_rows": 4})
    assert setup_page.silent_error_summary(root) == {"unchecked_rows": 5, "unchecked_edits": 1, "rows_added": 2, "skipped_rows": 4}


# ---- where the rows are used ----------------------------------------------------------------------------------


@pytest.fixture
def skipped(fx):
    """A verified document whose abnormal glucose, vital sign, scan and heart test nobody checked, in the cache."""
    root = fx.data_root
    _staged(root, lab_results=[_lab("Ferritin", 12.0, loinc="2276-4", flag="", unit="ng/mL"), _lab("Glucose", 250.0)],
            measurements=[
                _measure("Pulse", "64", "bpm"), _measure("T-score", "-2.1", None, "bone_density", site="lumbar spine", method="DXA"),
                _measure("QTc", "431", "ms", "heart_test", method="ECG"), _measure("Diversity", "3.1", None, "microbiome"),
            ], checks=[("lab_results", 0, "out_of_range")])
    rec, _ev = _verify(root)
    assert rec["not_checked"] == {"lab_results": [1], "measurements": [0, 1, 2, 3]}
    rebuild.run_rebuild(fx.ctx, fx.ctx.load())
    return fx


def test_every_view_marks_a_row_nobody_checked(skipped):
    conn = trends.open_cache(skipped.ctx.cache_db)
    try:
        tiers = {r["analyte_raw"]: r["trust"] for r in conn.execute("SELECT analyte_raw, trust FROM lab_results WHERE doc_id = ?", (DOC,))}
        assert tiers == {"Ferritin": "confirmed", "Glucose": "not_checked"}
        assert {t["name"]: t["latest_mark"] for t in trends.tests(conn, "pa") if t["name"] in tiers} == {"Ferritin": "", "Glucose": "Not checked"}
        assert "Not checked" in trends.figure("2345-7", trends.series(conn, "pa", "2345-7")).to_json()
        scan = next(c for c in body_scans.body_scans(conn, "pa")["charts"] if c.metric.key == "t-score")
        assert scan.points[-1].mark == "Not checked" and "Not checked" in body_scans.figure(scan).to_json()
        ecg = next(c for _k, _l, cs in test_numbers.test_numbers(conn, "pa")["groups"] for c in cs if c.name == "QTc")
        assert ecg.series[0][1][-1].mark == "Not checked"
        pulse = next(c for c in vital_signs.vital_signs(conn, "pa")["charts"] if c.sign.key == "pulse")
        assert pulse.mark(pulse.series[-1]) == "Not checked"
        report = next(r for r in microbiome.microbiome(conn, "pa")["reports"] if r.doc_id == DOC)
        assert report.groups[0].rows[0].value == "3.1 · Not checked"
        [day] = [r for r in issue_timeline._rows(conn, issue_timeline._LABS, "pa", "2026-03-14", "2026-03-14") if r["doc_id"] == DOC]
        assert (day["n"], issue_timeline._how_checked(day)) == (2, ", 1 Not checked")
        labs, _studies, _procs, _other = followups._profile_records(conn, "pa")
        assert [name for doc, _loinc, name, _spec in labs if doc == DOC] == ["Ferritin"]  # it can't close a follow-up
    finally:
        conn.close()
    state, c = _client(skipped)
    page = c.get("/trends?profile=pa").text
    assert page.count('<span class="badge info">Not checked</span>') >= 4
    hits = search.run(state, skipped.data_root, "pa", [re.compile("Glucose", re.IGNORECASE)], date.today().isoformat())
    assert any(h.detail == "250.0 mg/dL · Not checked" for g in hits.groups for h in g.hits)
    rows = c.get(f"/review/pa/{DOC}/rows").text
    assert rows.count('<span class="badge info">Not checked</span>') == 5 and "verified, revision 1" in rows


def test_the_same_reading_in_a_checked_report_clears_the_mark(skipped):
    root = skipped.data_root
    _staged(root, "aa00000000000002", measurements=[
        _measure("T-score", "-2.1", None, "bone_density", site="lumbar spine", method="DXA"), _measure("QTc", "431", "ms", "heart_test", method="ECG")])
    _verify(root, "aa00000000000002")
    rebuild.run_rebuild(skipped.ctx, skipped.ctx.load())
    conn = trends.open_cache(skipped.ctx.cache_db)
    try:
        scan = next(c for c in body_scans.body_scans(conn, "pa")["charts"] if c.metric.key == "t-score")
        ecg = next(c for _k, _l, cs in test_numbers.test_numbers(conn, "pa")["groups"] for c in cs if c.name == "QTc")
        assert [p.mark for p in scan.points if p.day == "2026-03-14"] == [""] and [p.mark for p in ecg.series[0][1] if p.day == "2026-03-14"] == [""]
    finally:
        conn.close()


def _pending(fx) -> dict[str, dict]:
    made = brief.current(fx.data_root, fx.ctx.cache_db, "pa", date.today().isoformat(), stale_ok=True)
    return {r["name"]: r for r in made["sections"]["labs"]["needs_confirmation"]}


def _brief_form(c) -> dict[str, str]:
    page = c.get("/briefs?profile=pa").text
    assert "Confirm these values before printing" in page and '<span class="badge info">Not checked</span>' in page
    return {k: re.search(rf'name="{k}" value="([^"]*)"', page).group(1) for k in ("doc_id", "table", "row_key")} | {"return_to": "briefs"}


def test_the_brief_asks_for_an_unchecked_abnormal_result_and_confirming_it_prints_it(skipped):
    assert _pending(skipped)["Glucose"]["mark"] == "Not checked"
    _state, c = _client(skipped)
    r = c.post("/trust/pa/confirm-row", data=_brief_form(c) | {"source": "brief"}, headers=POST)
    assert r.status_code == 303 and "row_confirmed" in r.headers["location"]
    rebuild.run_rebuild(skipped.ctx, skipped.ctx.load())
    made = brief.current(skipped.data_root, skipped.ctx.cache_db, "pa", date.today().isoformat(), stale_ok=True)
    assert "Glucose" not in _pending(skipped) and "Glucose" in {r["name"] for r in made["sections"]["labs"]["rows"]}


def test_the_brief_shows_the_picture_of_an_unchecked_value(skipped):
    import hashlib

    from diagnoser import inventory
    from diagnoser.pdflib import pymupdf

    _state, c = _client(skipped)
    address = f"/review/pa/{DOC}/crop/lab_results/1.png"  # where the glucose stands in the verified document
    page = c.get("/briefs?profile=pa").text
    assert "Confirm these values before printing" in page and "No picture of this row could be made" in page and "/crop/" not in page
    cfg = skipped.ctx.load()
    token, folder = next(iter(cfg.raw_roots.items()))
    folder.mkdir(parents=True, exist_ok=True)
    with pymupdf.open() as doc:
        doc.new_page().insert_text((50, 120), "Glucose  250.0  mg/dL  70-99")
        doc.save(folder / "synthetic_panel.pdf")
    sha = hashlib.sha256((folder / "synthetic_panel.pdf").read_bytes()).hexdigest()
    inventory.write(cfg, inventory.Inventory(entries={
        DOC: inventory.Entry(doc_id=DOC, root=token, path="synthetic_panel.pdf", sha256=sha, kind="pdf", format="pdf", pages=1, page_kinds=["digital"])}))
    assert f'src="{address}"' in c.get("/briefs?profile=pa").text
    picture = c.get(address)
    assert picture.status_code == 200 and picture.content.startswith(b"\x89PNG")
    review_files.staging_path(skipped.data_root, "pa", DOC).unlink()  # neither picture needs what Review once held
    assert c.get(address).status_code == 200 and c.get(f"/review/pa/{DOC}/page/1.png").status_code == 200
    assert c.get(f"/review/pb/{DOC}/page/1.png").status_code == 404


def test_a_wrong_unchecked_value_opens_its_document_for_a_correction_and_suspends_nothing(skipped):
    root = skipped.data_root
    _state, c = _client(skipped)
    form = _brief_form(c)
    for _again in range(2):  # the second press finds it already open
        r = c.post("/trust/pa/reject-row", data=form, headers=POST)
        assert r.status_code == 303 and r.headers["location"].startswith(f"/review/pa/{DOC}")
    assert review_files.is_reopened_current(root, "pa", DOC)
    assert not list(events.read(root, (trust.ROW_REJECTED,), "pa"))


def test_only_a_row_nobody_checked_can_be_confirmed(skipped):
    root = skipped.data_root
    rec = json.loads(review_files.verified_path(root, "pa", DOC).read_text(encoding="utf-8"))
    checked = trust.rowkey.keys(rec, "lab_results")[0]
    with pytest.raises(UserError, match="already checked"):
        review_rulings.confirm_row(root, "pa", DOC, "lab_results", checked, "desktop")
    _reviewed_seed(root)
    with pytest.raises(UserError, match="none of its rows"):
        review_rulings.confirm_row(root, "pa", "0000111122223333", "lab_results", checked, "desktop")


def test_the_rows_page_of_an_auto_read_document_says_nobody_verified_it(fx):
    root = fx.data_root
    _qualify(root)
    _reviewed_seed(root)
    _auto_doc(root, "00000000eeeeffff", [_lab(), _lab("ALT", 60.0, loinc="1742-6")], checks=[{"table": "lab_results", "index": 1, "kind": "value_not_on_page"}])
    model = rowdrop_page.page_model(root, "pa", "00000000eeeeffff", auto_read=True)
    assert model["auto_read"] and [r["mark"] for r in model["tables"][0]["rows"]] == ["Auto-read", "Waiting in Review"]
    _state, c = _client(fx)
    page = c.get("/review/pa/00000000eeeeffff/rows").text
    assert "read automatically, not verified by a person" in page and "verified, revision 1" not in page
    assert page.count("Waiting in Review") == 2  # auto-read is off here, so both rows wait


# ---- what counts as a person's word ---------------------------------------------------------------------------


def _doubted(root, doc_id: str, **more) -> None:
    _staged(root, doc_id, conditions=[{"page": 1, "label": "Asthma"}], allergies=[{"page": 1, "substance": "Penicillin"}], checks=[
        ("conditions", 0, ideas.CONDITION_DOUBT), ("allergies", 0, ideas.ALLERGY_DOUBT)], **more)


def _asked(root, doc_id: str) -> tuple[bool, bool]:
    """Whether Review still raises the doubt on the condition and on the allergy."""
    groups = {g["table"]: g["rows"][0] for g in review_screen.screen(root, "pa", doc_id)["others"]}
    return bool(groups["conditions"]["checks"]), bool(groups["allergies"]["checks"])


FACTS = {"conditions": [{"page": 1, "label": "Asthma"}], "allergies": [{"page": 1, "substance": "Penicillin"}]}


def test_a_row_nobody_was_asked_about_settles_no_later_doubt(fx):
    root = fx.data_root
    _auto_doc(root, "00000000eeeeffff", [])
    path = review_files.verified_path(root, "pa", "00000000eeeeffff")
    _write_json(path, json.loads(path.read_text(encoding="utf-8")) | FACTS)  # held rows of a document read automatically
    _write_json(root / "verified" / "pa" / "1111222233334444.json", {  # imported from a portal
        "doc_id": "1111222233334444", "source_kind": "fhir", "doc_type": "fhir_export", "doc_date": "2026-01-10", "revision": 1, "machine": "desktop", **FACTS})
    _staged(root, "aa00000000000002", **FACTS)  # verified with no doubt raised
    rec, _ev = _verify(root, "aa00000000000002")
    assert "answered" not in rec
    _doubted(root, DOC)
    assert review_facts.known_fact_decisions(root, "pa") == ({}, {}) and _asked(root, DOC) == (True, True)


def test_a_settled_doubt_is_not_raised_again_and_a_correction_keeps_the_answer(fx):
    root = fx.data_root
    _doubted(root, DOC)
    rec, _ev = _verify(root, **{f"cond_0_{review_words.SAID}": review_words.DIAGNOSED, "allergy_0_certainty": ideas.SUSPECTED})
    assert rec["answered"] == {"conditions": [0], "allergies": [0]}
    _doubted(root, "aa00000000000002")
    assert _asked(root, "aa00000000000002") == (False, False)
    later, _ev = _verify(root, "aa00000000000002", now="2026-12-01T10:00:00Z")
    assert "answered" not in later and later["allergies"][0]["certainty"] == ideas.SUSPECTED  # repeated, not answered again
    review_save.reopen(root, "pa", DOC, "desktop")
    rec, _ev = _verify(root, now="2026-12-02T10:00:00Z")
    assert rec["answered"] == {"conditions": [0], "allergies": [0]}
    review_save.reopen(root, "pa", DOC, "desktop")
    rec, _ev = _verify(root, now="2026-12-03T10:00:00Z", allergy_0_drop="on")
    assert rec["answered"] == {"conditions": [0]} and review_facts.known_fact_decisions(root, "pa")[1] == {}


def test_a_condition_moved_to_ideas_is_remembered_from_there(fx):
    root = fx.data_root
    _doubted(root, DOC)
    rec, _ev = _verify(root, **{f"cond_0_{review_words.SAID}": review_words.AN_IDEA})
    assert rec["answered"] == {"ideas": [0], "allergies": [0]} and not rec.get("conditions")
    assert review_facts.known_fact_decisions(root, "pa")[0] == {"asthma": review_words.AN_IDEA}


def test_only_a_full_review_of_a_documents_results_opens_a_lab_for_auto_read(fx):
    _reviewed_seed(fx.data_root)
    seed = json.loads(review_files.verified_path(fx.data_root, "pa", "0000111122223333").read_text(encoding="utf-8"))
    note = {k: v for k, v in seed.items() if k != "lab_results"}
    assert trust.first_doc_reviewed_labs({DOC: seed}) == {"synthlab"}
    for other in (note, seed | {"authored_by": "self"}, seed | {"source_kind": "fhir"}, seed | {"source_kind": "tabular"}, seed | {"verified_at": None},
                  seed | {"not_checked": {"lab_results": [0]}}):
        assert trust.first_doc_reviewed_labs({DOC: other}) == set()


def test_an_unchecked_result_rules_nothing_out_until_it_is_checked(fx):
    root = fx.data_root
    _staged(root, lab_results=[_lab("Ferritin", 12.0, flag="", unit="ng/mL"), _lab("Glucose", 92.0, flag=""), _lab("Sodium", 140.0, flag="") | {"page": 2}],
            checks=[("lab_results", 0, "out_of_range"), ("lab_results", 2, "low_confidence")])
    path = root / "staging" / "pa" / f"{DOC}.json"
    staging = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(staging | {"record": staging["record"] | {"pages": 2}}), encoding="utf-8")
    rec, _ev = _verify(root)
    assert rec["not_checked"] == {"lab_results": [1]}  # on page 1

    def rule_out(**more):
        form = {"action": "rule_out", "scope": "condition", "label": "Fakeitis", "basis": "test_result", "reason": "Synthetic.", "doc_id": DOC}
        return possibilities.act(root, "pa", form | more, "desktop")

    for where in ({}, {"page": "1"}):
        with pytest.raises(UserError, match="nobody has checked 1 of the results there"):
            rule_out(**where)
    assert rule_out(page="2") == "exclusion_added"  # nothing on this page was left unchecked
    assert rule_out(page="1", basis="clinician_statement", label="Fakeosis") == "exclusion_added"  # it rests on no result
    review_save.reopen(root, "pa", DOC, "desktop")
    _verify(root, now="2026-12-01T10:00:00Z")
    assert rule_out(page="1", label="Fakealgia") == "exclusion_added"


def test_a_damaged_document_does_not_break_the_tiers(fx):
    _reviewed_seed(fx.data_root)
    seed = json.loads(review_files.verified_path(fx.data_root, "pa", "0000111122223333").read_text(encoding="utf-8"))
    assert trust.first_doc_reviewed_labs({DOC: seed | {"doc_type": ["lab_report"]}}) == set()
    _qualify(fx.data_root)
    auto = _auto_doc(fx.data_root, DOC, [_lab("Glucose", 92.0, flag="")])
    marks = review_trust.row_marks(fx.data_root, "pa", DOC, auto | {"lab_results": ["x", *auto["lab_results"]]}, auto_read=True)
    assert marks["lab_results"] == ["Waiting in Review", "Auto-read"]


def test_a_mapped_table_is_imported_not_confirmed(fx):
    rec = {"doc_id": DOC, "source_kind": "tabular", "verified_at": NOW, "lab_results": [_lab()] * 40}
    tiers = trust.derive_document_tiers(DOC, rec, enabled=False, confirmed_rows={}, qualifications=[], reviewed_labs=set(), suspended=set(), wrong_docs=set())
    assert set(tiers["lab_results"]) == {trust.IMPORTED}


def _lines(page: str) -> list[str]:
    """The words of each result drawn as one line, without its boxes."""
    found = re.findall(r'<details class="result-row"><summary class="result-line">(.*?)</summary>'.replace("><", r">\s*<"), page, re.DOTALL)
    return [" ".join(re.sub(r"<[^>]+>", " ", x).split()) for x in found]


def test_a_result_with_no_warning_is_one_line_that_says_all_its_boxes_hold(fx):
    """Verify counts these rows as checked, so nothing in the closed boxes may be missing from the line."""
    root = fx.data_root
    odd = {"page": 1, "name": "Femoral neck", "value_raw": "-1.2", "unit_raw": "T-score", "site": "Left hip", "method": "DXA", "measured_at": "2026-03-14",
           "ref_text": "above -1.0", "flag": "L", "section": "Bone density", "kind": "bone_density", "setting": "home", "position": "supine"}
    _staged(root, lab_results=[_lab("Glucose", 92.0), _lab("Sodium", 140.0, loinc="2951-2")], measurements=[odd])
    model = review_screen.screen(root, "pa", DOC)
    assert not model["folded"] and not model["flagged"]
    _state, c = _client(fx)
    page = c.get(f"/review/pa/{DOC}").text
    said = _lines(page)
    words = {"bone_density": "Bone density", "home": "Home"}  # what the boxes say, not the stored code
    assert len(said) == 3 and "Glucose" in said[0] and "92.0" in said[0]
    for row, line in zip([*model["labs"], *model["others"][0]["rows"]], said, strict=False):
        for f, v in row["values"].items():
            assert not v or (dates.day_words(v) if f in ("collected_at", "measured_at") else words.get(v, v)) in line, (f, v, line)
    assert _Page(page).form["lab-0-value_raw"] == "92.0"  # its boxes are there, closed, and are posted


def test_a_line_says_which_parts_the_reading_left_empty(fx):
    _staged(fx.data_root, lab_results=[_lab("Glucose", 92.0) | {"unit_raw": None, "ref_text": None, "flag": None}])
    _state, c = _client(fx)
    (line,) = _lines(c.get(f"/review/pa/{DOC}").text)
    assert "no unit read" in line and "Range none read" in line and "Flag none read" in line


def test_a_doubtful_dropped_or_nameless_row_keeps_its_boxes(fx):
    root = fx.data_root
    _three(root)
    labs = review_screen.screen(root, "pa", DOC)["labs"]
    assert labs[1]["checks"] and [bool(x["line"]) for x in labs] == [True, False, True]
    form = _form(review_screen.screen(root, "pa", DOC))
    review_form.save_draft(root, "pa", DOC, form | {"lab-0-drop": "on", "lab-2-value_raw": ""})
    assert [bool(x["line"]) for x in review_screen.screen(root, "pa", DOC)["labs"]] == [False, False, False]


def test_a_line_shows_the_draft_and_its_boxes_never_come_back_filled_by_the_browser(fx):
    """A line that said the old value over boxes holding another would have the person verify what they can't see."""
    root = fx.data_root
    _three(root)
    review_form.save_draft(root, "pa", DOC, _form(review_screen.screen(root, "pa", DOC)) | {"lab-0-value_raw": "93.5"})
    _state, c = _client(fx)
    page = c.get(f"/review/pa/{DOC}?view=all").text
    assert "93.5" in _lines(page)[0]
    rows = re.findall(r'<details class="result-row">.*?</details>', page, re.DOTALL)
    boxes = [b for r in rows for b in re.findall(r"<(?:input|select|textarea)\b[^>]*>", r)]
    assert boxes and all('autocomplete="off"' in b for b in boxes)
    css = c.get("/static/app.css").text
    assert ".result-row[open] > summary { display: none; }" in css  # once open, the old line is gone and can't be closed over them
