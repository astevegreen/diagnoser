"""`query` and `doc`, the agents' read-only view of the cache (PLAN §4.5, §7 Leaks)."""

import json
import sqlite3
import subprocess
import sys
import unicodedata

import pytest
from conftest import confirm_settings
from test_brief import _profiles

from diagnoser import events, issues, query, regimen
from diagnoser.errors import EXIT_REFUSED
from diagnoser.fixtures import CLINIC, OWNER, SSN
from diagnoser.inventory import sha256_file
from diagnoser.scrub import Scrubber

WRITES = [
    "INSERT INTO meta VALUES ('x', 'y')",
    "UPDATE lab_results SET value_raw = '0'",
    "DELETE FROM lab_results",
    "DROP TABLE lab_results",
    "CREATE TABLE t (a)",
    "ATTACH DATABASE 'other.db' AS other",
    "PRAGMA writable_schema = ON",
    "SELECT * FROM sqlite_master",
    "SELECT load_extension('x')",
    "VACUUM INTO 'copy.db'",
]
# A clinic and a clinician the identities file doesn't list, so the scrubber can't catch them:
# only leaving `facility` and `clinician` out of READABLE keeps them in.
CLINICIAN = "Dr Ottoline Brackwater"
UNSCRUBBED = [CLINIC, unicodedata.normalize("NFD", CLINIC), CLINICIAN]


@pytest.fixture
def qfx(fx, run):
    """The fixtures with a hand-made verified note that names the owner, rebuilt, and the settings confirmed."""
    folder = fx.data_root / "verified" / "pa"
    note = {"doc_id": "f" * 16, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-04-02", "pages": 1,
            "facility": CLINIC, "clinician": CLINICIAN,
            "notes": [{"page": 1, "section": "plan", "text": f"seen with {OWNER}, ssn {SSN}, recheck in 3 months"}],
            "med_mentions": [{"page": 1, "name_raw": "Examplestatin 20 mg", "sig_raw": f"nightly, per {OWNER}", "context": "started"}],
            "follow_ups": [{"page": 1, "text": "Recheck in three months", "due_by": "2025-07-02"}]}
    (folder / f"{'f' * 16}.json").write_text(json.dumps(note), encoding="utf-8")
    # The owner's typed reason for closing that follow-up names a clinician the identities file doesn't list: only
    # leaving `events.payload` and `follow_ups.reason` out of READABLE keeps it in.
    events.append(fx.data_root, "pa", "desktop", events.new("follow_up_closed", "2026-11-30T12:00:00Z", doc_id="f" * 16, row=0,
                                                            status="closed", reason=f"asked {CLINICIAN}"))
    confirm_settings(fx)
    code, _, err = run(fx.ctx, "rebuild")
    assert code == 0, err
    conn = sqlite3.connect(fx.ctx.cache_db)
    held = conn.execute("SELECT facility, clinician FROM documents WHERE doc_id = ?", ("f" * 16,)).fetchone()
    assert held == (CLINIC, CLINICIAN)  # the cache holds them, so the tests below would see them if they were readable
    assert conn.execute("SELECT count(*) FROM events WHERE payload LIKE ?", (f"%{CLINICIAN}%",)).fetchone() == (1,)
    assert conn.execute("SELECT status, reason FROM follow_ups WHERE doc_id = ?", ("f" * 16,)).fetchone() == ("closed", f"asked {CLINICIAN}")
    conn.close()
    return fx


def _vendor(fx):
    return sha256_file(fx.files["digital"])[:16]


def test_query_prints_the_rows_of_one_select(qfx, run):
    code, out, err = run(qfx.ctx, "query", "SELECT analyte_raw, value_raw, loinc FROM lab_results ORDER BY id")
    assert code == 0, err
    lines = out.splitlines()
    assert lines[0] == "analyte_raw\tvalue_raw\tloinc"
    assert lines[1].split("\t") == ["Hemoglobin A1c", "5.4", "4548-4"] and len(lines) == 4
    assert "(3 row(s))" in err


@pytest.mark.parametrize("sql", WRITES)
def test_query_refuses_anything_but_reading_listed_tables(qfx, run, sql):
    before = sqlite3.connect(qfx.ctx.cache_db).execute("SELECT COUNT(*) FROM lab_results").fetchone()
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 2 and out == ""
    assert sqlite3.connect(qfx.ctx.cache_db).execute("SELECT COUNT(*) FROM lab_results").fetchone() == before


def test_one_statement_at_a_time(qfx, run):
    code, _, err = run(qfx.ctx, "query", "SELECT 1; DELETE FROM lab_results")
    assert code == 2 and "one statement" in err


@pytest.mark.parametrize("doc", ["vendor", "f" * 16])
def test_columns_left_out_read_as_null(qfx, run, doc):
    doc_id = _vendor(qfx) if doc == "vendor" else doc
    code, out, _ = run(qfx.ctx, "query", f"SELECT doc_id, facility, clinician, sha256 FROM documents WHERE doc_id = '{doc_id}'")
    assert code == 0 and out.splitlines()[1] == f"{doc_id}\t\t\t"


@pytest.mark.parametrize("sql", [
    "SELECT payload FROM events",
    "SELECT json_extract(payload, '$.reason') FROM events",
    "SELECT payload ->> '$.reason', payload -> 'reason' FROM events",
    "SELECT e.payload FROM events e JOIN profiles p USING (profile_id) WHERE p.token = 'pa'",
    "SELECT * FROM events",
    "SELECT reason FROM follow_ups",
    "SELECT * FROM follow_ups",
    "SELECT f.reason, f.status FROM follow_ups f JOIN documents d USING (doc_id)",
])
def test_an_events_payload_and_a_closing_reason_read_as_null(qfx, run, sql):
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 0, err
    assert CLINICIAN.split()[-1] not in out + err and "asked" not in out


def test_doc_leaves_out_the_closing_reason(qfx, run):
    code, out, err = run(qfx.ctx, "doc", "f" * 16)
    assert code == 0, err
    (fu,) = json.loads(out)["follow_ups"]
    assert fu["status"] == "closed" and "reason" not in fu
    assert CLINICIAN.split()[-1] not in out + err


def test_a_where_on_the_closing_reason_matches_nothing(qfx, run):
    code, out, _ = run(qfx.ctx, "query", "SELECT count(*) FROM follow_ups WHERE reason IS NOT NULL")
    assert code == 0 and out.splitlines()[1] == "0"


def test_agents_still_see_each_events_kind_but_not_its_fields(qfx, run):
    code, out, _ = run(qfx.ctx, "query", "SELECT kind, count(*) FROM events WHERE kind = 'follow_up_closed' GROUP BY kind")
    assert code == 0 and out.splitlines()[1] == "follow_up_closed\t1"
    code, out, _ = run(qfx.ctx, "query", "SELECT count(*) FROM events WHERE payload LIKE '%Brackwater%' OR payload IS NOT NULL")
    assert code == 0 and out.splitlines()[1] == "0"


def test_a_where_on_a_column_left_out_matches_nothing(qfx, run):
    code, out, _ = run(qfx.ctx, "query", "SELECT count(*) FROM documents WHERE clinician IS NOT NULL")
    assert code == 0 and out.splitlines()[1] == "0"


def test_rows_are_capped(qfx, run):
    code, out, err = run(qfx.ctx, "query", "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 900) SELECT i FROM n", "--limit", "5")
    assert code == 0 and len(out.splitlines()) == 6 and "more not shown" in err


def test_a_runaway_query_is_stopped(qfx, run, monkeypatch):
    monkeypatch.setattr(query, "STEP_BUDGET", 50)
    code, _, err = run(qfx.ctx, "query", "WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n) SELECT count(*) FROM n")
    assert code == 2 and "too long" in err


def test_a_name_that_slipped_into_the_cache_is_scrubbed_on_the_way_out(qfx, run):
    code, out, err = run(qfx.ctx, "query", "SELECT text FROM notes")
    assert code == 0 and "recheck in 3 months" in out
    assert OWNER.split()[0] not in out and SSN not in out


def test_a_failing_query_doesnt_echo_what_it_was_given(qfx, run):
    code, out, err = run(qfx.ctx, "query", f"SELECT {OWNER.split()[0]} FROM notes WHERE")
    assert code == 2 and OWNER.split()[0] not in out + err


def test_doc_prints_one_document_as_json(qfx, run):
    code, out, err = run(qfx.ctx, "doc", _vendor(qfx))
    assert code == 0, err
    d = json.loads(out)
    assert d["doc_id"] == _vendor(qfx) and d["profile"] == "pa" and d["status"] == "verified"
    assert [r["analyte_raw"] for r in d["lab_results"]] == ["Hemoglobin A1c", "LDL cholesterol", "TSH"]
    assert not {"facility", "clinician", "sha256", "profile_id"} & set(d)


def test_doc_scrubs_free_text(qfx, run):
    code, out, _ = run(qfx.ctx, "doc", "f" * 16)
    assert code == 0 and "recheck" in out and OWNER.split()[0] not in out and SSN not in out
    assert not [s for s in UNSCRUBBED if s.lower() in out.lower()]
    assert not {"facility", "clinician"} & set(json.loads(out))


def test_doc_prints_the_medications_named(qfx, run):
    code, out, err = run(qfx.ctx, "doc", "f" * 16)
    assert code == 0, err
    (m,) = json.loads(out)["record_med_mentions"]
    assert (m["name_raw"], m["context"], m["doc_date"]) == ("Examplestatin 20 mg", "started", "2025-04-02")
    assert OWNER.split()[0] not in m["sig_raw"]


@pytest.mark.parametrize(("arg", "msg"), [("0" * 16, "no document"), ("NOT-AN-ID", "16 lowercase hex"), (None, "give a doc_id")])
def test_doc_refuses_what_isnt_a_cached_document(qfx, run, arg, msg):
    code, _, err = run(qfx.ctx, *(["doc", arg] if arg else ["doc"]))
    assert code == 2 and msg in err


def test_without_a_cache_both_say_to_rebuild(fx, run):
    confirm_settings(fx)
    for argv in (["query", "SELECT 1"], ["doc", "0" * 16]):
        code, _, err = run(fx.ctx, *argv)
        assert code == 2 and "rebuild" in err


def test_both_refuse_until_the_settings_are_confirmed(fx, run):
    for argv in (["query", "SELECT 1"], ["doc", "0" * 16]):
        code, _, err = run(fx.ctx, *argv)
        assert code == EXIT_REFUSED and "model-training" in err


def test_every_readable_table_reads_without_a_planted_string(qfx, run):
    """The leak test over the whole cache: SELECT * from every table the authorizer allows."""
    for table in query.READABLE:
        code, out, err = run(qfx.ctx, "query", f"SELECT * FROM {table}", "--limit", "500")
        assert code == 0, (table, err)
        low = (out + err).lower()
        for s in [*qfx.planted, *UNSCRUBBED]:
            assert s.lower() not in low, (table, "a planted string was printed")
        assert str(qfx.base).lower() not in low


# ---- text transforms that would carry a name past the scrubber (PLAN §4.5 output rule) ---------

BYPASSES = [
    "SELECT replace(text, ' ', '_') FROM notes",
    "SELECT hex(text) FROM notes",
    "SELECT group_concat(text, '') FROM notes",
    "SELECT group_concat(text) FROM notes",
    "SELECT string_agg(text, '') FROM notes",
    "SELECT unicode(substr(text, 10, 1)) FROM notes",
    "SELECT substr(text, 10, 2) FROM notes",
    "SELECT char(74, 111) FROM notes",
    "SELECT printf('%s!', text) FROM notes",
    "SELECT format('%s!', text) FROM notes",
    "SELECT quote(text) FROM notes",
    "SELECT unhex(hex(text)) FROM notes",
    "SELECT zeroblob(4) FROM notes",
    "SELECT instr(text, 'a') FROM notes",
    "SELECT trim(text, 'abc') FROM notes",
    "SELECT lower(text) FROM notes",
    "SELECT concat(text, 'x') FROM notes",
    "SELECT 'x' || text FROM notes",
    "SELECT text||'x' FROM notes",
]


@pytest.mark.parametrize("sql", BYPASSES)
def test_text_transforms_are_refused(qfx, run, sql):
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 2 and out == ""
    assert "isn't allowed" in err


LEGIT = [
    "SELECT * FROM documents LIMIT 5",
    "SELECT count(*) FROM lab_results",
    "SELECT doc_id, count(*), min(value_num), max(value_num), avg(value_num), sum(value_num), total(value_num) FROM lab_results GROUP BY doc_id",
    "SELECT analyte_raw, value_raw FROM lab_results WHERE collected_at >= '2025-01-01' AND date(collected_at) < date('now')",
    "SELECT strftime('%Y-%m', collected_at) AS month, count(*) FROM lab_results GROUP BY month ORDER BY month",
    "SELECT analyte_raw FROM lab_results WHERE analyte_raw LIKE '%a1c%' AND abs(round(value_num, 1) - 5.4) < 0.01",
    "SELECT coalesce(loinc, 'none'), ifnull(flag, ''), typeof(value_num), length(analyte_raw) FROM lab_results",
    "SELECT doc_id, row_number() OVER (PARTITION BY doc_id ORDER BY id) FROM lab_results",
    "SELECT kind, json_extract(payload, '$.kind'), payload ->> '$.ts' FROM events",
    "SELECT 'a || b' AS \"x || y\" FROM meta -- a || comment",
]


@pytest.mark.parametrize("sql", LEGIT)
def test_common_queries_still_work(qfx, run, sql):
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 0, err


def test_the_refusal_names_the_function_and_echoes_nothing_else(qfx, run):
    code, out, err = run(qfx.ctx, "query", f"SELECT substr(text, 1, 3) AS {OWNER.split()[0]} FROM notes")
    assert code == 2 and "substr()" in err and OWNER.split()[0] not in out + err


# ---- letter case: SQL keywords and function names are case-insensitive, so the checks must be too ---------

CASED_BYPASSES = [
    "SELECT SUBSTR(text, 10, 2) FROM notes",
    "SELECT Hex(text) FROM notes",
    "select Group_Concat(text, '') from notes",
    "SeLeCt RePlAcE(text, ' ', '_') FrOm notes",
    "SELECT PRINTF('%s!', TEXT) FROM NOTES",
    "SELECT Lower(text) FROM notes",
    "SELECT 'x' || TEXT FROM NOTES",
]


@pytest.mark.parametrize("sql", CASED_BYPASSES)
def test_text_transforms_are_refused_in_any_letter_case(qfx, run, sql):
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 2 and out == "" and "isn't allowed" in err


CASED_WRITES = [
    "Insert Into meta Values ('x', 'y')",
    "DELETE from LAB_RESULTS",
    "drop TABLE lab_results",
    "SELECT * FROM SQLITE_MASTER",
    "Attach Database 'other.db' As other",
    "pragma WRITABLE_SCHEMA = on",
]


@pytest.mark.parametrize("sql", CASED_WRITES)
def test_writes_are_refused_in_any_letter_case(qfx, run, sql):
    before = sqlite3.connect(qfx.ctx.cache_db).execute("SELECT COUNT(*) FROM lab_results").fetchone()
    code, out, _ = run(qfx.ctx, "query", sql)
    assert code == 2 and out == ""
    assert sqlite3.connect(qfx.ctx.cache_db).execute("SELECT COUNT(*) FROM lab_results").fetchone() == before


@pytest.mark.parametrize("sql", ["SELECT TEXT FROM NOTES", "select Text from Notes", "SeLeCt CoAlEsCe(text, '') FrOm notes"])
def test_scrubbing_works_in_any_letter_case(qfx, run, sql):
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 0, err
    assert "recheck in 3 months" in out and OWNER.split()[0] not in out and SSN not in out


@pytest.mark.parametrize("sql", ["SELECT FACILITY, Clinician FROM DOCUMENTS", "select * from Documents"])
def test_columns_left_out_read_as_null_in_any_letter_case(qfx, run, sql):
    code, out, err = run(qfx.ctx, "query", sql)
    assert code == 0, err
    assert not [s for s in UNSCRUBBED if s.lower() in out.lower()]


# ---- numbers made from text: CAST(x AS INTEGER), x+0 and round(x) keep a text column's leading digits ---------

# Synthetic identifiers made of digits: one known whole, one known with a suffix (CAST keeps only its leading digits).
NUMERIC_ID = "6105559876"
SUFFIXED_ID = "40417733-9"


@pytest.fixture
def nfx(qfx, run):
    """qfx plus a note whose text starts with each numeric identifier, listed in the identities file after the rebuild."""
    doc = "e" * 16
    note = {"doc_id": doc, "source_kind": "digital", "doc_type": "visit_note", "doc_date": "2025-05-02", "pages": 1,
            "notes": [{"page": 1, "section": "a", "text": f"{NUMERIC_ID} on the intake form"},
                      {"page": 1, "section": "b", "text": f"{SUFFIXED_ID} on the referral"}]}
    (qfx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(note), encoding="utf-8")
    code, _, err = run(qfx.ctx, "rebuild")
    assert code == 0, err
    path = qfx.data_root / "private" / "identities.json"
    ids = json.loads(path.read_text(encoding="utf-8"))
    ids["profiles"]["pa"]["identifiers"] += [NUMERIC_ID, SUFFIXED_ID]
    path.write_text(json.dumps(ids), encoding="utf-8")
    return qfx


@pytest.mark.parametrize(("expr", "want"), [
    ("CAST(text AS INTEGER)", "0"), ("cast(text as integer)", "0"), ("text+0", "0"), ("text + 0", "0"), ("round(text)", "0.0"),
    ("CAST(text AS REAL)", "0.0"), ("text+1", "1"), ("text*2", "0"), ("~text", "-1"), ("datetime(text, 'unixepoch')", ""),
    ("CASE WHEN text > '4' AND text < '7' THEN 'yes' ELSE 'no' END", "no"),  # nor can a comparison probe it
])
def test_no_arithmetic_reaches_a_known_identifier(nfx, run, expr, want):
    """The query sees the text already scrubbed, so there are no leading digits to turn into a number."""
    code, out, err = run(nfx.ctx, "query", f"SELECT {expr} FROM notes WHERE doc_id = '{'e' * 16}' ORDER BY section")
    assert code == 0, err
    assert out.splitlines()[1:] == [want, want]


def test_the_text_itself_is_masked_too(nfx, run):
    code, out, err = run(nfx.ctx, "query", f"SELECT text FROM notes WHERE doc_id = '{'e' * 16}' ORDER BY section")
    assert code == 0, err
    assert out.splitlines()[1:] == ["[redacted] on the intake form", "[redacted] on the referral"]


@pytest.mark.parametrize(("term", "n"), [
    ("00417733-9", 417733),  # leading zeros are gone once the text is a number
    ("00417733-9", 417733.0),
    ("+6105559876", 6105559876),
    ("610.555.9876", 610.555),  # CAST AS REAL reads up to the second point
    ("41773.25", 41773.25),
    ("41773.25", 41773),
    ("12345678901234567890", 12345678901234567890.0),  # more digits than a REAL keeps
])
def test_masks_number_reads_an_identifier_as_sql_does(term, n):
    conn = sqlite3.connect(":memory:")
    kind = "REAL" if isinstance(n, float) else "INTEGER"
    assert conn.execute(f"SELECT CAST(? AS {kind})", (f"{term} on the form",)).fetchone()[0] == pytest.approx(n, rel=1e-15)
    conn.close()
    assert Scrubber([term]).masks_number(n) and Scrubber([term]).masks_number(-n)


@pytest.mark.parametrize(("term", "n"), [
    ("0041-7733", 41), ("0041-7733", 41.0), ("10.50 Example", 10.5), ("00000", 0), ("Testperson", 0), (".", 0), ("41773-9", 41774), ("41773-9", 41773.5),
])
def test_masks_number_leaves_counts_and_lab_values(term, n):
    assert not Scrubber([term]).masks_number(n)


def test_a_query_masks_an_identifier_with_leading_zeros_or_a_point(nfx, run):
    path = nfx.data_root / "private" / "identities.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"]["pa"].setdefault("identifiers", []).extend(["00417733-9", "610.555.9876"])
    path.write_text(json.dumps(data), encoding="utf-8")
    code, out, err = run(nfx.ctx, "query", "SELECT CAST('00417733-9' AS INTEGER), '00417733-9' + 0, CAST('610.555.9876' AS REAL)")
    assert code == 0, err
    assert out.splitlines()[1].split("	") == ["[redacted]"] * 3


@pytest.mark.parametrize(("sql", "want"), [
    ("SELECT CAST(value_raw AS INTEGER) FROM lab_results WHERE analyte_raw = 'LDL cholesterol'", "112"),
    ("SELECT unixepoch('2025-03-14')", "1741910400"),  # a long number that is no identifier
    ("SELECT count(*) FROM lab_results", "3"),
])
def test_other_numbers_print_as_they_are(nfx, run, sql, want):
    code, out, err = run(nfx.ctx, "query", sql)
    assert code == 0, err
    assert out.splitlines()[1] == want


# ---- the owner's log and Garmin: structured columns only ----------------------------------------

TYPED = "Zephyrine Quillfeather"  # a name no identities file lists, in every field the owner can type
ISSUE, ITEM = "is-00000000000000a1", "it-00000000000000a1"
LOG_TABLES = ("issues", "issue_checkins", "issue_history", "red_flag_hits", "regimen_items", "regimen_periods",
              "reconciliation_items", "garmin_activities", "garmin_weekly", "biometrics_daily")


@pytest.fixture
def lfx(qfx, run):
    """qfx with an issue, a check-in, a medication and a Garmin day, each free-text field naming someone."""
    for sec, (kind, f) in enumerate((
        (issues.REPORTED, {"issue_id": ISSUE, "issue": f"Zindle pain {TYPED}", "body_site": TYPED, "onset": "2024-03", "notes": TYPED}),
        (issues.CHECKIN, {"issue_id": ISSUE, "severity": 4, "stiffness": 10, "character": TYPED, "triggers": TYPED, "helped": TYPED,
                          "function_note": TYPED, "treatment": TYPED, "notes": TYPED}),
        (issues.CLOSED, {"issue_id": ISSUE, "reason": TYPED}),
        (regimen.ADDED, {"item_id": ITEM, "name": f"Examplestatin {TYPED}", "item_kind": "rx", "ingredients": [TYPED], "form_route": TYPED}),
        (regimen.STARTED, {"item_id": ITEM, "date": "2025-01", "precision": "month", "dose_amount": 20, "dose_unit": TYPED,
                           "frequency": {"per_day": 1, "text": TYPED}, "body_site": TYPED, "reason": TYPED, "prescriber": TYPED, "notes": TYPED}),
        (regimen.STOPPED, {"item_id": ITEM, "date": "2025-02-03", "precision": "day", "stop_reason": TYPED, "side_effect": True}),
    )):
        events.append(qfx.data_root, "pa", "desktop", events.new(kind, f"2026-11-30T13:00:0{sec}Z", **f))
    code, _, err = run(qfx.ctx, "rebuild")
    assert code == 0, err
    conn = sqlite3.connect(qfx.ctx.cache_db)
    pid = conn.execute("SELECT profile_id FROM profiles WHERE token = 'pa'").fetchone()[0]
    # activity_type is no longer planted: load() keeps only garmin.ACTIVITY_TYPES (test_garmin covers it).
    conn.execute("INSERT INTO garmin_activities VALUES (?, 'k1', 'running', '2025-03-01T10:00:00', '2025-03-01T11:00:00', '2025-03-01', "
                 "'2025-W09', 600, 590, 2000, 300, 41, ?)", (pid, TYPED))
    conn.execute("INSERT INTO biometrics_daily VALUES (?, '2025-03-01', 'garmin', 'hrv_overnight', 52, 'ms', ?)", (pid, TYPED))
    conn.execute("INSERT INTO reconciliation_items (profile_id, kind, proposal, status, resolution, key) VALUES (?, 'proposed', ?, 'open', ?, ?)",
                 (pid, TYPED, TYPED, TYPED))
    conn.execute("INSERT INTO red_flag_hits VALUES (1, ?, ?, 'rule-1', 'checkin', 'ev-1', '2025-03-01T11:00:00Z', ?, NULL)", (pid, ISSUE, TYPED))
    conn.commit()
    conn.close()
    return qfx


def test_agents_read_the_logs_structured_columns(lfx):
    def rows(sql):
        return query.run_query(lfx.ctx.cache_db, sql, Scrubber([]))[1]

    assert rows("SELECT issue_id, onset, status, source FROM issues") == [[ISSUE, "2024-03", "closed", "page"]]
    assert rows("SELECT issue_id, severity_0_10, stiffness_min FROM issue_checkins") == [[ISSUE, "4", "10"]]
    assert rows("SELECT change FROM issue_history ORDER BY id") == [["reported"], ["closed"]]
    assert rows("SELECT rule_id, trigger FROM red_flag_hits") == [["rule-1", "checkin"]]
    assert rows("SELECT i.kind, p.start_date, p.start_precision, p.stop_date, p.stopped_for_side_effect FROM regimen_periods p "
                "JOIN regimen_items i USING (item_id)") == [["rx", "2025-01", "month", "2025-02-03", "1"]]
    assert rows("SELECT kind, status FROM reconciliation_items WHERE kind = 'proposed'") == [["proposed", "open"]]
    assert rows("SELECT iso_week, activities, distance_m FROM garmin_weekly") == [["2025-W09", "1", "2000.0"]]
    assert rows("SELECT metric, value, unit FROM biometrics_daily") == [["hrv_overnight", "52.0", "ms"]]


def test_agents_never_read_what_the_owner_typed_in_the_log(lfx, run):
    conn = sqlite3.connect(lfx.ctx.cache_db)
    conn.row_factory = sqlite3.Row
    for table in LOG_TABLES:
        held = [dict(r) for r in conn.execute(f"SELECT * FROM {table}")]
        typed = {c for r in held for c, v in r.items() if "quillfeather" in str(v).lower()}
        assert typed or table == "garmin_weekly", table  # the cache holds it (the weekly view has no typed column left)
        assert not typed & set(query.READABLE[table]), table
        code, out, err = run(lfx.ctx, "query", f"SELECT * FROM {table}")
        assert code == 0 and "quillfeather" not in (out + err).lower(), table
        for col in sorted(typed):  # nor through a join, which the authorizer isn't asked about
            code, out, err = run(lfx.ctx, "query", f"SELECT {col} FROM {table} FULL JOIN (SELECT NULL AS {col} WHERE 0) x USING ({col})")
            assert code == 0 and not "".join(out.splitlines()[1:]).strip(), (table, col, err)
    conn.close()


def test_every_log_column_is_readable_or_left_out_by_name(lfx):
    """A new column stays unreadable until someone puts it in one of the two lists."""
    left_out = {
        "issues": {"title", "body_site", "notes"},
        "issue_checkins": {"character", "triggers", "relief", "function_note", "treatment", "notes"},
        "issue_history": {"reason"},
        "red_flag_hits": {"key"},
        "regimen_items": {"name_entered", "rxcui_ingredients", "form_route"},
        "regimen_periods": {"dose_amount", "dose_unit", "frequency", "body_site", "reason", "prescriber", "stop_reason", "notes"},
        "reconciliation_items": {"proposal", "resolution", "key", "detail"},
        "garmin_activities": {"activity_key", "source_file"},
        "garmin_weekly": set(),
        "biometrics_daily": {"source_file"},
    }
    conn = sqlite3.connect(lfx.ctx.cache_db)
    for table in LOG_TABLES:
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        assert cols - set(query.READABLE[table]) == left_out[table], table
        assert set(query.READABLE[table]) <= cols, table
    conn.close()


# ---- the query runs on a copy that holds only what agents may read -------------------------------

@pytest.mark.parametrize(("table", "col"), [
    ("events", "payload"), ("documents", "clinician"), ("documents", "facility"), ("documents", "sha256"), ("follow_ups", "reason"),
])
@pytest.mark.parametrize("join", ["FULL", "LEFT", "INNER", "NATURAL FULL"])
def test_a_join_on_a_column_left_out_reads_nothing(qfx, run, table, col, join):
    """SQLite never asks the authorizer about a column named in USING."""
    using = "" if join.startswith("NATURAL") else f"USING ({col})"
    code, out, err = run(qfx.ctx, "query", f"SELECT {col} FROM {table} {join} JOIN (SELECT NULL AS {col} WHERE 0) x {using}")
    assert code == 0, err
    assert not [line for line in out.splitlines()[1:] if line.strip()]


def test_a_join_cannot_probe_a_column_left_out(qfx, run):
    code, out, err = run(qfx.ctx, "query", f"SELECT count(*) FROM documents JOIN (SELECT '{CLINICIAN}' AS clinician) x USING (clinician)")
    assert code == 0, err
    assert out.splitlines()[1] == "0"


@pytest.mark.parametrize(("table", "col"), [("hypotheses", "rationale"), ("exclusions", "reason"), ("row_keys", "key")])
def test_a_join_cannot_read_a_table_that_is_not_listed(qfx, run, table, col):
    assert table not in query.READABLE
    code, out, _ = run(qfx.ctx, "query", f"SELECT {col} FROM {table} FULL JOIN (SELECT NULL AS {col} WHERE 0) x USING ({col})")
    assert code == 2 and out == ""


def test_a_join_on_the_schema_table_shows_only_the_copys_own_tables(qfx, run):
    sql = "SELECT sql FROM sqlite_master FULL JOIN (SELECT NULL AS sql WHERE 0) x USING (sql)"
    code, out, err = run(qfx.ctx, "query", f"{sql} -- events")
    assert code == 0, err
    assert len(out.splitlines()) == 2 and out.splitlines()[1].startswith("CREATE TABLE events")


def test_the_copy_holds_the_same_rows_and_types(qfx):
    """With nothing to scrub, every readable column reads as it does in the cache (the note's text has an SSN shape)."""
    cache = sqlite3.connect(qfx.ctx.cache_db)
    for table, readable in query.READABLE.items():
        cols = [r[1] for r in cache.execute(f"PRAGMA table_info({table})") if "*" in readable or r[1] in readable]
        copy = query.open_copy(qfx.ctx.cache_db, f"SELECT * FROM {table.upper()}", Scrubber([]))
        sql = ", ".join(f"{c}, typeof({c})" for c in cols if (table, c) not in {("notes", "text")})
        assert copy.execute(f"SELECT {sql} FROM {table}").fetchall() == cache.execute(f"SELECT {sql} FROM {table}").fetchall(), table
        copy.close()
    cache.close()


def test_rowid_still_names_the_key_column(qfx, run):
    _, out, _ = run(qfx.ctx, "query", "SELECT rowid, id FROM lab_results ORDER BY rowid DESC")
    rows = [line.split("	") for line in out.splitlines()[1:]]
    assert [a for a, _b in rows] == [b for _a, b in rows] == ["3", "2", "1"]


def test_a_query_that_sorts_without_end_stops_in_memory(tmp_path):
    """In its own process: SQLite's heap limit can only be lowered, and it holds for the process."""
    code = (
        "import sys; from pathlib import Path; from diagnoser import query; from diagnoser.errors import UserError; from diagnoser.scrub import Scrubber\n"
        "query.HEAP_LIMIT = 8_000_000\n"
        "try:\n"
        "    query.run_query(Path(sys.argv[1]), 'WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM n WHERE i < 3000000) SELECT i FROM n ORDER BY -i', Scrubber([]))\n"
        "except UserError as exc:\n"
        "    print(exc)\n"
    )
    db = tmp_path / "cache.db"
    sqlite3.connect(db).close()
    db.touch()
    got = subprocess.run([sys.executable, "-c", code, str(db)], capture_output=True, text=True, timeout=120)
    assert got.stdout.strip() == query.TOO_LONG, got.stderr


def test_doc_masks_a_known_identifier_in_a_number_column(qfx):
    conn = sqlite3.connect(qfx.ctx.cache_db)
    (doc,) = conn.execute("SELECT doc_id FROM lab_results WHERE value_num IS NOT NULL LIMIT 1").fetchone()
    conn.execute("UPDATE lab_results SET value_num = ? WHERE doc_id = ?", (float(NUMERIC_ID), doc))
    conn.commit()
    conn.close()
    got = query.document(qfx.ctx.cache_db, doc, Scrubber([NUMERIC_ID]))
    assert {r["value_num"] for r in got["lab_results"]} == {"[redacted]"}
    assert {r["page"] for r in got["lab_results"]} == {1}


def test_query_and_doc_mask_a_birth_date_and_a_name_only_in_profiles_toml(qfx, run):
    _profiles(qfx, 'brief_name = "Zephyrine Quillfeather"\nbirth_date = "1979-04-17"')
    conn = sqlite3.connect(qfx.ctx.cache_db)
    conn.execute("UPDATE notes SET text = 'Quillfeather, born 04/17/1979' WHERE doc_id = ?", ("f" * 16,))
    conn.commit()
    conn.close()
    for args in (("query", "SELECT text FROM notes"), ("doc", "f" * 16)):
        code, out, err = run(qfx.ctx, *args)
        assert code == 0, err
        assert "[redacted], born [redacted]" in out and "Quillfeather" not in out and "1979" not in out


@pytest.mark.parametrize("value", ['"7 April 1979"', "1979-04-07T00:00:00"])
def test_a_birth_date_that_cannot_be_masked_stops_the_output(qfx, run, value):
    _profiles(qfx, f"birth_date = {value}")
    code, out, err = run(qfx.ctx, "query", "SELECT text FROM notes")
    assert code != 0 and out == "" and "birth_date" in err and "1979" not in err


@pytest.mark.parametrize("text", [
    "[profiles",  # not TOML
    "",  # empty, as a file Drive hasn't filled yet
    '[profiles.pa]\ndisplay_name = "Zephyrine"\n',  # cut off before the second profile
    '[profile.pa]\ndisplay_name = "Zephyrine"\n[profiles.pb]\n',  # a mistyped header
    'profiles = "x"\n',
    '[profiles]\npa = "x"\n[profiles.pb]\n',
    '[profiles.pa]\nbrief_name = ["Zephyrine"]\n[profiles.pb]\n',
])
def test_without_a_whole_profiles_toml_nothing_is_printed(qfx, run, text):
    (qfx.data_root / "private" / "profiles.toml").write_text(text, encoding="utf-8")
    for args in (("query", "SELECT text FROM notes"), ("doc", "f" * 16)):
        code, out, err = run(qfx.ctx, *args)
        assert code != 0 and out == "" and "profiles.toml" in err and "Zephyrine" not in err


def test_the_unified_wearable_view_is_readable_without_its_source_file(qfx, run):
    conn = sqlite3.connect(qfx.ctx.cache_db)
    conn.execute("INSERT INTO biometrics_daily VALUES (1, '2026-11-02', 'fit', 'steps', 5000, 'count', 'fit/2026-12-08-0000aaaa')")
    conn.commit()
    conn.close()
    code, out, err = run(qfx.ctx, "query", "SELECT date, source, metric, value, source_file FROM v_biometrics_daily_unified WHERE metric = 'steps'")
    assert code == 0, err
    assert out.splitlines()[1].split("\t") == ["2026-11-02", "fit", "steps", "5000.0", ""]
