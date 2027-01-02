"""Search on the page (serve/search.py): what it finds, whose records, where the words go, and that a source it couldn't
read is never shown as "nothing found"."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from html import unescape

import pytest
from fastapi.testclient import TestClient

from diagnoser import (
    diaries, events, followups, issues, medications, phone_queue, rebuild, records, regimen, rowdrop_page, rowkey,
)
from diagnoser.dates import day_words
from diagnoser.fixtures import demo_fixtures
from diagnoser.serve import launcher, loose_ends, search
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54371
ORIGIN = f"http://127.0.0.1:{PORT}"
WORD = "quuxberry"  # an invented word every kind of item holds, once each
SECRET = "Zyxxsecret"
DOC = "d0000000000000aa"
ISSUE = "is-00000000000000a1"  # the demo's


def _doc(doc_id: str, **tables) -> dict:
    return {"doc_id": doc_id, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-02-03", "pages": 2, "quality": "good",
            "revision": 1, "machine": "desktop", "extractor_version": "test", "verified_at": "2025-02-04T00:00:00Z", **tables}


def _save(fx, profile: str, doc: dict) -> None:
    path = fx.data_root / "verified" / profile / f"{doc['doc_id']}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc), encoding="utf-8")


def _rebuild(fx) -> None:
    rebuild.run_rebuild(fx.ctx, fx.ctx.load())


def _log(fx, kind: str, ts: str, profile: str = "pa", **fields) -> dict:
    ev = events.new(kind, ts, **fields)
    events.append(fx.data_root, profile, "desktop", ev)
    return ev


def _lab(name: str, day: str = "2025-02-01", value: str = "7", **more) -> dict:
    return {"page": 1, "analyte_raw": name, "value_raw": value, "value_num": float(value), "unit_raw": "mg/dL", "collected_at": day, **more}


@pytest.fixture()
def demo(tmp_path):
    return demo_fixtures(tmp_path)


@pytest.fixture()
def full(demo):
    """The demo with one item of every kind holding WORD for pa, and one note holding it for pb."""
    _save(demo, "pa", _doc(
        DOC,
        lab_results=[_lab("Plain test"), _lab(f"{WORD} index")],
        notes=[{"page": 1, "section": "Plan", "text": "Nothing here."}, {"page": 2, "section": "Plan", "text": f"Ate a {WORD} today."}],
        med_mentions=[{"page": 1, "name_raw": f"{WORD} drops", "dose_raw": "2 mL"}],
        conditions=[{"page": 1, "label": f"{WORD} syndrome", "status": "active", "onset": "2019"}],
        allergies=[{"page": 1, "substance": f"{WORD} pollen", "reaction": "hives"}],
        measurements=[{"page": 1, "kind": "body_composition", "name": f"{WORD} mass", "value_raw": "7", "value_num": 7, "unit_raw": "kg", "measured_at": "2025-01-30"}],
        immunizations=[{"page": 1, "vaccine": f"{WORD} vaccine", "given_at": "2019-05", "status": "given"}],
        procedures=[{"page": 1, "name": f"{WORD} removal", "done_at": "2024-12-02", "status": "done"}],
        family_history=[{"page": 1, "relation": "mother", "condition": f"{WORD} disease", "status": "absent"}],
        questionnaires=[{"page": 1, "instrument": f"{WORD} scale", "score_raw": "9", "score_num": 9, "answered_at": "2025-01-20"}],
        cultures=[{"page": 1, "specimen": "Urine", "organism": f"{WORD} coli", "collected_at": "2025-01-21"}],
        susceptibilities=[{"page": 1, "organism": f"{WORD} coli", "antibiotic": "Ampicillin", "value_raw": "2", "value_num": 2, "result": "S"}],
        symptoms=[{"page": 1, "title": f"{WORD} pain", "onset": "2024-11", "status": "active"}],
        ideas=[{"page": 1, "kind": "cause", "label": f"{WORD} deficiency", "raised_by": "ai"}],
        imaging_studies=[{"page": 1, "modality": "XR", "region": "left zindle", "impression": f"No {WORD} seen."}],
        follow_ups=[{"page": 1, "text": "Come back."}, {"page": 1, "text": f"Repeat the {WORD} test.", "due_by": "2025-08-01"}],
    ))
    _save(demo, "pb", _doc("d0000000000000bb", notes=[{"page": 1, "text": f"The other person's {WORD}."}]))
    _log(demo, regimen.ADDED, "2026-09-10T10:00:00Z", item_id="it-00000000000000f1", name=f"{WORD} capsules", item_kind="supplement",
         ingredients=["plain filler"])
    _log(demo, issues.CHECKIN, "2026-09-11T10:00:00Z", issue_id=ISSUE, severity=3, notes=f"Worse after {WORD}.")
    _log(demo, diaries.LOGGED, "2026-09-12T10:00:00Z", diary="bowel", at="2026-09-12", answers=[{"k": "notes", "q": "Notes", "a": f"After {WORD}", "w": f"After {WORD}"}])
    _rebuild(demo)
    return demo


@pytest.fixture()
def readable(full, monkeypatch):
    """`full`, with every document read in and nothing waiting on the phone: a miss is a real "nothing found"."""
    monkeypatch.setattr(search, "_not_read_in", lambda *a: (0, 0))
    monkeypatch.setattr(phone_queue, "page_model", lambda *a: {"answers": [], "waiting": [], "notes": [], "diary": []})
    return full


def _client(fx, **kw) -> TestClient:
    state = ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")
    return TestClient(create_app(state), base_url=ORIGIN, headers={"Origin": ORIGIN}, follow_redirects=False, **kw)


def _post(fx, q: str, profile: str = "pa", status: int = 200) -> str:
    r = _client(fx).post("/search", data={"q": q, "profile": profile})
    assert r.status_code == status
    return r.text


def _text(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html.split("<main", 1)[1])).split())


def _group(html: str, key: str) -> str:
    m = re.search(rf'<section class="search-group" id="search-{key}">.*?</section>', html, re.S)
    return m.group(0) if m else ""


def _links(html: str) -> list[str]:
    return [unescape(h) for h in re.findall(r'<div class="search-hit-head"><a href="([^"]+)"', html)]


# ---- what it finds ----------------------------------------------------------------------------------------------


def test_every_kind_is_found_with_its_date_and_a_link_that_lands_on_it(full):
    html = _post(full, WORD)
    dates = {"results": "2025-02-01", "notes": "2025-02-03", "medications": "2025-02-03", "conditions": "2025-02-03", "symptoms": "2025-02-03", "ideas": "2025-02-03",
             "measurements": "2025-01-30", "imaging": "2025-02-03", "immunizations": "2019-05", "procedures": "2024-12-02", "family_history": "2025-02-03",
             "questionnaires": "2025-01-20", "cultures": "2025-01-21", "follow_ups": "2025-02-03", "issues": "2026-09-11", "diaries": "2026-09-12"}
    assert list(dates) == [k for k, _ in search.KINDS] == re.findall(r'class="search-group" id="search-([a-z_]+)"', html)
    for key, day in dates.items():
        assert day_words(day) in _group(html, key), key
    assert len(_links(html)) == 19  # two in medications (the log and a document), in conditions (with the allergy) and in cultures (with the antibiotic)
    client = _client(full)
    for href in _links(html):
        path, anchor = href.split("#")
        page = client.get(path)
        assert page.status_code == 200, href
        at = page.text.index(f'id="{anchor}"')
        assert WORD in page.text[max(0, at - 600):at + 1200], href  # the item itself is there, not only the page


def test_a_link_names_the_right_row_after_a_row_before_it_was_dropped(full):
    for table in ("lab_results", "notes"):
        rowdrop_page.act(full.data_root, "pa", DOC, {"action": "drop", "table": table, "row": "0"}, "desktop")
    _rebuild(full)
    html = _post(full, WORD)
    rows = _client(full).get(f"/review/pa/{DOC}/rows").text
    for key in ("results", "notes"):
        anchor = _links(_group(html, key))[0].split("#")[1]
        assert WORD in re.search(rf'<tr id="{re.escape(anchor)}".*?</tr>', rows, re.S).group(0)


def test_a_closed_follow_up_links_to_its_document_and_says_closed(full):
    conn = sqlite3.connect(full.ctx.cache_db)
    key = rowkey.by_position(conn, "follow_ups")[(DOC, 1)]
    followups.close(full.data_root, conn, "pa", {"doc_id": DOC, "row": "1", "row_key": key, "status": "closed", "reason": "done"}, "desktop")
    conn.close()
    group = _group(_post(full, WORD), "follow_ups")
    assert "closed" in _text("<main" + group) and _links(group)[0].startswith(f"/review/pa/{DOC}/rows#follow_ups-")


def test_a_closed_issue_and_an_old_check_in_link_to_the_issue(full):
    for n in range(issues.TIMELINE_SHOWN + 1):
        _log(full, issues.CHECKIN, f"2026-10-01T10:00:{n:02d}Z", issue_id=ISSUE, severity=1)
    assert _links(_group(_post(full, WORD), "issues")) == [f"/issues?profile=pa#issue-{ISSUE}"]
    _log(full, issues.CLOSED, "2026-10-02T10:00:00Z", issue_id=ISSUE)
    assert _links(_group(_post(full, "zindle pain"), "issues"))[0] == f"/issues?profile=pa#issue-{ISSUE}"
    assert f'id="issue-{ISSUE}"' in _client(full).get("/issues?profile=pa").text
    _log(full, issues.REOPENED, "2026-10-03T10:00:00Z", issue_id=ISSUE)
    _log(full, issues.CLOSED, "2026-10-04T10:00:00Z", issue_id=ISSUE, ended="2026-10")
    assert "closed, ended Oct 2026" in _group(_post(full, "zindle pain"), "issues")


@pytest.mark.parametrize("typed, found", [
    ("QUUXBERRY", True), ("quux", True), ("berry", False), ("quuxberry pollen", True), ("pollen quux", True), ("quuxberry absentword", False),
    ("quuxberry*", True), ("quux%", True), ("_uuxberry", False), ("%", None), ("' OR 1=1 --", False),
])
def test_words_and_word_starts_any_case_and_all_required(readable, typed, found):
    html = _post(readable, typed, status=422 if found is None else 200)
    if found is None:
        assert "Not searched: type a word" in _text(html)
    else:
        assert bool(_links(html)) is found
        assert ("Nothing found" in _text(html)) is not found


@pytest.mark.parametrize("typed, text, hit", [
    ("25-hydroxy", "Vitamin D, 25-Hydroxyvitamin", True), ("5.6", "at 5.61 now", True), ("5.6", "5 and 46", False), ("cafe", "Café", True),
    ("CAFÉ", "cafe", True), ("a.c", "abc", False), ("doctor's", "the doctor’s note", True), ("strasse", "Straße 5", True), ("μmol", "µmol/L", True),
    ("hemoglobin", "hemo\u00adglobin", True), ("d", "vitamin_d", True),
])
def test_marks_accents_and_parts(typed, text, hit):
    assert bool(search._Finder(search.patterns(typed)).matches([text])) is hit
    if hit:
        pieces = search._marked(text, search.patterns(typed))
        assert "".join(p for p, _ in pieces) == text and any(m for _, m in pieces)


def test_words_typed_as_one_never_match_across_two_fields():
    assert not search._Finder(search.patterns("left-right")).matches(["left", "right"])
    assert search._Finder(search.patterns("left right")).matches(["left", "right"])


def test_an_issues_title_narrows_its_check_ins_but_alone_does_not_list_them(full):
    assert "Check-in" in _group(_post(full, f"zindle {WORD}"), "issues")
    assert "Check-in" not in _group(_post(full, "zindle"), "issues")
    assert not _group(_post(full, "check-in"), "issues")  # the page's own heading isn't the record's word


def test_history_answers_and_medication_reasons_are_searched(full):
    assert "more hill repeats" in _text(_group("<main" + _post(full, "hill repeats"), "issues").join(["<main", ""]))
    item = "it-00000000000000f1"
    _log(full, regimen.STARTED, "2026-09-12T10:00:00Z", item_id=item, date="2026-09-12", precision="day", reason="splorfing")
    assert _links(_group(_post(full, "splorf"), "medications")) == [f"/medications?profile=pa#med-{item}"]


def test_a_phone_check_in_that_names_no_issue_is_found(full):
    _log(full, issues.CHECKIN, "2026-09-12T10:00:00Z", issue="Glorp ache", severity=2, via="phone", response_id="r1")
    assert _links(_group(_post(full, "glorp"), "issues")) == ["/issues?profile=pa#unmatched"]


def test_a_copy_of_a_result_is_listed_once_and_still_found_by_its_own_name(full):
    conn = sqlite3.connect(full.ctx.cache_db)
    first, second = (r[0] for r in conn.execute("SELECT id FROM lab_results WHERE doc_id = ? ORDER BY id", (DOC,)))
    with conn:
        conn.execute("UPDATE lab_results SET duplicate_of = ? WHERE id = ?", (first, second))
    conn.close()
    assert len(_links(_group(_post(full, WORD), "results"))) == 1
    group = _group(_post(full, "7 mg"), "results")
    assert "Plain test" in group and WORD not in group


def test_results_are_capped_per_kind_newest_first_and_it_says_so(demo):
    _save(demo, "pa", _doc(DOC, lab_results=[_lab("Flimflam", f"2024-01-{d:02d}", str(d)) for d in range(1, search.SHOWN + 6)]))
    _rebuild(demo)
    group = _group(_post(demo, "flimflam"), "results")
    assert len(_links(group)) == search.SHOWN
    assert f"Showing the newest {search.SHOWN} of {search.SHOWN + 5}." in group
    days = re.findall(r"nowrap\">(\d{1,2}) Jan 2024", group)
    assert [int(d) for d in days] == sorted(map(int, days), reverse=True) and days[0] == "25"
    assert "Showing the newest" not in _post(demo, "ldl")


def test_a_long_note_shows_the_text_around_the_word(demo):
    _save(demo, "pa", _doc(DOC, notes=[{"page": 1, "text": "filler " * 500 + "the glimmerstone here " + "tail " * 500}]))
    _rebuild(demo)
    group = _text("<main" + _group(_post(demo, "glimmerstone"), "notes"))
    assert "the glimmerstone here" in group and len(group) < 500


# ---- one person -------------------------------------------------------------------------------------------------


def test_only_the_person_asked_for_is_searched(full):
    assert "other person" not in _post(full, WORD)
    theirs = _post(full, WORD, "pb")
    assert "other person" in _text(theirs) and len(_links(theirs)) == 1 and "/pb/" in _links(theirs)[0]


@pytest.mark.parametrize("profile", ["", "pz", "pa' OR '1'='1"])
def test_an_unknown_person_searches_nobody(full, profile):
    html = _post(full, WORD, profile, 422)
    assert "Nobody's records were searched" in _text(html) and not _links(html)


def test_the_box_carries_the_person_the_page_shows(demo):
    for profile in ("pa", "pb"):
        html = _client(demo).get(f"/issues?profile={profile}").text
        form = re.search(r'<form method="post" action="/search".*?</form>', html, re.S).group(0)
        assert f'name="profile" value="{profile}"' in form and 'autocomplete="off"' in form and 'spellcheck="false"' in form


# ---- where the words go -----------------------------------------------------------------------------------------


def _files(base) -> list[bytes]:
    return [p.read_bytes() for p in base.rglob("*") if p.is_file()]


def _nowhere(fx, *texts: str) -> None:
    for blob in [*_files(fx.ctx.logs_dir.parent), *_files(fx.data_root), *_files(fx.ctx.cache_db.parent), *(t.encode() for t in texts)]:
        assert SECRET.lower().encode() not in blob.lower()


def test_the_words_come_back_only_in_the_page_body(full, capfd):
    r = _client(full).post("/search", data={"q": SECRET, "profile": "pa"})
    assert r.status_code == 200 and SECRET in r.text
    assert SECRET not in str(r.headers) and SECRET not in re.search(r"<title>.*?</title>", r.text).group(0)
    assert not [u for u in re.findall(r'(?:href|action|src)="([^"]*)"', r.text) if SECRET in u]
    assert r.headers["cache-control"] == "no-store" and r.headers["content-security-policy"] in (CSP,)
    assert "<script" not in r.text and "style=" not in r.text
    _nowhere(full, *capfd.readouterr())


def test_an_address_is_never_searched(full):
    r = _client(full).get("/search", params={"q": SECRET, "profile": "pa"})
    assert r.status_code == 200 and SECRET not in r.text and not _links(r.text)


def test_a_form_from_elsewhere_is_refused(full):
    for origin in ("http://evil.example", None):
        client = _client(full)
        client.headers.pop("Origin")
        r = client.post("/search", data={"q": SECRET, "profile": "pa"}, headers={"Origin": origin} if origin else {})
        assert r.status_code == 403 and SECRET not in r.text


def _quoting(*_a, **_k):
    raise RuntimeError(f"near {SECRET}: synthetic")


@pytest.mark.parametrize("target, name, status", [(search, "run", 500), (search, "_results", 200), (search, "patterns", 500)])
def test_an_error_that_quotes_the_words_leaves_them_nowhere(full, monkeypatch, capfd, target, name, status):
    monkeypatch.setattr(target, name, _quoting)
    r = _client(full).post("/search", data={"q": SECRET, "profile": "pa"})
    assert r.status_code == status
    logs = [p.read_text(encoding="utf-8") for p in full.ctx.logs_dir.glob("error-*.log")]
    assert len(logs) == 1 and "search: RuntimeError" in logs[0] and "_quoting" in logs[0]  # the place, not the text
    if status == 500:
        assert SECRET not in r.text and 'this is not "nothing found"' in unescape(r.text)
    else:
        assert "Results: it couldn't be read" in unescape(r.text)
    _nowhere(full, *capfd.readouterr())


def test_a_broken_form_leaves_the_words_nowhere(full, capfd):
    r = _client(full).post("/search", content=f"--x\r\n{SECRET}".encode(), headers={"Content-Type": "multipart/form-data; boundary=y"})
    assert r.status_code == 500 and SECRET not in r.text
    _nowhere(full, *capfd.readouterr())


def test_the_real_server_logs_no_words(full, capfd):
    """Through uvicorn as the launcher starts it: no access line, and nothing printed."""
    opened = []
    sock = launcher.bind_local()
    state = ServeState(ctx=full.ctx, port=sock.getsockname()[1], mode="fixtures", opener=opened.append)
    server = launcher.Server(state, sock, launcher.lock_path(full.ctx, True), "fixtures")
    assert server.uv.config.access_log is False
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(200):
        if opened:
            break
        time.sleep(0.05)
    web = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    body = urllib.parse.urlencode({"q": SECRET, "profile": "pa"}).encode()
    answer = web.open(urllib.request.Request(state.origin + "/search", data=body, headers={"Origin": state.origin}, method="POST"))
    assert answer.status == 200 and SECRET in answer.read().decode() and SECRET not in answer.url
    server.stop()
    t.join(10)
    _nowhere(full, *capfd.readouterr())


def test_what_was_typed_and_what_is_found_are_escaped(demo):
    _save(demo, "pa", _doc(DOC, notes=[{"page": 1, "text": "<script>alert(1)</script> & more"}]))
    _rebuild(demo)
    html = _post(demo, '<script>"alert')
    assert "<script" not in html and '"alert' not in html.replace('&#34;alert', "")
    html = _post(demo, "script")
    assert "<script" not in html and '&lt;<mark class="hit">script</mark>&gt;' in html


# ---- never a false "nothing found" ------------------------------------------------------------------------------


def _miss(fx) -> str:
    """The page for a word no record holds."""
    text = _text(_post(fx, "absentword"))
    assert "matches" not in text
    return text


def test_nothing_found_is_said_when_everything_was_read(readable):
    text = _miss(readable)
    assert "Nothing found" in text and "Couldn't search" not in text


def _unsure(text: str, line: str) -> None:
    assert "Nothing found" not in text and "Couldn't search everything:" in text and line in text


def test_no_database_is_said_and_the_logs_are_still_searched(readable):
    readable.ctx.cache_db.unlink()
    _unsure(_miss(readable), "there is no database yet Update database on Setup")
    assert _group(_post(readable, WORD), "issues")


def test_a_database_behind_the_files_is_said_beside_what_was_found(readable):
    _save(readable, "pa", _doc("d0000000000000cc", notes=[{"page": 1, "text": "newer"}]))
    _unsure(_miss(readable), "Newer entries: the database is behind your files")
    assert "Newer entries: the database is behind your files" in _text(_post(readable, WORD))


def test_a_database_from_another_version_is_said(readable):
    conn = sqlite3.connect(readable.ctx.cache_db)
    with conn:
        conn.execute("UPDATE meta SET value = '1' WHERE key = 'schema_version'")
    conn.close()
    _unsure(_miss(readable), "Newer entries: the database was made by another version of Diagnoser")


def test_a_locked_database_is_said(readable, monkeypatch):
    real = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda *a, **k: real(*a, **{"timeout": 0} | k))
    lock = real(readable.ctx.cache_db, isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    try:
        _unsure(_miss(readable), "the database couldn't be read")
    finally:
        lock.close()


def test_a_damaged_database_is_said(readable):
    readable.ctx.cache_db.write_bytes(b"not a database" * 100)
    _unsure(_miss(readable), "the database couldn't be read")


@pytest.mark.parametrize("table, line", [
    ("lab_results", "Results: "), ("notes", "Notes: "), ("record_med_mentions", "Medications named in documents: "), ("conditions", "Conditions: "),
    ("allergies", "Allergies: "), ("measurements", "Measurements: "), ("imaging_studies", "Imaging: "), ("follow_ups", "Follow-ups: "),
])
def test_a_table_that_cannot_be_read_is_named(readable, monkeypatch, table, line):
    conn = sqlite3.connect(readable.ctx.cache_db)
    with conn:
        conn.execute(f"DROP TABLE {table}")
    conn.close()
    monkeypatch.setattr(loose_ends, "_database", lambda *a: "")
    _unsure(_miss(readable), line + "it couldn't be read")


def _fail(*_a, **_k):
    raise OSError("synthetic")


@pytest.mark.parametrize("target, name, line", [
    (loose_ends, "_database", "Newer entries: the database couldn't be checked"),
    (events, "problem", "Saved entries: it couldn't be read"),
    (medications, "load", "Medication log: it couldn't be read"),
    (issues, "load", "Issues and check-ins: it couldn't be read"),
    (search, "_not_read_in", "Documents not read in yet: they couldn't be counted"),
    (phone_queue, "page_model", "Phone entries waiting for you: it couldn't be read"),
])
def test_each_source_that_fails_is_named(readable, monkeypatch, target, name, line):
    monkeypatch.setattr(target, name, _fail)
    _unsure(_miss(readable), line)


def test_a_broken_event_line_and_a_skipped_entry_are_said(readable):
    _log(readable, issues.CHECKIN, "2026-09-13T10:00:00Z", issue_id=ISSUE, severity="not a number")
    _log(readable, regimen.STOPPED, "2026-09-13T10:00:00Z", item_id="it-none", date="2026-09-13", precision="day")
    text = _miss(readable)
    _unsure(text, "Issues and check-ins: some saved entries were skipped")
    _unsure(text, "Medication log: some saved entries were skipped")
    path = next((readable.data_root / "events" / "pa").rglob("*.jsonl"))
    path.write_bytes(path.read_bytes() + b'{"id": "ev-1", "ki')
    _unsure(_miss(readable), "Saved entries: some lines in the event files can't be read")


def test_no_records_folder_is_not_nothing_found():
    answer = search.run(None, None, "pa", search.patterns("x"), "2026-12-22")
    assert not answer.searched and answer.problems == ["Everything: the records folder isn't open"]


def test_documents_not_read_in_and_phone_entries_are_said(full, monkeypatch):
    text = _miss(full)
    assert "Nothing found" not in text and "No match in what is read in so far" in text
    assert re.search(r"\d+ documents of this person aren't read in yet, so their words can't be found\.", text)
    assert re.search(r"2 documents have no person picked yet, so they aren't searched for anyone\.", text)
    monkeypatch.setattr(search, "_not_read_in", lambda *a: (1, 0))
    monkeypatch.setattr(phone_queue, "page_model", lambda *a: {"answers": [], "waiting": [1], "notes": [], "diary": []})
    text = _miss(full)
    assert "1 document of this person isn't read in yet, so its words can't be found." in text
    assert "1 phone entry waits for you and isn't searched." in text and "No match in what is read in so far" in text


def test_a_missing_inventory_is_not_no_documents_waiting(full):
    (full.data_root / "private" / "inventory.json").unlink()
    _unsure(_miss(full), "Documents not read in yet: they couldn't be counted")


def test_a_staged_file_that_cannot_be_read_is_said(full):
    folder = full.data_root / "staging" / "pa"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "d0000000000000dd.json").write_text('{"rec', encoding="utf-8")
    _unsure(_miss(full), "Documents waiting for review: some files can't be read")


def test_nothing_found_with_the_real_count(full, monkeypatch):
    """Every document on the list read in, by the count itself and not a stand-in."""
    monkeypatch.setattr(phone_queue, "page_model", lambda *a: {"answers": [], "waiting": [], "notes": [], "diary": []})
    path = full.data_root / "private" / "inventory.json"
    held = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(held | {"documents": {}}), encoding="utf-8")
    for staged in (full.data_root / "staging").glob("*/*.json"):
        staged.unlink()
    assert search._not_read_in(full.data_root, "pa") == (0, 0)
    _rebuild(full)
    assert "Nothing found" in _miss(full)


def test_a_document_counts_as_read_in_once_it_is_verified(full):
    mine, _nobody = search._not_read_in(full.data_root, "pa")
    conn = sqlite3.connect(full.ctx.cache_db)
    waiting = conn.execute("SELECT COUNT(*) FROM documents d JOIN profiles p USING (profile_id) WHERE p.token = 'pa' AND d.status != 'verified'").fetchone()[0]
    conn.close()
    assert mine == waiting


def test_every_record_table_is_searched():
    """A table added to the records needs a source here, or its rows would read as "nothing found"."""
    assert set(records.RECORD_COLUMNS) == {"lab_results", "conditions", "allergies", "imaging_studies", "measurements", "immunizations", "procedures", "family_history", "questionnaires", "cultures", "susceptibilities", "notes", "follow_ups", "med_mentions", "ideas", "symptoms"}
