"""The Phone queue page: unmatched phone entries mapped to log items (saving aliases) or dismissed (PLAN §6.1, §4.5)."""

import json
import re
import sqlite3
from html import unescape

import pytest
from conftest import confirm_settings
from fastapi.testclient import TestClient

from diagnoser import cli, events, medications, phone, phone_queue, regimen
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL, OWNER, PLANTED, SSN
from diagnoser.rebuild import build, run_rebuild
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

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


def _empty_list(fx, rid="r-301"):
    """The Form's answer for a list with nothing on it, taken in as the page and the command take it."""
    _drop(fx, rid, {"confirmed_items": ["(nothing on the list)"]}, section="confirm_list")
    return cli.run_all_imports(fx.cfg, cache_db=fx.ctx.cache_db).reports["phone"]


def _shown(c):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", unescape(c.get("/phone?profile=pa").text)))


def test_an_empty_list_from_the_phone_waits_while_the_database_cant_say(fx):
    fx.ctx.cache_db.unlink(missing_ok=True)
    rep = _empty_list(fx)
    assert (rep.imported, rep.queued) == (1, 1) and "a list with nothing on it can't be confirmed yet" in rep.problems[0]
    assert not medications.load(fx.data_root, "pa").confirmed
    c = _client(fx)
    page = _shown(c)
    assert "Sent: nothing on the list." in page and f"Not saved: {medications.UNSURE}." in page
    assert "fit more than one medicine" not in page and "No name from the phone is waiting" in page
    run_rebuild(fx.ctx, fx.cfg)
    assert "Nothing stands in the way now, so confirm the list on Medications." in _shown(c)
    assert not medications.load(fx.data_root, "pa").confirmed  # a rebuild confirms nothing by itself
    [waiting] = phone_queue.page_model(fx.data_root, "pa", fx.ctx.cache_db)["answers"]
    assert _post(c, {"action": "done", "entry": waiting["id"]}).status_code == 303
    assert "Sent: nothing on the list." not in _shown(c) and not medications.load(fx.data_root, "pa").confirmed


def test_an_empty_list_that_waits_has_nothing_left_to_do_once_the_list_is_confirmed(fx):
    since = "You have confirmed your list since, so there is nothing left to do here."
    events.append(fx.data_root, "pa", "desktop", events.new(regimen.CONFIRMED, "2026-01-05T09:00:00Z", date="2026-01-05", items=[]))
    fx.ctx.cache_db.unlink(missing_ok=True)
    assert _empty_list(fx).queued == 1
    c = _client(fx)
    page = _shown(c)
    assert "Not saved:" in page and since not in page and "Confirm your list on Medications" in page  # that one was before
    run_rebuild(fx.ctx, fx.cfg)
    medications.act(fx.data_root, "pa", {"action": "confirm"}, "desktop", fx.ctx.cache_db)
    page = _shown(c)
    assert f"Sent: nothing on the list. {since}" in page and "Done, remove this" in page
    assert "Not saved:" not in page and "confirm the list on Medications" not in page and "Confirm your list on Medications" not in page
    [waiting] = phone_queue.page_model(fx.data_root, "pa", fx.ctx.cache_db)["answers"]
    assert _post(c, {"action": "done", "entry": waiting["id"]}).status_code == 303
    assert "Sent: nothing on the list." not in _shown(c)


def test_an_empty_list_from_the_phone_waits_while_a_paper_names_a_medicine(fx, run):
    doc = "e" * 16
    (fx.data_root / "verified" / "pa" / f"{doc}.json").write_text(json.dumps(
        {"doc_id": doc, "source_kind": "digital", "doc_type": "lab_report", "doc_date": "2025-05-01", "pages": 1, "lab_results": []}), encoding="utf-8")
    confirm_settings(fx)
    run_rebuild(fx.ctx, fx.cfg)
    code, _, err = run(fx.ctx, "regimen", "propose", "pa", "Examplezole", "--kind", "otc", "--start", "2025", "--doc", doc)
    assert code == 0, err
    run_rebuild(fx.ctx, fx.cfg)
    assert _empty_list(fx).queued == 1 and not medications.load(fx.data_root, "pa").confirmed
    with pytest.raises(UserError) as page_says:  # the same words as the page that refuses it
        medications.act(fx.data_root, "pa", {"action": "confirm"}, "desktop", fx.ctx.cache_db)
    assert "your papers name 1 medicine that is not on this list yet" in str(page_says.value)
    assert f"Not saved: {page_says.value}." in _shown(_client(fx))


def test_an_empty_list_from_the_phone_is_confirmed_when_no_paper_names_a_medicine(fx):
    run_rebuild(fx.ctx, fx.cfg)
    assert _empty_list(fx).queued == 0 and medications.load(fx.data_root, "pa").confirmed["pa"]["items"] == []


def test_an_unmatched_entry_shows_with_its_name_and_count(fx):
    _item(fx)
    _queue_start(fx)
    _queue_start(fx, rid="r-102", name="mag glycinate ")
    r = _client(fx).get("/phone")
    assert r.status_code == 200 and "<script" not in r.text.lower()
    assert "Mag glycinate" in r.text and "2 answers waiting" in r.text
    assert phone_queue.queue(fx.data_root, "pa") == [{"key": "mag glycinate", "name": "Mag glycinate", "count": 2, "mappable": True}]
    listed = _client(fx).get("/records").text
    assert 'href="/phone"' in listed or 'href="/phone?' in listed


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


def _two_unmatched_list(fx):
    _item(fx)
    _item(fx, item="it-99aa88bb", name="Fish oil capsules")
    _item(fx, item="it-55ee44ff", name="Zinc tablets")
    _drop(fx, "r-113", {"confirmed_items": ["Vitamin D3", "Fish oil", "Zinc"]}, section="confirm_list")
    assert _import(fx).queued == 1
    assert [w["name"] for w in phone_queue.queue(fx.data_root, "pa")] == ["Fish oil", "Zinc"]


def test_a_confirm_list_entry_waits_until_every_name_is_mapped(fx):
    _two_unmatched_list(fx)
    c = _client(fx)
    r = _post(c, {"action": "map", "key": "fish oil", "item_id": "it-99aa88bb"})
    assert r.status_code == 303, r.text
    assert events.read(fx.data_root, (regimen.CONFIRMED,)) == []  # Zinc still matches nothing: nothing is confirmed
    assert _aliases(fx) == {"pa": {"fish oil": "it-99aa88bb"}}
    assert [(w["name"], w["count"]) for w in phone_queue.queue(fx.data_root, "pa")] == [("Zinc", 1)]
    assert _post(c, {"action": "map", "key": "zinc", "item_id": "it-55ee44ff"}).status_code == 303
    [(_, ev)] = events.read(fx.data_root, (regimen.CONFIRMED,))
    assert ev["items"] == sorted([ITEM, "it-99aa88bb", "it-55ee44ff"]) and ev["response_id"] == "r-113"
    assert phone_queue.queue(fx.data_root, "pa") == []


def test_dismissing_one_name_of_a_confirm_list_sets_the_whole_entry_aside(fx):
    _two_unmatched_list(fx)
    assert _post(_client(fx), {"action": "dismiss", "key": "fish oil"}).headers["location"].endswith("msg=phone_dismissed")
    assert phone_queue.queue(fx.data_root, "pa") == []
    assert events.read(fx.data_root, (regimen.CONFIRMED,)) == [] and _aliases(fx) == {}


def test_an_entry_that_would_unseat_a_later_log_entry_is_refused(fx):
    _item(fx)
    later = events.new(regimen.STARTED, "2026-11-22T09:00:00Z", item_id=ITEM, date="2026-11-22", precision="day", source="self")
    events.append(fx.data_root, "pa", "desktop", later)
    _queue_start(fx)  # a start on 2026-11-18, sent on 2026-11-20: the start typed on the 22nd would then be a second start
    before = _all_events(fx)
    r = _post(_client(fx), {"action": "map", "key": "mag glycinate", "item_id": ITEM})
    assert r.status_code == 422 and "saved later" in r.text
    assert _all_events(fx) == before and _aliases(fx) == {}


def test_the_trial_orders_same_second_events_as_rebuild(fx):
    # The owner's stop and the phone's dose change share a second, so rebuild orders them by machine:
    # written from "laptop" the change lands after the desktop's stop (nothing open: refused);
    # written from "aaa" it lands before it, and fits.
    _item(fx)
    start = events.new(regimen.STARTED, "2026-11-01T09:00:00Z", item_id=ITEM, date="2026-11-01", precision="day", source="self")
    stop = events.new(regimen.STOPPED, TS, item_id=ITEM, date="2026-11-20", precision="day")
    events.append(fx.data_root, "pa", "desktop", start)
    events.append(fx.data_root, "pa", "desktop", stop)
    _drop(fx, "r-114", {"change": "dose", "item": "Other (type it)", "other": "D3", "dose_amount": "1", "date": "2026-11-20"})
    _import(fx)
    with pytest.raises(UserError, match="no open period"):  # after the desktop's stop: nothing open to change
        phone_queue.map_name(fx.data_root, "pa", "d3", ITEM, "laptop")
    assert phone_queue.map_name(fx.data_root, "pa", "d3", ITEM, "aaa") == "phone_mapped"  # before it: the change fits
    conn = sqlite3.connect(":memory:")
    assert build(conn, fx.data_root)["regimen_events_skipped"] == 0


def test_a_retry_after_a_failure_part_way_writes_only_the_rest(fx, monkeypatch):
    _item(fx)
    _queue_start(fx)
    _drop(fx, "r-115", {"change": "dose", "item": "Other (type it)", "other": "Mag glycinate", "dose_amount": "400",
                        "dose_unit": "mg", "date": "2026-11-25"}, ts="2026-11-25T08:00:00Z")
    _import(fx)
    real, calls = events.append, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise OSError("disk went away")
        return real(*args, **kwargs)

    monkeypatch.setattr(events, "append", flaky)
    with pytest.raises(OSError):
        phone_queue.map_name(fx.data_root, "pa", "mag glycinate", ITEM, "desktop")
    monkeypatch.setattr(events, "append", real)
    assert [(len(events.read(fx.data_root, (k,)))) for k in (regimen.STARTED, regimen.CHANGED)] == [1, 0]
    assert [w["count"] for w in phone_queue.queue(fx.data_root, "pa")] == [1]  # the dose change is still waiting
    assert phone_queue.map_name(fx.data_root, "pa", "mag glycinate", ITEM, "desktop") == "phone_mapped"
    assert [(len(events.read(fx.data_root, (k,)))) for k in (regimen.STARTED, regimen.CHANGED)] == [1, 1]
    assert phone_queue.queue(fx.data_root, "pa") == []


def test_dismissing_hides_the_name_and_saves_no_alias(fx):
    _item(fx)
    _queue_start(fx)
    r = _post(_client(fx), {"action": "dismiss", "key": "mag glycinate", "reason": "typed by mistake"})
    assert r.status_code == 303 and r.headers["location"].endswith("msg=phone_dismissed")
    assert phone_queue.queue(fx.data_root, "pa") == []
    assert _aliases(fx) == {}
    [(_, ev)] = events.read(fx.data_root, (phone_queue.DISMISSED,))
    assert "name" not in ev and len(ev["entries"]) == 1 and ev["reason"] == "typed by mistake"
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
    main = _client(fx).get("/phone").text.split("<main", 1)[1]
    assert "Mag glycinate" in main
    for s in [*PLANTED, "r-planted-417", "2026-11-20"]:
        assert s not in main, s


def test_a_typed_identifier_is_refused(fx):
    _item(fx)
    _queue_start(fx)
    r = _post(_client(fx), {"action": "dismiss", "key": "mag glycinate", "reason": f"from {OWNER}"})
    main = r.text.split("<main", 1)[1]
    assert r.status_code == 422 and "known" in main and OWNER not in main
    assert events.read(fx.data_root, (phone_queue.DISMISSED,)) == []
    # a name holding an identifier is never saved as an alias
    _queue_start(fx, rid="r-111", name=f"{OWNER} pills")
    with pytest.raises(UserError, match="identifier"):
        phone_queue.map_name(fx.data_root, "pa", "[redacted] pills", ITEM, "desktop")  # import has masked it
    assert _aliases(fx) == {}


def test_the_shape_of_an_identifier_is_refused(fx):
    _item(fx)
    _queue_start(fx)
    r = _post(_client(fx), {"action": "dismiss", "key": "mag glycinate", "reason": "call 212-555-0177"})
    assert r.status_code == 422 and "(phone)" in r.text and events.read(fx.data_root, (phone_queue.DISMISSED,)) == []
    _queue_start(fx, rid="r-111", name="pills from 77 Sample Street")
    with pytest.raises(UserError, match="identifier"):
        phone_queue.map_name(fx.data_root, "pa", "pills from [redacted]", ITEM, "desktop")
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
    for broken in ("{not json", '{"pa": []}', "[]", '{"pa": {"x": "it-1"}, "pb": "zinc"}'):
        path.write_text(broken, encoding="utf-8")
        with pytest.raises(UserError):
            phone.save_alias(fx.data_root, "pa", "Zinc", ITEM)
        assert path.read_text(encoding="utf-8") == broken


def test_no_cli_path_maps_an_alias():
    for name, (_milestone, text) in cli.ALLOWLIST.items():
        assert not re.search(r"alias|phone", name), name
        assert "alias" not in text.lower(), name


@pytest.mark.parametrize("form,msg", [
    ({"action": "map", "item_id": ITEM}, "phone_mapped"), ({"action": "add", "name": "Cipro", "item_kind": "rx"}, "phone_added"),
])
def test_a_waiting_start_put_on_the_log_says_when_it_raises_a_red_flag(fx, form, msg):
    from diagnoser import issues, safety_drafts, safety_rules

    draft = next(d for d in safety_drafts.DRAFTS if d.draft_id == "sr-fq-tendon")
    picked = safety_drafts.resolve(draft, {"window": "during", "action": "help"}, {}, False)
    iid = "is-00000000000000a1"
    for ev in (events.new(safety_rules.ACCEPTED, "2026-11-01T09:00:00Z", **picked),
               events.new(issues.REPORTED, "2026-11-01T09:01:00Z", issue_id=iid, issue="Zindle"),
               events.new(issues.CHECKIN, "2026-11-19T09:00:00Z", issue_id=iid, local_date="2026-11-19", signs=["tendon_new"])):
        events.append(fx.data_root, "pa", "desktop", ev)
    _item(fx, name="Ciprofloxacin")
    _queue_start(fx, name="cipro tabs")
    c = _client(fx)
    r = _post(c, {"key": "cipro tabs"} | form)
    assert r.headers["location"].endswith(f"msg={msg}_flag")
    assert "raises a red flag" in c.get(r.headers["location"]).text


# ---- adding a new item from the queue -----------------------------------------------------


NEW = {"action": "add", "key": "mag glycinate", "name": "Mag glycinate", "item_kind": "supplement", "ingredients": "magnesium, glycine"}


def test_adding_a_new_item_puts_it_and_its_entries_on_the_log(fx):
    _queue_start(fx)
    _drop(fx, "r-201", {"change": "dose", "item": "Other (type it)", "other": "mag glycinate", "dose_amount": "400",
                        "dose_unit": "mg", "date": "2026-11-25"}, ts="2026-11-25T08:00:00Z")
    _import(fx)
    c = _client(fx)
    assert "Add it as a new medicine or supplement" in c.get("/phone").text  # with no item on the log yet
    r = _post(c, NEW)
    assert r.headers["location"] == "/phone?profile=pa&msg=phone_added"
    [(_, added)] = events.read(fx.data_root, (regimen.ADDED,))
    assert (added["name"], added["item_kind"], added["ingredients"]) == ("Mag glycinate", "supplement", ["magnesium", "glycine"])
    assert added["ts"] == "2026-11-20T14:29:59Z"  # a second before the first entry
    assert phone_queue.queue(fx.data_root, "pa") == [] and _aliases(fx) == {}  # its own name is enough
    conn = sqlite3.connect(":memory:")
    counts = build(conn, fx.data_root)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (2, 0)
    assert "Added to your medicines, with what the phone sent about it" in c.get(r.headers["location"]).text
    _drop(fx, "r-202", {"change": "stop", "item": "Mag glycinate"}, ts="2026-11-28T08:00:00Z")
    assert _import(fx).queued == 0


def test_an_item_added_under_another_name_saves_the_alias(fx):
    _queue_start(fx)
    assert _post(_client(fx), NEW | {"name": "Magnesium glycinate"}).status_code == 303
    [(_, added)] = events.read(fx.data_root, (regimen.ADDED,))
    assert _aliases(fx) == {"pa": {"mag glycinate": added["item_id"]}}
    [(_, started)] = events.read(fx.data_root, (regimen.STARTED,))
    assert started["item_id"] == added["item_id"] and phone_queue.queue(fx.data_root, "pa") == []


def test_an_item_added_for_one_name_of_a_list_predates_the_list(fx):
    _drop(fx, "r-210", {"confirmed_items": ["Fish oil", "Zinc"]}, section="confirm_list")
    _import(fx)
    c = _client(fx)
    for name in ("Fish oil", "Zinc"):  # the list itself is written with the second
        assert events.read(fx.data_root, (regimen.CONFIRMED,)) == []
        assert _post(c, {"action": "add", "key": name, "name": name, "item_kind": "supplement"}).status_code == 303
    assert len(events.read(fx.data_root, (regimen.CONFIRMED,))) == 1
    assert build(sqlite3.connect(":memory:"), fx.data_root)["regimen_events_skipped"] == 0


def test_adding_a_name_already_on_the_log_is_refused(fx):
    _item(fx)
    _queue_start(fx)
    before = _all_events(fx)
    r = _post(_client(fx), NEW | {"name": "vitamin d3"})
    assert r.status_code == 422 and "already on this person&#39;s list" in r.text
    assert _all_events(fx) == before and _aliases(fx) == {}


@pytest.mark.parametrize("form, why", [({"name": ""}, "a name"), ({"item_kind": ""}, "what kind"), ({"name": f"{OWNER} pills"}, "identifier")])
def test_an_add_form_that_isnt_right_writes_nothing(fx, form, why):
    _queue_start(fx)
    before = _all_events(fx)
    r = _post(_client(fx), NEW | form)
    main = r.text.split("<main", 1)[1]
    assert r.status_code == 422 and why in main and OWNER not in main
    assert _all_events(fx) == before


def test_an_entry_that_never_fits_a_new_item_is_refused(fx):
    _drop(fx, "r-211", {"change": "stop", "item": "Other (type it)", "other": "Mag glycinate"})  # never started
    _import(fx)
    before = _all_events(fx)
    r = _post(_client(fx), NEW)
    assert r.status_code == 422 and "no open period" in r.text and _all_events(fx) == before


@pytest.mark.parametrize("name", ["Mag glycinate", "Magnesium glycinate"])
def test_an_add_sent_again_adds_one_item(fx, monkeypatch, name):
    _queue_start(fx)
    real, calls = events.append, []

    def flaky(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:  # the item is written, the entry's start isn't
            raise OSError("disk went away")
        return real(*args, **kwargs)

    monkeypatch.setattr(events, "append", flaky)
    assert _post(_client(fx), NEW | {"name": name}).status_code == 422
    monkeypatch.setattr(events, "append", real)
    assert len(events.read(fx.data_root, (regimen.ADDED,))) == 1 and events.read(fx.data_root, (regimen.STARTED,)) == []
    for _ in range(2):  # a retry, then a double submit
        assert _post(_client(fx), NEW | {"name": name}).headers["location"].endswith("msg=phone_added")
    assert [len(events.read(fx.data_root, (k,))) for k in (regimen.ADDED, regimen.STARTED)] == [1, 1]
    assert phone_queue.queue(fx.data_root, "pa") == []


# ---- the saved aliases --------------------------------------------------------------------


FISH = "it-99aa88bb"


def _alias(fx, name="mag glycinate", item=ITEM, profile="pa"):
    phone.save_alias(fx.data_root, profile, name, item)


def test_a_pick_against_an_entrys_own_name_settles_what_waits_and_no_later_answer(fx):
    _item(fx)
    _queue_start(fx)  # queued while nothing on the log had the name
    _item(fx, item=FISH, name="Mag glycinate")
    _drop(fx, "r-301", {"change": "start", "item": "Mag glycinate", "date": "2026-11-18"}, ts="2026-11-21T08:00:00Z")
    _import(fx)
    assert [ev["item_id"] for _p, ev in events.read(fx.data_root, (regimen.STARTED,))] == [FISH]
    c = _client(fx)
    r = _post(c, {"action": "map", "key": "mag glycinate", "item_id": ITEM})
    assert r.headers["location"].endswith("msg=phone_mapped_once") and _aliases(fx) == {}
    assert "goes to that one" in c.get(r.headers["location"]).text
    _alias(fx)  # and one saved by an earlier version isn't used
    _drop(fx, "r-302", {"change": "dose", "item": "Mag glycinate", "dose_amount": "400", "date": "2026-11-25"}, ts="2026-11-25T08:00:00Z")
    _import(fx)
    assert [ev["item_id"] for _p, ev in events.read(fx.data_root, (regimen.STARTED,))] == [ITEM, FISH]  # the queued one
    [(_, changed)] = events.read(fx.data_root, (regimen.CHANGED,))
    assert changed["item_id"] == FISH  # the later one, by its own name
    assert "not used: a medicine on your list has this name itself" in c.get("/phone").text
    r = _post(c, {"action": "alias_change", "key": "mag glycinate", "item_id": "it-0a1b2c3e"})
    assert r.status_code == 422


def test_an_alias_to_an_item_off_the_log_is_passed_over(fx):
    _item(fx)
    _item(fx, profile="pb", item=FISH, name="Iron")
    _alias(fx, "vitamin d3", "it-00000000")
    _alias(fx, "ferrous", FISH)  # pb's item, under pa
    items = phone._Items(fx.data_root)
    assert items.resolve("pa", "Vitamin D3") == ITEM and items.resolve("pa", "ferrous") is None
    assert "on this person's list, so it isn't used" in _client(fx).get("/phone").text


def test_the_aliases_are_listed_changed_and_removed(fx):
    _item(fx)
    _item(fx, item=FISH, name="Fish oil")
    _item(fx, profile="pb", item="it-77cc66dd", name="Iron")
    _alias(fx)
    _alias(fx, "ferrous", "it-77cc66dd", "pb")
    c = _client(fx)
    text = c.get("/phone").text
    assert "<strong>mag glycinate</strong> means Vitamin D3" in text and "ferrous" not in text and "<script" not in text.lower()
    change = {"action": "alias_change", "key": "mag glycinate", "item_id": FISH}
    assert _post(c, change).headers["location"].endswith("msg=phone_alias_changed")
    assert _aliases(fx) == {"pa": {"mag glycinate": FISH}, "pb": {"ferrous": "it-77cc66dd"}}
    assert _post(c, change).headers["location"].endswith("msg=unchanged")
    remove = {"action": "alias_remove", "key": "mag glycinate"}
    assert _post(c, remove).headers["location"].endswith("msg=phone_alias_removed")
    assert _post(c, remove).headers["location"].endswith("msg=unchanged")
    assert _aliases(fx) == {"pa": {}, "pb": {"ferrous": "it-77cc66dd"}}
    assert "No name is saved for this person" in c.get("/phone").text
    log = [(ev["alias"], ev["was"], ev.get("item_id")) for _p, ev in events.read(fx.data_root, (phone_queue.ALIAS_CHANGED,))]
    assert log == [("mag glycinate", ITEM, FISH), ("mag glycinate", FISH, None)]


def test_an_alias_is_only_pointed_at_this_profiles_items_and_from_the_page(fx):
    _item(fx)
    _item(fx, profile="pb", item="it-77cc66dd", name="Iron")
    _alias(fx)
    c = _client(fx)
    for item in ("it-77cc66dd", "it-00000000", ""):
        r = _post(c, {"action": "alias_change", "key": "mag glycinate", "item_id": item})
        assert r.status_code == 422 and "this profile" in r.text
    for form in ({"action": "alias_remove", "key": "mag glycinate"}, NEW):
        assert _post(c, form, headers={}).status_code == 403
    assert _aliases(fx) == {"pa": {"mag glycinate": ITEM}} and events.read(fx.data_root, (phone_queue.ALIAS_CHANGED,)) == []


def test_an_alias_whose_name_is_waiting_is_changed_in_the_queue(fx):
    _item(fx)
    _queue_start(fx)
    _alias(fx, item="it-00000000")  # names nothing on the log, so the entry waits
    r = _post(_client(fx), {"action": "alias_change", "key": "mag glycinate", "item_id": ITEM})
    assert r.status_code == 422 and "waiting on that name" in r.text
    assert _aliases(fx) == {"pa": {"mag glycinate": "it-00000000"}} and events.read(fx.data_root, (phone_queue.ALIAS_CHANGED,)) == []


@pytest.mark.parametrize("action", ["alias_change", "alias_remove"])
def test_an_alias_change_that_failed_part_way_is_finished_by_a_retry(fx, monkeypatch, action):
    _item(fx)
    _item(fx, item=FISH, name="Fish oil")
    _alias(fx)
    real = phone._write_aliases

    def failing(*args):
        raise OSError("disk went away")

    monkeypatch.setattr(phone, "_write_aliases", failing)
    form = {"action": action, "key": "mag glycinate", "item_id": FISH}
    assert _post(_client(fx), form).status_code == 422
    monkeypatch.setattr(phone, "_write_aliases", real)
    assert _post(_client(fx), form).status_code == 303
    assert _aliases(fx) == {"pa": {"mag glycinate": FISH} if action == "alias_change" else {}}
    assert events.read(fx.data_root, (phone_queue.ALIAS_CHANGED,))


def test_a_new_item_may_not_take_a_name_that_is_another_items_alias(fx):
    _item(fx)
    _alias(fx, "magnesium")
    _queue_start(fx)
    c = _client(fx)
    before = _all_events(fx)
    r = _post(c, NEW | {"name": "Magnesium"})
    assert r.status_code == 422 and "already uses that name" in r.text
    r = c.post("/medications/pa", data={"action": "add", "name": "Magnesium", "item_kind": "vitamin"}, headers=POST)
    assert r.status_code == 422 and "already uses that name" in r.text
    assert _all_events(fx) == before and _aliases(fx) == {"pa": {"magnesium": ITEM}}


@pytest.mark.parametrize("other, why", [(f"{OWNER} pills", "identifier"), (None, "no name typed")])
def test_a_phone_name_that_cant_be_an_alias_adds_no_item(fx, other, why):
    _drop(fx, "r-212", {"change": "start", "item": "Other (type it)"} | ({"other": other} if other else {}))
    _import(fx)
    before = _all_events(fx)
    [w] = phone_queue.queue(fx.data_root, "pa")
    with pytest.raises(UserError, match=why):
        phone_queue.add_item(fx.data_root, "pa", w["key"], {"name": "Magnesium", "item_kind": "vitamin"}, "desktop")
    assert _all_events(fx) == before and _aliases(fx) == {}


def test_a_broken_alias_file_refuses_before_anything_is_written(fx):
    _queue_start(fx)
    (fx.data_root / "mappings" / "aliases.json").write_text("{not json", encoding="utf-8")
    before = _all_events(fx)
    r = _post(_client(fx), NEW | {"name": "Magnesium glycinate"})
    assert r.status_code == 422 and "valid JSON" in r.text and _all_events(fx) == before


def test_an_add_sent_again_under_another_name_adds_no_second_item(fx, monkeypatch):
    _queue_start(fx)
    real = phone.save_alias

    def failing(*args):
        raise OSError("disk went away")

    monkeypatch.setattr(phone, "save_alias", failing)
    assert _post(_client(fx), NEW | {"name": "Magnesium glycinate"}).status_code == 422
    monkeypatch.setattr(phone, "save_alias", real)
    r = _post(_client(fx), NEW)  # the page shows the phone's name again
    assert r.status_code == 422 and "already added Magnesium glycinate" in r.text
    assert len(events.read(fx.data_root, (regimen.ADDED,))) == 1


def test_a_name_typed_under_other_resolves_at_the_next_import(fx):
    _item(fx)
    _alias(fx)
    _drop(fx, "r-303", {"change": "start", "item": "Other (type it)", "other": "Mag Glycinate", "date": "2026-11-18"})
    _drop(fx, "r-304", {"change": "stop", "item": "Other (type it)", "other": "vitamin d3"}, ts="2026-11-25T08:00:00Z")
    assert _import(fx).queued == 0
    assert [ev["item_id"] for _p, ev in events.read(fx.data_root, (regimen.STARTED, regimen.STOPPED))] == [ITEM, ITEM]


def test_a_typed_entry_that_doesnt_fit_the_log_is_queued_not_lost(fx):
    _item(fx)
    _drop(fx, "r-305", {"change": "stop", "item": "Other (type it)", "other": "Vitamin D3"})  # never started
    _drop(fx, "r-306", {"change": "start", "item": "Other (type it)", "other": "Vitamin D3", "date": "2026-11-21"}, ts="2026-11-21T08:00:00Z")
    _drop(fx, "r-307", {"change": "start", "item": "Other (type it)", "other": "Vitamin D3", "date": "2026-11-22"}, ts="2026-11-22T08:00:00Z")
    assert _import(fx).queued == 2  # the stop, and the second start in the same import
    assert [(w["name"], w["count"]) for w in phone_queue.queue(fx.data_root, "pa")] == [("Vitamin D3", 2)]
    counts = build(sqlite3.connect(":memory:"), fx.data_root)
    assert (counts["regimen_periods"], counts["regimen_events_skipped"]) == (1, 0)


def test_an_item_added_for_a_name_with_an_old_alias_gets_the_name(fx):
    _item(fx)
    _queue_start(fx)
    _alias(fx)
    assert _post(_client(fx), NEW).status_code == 303
    [(_, added)] = [e for e in events.read(fx.data_root, (regimen.ADDED,)) if e[1]["item_id"] != ITEM]
    assert phone._Items(fx.data_root).resolve("pa", "mag glycinate") == added["item_id"]


LATER = "2026-11-28T09:00:00Z"


def _started(fx):
    log = regimen.replay(events.read(fx.data_root, regimen.EVENT_KINDS, "pa"))
    assert log.skipped == 0
    return [(p["item_id"], p["start_date"], p["stop_date"]) for p in log.periods]


def test_an_item_added_after_the_phone_entry_can_be_mapped(fx):
    _queue_start(fx)
    _drop(fx, "r-401", {"change": "stop", "item": "Other (type it)", "other": "Mag glycinate", "date": "2026-11-22"}, ts="2026-11-22T08:00:00Z")
    assert _import(fx).queued == 1
    _item(fx, item=FISH, name="Magnesium", ts=LATER)
    assert _post(_client(fx), {"action": "map", "key": "mag glycinate", "item_id": FISH}).status_code == 303
    assert _started(fx) == [(FISH, "2026-11-18", "2026-11-22")]  # the real days, whatever the order on the log
    assert phone_queue.queue(fx.data_root, "pa") == []


def test_an_item_added_before_the_import_takes_the_earlier_phone_entry(fx):
    _item(fx, item=FISH, name="Mag glycinate", ts=LATER)
    _drop(fx, "r-402", {"change": "start", "item": "Other (type it)", "other": "Mag glycinate"})  # sent before the item was added
    assert _import(fx).queued == 0
    assert _started(fx) == [(FISH, TS[:10], None)]


def test_an_alias_file_saved_with_a_bom_is_read_and_kept(fx):
    _item(fx)
    (fx.data_root / "mappings" / "aliases.json").write_text(json.dumps({"pa": {"sunny": ITEM}}), encoding="utf-8-sig")
    assert phone._Items(fx.data_root).resolve("pa", "Sunny") == ITEM
    assert phone.save_alias(fx.data_root, "pa", "d3", ITEM) and _aliases(fx) == {"pa": {"d3": ITEM, "sunny": ITEM}}
