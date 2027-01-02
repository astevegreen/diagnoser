"""One machine updated, the other not: the messages say which side is behind (SAF-9)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import brief, extracts, garmin, rebuild, records, versioning, wearables
from diagnoser.doctor import run_doctor
from diagnoser.errors import UserError
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"


def test_an_unknown_key_in_a_verified_file_says_to_update_this_machine():
    with pytest.raises(UserError) as e:
        records.check_document("d1", {"mystery": 1})
    assert "unknown key `mystery`" in str(e.value) and "probably written by newer code" in str(e.value)


@pytest.mark.parametrize("module", [garmin, wearables])
@pytest.mark.parametrize("text", [json.dumps({"version": 2, "rows": []}), '{"rows": [], "version": 2'])  # whole, and cut short
def test_an_extract_from_newer_code_refuses_and_says_to_update_this_machine(tmp_path, module, text):
    (tmp_path / module.EXTRACT).write_text(text, encoding="utf-8")
    with pytest.raises(UserError) as e:
        module._read_extract(*_args(tmp_path, module))
    assert "update this machine" in str(e.value) and str(tmp_path) not in str(e.value)


@pytest.mark.parametrize("module", [garmin, wearables])
@pytest.mark.parametrize("found, state", [(0, extracts.OLDER), ("x", extracts.DAMAGED), (None, extracts.DAMAGED), (True, extracts.DAMAGED)])
def test_an_older_or_unreadable_extract_is_told_apart_and_never_refuses(tmp_path, module, found, state):
    (tmp_path / module.EXTRACT).write_text(json.dumps({"version": found, "rows": []}), encoding="utf-8")
    assert module._read_extract(*_args(tmp_path, module)).state == state


def _args(folder, module):
    return (folder, "pa") if module is garmin else (folder, "pa", "scale")


def test_schema_skew_directions():
    assert versioning.schema_skew("m1.5-x", "m1.5-x") == ""
    assert versioning.schema_skew("m1.4-x", "m1.5-x") == "older"
    assert versioning.schema_skew("m1.6-x", "m1.5-x") == "newer"
    assert versioning.schema_skew(None, "m1.5-x") == "older"
    assert versioning.schema_skew("weird", "m1.5-x") == "older"  # can't be ordered
    assert versioning.schema_skew("m1.5-other", "m1.5-x") == "older"  # same numbers, another name


def test_a_cache_without_meta_or_not_sqlite_gives_no_skew_and_the_page_renders(fx):
    db = fx.ctx.cache_db
    db.parent.mkdir(parents=True, exist_ok=True)
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN)
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE other (x)")
    conn.close()
    assert versioning.cache_skew(db, "m1.5-x") == ""
    assert client.get("/").status_code == 200
    db.write_bytes(b"not a database" * 100)
    assert versioning.cache_skew(db, "m1.5-x") == ""
    assert client.get("/").status_code == 200


def _set_schema(fx, value):
    conn = sqlite3.connect(fx.ctx.cache_db)
    conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (value,))
    conn.commit()
    conn.close()


@pytest.mark.parametrize("value, text", [("m0.1-old", "older version"), ("m99.0-new", "newer version")])
def test_the_page_banner_and_doctor_show_a_schema_mismatch(fx, value, text):
    run_rebuild(fx.ctx, fx.cfg)
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN)
    assert text not in client.get("/").text
    assert "Database version" not in {c.title for c in run_doctor(fx.ctx)[0]}
    _set_schema(fx, value)
    assert text in client.get("/").text
    assert {c.title: c for c in run_doctor(fx.ctx)[0]}["Database version"].status == "warn"
    _set_schema(fx, rebuild.SCHEMA_VERSION)
    assert text not in client.get("/").text


@pytest.mark.parametrize("found, says, never", [("m99.0-later", "made by a newer version of Diagnoser", "diagnoser rebuild"),
                                                ("m1.1-early", "Press Update database on Setup", "git pull"), (None, "Press Update database on Setup", "git pull")])
def test_a_brief_from_a_database_of_another_version_says_which_side_is_behind(fx, found, says, never):
    run_rebuild(fx.ctx, fx.cfg)
    conn = sqlite3.connect(fx.ctx.cache_db)
    with conn:
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (found,)) if found else conn.execute("DELETE FROM meta WHERE key = 'schema_version'")
    conn.close()
    with pytest.raises(UserError) as e:
        brief.current(fx.data_root, fx.ctx.cache_db, "pa", "2026-12-01")
    assert says in str(e.value) and never not in str(e.value)
