"""One machine updated, the other not: the messages say which side is behind (SAF-9)."""

import json
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import garmin, rebuild, records, versioning, wearables
from diagnoser.doctor import run_doctor
from diagnoser.errors import UserError
from diagnoser.rebuild import run_rebuild
from diagnoser.serve.app import ServeState, create_app

PORT = 8765
ORIGIN = f"http://127.0.0.1:{PORT}"


def test_an_unknown_key_in_a_verified_file_says_to_update_this_machine():
    with pytest.raises(UserError) as e:
        records.check_document("d1", {"mystery": 1})
    assert "unknown key `mystery`" in str(e.value) and "update this machine" in str(e.value)


@pytest.mark.parametrize("module", [garmin, wearables])
@pytest.mark.parametrize("found, needle", [(2, "update this machine"), (0, "re-import"), ("x", "re-import"), (None, "re-import")])
def test_an_extract_of_another_version_names_the_side_that_is_behind(tmp_path, module, found, needle):
    (tmp_path / module.EXTRACT).write_text(json.dumps({"version": found, "rows": []}), encoding="utf-8")
    args = (tmp_path, "pa") if module is garmin else (tmp_path, "pa", "scale")
    with pytest.raises(UserError) as e:
        module._read_extract(*args)
    assert needle in str(e.value) and str(tmp_path) not in str(e.value)


def test_schema_skew_directions():
    assert versioning.schema_skew("m1.5-x", "m1.5-x") == ""
    assert versioning.schema_skew("m1.4-x", "m1.5-x") == "older"
    assert versioning.schema_skew("m1.6-x", "m1.5-x") == "newer"
    assert versioning.schema_skew(None, "m1.5-x") == "older"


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
