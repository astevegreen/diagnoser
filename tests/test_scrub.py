"""The scrubber itself: what it loads, what it masks and what it leaves (PLAN §4.2)."""

import json
import shutil

import pytest
from conftest import confirm_settings

from diagnoser import keystore
from diagnoser.doctor import run_doctor
from diagnoser.errors import UserError
from diagnoser.fixtures import OWNER, SPOUSE
from diagnoser.scrub import Scrubber

# A file the scrubber can't work from, by what is wrong with it; None deletes it.
BROKEN = {
    "missing": None,
    "not JSON": "{",
    "not UTF-8": b'{"profiles": {"pa": {"names": ["\xff\xfe"]}}}',
    "a list": "[]",
    "no profiles": "{}",
    "profiles as a list": '{"profiles": []}',
    "a person as a list": '{"profiles": {"pa": ["Quillon Testperson"]}}',
    "names as text": '{"profiles": {"pa": {"names": "Quillon Testperson"}}}',
    "a name as a number": '{"profiles": {"pa": {"identifiers": [5550199]}}}',
}


def _break(fx, content):
    path = fx.data_root / "private" / "identities.json"
    if content is None:
        path.unlink()
    else:
        path.write_bytes(content if isinstance(content, bytes) else content.encode())
    return path


@pytest.mark.parametrize("what", BROKEN)
def test_a_list_that_cannot_be_used_refuses(fx, what):
    path = _break(fx, BROKEN[what])
    with pytest.raises(UserError, match="private/identities.json") as exc:
        Scrubber.from_identities(path)
    assert "Testperson" not in str(exc.value) and str(fx.base) not in str(exc.value)


@pytest.mark.parametrize("what", ["missing", "not JSON", "names as text"])
@pytest.mark.parametrize("cmd", [
    ["query", "SELECT 1"], ["doc", "0123456789abcdef"], ["extract", "--all"], ["import"], ["brief", "show", "pa"],
])
def test_the_commands_refuse_without_the_list(fx, run, what, cmd):
    assert run(fx.ctx, "rebuild")[0] == 0
    confirm_settings(fx)
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox")
    _break(fx, BROKEN[what])
    code, out, err = run(fx.ctx, *cmd)
    assert code == 2 and "private/identities.json" in err and not out
    assert "Testperson" not in err and "Traceback" not in err
    assert not list((fx.data_root / "staging").glob("*/*.json"))


def test_an_import_with_no_new_bundle_needs_no_list(fx, run):
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox")
    assert run(fx.ctx, "import")[0] == 0  # now archived
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox")
    _break(fx, None)
    assert run(fx.ctx, "import")[0] == 0


def test_a_list_with_nobody_in_it_still_loads(tmp_path):
    path = tmp_path / "identities.json"
    path.write_text('{"version": 1, "profiles": {}}', encoding="utf-8")  # as `init` writes it
    assert Scrubber.from_identities(path).terms == []


def _doctor(fx, monkeypatch):
    monkeypatch.setattr(keystore, "has_gemini_key", lambda: False)
    return {c.title: c for c in run_doctor(fx.ctx)[0]}["Scrubber list"]


def test_doctor_checks_the_list(fx, monkeypatch):
    assert _doctor(fx, monkeypatch).status == "ok"
    path = fx.data_root / "private" / "identities.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["profiles"]["pb"]["names"] = []
    data["profiles"]["pa"]["adresses"] = ["1 Test Lane"]
    path.write_text(json.dumps(data), encoding="utf-8")
    c = _doctor(fx, monkeypatch)
    assert c.status == "warn" and "no names listed for profile pb" in c.detail and "1 field(s)" in c.detail
    assert OWNER not in c.detail and SPOUSE not in c.detail and "adresses" not in c.detail
    (fx.data_root / "private" / "profiles.toml").write_text("[", encoding="utf-8")
    assert "profiles.toml can't be read" in _doctor(fx, monkeypatch).detail
    path.write_text('{"version": 1, "profiles": {}}', encoding="utf-8")
    assert "no profiles listed" in _doctor(fx, monkeypatch).detail
    _break(fx, None)
    c = _doctor(fx, monkeypatch)
    assert c.status == "fail" and "refuse" in c.detail
