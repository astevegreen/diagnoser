"""The Phone queue page: unmatched phone entries mapped to log items (saving aliases) or dismissed (PLAN §6.1, §4.5)."""

import json
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from diagnoser import cli, events, phone, phone_queue, regimen
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, OWNER, PLANTED, SSN
from diagnoser.rebuild import build
from diagnoser.serve.app import ServeState, create_app

PORT = 8776
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
TS = "2026-11-20T14:30:00Z"
ITEM = "it-0a1b2c3d"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, data, profile="pa", headers=POST):
    return c.post(f"/phone/{profile}", data=data, headers=headers)


def _item(fx, profile="pa", item=ITEM, name="Vitamin D3", ts="2026-01-05T09:00:00Z"):
    ev = events.new(regimen.ADDED, ts, item_id=item, name=name, item_kind="vitamin", ingredients=[name])
    events.append(fx.data_root, profile, "desktop", ev)


def _drop(fx, rid, answers, section="med_change", profile="pa", ts=TS):
    resp = {"version": 1, "response_id": rid, "submitted_at": ts, "email": EMAIL, "section": section, "profile": profile, "answers": answers}
    (fx.data_root / "inbox" / "phone" / f"{rid}.json").write_text(json.dumps(resp), encoding="utf-8")


def _import(fx):
    return phone.run_import(fx.data_root, "desktop")


def _queue_start(fx, rid="r-101", name="Mag glycinate", profile="pa", **extra):
    _drop(fx, rid, {"change": "start", "item": "Other (type it)", "other": name, "date": "2026-11-18", "dose_amount": "200",
                    "dose_unit": "mg", "frequency": "Once a day"} | extra, profile=profile)
    assert _import(fx).queued == 1


def _aliases(fx):
    path = fx.data_root / "mappings" / "aliases.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _all_events(fx):
    return events.read(fx.data_root, (*phone.PHONE_KINDS, phone_queue.DISMISSED, *regimen.EVENT_KINDS))


def test_an_unmatched_entry_shows_with_its_name_and_count(fx):
    _item(fx)
    _queue_start(fx)
    _queue_start(fx, rid="r-102", name="mag glycinate ")
    r = _client(fx).get("/phone")
    assert r.status_code == 200 and "<script" not in r.text.lower()
    assert "Mag glycinate" in r.text and "2 entries waiting" in r.text
    assert phone_queue.queue(fx.data_root, "pa") == [{"key": "mag glycinate", "name": "Mag glycinate", "count": 2, "mappable": True}]
    assert 'href="/phone"' in _client(fx).get("/").text


def test_mapping_saves_the_alias_and_puts_the_entry_on_the_log(fx):
    _item(fx)
    _queue_start(fx)
    c = _client(fx)
    r = _post(c, {"action": "map", "key": "Mag glycinate", "item_id": ITEM})
    assert r.status_code == 303 and r.headers["location"] == "/phone?profile=pa&msg=phone_mapped"
    assert _aliases(fx) == {"pa": {"mag glycinate": ITEM}}
    assert phone_queue.queue(fx.data_root, "pa") == []
    [(_, unmatched)] = events.read(fx.data_root, ("phone_unmatched",))
    [(_, started)] = events.read(fx.data_root, (regimen.STARTED,))
    assert started["item_id"] == ITEM and started["resolves"] == unmatched["id"] and started["ts"] == TS
    assert (started["via"], started["response_id"], started["date"], started["dose_amount"]) == ("phone", "r-101", "2026-11-18", 200)
    # rebuild loads it as a log period
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 0)
    assert [p["dose_amount"] for p in regimen.regimen_on(conn, "pa", "2026-11-19")] == [200.0]
    # and the next import matches the name by the alias
    _drop(fx, "r-103", {"change": "dose", "item": "MAG GLYCINATE", "dose_amount": "400", "dose_unit": "mg", "date": "2026-11-25"},
          ts="2026-11-25T08:00:00Z")
    assert _import(fx).queued == 0
    [(_, changed)] = events.read(fx.data_root, (regimen.CHANGED,))
    assert changed["item_id"] == ITEM


def test_mapping_completes_a_confirm_list_entry(fx):
    _item(fx)
    _item(fx, item="it-99aa88bb", name="Fish oil capsules")
    _drop(fx, "r-110", {"confirmed_items": ["Vitamin D3", "Fish oil"]}, section="confirm_list")
    assert _import(fx).queued == 1
    assert [w["name"] for w in phone_queue.queue(fx.data_root, "pa")] == ["Fish oil"]  # the name that matches is not listed
    assert _post(_client(fx), {"action": "map", "key": "fish oil", "item_id": "it-99aa88bb"}).status_code == 303
    [(_, ev)] = events.read(fx.data_root, (regimen.CONFIRMED,))
    assert ev["items"] == sorted([ITEM, "it-99aa88bb"]) and ev["date"] == TS[:10] and ev["response_id"] == "r-110"


def test_dismissing_hides_the_name_and_saves_no_alias(fx):
    _item(fx)
    _queue_start(fx)
    r = _post(_client(fx), {"action": "dismiss", "key": "mag glycinate", "reason": "typed by mistake"})
    assert r.status_code == 303 and r.headers["location"].endswith("msg=phone_dismissed")
    assert phone_queue.queue(fx.data_root, "pa") == []
    assert _aliases(fx) == {}
    [(_, ev)] = events.read(fx.data_root, (phone_queue.DISMISSED,))
    assert ev["name"] == "mag glycinate" and len(ev["entries"]) == 1 and ev["reason"] == "typed by mistake"
    assert events.read(fx.data_root, regimen.EVENT_KINDS)[-1][1]["kind"] == regimen.ADDED  # nothing went on the log
    _queue_start(fx, rid="r-104")  # the same name sent again is queued again
    assert phone_queue.queue(fx.data_root, "pa")[0]["count"] == 1


def test_the_other_profile_is_unaffected(fx):
    _item(fx)
    _item(fx, profile="pb", item="it-77cc66dd", name="Iron")
    _queue_start(fx, profile="pa")
    _queue_start(fx, rid="r-105", profile="pb")
    assert _post(_client(fx), {"action": "map", "key": "mag glycinate", "item_id": ITEM}).status_code == 303
    assert set(_aliases(fx)) == {"pa"}
    assert [w["count"] for w in phone_queue.queue(fx.data_root, "pb")] == [1]
    assert events.read(fx.data_root, regimen.EVENT_KINDS, "pb")[-1][1]["kind"] == regimen.ADDED
    # pb's import of the same name is still unmatched: pa's alias never applies to pb
    _drop(fx, "r-106", {"change": "stop", "item": "Mag glycinate"}, profile="pb", ts="2026-11-26T08:00:00Z")
    assert _import(fx).queued == 1
    # and pa can't map to pb's item
    _queue_start(fx, rid="r-107", name="Ferrous", profile="pa")
    r = _post(_client(fx), {"action": "map", "key": "ferrous", "item_id": "it-77cc66dd"})
    assert r.status_code == 422 and "this profile" in r.text
    assert set(_aliases(fx)) == {"pa"} and "ferrous" not in _aliases(fx)["pa"]


def test_posts_need_the_origin(fx):
    _item(fx)
    _queue_start(fx)
    c = _client(fx)
    before = _all_events(fx)
    for headers in ({}, {"Origin": "http://127.0.0.1:9999"}, {"Origin": "https://example.invalid"}):
        assert _post(c, {"action": "map", "key": "mag glycinate", "item_id": ITEM}, headers=headers).status_code == 403
        assert _post(c, {"action": "dismiss", "key": "mag glycinate"}, headers=headers).status_code == 403
    assert _all_events(fx) == before and _aliases(fx) == {}
    r = _post(c, {"action": "map", "key": "mag glycinate", "item_id": ITEM}, profile="zz")
    assert r.status_code == 303 and r.headers["location"] == "/phone"


def test_a_double_submit_writes_once(fx):
    _item(fx)
    _queue_start(fx)
    _queue_start(fx, rid="r-108", name="Zinc")
    c = _client(fx)
    for _ in range(2):
        r = _post(c, {"action": "map", "key": "mag glycinate", "item_id": ITEM})
        assert r.status_code == 303 and r.headers["location"].endswith("msg=phone_mapped")
    assert len(events.read(fx.data_root, (regimen.STARTED,))) == 1
    assert _post(c, {"action": "dismiss", "key": "zinc"}).headers["location"].endswith("msg=phone_dismissed")
    assert _post(c, {"action": "dismiss", "key": "zinc"}).headers["location"].endswith("msg=unchanged")
    assert len(events.read(fx.data_root, (phone_queue.DISMISSED,))) == 1


def test_an_entry_that_doesnt_fit_the_log_is_refused_and_nothing_is_written(fx):
    _item(fx)
    _drop(fx, "r-109", {"change": "stop", "item": "Other (type it)", "other": "D3"})  # never started
    _import(fx)
    before = _all_events(fx)
    r = _post(_client(fx), {"action": "map", "key": "d3", "item_id": ITEM})
    assert r.status_code == 422 and "no open period" in r.text
    assert _all_events(fx) == before and _aliases(fx) == {}


def test_the_page_shows_no_planted_identifier(fx):
    _item(fx)
    _drop(fx, "r-planted-417", {"change": "start", "item": "Other (type it)", "other": "Mag glycinate",
                                "notes": f"{OWNER} {SSN}", "reason": f"asked {OWNER}"})
    _import(fx)
    text = _client(fx).get("/phone").text
    assert "Mag glycinate" in text
    for s in [*PLANTED, "r-planted-417", "2026-11-20"]:
        assert s not in text, s


def test_a_typed_identifier_is_refused(fx):
    _item(fx)
    _queue_start(fx)
    r = _post(_client(fx), {"action": "dismiss", "key": "mag glycinate", "reason": f"from {OWNER}"})
    assert r.status_code == 422 and "known" in r.text and OWNER not in r.text
    assert events.read(fx.data_root, (phone_queue.DISMISSED,)) == []
    # a name holding an identifier is never saved as an alias
    _queue_start(fx, rid="r-111", name=f"{OWNER} pills")
    with pytest.raises(UserError, match="identifier"):
        phone_queue.map_name(fx.data_root, "pa", phone.fold(f"{OWNER} pills"), ITEM, "desktop")
    assert _aliases(fx) == {}


def test_other_with_no_name_can_only_be_dismissed(fx):
    _item(fx)
    _drop(fx, "r-112", {"change": "start", "item": "Other (type it)"})
    _import(fx)
    [w] = phone_queue.queue(fx.data_root, "pa")
    assert w["mappable"] is False
    with pytest.raises(UserError):
        phone_queue.map_name(fx.data_root, "pa", w["key"], ITEM, "desktop")
    assert phone_queue.dismiss(fx.data_root, "pa", w["key"], None, "desktop") == "phone_dismissed"


def test_save_alias_folds_keys_and_refuses_a_broken_file(fx):
    path = fx.data_root / "mappings" / "aliases.json"
    path.write_text(json.dumps({"pa": {"D3 Drops": ITEM}}), encoding="utf-8")
    assert phone.save_alias(fx.data_root, "pa", "Fish Oil", "it-99aa88bb") is True
    assert _aliases(fx) == {"pa": {"d3 drops": ITEM, "fish oil": "it-99aa88bb"}}
    assert phone.save_alias(fx.data_root, "pa", " fish oil", "it-99aa88bb") is False
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(UserError):
        phone.save_alias(fx.data_root, "pa", "Zinc", ITEM)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_no_cli_path_maps_an_alias():
    for name, (_milestone, text) in cli.ALLOWLIST.items():
        assert not re.search(r"alias|phone", name), name
        assert "alias" not in text.lower(), name
