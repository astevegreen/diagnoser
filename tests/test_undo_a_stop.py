"""A stop pressed by mistake can be taken back from the page that says it is saved. Synthetic entries only."""

import re

from fastapi.testclient import TestClient

from diagnoser import events, issues, medications, regimen
from diagnoser.serve.app import ServeState, create_app

PORT = 8798
ORIGIN = f"http://127.0.0.1:{PORT}"
ITEM = "it-00000000000000d1"


def _client(fx):
    return TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)


def _post(c, **data):
    return c.post("/medications/pa", data=data, headers={"Origin": ORIGIN})


def _taking(fx):
    for n, ev in enumerate((
            events.new(regimen.ADDED, item_id=ITEM, name="Examplestatin", item_kind="rx", ingredients=["Examplestatin"]),
            events.new(regimen.STARTED, item_id=ITEM, date="2026-01-05", precision="day", dose_amount=20, dose_unit="mg"),
            events.new(regimen.PLANNED, item_id=ITEM, ranges=[{"from": "2026-01-05", "to": "2099-01-05"}]))):
        events.append(fx.data_root, "pa", "desktop", ev | {"ts": f"2026-01-05T09:0{n}:00Z"})


def test_the_saved_message_offers_undo_and_it_puts_everything_back(fx):
    _taking(fx)
    before = medications.load(fx.data_root, "pa")
    c = _client(fx)
    r = _post(c, action="stop", item_id=ITEM, date="2026-03-01", stop_reason="slip", side_effect="yes")
    html = c.get(r.headers["location"]).text
    assert "Didn't mean to stop Examplestatin?" in html and "Undo the stop" in html
    stop_id = re.search(r'name="stop_id" value="([^"]+)"', html)[1]
    r = _post(c, action="undo_stop", item_id=ITEM, stop_id=stop_id)
    assert "msg=med_stop_undone" in r.headers["location"]
    after = medications.load(fx.data_root, "pa")
    assert after.periods == before.periods and after.open == before.open and after.plans == before.plans and not after.skipped
    page = c.get(f"/medications?profile=pa&msg=med_stopped&undo={stop_id}").text
    assert "Undo the stop" not in page  # nothing left to undo
    assert _post(c, action="undo_stop", item_id=ITEM, stop_id=stop_id).status_code == 422  # pressed twice


def test_a_stop_that_was_followed_by_a_new_start_cannot_be_undone(fx):
    _taking(fx)
    c = _client(fx)
    _post(c, action="stop", item_id=ITEM, date="2026-03-01")
    stop_id = medications.last_stop(fx.data_root, "pa", ITEM)
    _post(c, action="start", item_id=ITEM, date="2026-04-01")
    assert stop_id and _post(c, action="undo_stop", item_id=ITEM, stop_id=stop_id).status_code == 422
    assert len(medications.load(fx.data_root, "pa").periods) == 2


def test_the_red_flags_read_the_check_ins_again_after_an_undo():
    assert regimen.STOP_UNDONE in issues.REREAD_TRIGGERS and regimen.STOP_UNDONE in issues.REPLAY_KINDS
