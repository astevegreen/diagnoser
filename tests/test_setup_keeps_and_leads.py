"""Setup keeps what was typed when it refuses a form, names the records folders, and leads on from a saved key. Synthetic data only."""

import re
import types
from html import escape, unescape
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import backup, inventory, keystore, setup_actions, setup_checklist, setup_page, setup_waiting
from diagnoser.errors import UserError
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState
from diagnoser.serve.refill import HERE

PORT = 8811
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
JSON = POST | {"Accept": "application/json"}
FAKE_KEY = "AIzaSYNTHETIC_not_a_real_key_0123456789"
TYPED = r"Q:\Not there & <never>"


@pytest.fixture
def vault(monkeypatch):
    kept = {}
    ring = types.SimpleNamespace(
        get_password=lambda s, a: kept.get((s, a)),
        set_password=lambda s, a, v: kept.__setitem__((s, a), v),
        get_keyring=lambda: object(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: ring)
    return kept


@pytest.fixture
def state(fx, vault):
    return ServeState(ctx=fx.ctx, port=PORT, mode="real")  # demo mode refuses a backup folder before it looks at it


@pytest.fixture
def c(state):
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return client


def _beside(page):
    """The addresses of the buttons beside the reason."""
    at = page.find('<div class="error-fixes">')
    return re.findall(r'href="([^"]*)"', page[at : page.index("</div>", at)]) if at >= 0 else []


def _folder_box(page):
    return unescape(re.search(r'<input[^>]*id="backup-dest"[^>]*>', page).group(0))


@pytest.mark.parametrize("address", ["/setup/backup/folder", "/setup/run/backup", "/setup/tasks/backup"])
def test_a_refused_backup_folder_stays_in_its_box(c, address):
    r = c.post(address, data={"backup_dest": TYPED}, headers=POST)
    assert r.status_code == 422
    assert f'value="{TYPED}"' in _folder_box(r.text) and f'id="{HERE}"' in r.text and "<never>" not in r.text
    assert not [h for h in _beside(r.text) if h in ("/setup", "/setup#backup")]


def test_a_backup_that_waits_for_another_task_keeps_the_folder(state, c):
    with state.run_lock:
        r = c.post("/setup/run/backup", data={"backup_dest": TYPED}, headers=POST)
        said = c.post("/setup/tasks/backup", data={"backup_dest": TYPED}, headers=JSON).json()
    assert r.status_code == 409 and f'value="{TYPED}"' in _folder_box(r.text)
    assert _beside(r.text) == [] and "already running" in said["error"] and "fixes" not in said


def test_a_folder_refused_to_the_script_leads_to_the_box_on_the_same_page(c, monkeypatch):
    monkeypatch.setattr(backup, "require_key", lambda cfg: None)
    r = c.post("/setup/tasks/backup", data={"backup_dest": TYPED}, headers=JSON)
    assert r.status_code == 422 and [f["href"] for f in r.json()["fixes"]] == ["#backup"]


def test_an_empty_backup_box_is_refused_without_saying_that_something_was_typed(c):
    r = c.post("/setup/backup/folder", data={"backup_dest": " "}, headers=POST)
    assert r.status_code == 422 and f'id="{HERE}"' not in r.text and "/setup#backup" in _beside(r.text)


def test_a_refused_skip_list_keeps_its_ticks_and_its_text(fx, c):
    folder = fx.cfg.raw_roots["pa1"]
    for name in ("Ticked", "Unticked"):
        (folder / name).mkdir()
    cfg = fx.ctx.load()
    cfg.exclude = [folder / "Unticked"]
    fx.ctx.save(cfg)
    r = c.post("/setup/excludes", data={"exclude_folder": ["pa1:Ticked"], "custom_excludes": "*.tmp\nnot/a/full/path"}, headers=POST)
    assert r.status_code == 422
    form = r.text[r.text.index('action="/setup/excludes"'):].split("</form>")[0]
    ticked = [t for t in re.findall(r"<input[^>]*>", form) if re.search(r"\schecked[\s>=]", t)]
    assert len(ticked) == 1 and 'value="pa1:Ticked"' in ticked[0]
    assert "*.tmp\nnot/a/full/path</textarea>" in form and f'id="{HERE}"' in form
    assert _beside(r.text) == [f"#{HERE}"]
    assert fx.ctx.load().exclude == [folder / "Unticked"]  # nothing was saved


def test_a_records_folder_goes_by_its_name_and_place(fx, c):
    pa1 = fx.cfg.raw_roots["pa1"]
    (pa1 / "Letters").mkdir()
    page = c.get("/setup").text
    for token, path in fx.cfg.raw_roots.items():
        label = unescape(re.search(rf'<label for="add-root-{token}">([^<]*)</label>', page).group(1))
        assert label == setup_waiting.folder_label(fx.ctx, path) and label.startswith(path.name)
    skip = page[page.index('id="excludes"'):].split("</section>")[0]
    assert f"<legend>{escape(setup_waiting.folder_label(fx.ctx, pa1))}</legend>" in skip


def test_folder_label_names_the_folder_and_where_it_is(fx):
    home, disk = fx.ctx.home, Path(fx.ctx.home.anchor)
    said = {
        home / "Documents" / "Papers": "Papers, in Documents",
        home / "Papers": "Papers, in your own user folder",
        home / "My Drive" / ".shortcut-targets-by-id" / "0abc" / "Papers": "Papers (shared with you in Google Drive)",
        disk: str(disk),
        disk / "Scans": f"Scans, in {disk}",
    }
    assert {p: setup_waiting.folder_label(fx.ctx, p) for p in said} == said


def test_two_folders_that_read_the_same_are_numbered(fx):
    cfg = fx.ctx.load()
    shared = fx.ctx.home / "My Drive" / ".shortcut-targets-by-id"
    cfg.raw_roots = {"r1": shared / "0abc" / "Papers", "r2": shared / "0def" / "Papers", "r3": fx.ctx.home / "Papers"}
    said = "Papers (shared with you in Google Drive), folder "
    assert setup_waiting.folder_labels(fx.ctx, cfg) == {"r1": said + "1", "r2": said + "2", "r3": "Papers, in your own user folder"}


def test_the_last_scan_names_the_records_folders(fx, c, monkeypatch):
    row = {"folder": "Letters", "total": 1, "pdf_image": 1, "other_image": 0, "text": 0, "tables": 0, "web_assets": 0}
    monkeypatch.setattr(inventory, "folder_summary", lambda *a: [row | {"root": "pa1"}, row | {"root": "r9"}])
    page = c.get("/setup").text
    table = page[page.index("Folders seen in last scan"):].split("</table>")[0]
    assert f"<td>{escape(setup_waiting.folder_label(fx.ctx, fx.cfg.raw_roots['pa1']))}</td>" in table
    assert "have</td>" in table and "r9" not in table and "<code>" not in table


def test_a_backup_inside_a_records_folder_is_refused_without_its_code(fx):
    with pytest.raises(UserError, match="inside one of your records folders"):
        setup_actions.backup_folder(fx.ctx, fx.cfg, str(fx.cfg.raw_roots["pa1"]))


def test_a_link_in_the_reason_stays_on_the_page_that_holds_the_form(c):
    r = c.post("/setup/run/backup", data={"backup_dest": TYPED}, headers=POST)  # no backup key yet: the reason says where to make one
    reason = re.search(r'<p class="banner fail".*?</p>', r.text, re.S).group(0)
    assert 'href="#backup"' in reason and 'href="/setup' not in reason


def test_a_saved_key_leads_on_to_the_papers_once_somebody_is_added(fx, c, monkeypatch):
    saved = c.post("/setup/gemini-key", data={"gemini_key": FAKE_KEY}, headers=POST).headers["location"]
    page = c.get(saved).text
    box = page[page.index('id="papers-after-key"'):].split("</div>")[0]
    assert 'action="/home/scan-papers"' in box and ">Add new papers</button>" in box
    assert page.index("AI reader key saved") < page.index('id="papers-after-key"') < page.index('id="checklist"')
    assert 'id="papers-after-key"' not in c.get("/setup").text

    for module in (setup_page, setup_checklist):  # nobody is added yet, for the page and for its checklist
        monkeypatch.setattr(module, "_load_profiles_raw", lambda root: ({}, None))
    alone = c.get(saved).text
    assert "AI reader key saved" in alone and 'id="papers-after-key"' not in alone


def test_the_address_of_a_saved_key_offers_nothing_without_a_key(c):
    assert 'id="papers-after-key"' not in c.get("/setup?msg=gemini_key_saved").text
