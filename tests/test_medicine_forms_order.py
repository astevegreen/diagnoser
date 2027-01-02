"""Opening a medicine on Medications shows the common actions first. Synthetic entries only."""

from fastapi.testclient import TestClient

from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

PORT = 8796
ORIGIN = f"http://127.0.0.1:{PORT}"


def test_stop_and_change_the_dose_come_first_in_a_medicines_forms(fx):
    c = TestClient(create_app(ServeState(ctx=fx.ctx, port=PORT, mode="fixtures")), base_url=ORIGIN, follow_redirects=False)
    c.post("/medications/pa", data={"action": "add", "name": "Examplestatin", "item_kind": "rx", "date": "2026-01-05", "dose_amount": "20", "dose_unit": "mg"},
           headers={"Origin": ORIGIN})
    html = c.get("/medications?profile=pa").text
    card = html[html.index('<details class="med-card">'):].split("</details>\n")[0]
    at = [card.index(f'name="action" value="{a}"') for a in ("stop", "change", "rename", "plan")]
    assert at == sorted(at)
