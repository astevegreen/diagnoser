"""Setup's pages for the backup key and for restoring a backup, on synthetic data in tmp_path."""

from __future__ import annotations

import hashlib
import html
import io
import json
import os
import re
import shutil
import tarfile
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from diagnoser import backup, page_restore
from diagnoser.config import Context
from diagnoser.datainit import init_root
from diagnoser.errors import UserError
from diagnoser.layout import is_junk
from diagnoser.serve import tasks
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import CSP, ServeState

PORT = 54377
ORIGIN = f"http://127.0.0.1:{PORT}"
POST = {"Origin": ORIGIN}
SECRET = re.compile(r"AGE-SECRET-KEY-1[0-9A-Z]{20,}")


def _client(ctx, mode="real"):
    state = ServeState(ctx=ctx, port=PORT, mode=mode)
    client = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    if mode == "real":
        assert client.get("/_auth", params={"t": state.new_token()}).status_code == 302
    return state, client


def _text(response) -> str:
    return html.unescape(response.text)


def _ticket(page: str) -> str:
    return re.search(r'name="ticket" value="([0-9a-f]{16})"', page).group(1)


def _wait(state, response) -> tasks.TaskState:
    assert response.status_code == 303, _text(response)[:3000]
    task = tasks.get_task(state, response.headers["location"].rsplit("/", 1)[-1])
    until = time.monotonic() + 60
    while task.status == "running":
        assert time.monotonic() < until
        time.sleep(0.02)
    return task


def _tree(base: Path) -> dict[str, bytes]:
    return {p.relative_to(base).as_posix(): p.read_bytes() for p in sorted(base.rglob("*")) if p.is_file()}


def _nowhere(secret: str, *folders: Path) -> None:
    """The secret is in no file under these folders."""
    for folder in folders:
        for path in folder.rglob("*"):
            if path.is_file():
                assert secret.encode() not in path.read_bytes(), path


# ---- the key ---------------------------------------------------------------------


@pytest.fixture
def unkeyed(fx):
    cfg = fx.ctx.load()
    cfg.backup_recipients = []
    fx.ctx.save(cfg)
    return (fx, *_client(fx.ctx))


def _make(client, **data):
    r = client.post("/setup/backup/key", data=data, headers=POST)
    assert r.status_code == 200
    (secret,) = SECRET.findall(r.text)
    return r, secret, _ticket(r.text)


def test_a_key_is_shown_once_and_saved_only_after_it_is_pasted_back(unkeyed):
    fx, _state, client = unkeyed
    assert "/setup/backup/key" in client.get("/setup").text
    assert "can't be opened by anyone" in _text(client.get("/setup/backup/key"))
    r, secret, ticket = _make(client)
    assert r.headers["cache-control"] == "no-store" and r.headers["content-security-policy"] == CSP
    assert "nobody can open your backups" in _text(r)
    assert fx.ctx.load().backup_recipients == []

    r = client.post("/setup/backup/key/save", data={"ticket": ticket, "again": f" {secret} ", "understood": "1"}, headers=POST)
    assert (r.status_code, r.headers["location"]) == (303, "/setup")
    (public,) = fx.ctx.load().backup_recipients
    assert str(backup.identity_from(secret).to_public()) == public
    assert backup.read_shared(fx.ctx.load())["recipients"] == [public]
    done = client.get("/setup")
    assert backup.fingerprint(public) in done.text and "Your backup key is ready" in done.text
    for url in ("/setup", "/", "/setup/backup/key"):
        assert not SECRET.search(client.get(url).text)
    _nowhere(secret, fx.base)


def test_a_wrong_paste_saves_nothing_forgets_the_key_and_never_shows_it_again(unkeyed):
    fx, _state, client = unkeyed
    _r, secret, ticket = _make(client)
    other = backup.make_key()[0]
    r = client.post("/setup/backup/key/save", data={"ticket": ticket, "again": other, "understood": "1"}, headers=POST)
    assert r.status_code == 422 and "not the key that was shown" in _text(r) and not SECRET.search(r.text)
    r = client.post("/setup/backup/key/save", data={"ticket": ticket, "again": secret, "understood": "1"}, headers=POST)
    assert r.status_code == 422 and "no longer waiting" in _text(r)
    assert fx.ctx.load().backup_recipients == []


def test_the_box_is_needed_and_the_key_stays_hidden_while_asking_again(unkeyed):
    fx, _state, client = unkeyed
    _r, secret, ticket = _make(client)
    r = client.post("/setup/backup/key/save", data={"ticket": ticket, "again": secret}, headers=POST)
    assert r.status_code == 422 and "Tick the box" in _text(r) and not SECRET.search(r.text)
    assert fx.ctx.load().backup_recipients == []
    r = client.post("/setup/backup/key/save", data={"ticket": _ticket(r.text), "again": secret, "understood": "1"}, headers=POST)
    assert r.status_code == 303 and len(fx.ctx.load().backup_recipients) == 1


def test_a_key_left_waiting_is_forgotten(unkeyed):
    fx, state, client = unkeyed
    _r, secret, ticket = _make(client)
    now = state.clock()
    state.clock = lambda: now + 31 * 60
    r = client.post("/setup/backup/key/save", data={"ticket": ticket, "again": secret, "understood": "1"}, headers=POST)
    assert r.status_code in (403, 422) and fx.ctx.load().backup_recipients == []


def test_a_second_key_is_added_only_on_purpose(unkeyed):
    fx, _state, client = unkeyed
    _r, secret, ticket = _make(client)
    client.post("/setup/backup/key/save", data={"ticket": ticket, "again": secret, "understood": "1"}, headers=POST)
    r = client.post("/setup/backup/key", headers=POST)
    assert r.status_code == 422 and "already a backup key" in _text(r) and not SECRET.search(r.text)
    r, second, ticket = _make(client, add="1")
    assert "still need the older key" in _text(r)
    client.post("/setup/backup/key/save", data={"ticket": ticket, "again": second, "understood": "1"}, headers=POST)
    assert len(fx.ctx.load().backup_recipients) == 2


def test_a_key_from_another_computer_is_offered_before_a_new_one(unkeyed):
    fx, _state, client = unkeyed
    cfg = fx.ctx.load()
    cfg.backup_recipients = [backup.make_key()[1]]
    backup.publish_shared(cfg)  # as the other computer does
    r = client.post("/setup/backup/key", headers=POST)
    assert r.status_code == 422 and "confirm it on Setup" in r.text and not SECRET.search(r.text)


@pytest.mark.parametrize("path", ["/setup/backup/key", "/setup/backup/key/save", "/setup/restore", "/setup/restore/look",
                                  "/setup/restore/run", "/setup/restore/forget"])
def test_the_actions_need_the_session_and_this_pages_origin(unkeyed, path):
    _fx, state, client = unkeyed
    assert client.post(path, headers={"Origin": "http://evil.example"}).status_code == 403
    assert client.post(path).status_code == 403
    stranger = TestClient(create_app(state), base_url=ORIGIN, follow_redirects=False)
    assert stranger.post(path, headers=POST).status_code in (401, 403)
    assert client.get(path).status_code in (200, 303)


def test_the_demo_makes_no_key_and_restores_nothing(fx):
    _state, client = _client(fx.ctx, mode="fixtures")
    for path in ("/setup/backup/key", "/setup/restore", "/setup/restore/look"):
        r = client.post(path, data={"where": "C:\\", "add": "1"}, headers=POST)
        assert r.status_code == 422 and "Demo mode" in r.text and not SECRET.search(r.text)


# ---- restoring --------------------------------------------------------------------


class Made:
    """A backup of the fixtures, its key, and a computer to restore it on."""

    def __init__(self, fx, tmp_path):
        self.fx = fx
        self.secret, self.public = backup.make_key()
        cfg = fx.ctx.load()
        cfg.backup_recipients = [self.public]
        fx.ctx.save(cfg)
        self.usb = tmp_path / "usb"
        self.usb.mkdir()
        backup.run_backup(fx.ctx, cfg, self.usb)
        (self.archive,) = self.usb.glob("*.tar.age")
        self.base = tmp_path / "pc"
        self.home = self.base / "home"
        self.ctx = Context(repo=self.base / "repo", app_data=self.base / "appdata", home=self.home)
        self.root = self.home / "Diagnoser data"
        self.mine = self.home / "Medical papers"
        self.mine.mkdir(parents=True)
        init_root(self.ctx, self.root, machine_id="desktop", records=self.mine)  # as the setup file does
        cfg = self.ctx.load()
        cfg.raw_roots = {"pa1": self.mine}  # the name the backup's computer used for its papers folder too
        self.ctx.save(cfg)
        self.state, self.client = _client(self.ctx)

    def look(self, archive=None, secret=None):
        archive = archive or self.archive
        return self.client.post("/setup/restore/look", headers=POST, data={
            "folder": str(archive.parent), "archive": archive.name, "secret_key": secret or self.secret})

    def review(self) -> str:
        task = _wait(self.state, self.look())
        assert task.status == "completed", task.error
        r = self.client.get("/setup/restore/review")
        assert r.status_code == 200
        return _text(r)

    def run(self, page: str, **data):
        return self.client.post("/setup/restore/run", headers=POST, data={"ticket": _ticket(page), **data})

    def used(self) -> dict[str, bytes]:
        """Give the computer records of its own, and return them."""
        f = self.root / "events" / "pa" / "2026-12" / "desktop-2026-12-20.jsonl"
        f.parent.mkdir(parents=True)
        f.write_text("{}\n", encoding="utf-8")
        return _tree(self.root)

    def beside(self) -> list[str]:
        return sorted(p.name for p in self.home.iterdir())


@pytest.fixture
def made(fx, tmp_path, no_battery, monkeypatch):
    monkeypatch.setattr(page_restore, "_WAITS", (0.0, 0.0))
    return Made(fx, tmp_path)


def _data(fx) -> dict[str, bytes]:
    return {k: v for k, v in _tree(fx.data_root).items()
            if k.split("/")[0] in backup.BACKED_UP and k != "private/backup_state.json" and not is_junk(k.split("/")[-1])}


def test_a_new_computer_gets_everything_back(made):
    m = made
    assert "Restore it" in m.client.get("/setup").text
    r = m.client.post("/setup/restore", data={"where": f'"{m.archive}"'}, headers=POST)  # as Copy as path gives it
    assert r.status_code == 200 and m.archive.name in r.text
    page = m.review()
    assert "no records yet" in page and 'name="existing"' not in page and 'value="bring" required checked' in page
    papers = m.home / "Restored papers"
    assert str(papers) in page
    assert not page_restore.records_in(m.root)

    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(papers)))
    assert task.status == "completed", task.error
    now = _tree(m.root)
    assert all(now[k] == v for k, v in _data(m.fx).items())
    cfg = m.ctx.load()
    assert cfg.data_root == m.root and cfg.backup_recipients == [m.public]
    assert cfg.raw_roots and all(p.parent == papers and p.is_dir() for p in cfg.raw_roots.values())
    assert m.ctx.cache_db.is_file(), task.summary
    assert m.beside() == ["Diagnoser data", "Medical papers", "Restored papers"]  # the untouched starter folder isn't kept
    assert not (m.ctx.local / page_restore.JOURNAL).exists() and not (m.ctx.local / page_restore.SCRATCH).exists()
    assert m.mine in cfg.extra_denied  # agents still can't read the folder it no longer uses
    assert not [p for p in cfg.extra_denied if not p.exists()]
    assert m.client.get("/setup/restore/review").status_code == 303  # the key is forgotten
    assert m.client.get("/setup").status_code == 200
    _nowhere(m.secret, m.base)


def test_records_already_here_are_shown_and_set_aside_only_when_asked(made):
    m = made
    before = m.used()
    page = m.review()
    assert "Newest typed entry" in page and "20 Dec 2026" in page and "Set aside the 1 file(s)" in page
    r = m.run(page, papers="leave")
    assert r.status_code == 422 and "tick the box" in _text(r) and _tree(m.root) == before

    task = _wait(m.state, m.run(page, papers="leave", existing="aside"))
    assert task.status == "completed", task.error
    (kept,) = [p for p in m.home.iterdir() if "set aside" in p.name]
    assert _tree(kept) == before and kept.name in task.summary
    assert kept in m.ctx.load().extra_denied
    assert "were left out" in task.summary
    assert not (m.root / "events" / "pa" / "2026-12" / "desktop-2026-12-20.jsonl").exists()


def test_an_entry_saved_after_todays_backup_is_warned_of(made, monkeypatch):
    m = made
    for rel, held in _data(m.fx).items():  # this computer holds just what the backup does
        (m.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (m.root / rel).write_bytes(held)
    (m.root / "private" / "backup_state.json").write_text("{}", encoding="utf-8")  # written after the backup, holds no records
    real = page_restore._holdings
    monkeypatch.setattr(page_restore, "_holdings", lambda rels, _day: real(rels, "2099-01-01"))  # both changed the same day
    page = m.review()
    assert "in the backup, or" not in page and "newer than the backup" not in page
    log = sorted((m.root / "events").rglob("*.jsonl"))[0]
    log.write_bytes(log.read_bytes() + b"{}\n")
    warning = "1 file of records here isn't in the backup, or differs from it."
    assert warning in m.review()
    calls = []
    monkeypatch.setattr(page_restore, "not_in_backup", lambda *a: calls.append(a) or 0)
    ticket = re.search(r'name="ticket" value="([^"]+)"', m.client.get("/setup/restore/review").text).group(1)
    calls.clear()
    refused = m.client.post("/setup/restore/run", data={"ticket": ticket}, headers={"origin": ORIGIN})
    assert refused.status_code == 422 and not calls  # the files are not all read again for a box left empty


def test_both_sides_count_the_same_files(made):
    m = made
    counts = backup._read_archive(m.archive, backup.identity_from(m.secret))
    here = [r for r in page_restore.records_in(m.fx.data_root) if r != "private/backup_state.json"]
    assert page_restore.in_backup(counts).files == len(here)
    assert page_restore.not_in_backup(m.fx.data_root, counts) == 0


def test_the_next_step_is_offered_only_when_there_is_one(made):
    m = made
    r = m.look(secret=backup.make_key()[0])
    assert _wait(m.state, r).status == "failed"

    def offered(r) -> list[str]:
        """The steps the task page shows; enhance.js shows the others when the task ends that way."""
        steps = re.findall(r'<span data-task-when="([a-z ]+)"( hidden)?><a href="([^"]+)"', m.client.get(r.headers["location"]).text)
        assert [(when, href) for when, _, href in steps] == [("completed", "/setup/restore/review"), ("failed cancelled", "/setup/restore")]
        return [href for _, hidden, href in steps if not hidden]

    assert offered(r) == ["/setup/restore"]
    r = m.look()
    task = _wait(m.state, r)
    assert task.status == "completed" and offered(r) == ["/setup/restore/review"]
    task.status = "running"
    assert offered(r) == []
    js = m.client.get("/static/enhance.js").text  # and the page shows the step itself when the task ends
    ended = js[js.index("function initTaskPage"):]
    assert ended.index("card.dataset.taskStatus = st.status;") < ended.index('querySelectorAll("[data-task-when]")') < ended.index("steps[i].hidden =")


def test_a_folder_of_papers_in_use_keeps_its_place(made):
    m = made
    (m.mine / "scan.pdf").write_bytes(b"mine")
    page = m.review()
    assert 'value="leave" required checked' in page
    inside = m.run(page, papers="bring", papers_folder=str(m.mine / "new"))
    if inside.status_code == 303:
        assert _wait(m.state, inside).status == "failed"
    assert not page_restore.records_in(m.root) and _tree(m.mine) == {"scan.pdf": b"mine"}
    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(m.home / "Back")))
    assert task.status == "completed", task.error
    assert m.ctx.load().raw_roots["pa1"] == m.mine and (m.mine / "scan.pdf").read_bytes() == b"mine"
    assert "pa1 from" not in task.summary and 'already used here, because that one holds papers: "Medical papers"' in task.summary
    assert "If a paper can't be opened, copy it there from" in task.summary and "Back" in task.summary.split("copy it there from")[1]


def test_papers_left_out_with_no_folder_here_say_what_to_do(made):
    m = made
    cfg = m.ctx.load()
    cfg.raw_roots = {}
    m.ctx.save(cfg)
    task = _wait(m.state, m.run(m.review(), papers="leave"))
    assert task.status == "completed", task.error
    counts = backup._read_archive(m.archive, backup.identity_from(m.secret))
    assert f"{counts['raw']} of them can't be opened on this computer" in task.summary
    assert "open Restore a backup again" in task.summary and "bring the papers back into a new folder" in task.summary
    assert not any(f"for {t}" in task.summary for t in counts["raw_tokens"]) and "section 9" not in task.summary


def _damage(m, how: str) -> tuple[Path, str]:
    bad = m.usb / "bad.tar.age"
    whole = m.archive.read_bytes()
    if how == "key":
        return m.archive, backup.make_key()[0]
    if how == "header":  # one letter of the part that says which key fits
        head = whole.index(b"\n", whole.index(b"-> X25519")) + 5
        bad.write_bytes(whole[:head] + (b"A" if whole[head : head + 1] != b"A" else b"B") + whole[head + 1 :])
    elif how == "cut":
        bad.write_bytes(whole[: len(whole) // 2])
    elif how == "flipped":
        bad.write_bytes(whole[:4000] + bytes([whole[4000] ^ 1]) + whole[4001:])
    elif how == "empty":
        bad.write_bytes(b"")
    return bad, m.secret


@pytest.mark.parametrize("how, says", [("key", "This key doesn't open that backup, or the start of the file is damaged"),
                                       ("header", "This key doesn't open that backup, or the start of the file is damaged"), ("cut", "damaged or incomplete"),
                                       ("flipped", "damaged or incomplete"), ("empty", "damaged or incomplete")])
def test_a_wrong_key_or_a_bad_file_is_said_plainly_and_changes_nothing(made, how, says):
    m = made
    before, beside = m.used(), m.beside()
    archive, secret = _damage(m, how)
    r = m.look(archive, secret)
    task = _wait(m.state, r)
    assert task.status == "failed" and says in task.error and "Nothing was changed" in task.error
    assert says in _text(m.client.get(r.headers["location"]))
    assert m.client.get("/setup/restore/review").status_code == 303
    assert _tree(m.root) == before and m.beside() == beside
    _nowhere(secret, m.base)


def test_text_that_is_no_key_is_refused_without_repeating_it(made):
    r = made.look(secret="AGE-SECRET-KEY-1NOTREALLYAKEY0123456789")
    assert r.status_code == 422 and "isn't a backup key" in _text(r) and "NOTREALLY" not in r.text


def _archive(tmp_path, members: dict[str, bytes], fmt=1) -> tuple[Path, str]:
    import pyrage

    secret, public = backup.make_key()
    out = io.BytesIO()
    manifest = {"format": fmt, "created": "2026-12-01", "machine": "desktop", "files": [
        {"name": n, "size": len(b), "sha256": hashlib.sha256(b).hexdigest()} for n, b in members.items()]}
    with tarfile.open(fileobj=out, mode="w") as tar:
        for name, body in {**members, "manifest.json": json.dumps(manifest).encode()}.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            tar.addfile(info, io.BytesIO(body))
    path = tmp_path / "usb" / "made.tar.age"
    path.write_bytes(pyrage.encrypt(out.getvalue(), [pyrage.x25519.Recipient.from_str(public)]))
    return path, secret


@pytest.mark.parametrize("members, fmt, says", [
    ({"data/private/profiles.toml": b"x"}, 2, "newer version"),
    ({"data/private/something_new.json": b"{}"}, 1, "newer version"),
    ({"other/file": b"x"}, 1, "isn't a Diagnoser backup"),
])
def test_a_backup_this_version_cannot_read_is_refused(made, tmp_path, members, fmt, says):
    archive, secret = _archive(tmp_path, members, fmt)
    task = _wait(made.state, made.look(archive, secret))
    assert task.status == "failed" and says in task.error


@pytest.mark.parametrize("fails_at", [1, 2, 3])
def test_a_restore_that_fails_at_any_rename_leaves_the_records_as_they_were(made, monkeypatch, fails_at):
    m = made
    before, beside, cfg = m.used(), m.beside(), m.ctx.load()
    page = m.review()
    real, calls = os.rename, []

    def rename(src, dest):
        calls.append(src)
        if fails_at <= len(calls) <= fails_at + 1:  # both tries of one move
            raise PermissionError(13, "in use")
        return real(src, dest)

    monkeypatch.setattr(page_restore.os, "rename", rename)
    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(m.home / "Back"), existing="aside"))
    assert task.status == "failed" and "Your records are as they were" in task.error and "open in another program" in task.error
    assert _tree(m.root) == before and m.beside() == beside
    assert m.ctx.load() == cfg and not (m.ctx.local / page_restore.JOURNAL).exists()
    assert m.client.get("/setup/restore/review").status_code == 200  # the backup is still open, to try again


def test_a_restore_that_fails_while_unpacking_changes_nothing(made, monkeypatch):
    m = made
    before, beside = m.used(), m.beside()
    page = m.review()

    def full(*_a, **_k):
        raise OSError(28, "disk full")

    monkeypatch.setattr(backup, "run_restore", full)
    task = _wait(m.state, m.run(page, papers="leave", existing="aside"))
    assert task.status == "failed" and "Your records are as they were" in task.error
    assert _tree(m.root) == before and m.beside() == beside


def test_no_room_and_a_changed_file_are_refused_before_anything_is_written(made, monkeypatch):
    m = made
    page = m.review()
    with monkeypatch.context() as mp:
        mp.setattr(page_restore.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1, 1, 0))
        assert "enough room" in _wait(m.state, m.run(page, papers="leave")).error
    m.archive.write_bytes(m.archive.read_bytes() + b"x")
    assert "changed since you looked" in _wait(m.state, m.run(page, papers="leave")).error
    assert not page_restore.records_in(m.root)


def test_cancelling_leaves_everything(made, monkeypatch):
    m = made
    before, beside = m.used(), m.beside()
    page = m.review()
    real = page_restore.restore

    def cancelled(*args, tick, **kw):
        for task in m.state.tasks.values():
            if task.status == "running":
                task.cancel_event.set()
        return real(*args, tick=tick, **kw)

    monkeypatch.setattr(page_restore, "restore", cancelled)
    task = _wait(m.state, m.run(page, papers="leave", existing="aside"))
    assert task.status == "cancelled" and _tree(m.root) == before and m.beside() == beside


def test_leaving_it_forgets_the_key(made):
    page = made.review()
    r = made.client.post("/setup/restore/forget", headers=POST)
    assert r.status_code == 303 and "Nothing was restored" in made.client.get("/setup").text
    r = made.run(page, papers="leave")
    assert r.status_code == 422 and "isn't open any more" in _text(r)


def test_the_bitlocker_rule_holds_here_too(made, bitlocker):
    cfg = made.ctx.load()
    cfg.portable = True
    made.ctx.save(cfg)
    r = made.look()
    assert r.status_code == 403 and "BitLocker" in r.text


def test_a_set_aside_folder_that_cannot_be_read_is_never_deleted(made, monkeypatch):
    m = made
    before = m.used()
    page = m.review()
    real, failed = os.scandir, []

    def scandir(path="."):
        if "set aside" in str(path) and Path(path).name == "events":
            failed.append(path)
            raise PermissionError(13, "not ready")
        return real(path)

    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", scandir)
        task = _wait(m.state, m.run(page, papers="leave", existing="aside"))
    (kept,) = [p for p in m.home.iterdir() if "set aside" in p.name]
    assert _tree(kept) == before and kept.name in (task.summary or task.error)


def test_records_that_cannot_be_read_are_not_taken_for_none(made, monkeypatch):
    m = made
    before = m.used()
    page = m.review()
    real = os.scandir

    def scandir(path="."):
        if Path(path) == m.root / "events":
            raise PermissionError(13, "not ready")
        return real(path)

    with monkeypatch.context() as mp:
        mp.setattr(os, "scandir", scandir)
        r = m.run(page, papers="leave")
        assert r.status_code == 422 and "couldn't be read just now" in _text(r)
        assert "couldn't be read just now" in _text(m.client.get("/setup/restore/review"))
    assert _tree(m.root) == before


@pytest.mark.parametrize("undone", ["at once", "at the next start"])
def test_a_save_made_during_the_swap_is_kept_denied_and_named(made, monkeypatch, undone):
    m = made
    before = m.used()
    page = m.review()
    real, calls = os.rename, []
    fail = {2, 3} if undone == "at once" else {2, 3, 5, 6}  # the new folder; then putting the old one back

    def rename(src, dest):
        calls.append(src)
        if len(calls) == 2:
            late = m.root / "events" / "pa" / "late.jsonl"
            late.parent.mkdir(parents=True)
            late.write_text("{}", encoding="utf-8")
        if len(calls) in fail:
            raise PermissionError(13, "in use")
        return real(src, dest)

    with monkeypatch.context() as mp:
        mp.setattr(page_restore.os, "rename", rename)
        task = _wait(m.state, m.run(page, papers="leave", existing="aside"))
    said = task.error
    if undone != "at once":
        assert "They are safe" in said
        said = _text(_client(m.ctx)[1].get("/"))
    (extra,) = [p for p in m.home.iterdir() if p.name.endswith(" extra")]
    assert extra.name in said and list(_tree(extra)) == ["events/pa/late.jsonl"]
    assert extra in m.ctx.load().extra_denied and _tree(m.root) == before


def test_a_backup_holding_a_stray_tmp_file_restores(made):
    m = made
    (m.fx.data_root / "private" / "~wrl0001.tmp").write_bytes(b"x")
    m.archive.unlink()
    backup.run_backup(m.fx.ctx, m.fx.ctx.load(), m.usb)
    (m.archive,) = m.usb.glob("*.tar.age")
    task = _wait(m.state, m.run(m.review(), papers="leave"))
    assert task.status == "completed", task.error
    assert (m.root / "private" / "~wrl0001.tmp").read_bytes() == b"x"


def test_leaving_everything_is_not_promised_while_a_task_runs(made):
    made.review()
    with made.state.run_lock:
        made.client.post("/setup/restore/forget", headers=POST)
    page = _text(made.client.get("/setup"))
    assert "still running" in page and "Nothing was restored" not in page


def test_leaving_after_a_restore_does_not_say_nothing_was_restored(made):
    assert _wait(made.state, made.run(made.review(), papers="leave")).status == "completed"
    made.client.post("/setup/restore/forget", headers=POST)
    page = _text(made.client.get("/setup"))
    assert "that restore stays" in page and "Nothing was restored" not in page


def test_a_protected_folder_among_the_papers_does_not_block_a_restore(made, monkeypatch):
    m = made
    (m.mine / "System Volume Information").mkdir()
    real = os.scandir

    def scandir(path="."):
        if Path(path).name == "System Volume Information":
            raise PermissionError(13, "protected")
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    page = m.review()
    assert 'value="leave" required checked' in page
    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(m.home / "Back")))
    assert task.status == "completed", task.error
    assert m.ctx.load().raw_roots["pa1"] == m.mine


def test_papers_inside_the_data_folder_are_refused_in_plain_words(made):
    task = _wait(made.state, made.run(made.review(), papers="bring", papers_folder=str(made.root / "papers")))
    assert "can't be inside Diagnoser's own folders" in task.error and "originals-to" not in task.error


class Died(BaseException):
    """The computer went off: no cleanup runs."""


def _die(*_a, **_k):
    raise Died


@pytest.mark.parametrize("dies_at", ["unpacking", 1, 2, 3, "settings"])
def test_a_restore_cut_short_is_undone_or_finished_at_the_next_start(made, monkeypatch, dies_at):
    m = made
    before = m.used()
    identity = backup.identity_from(m.secret)
    counts = page_restore.look(m.archive, identity)
    papers = m.home / "Back"
    calls = []
    real_rename, real_restore = os.rename, backup.run_restore

    def rename(src, dest):
        calls.append(src)
        if len(calls) == dies_at:
            raise Died
        return real_rename(src, dest)

    def unpack(*a, **k):
        real_restore(*a, **k)
        raise Died

    with monkeypatch.context() as mp:
        mp.setattr(page_restore, "_clean", _die)
        mp.setattr(page_restore, "_put_back", _die)
        mp.setattr(page_restore.os, "rename", rename)
        if dies_at == "unpacking":
            mp.setattr(backup, "run_restore", unpack)
        if dies_at == "settings":
            mp.setattr(page_restore, "_settle", _die)
        with pytest.raises((Died, UserError)):
            page_restore.restore(m.ctx, m.archive, identity, counts, raw_to=papers, set_aside=True)
    assert (m.ctx.local / page_restore.JOURNAL).is_file()

    _state, client = _client(m.ctx)
    home = _text(client.get("/"))
    assert not (m.ctx.local / page_restore.JOURNAL).exists()
    assert not [n for n in m.beside() if n.startswith("restoring-")]
    if dies_at in ("unpacking", 1, 2):
        assert "your records are as they were" in home and _tree(m.root) == before
    else:
        assert "is finished now" in home and m.ctx.load().raw_roots["pa1"] == papers / "pa1"
        now = _tree(m.root)
        assert all(now[k] == v for k, v in _data(m.fx).items())
        (kept,) = [p for p in m.home.iterdir() if "set aside" in p.name]
        assert _tree(kept) == before


def test_a_second_server_leaves_a_running_restore_alone(made):
    m = made
    journal = m.ctx.local / page_restore.JOURNAL
    journal.write_text("{}", encoding="utf-8")
    with open(m.ctx.local / page_restore.LOCK, "w"):
        assert page_restore.recover(m.ctx) is None and journal.exists()


def test_the_agents_deny_rules_follow_where_they_were_applied(made):
    from diagnoser.guard import rules

    m = made
    m.used()
    rules.apply_project(m.ctx, rules.generate(m.ctx, m.ctx.load()))
    page = m.review()
    papers = m.home / "Back"
    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(papers), existing="aside"))
    assert task.status == "completed", task.error
    deny = json.loads((m.ctx.repo / ".claude" / "settings.local.json").read_text(encoding="utf-8"))["permissions"]["deny"]
    (kept,) = [p for p in m.home.iterdir() if "set aside" in p.name]
    for folder in (m.root, kept, papers):
        assert [r for r in deny if r.startswith("Read(") and folder.name in r], folder
    assert not [r for r in deny if "restoring-" in r]


def test_a_papers_folder_on_a_disconnected_disk_stays_closed_to_agents(made):
    from diagnoser.guard import rules

    m = made
    rules.apply_project(m.ctx, rules.generate(m.ctx, m.ctx.load()))

    def denied():
        said = json.loads((m.ctx.repo / ".claude" / "settings.local.json").read_text(encoding="utf-8"))["permissions"]["deny"]
        return [r for r in said if m.mine.name in r]

    before = denied()
    assert before
    away = m.mine.rename(m.base / "unplugged")
    page = m.review()
    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(m.home / "Back")))
    assert task.status == "completed", task.error
    cfg = m.ctx.load()
    assert m.mine not in cfg.raw_roots.values() and m.mine in cfg.extra_denied and denied() == before
    away.rename(m.mine)


# ---- checking a backup without restoring it ------------------------------------------


def test_a_backup_is_checked_without_keeping_the_key_or_changing_anything(made):
    m = made
    before, beside = m.used(), m.beside()
    page = _text(m.client.post("/setup/restore", data={"where": str(m.archive)}, headers=POST))
    assert 'name="only_check" value="1"' in page
    r = m.client.post("/setup/restore/look", headers=POST, data={
        "folder": str(m.archive.parent), "archive": m.archive.name, "secret_key": m.secret, "only_check": "1"})
    task = _wait(m.state, r)
    assert task.status == "completed", task.error
    counts = backup._read_archive(m.archive, backup.identity_from(m.secret))
    assert f"all {counts['files']} files in it are whole" in task.summary and "the key you pasted is forgotten" in task.summary
    assert m.client.get("/setup/restore/review").status_code == 303  # nothing is held open
    assert _tree(m.root) == before and m.beside() == beside
    wrong = m.client.post("/setup/restore/look", headers=POST, data={
        "folder": str(m.archive.parent), "archive": m.archive.name, "secret_key": backup.make_key()[0], "only_check": "1"})
    assert _wait(m.state, wrong).status == "failed"
    _nowhere(m.secret, m.base)


# ---- the finished message and the back links -----------------------------------------


def test_the_finished_message_counts_as_the_comparison_and_names_no_short_codes(made):
    m = made
    (m.mine / "scan.pdf").write_bytes(b"mine")  # this computer's papers folder stays in use
    page = m.review()
    task = _wait(m.state, m.run(page, papers="bring", papers_folder=str(m.home / "Back")))
    assert task.status == "completed", task.error
    counts = backup._read_archive(m.archive, backup.identity_from(m.secret))
    shown = page_restore.in_backup(counts).files
    assert re.search(rf"Files of records in all</th><td>\d+</td><td>{shown}</td>", page)
    assert counts["data"] != shown  # the backup holds a starter file nobody changed
    assert f": {shown} file(s) of records." in task.summary
    assert 'copy it there from the folder you chose, "Back".' in task.summary
    assert "pa1" not in task.summary


@pytest.mark.parametrize("path", ["/setup/restore", "/setup/backup/key"])
def test_the_backup_pages_have_one_back_link(made, path):
    page = made.client.get(path).text
    assert page.count("&larr;") + page.count("←") == 1 and "upkeep-back" not in page


def test_the_review_page_has_one_back_link(made):
    made.review()
    page = made.client.get("/setup/restore/review").text
    assert page.count("&larr;") + page.count("←") == 1 and "upkeep-back" not in page
    assert "upkeep-back" in made.client.get("/setup").text  # the other upkeep pages keep the sidebar's


# ---- going back to the records set aside ---------------------------------------------


def _restored(m, **data) -> tuple[dict[str, bytes], Path]:
    """Restore over records of this computer's own; returns those records and the folder they were set aside in."""
    before = m.used()
    task = _wait(m.state, m.run(m.review(), existing="aside", **({"papers": "leave"} | data)))
    assert task.status == "completed", task.error
    (kept,) = page_restore.set_aside_folders(m.root)
    return before, kept


def _back(m, folder: str, **data):
    return m.client.post("/setup/restore/back/run", headers=POST, data={"folder": folder, "understood": "1", **data})


def test_going_back_swaps_the_folders_and_keeps_both(made):
    m = made
    before, kept = _restored(m)
    restored = _tree(m.root)
    page = _text(m.client.get("/setup/restore"))
    assert "Go back to the records set aside" in page and f'value="{kept.name}"' in page
    page = _text(m.client.post("/setup/restore/back", headers=POST, data={"folder": kept.name}))
    assert "Files of records in all" in page and "Nothing has changed yet" in page and "changed after" not in page
    assert page.count("←") == 1
    refused = m.client.post("/setup/restore/back/run", headers=POST, data={"folder": kept.name})
    assert refused.status_code == 422 and "Tick the box" in _text(refused) and _tree(m.root) == restored

    task = _wait(m.state, _back(m, kept.name))
    assert task.status == "completed", task.error
    assert _tree(m.root) == before and not kept.exists()
    (parked,) = page_restore.set_aside_folders(m.root)
    assert _tree(parked) == restored and parked.name in task.summary
    assert parked in m.ctx.load().extra_denied and kept not in m.ctx.load().extra_denied
    assert not (m.ctx.local / page_restore.BACK_JOURNAL).exists()

    task = _wait(m.state, _back(m, parked.name))  # and back again, the same way
    assert task.status == "completed", task.error
    assert _tree(m.root) == restored and len(page_restore.set_aside_folders(m.root)) == 1


def test_entries_made_since_the_restore_are_named_and_kept(made):
    m = made
    before, kept = _restored(m)
    late = m.root / "events" / "pa" / "2026-12" / "desktop-2026-12-26.jsonl"
    late.parent.mkdir(parents=True, exist_ok=True)
    late.write_text("{}\n", encoding="utf-8")
    os.utime(late, (time.time() + 60, time.time() + 60))
    page = _text(m.client.post("/setup/restore/back", headers=POST, data={"folder": kept.name}))
    assert "1 file of records in use changed after the records were set aside." in page
    task = _wait(m.state, _back(m, kept.name))
    assert task.status == "completed", task.error
    (parked,) = page_restore.set_aside_folders(m.root)
    assert "1 file(s) of records in them changed" in task.summary and parked.name in task.summary
    assert (parked / late.relative_to(m.root)).read_text(encoding="utf-8") == "{}\n" and _tree(m.root) == before


def test_a_restore_by_an_older_version_still_says_where_new_entries_go(made):
    m = made
    _before, kept = _restored(m)
    (m.ctx.local / page_restore.LAST).unlink()
    page = _text(m.client.post("/setup/restore/back", headers=POST, data={"folder": kept.name}))
    assert "Anything you entered since the restore stays only in the folder" in page


def test_going_back_points_the_papers_folder_back(made):
    m = made
    papers = m.home / "Back"
    _before, kept = _restored(m, papers="bring", papers_folder=str(papers))
    assert m.ctx.load().raw_roots["pa1"] == papers / "pa1"
    assert _wait(m.state, _back(m, kept.name)).status == "completed"
    assert m.ctx.load().raw_roots["pa1"] == m.mine
    assert papers / "pa1" in m.ctx.load().extra_denied  # agents still can't read the folder it no longer uses
    (parked,) = page_restore.set_aside_folders(m.root)
    assert _wait(m.state, _back(m, parked.name)).status == "completed"
    assert m.ctx.load().raw_roots["pa1"] == papers / "pa1"


@pytest.mark.parametrize("how, says", [
    ("unknown", "Choose one of the folders"),
    ("path", "Choose one of the folders"),
    ("gone", "isn't next to the data folder any more"),
    ("file", "isn't an ordinary folder"),
    ("empty", "doesn't hold Diagnoser's records"),
    ("journal", "didn't finish"),
])
def test_going_back_refuses_a_folder_that_is_not_as_expected(made, how, says):
    m = made
    _before, kept = _restored(m)
    name = kept.name
    other = name[:-9] + "00.00.01)"
    if how == "unknown":
        name = "Somewhere else"
    elif how == "path":
        name = str(kept)
    elif how == "gone":
        kept.rename(m.base / "moved")
    elif how == "file":
        name = other
        (m.home / name).write_text("x", encoding="utf-8")
    elif how == "empty":
        name = other
        (m.home / name).mkdir()
    else:
        (m.ctx.local / page_restore.BACK_JOURNAL).write_text("{}", encoding="utf-8")
    restored, beside = _tree(m.root), m.beside()
    for r in (m.client.post("/setup/restore/back", headers=POST, data={"folder": name}), _back(m, name)):
        assert r.status_code == 422 and says in _text(r), _text(r)[:3000]
    assert _tree(m.root) == restored and m.beside() == beside


@pytest.mark.parametrize("fails_at", [1, 2])
def test_going_back_that_fails_at_a_rename_changes_nothing(made, monkeypatch, fails_at):
    m = made
    _before, kept = _restored(m)
    restored, beside, cfg = _tree(m.root), m.beside(), m.ctx.load()
    real, calls = os.rename, []

    def rename(src, dest):
        calls.append(src)
        if fails_at <= len(calls) <= fails_at + 1:  # both tries of one move
            raise PermissionError(13, "in use")
        return real(src, dest)

    monkeypatch.setattr(page_restore.os, "rename", rename)
    task = _wait(m.state, _back(m, kept.name))
    assert task.status == "failed" and "Nothing was changed" in task.error and "open in another program" in task.error
    assert _tree(m.root) == restored and m.beside() == beside and m.ctx.load() == cfg
    assert not (m.ctx.local / page_restore.BACK_JOURNAL).exists()


@pytest.mark.parametrize("dies_at", ["journal", "deny", 1, 2, "settings", "putting back"])
def test_going_back_cut_short_at_any_step_is_undone_or_finished_at_the_next_start(made, monkeypatch, dies_at):
    m = made
    papers = m.home / "Back"
    before, kept = _restored(m, papers="bring", papers_folder=str(papers))
    restored = _tree(m.root)
    real_rename, real_write, calls = os.rename, page_restore.atomic_write_text, []

    def rename(src, dest):
        calls.append(src)
        if dies_at == "putting back":
            if len(calls) in (2, 3):  # the second move fails, both tries
                raise PermissionError(13, "in use")
            if len(calls) == 4:  # and the computer goes off while the first is put back
                raise Died
        elif dies_at == len(calls):
            raise Died
        return real_rename(src, dest)

    def write(path, text):
        real_write(path, text)
        if dies_at == "journal" and path.name == page_restore.BACK_JOURNAL:
            raise Died

    with monkeypatch.context() as mp:
        mp.setattr(page_restore.os, "rename", rename)
        mp.setattr(page_restore, "atomic_write_text", write)
        if dies_at == "deny":
            mp.setattr(page_restore, "_deny", _die)
        if dies_at == "settings":
            mp.setattr(page_restore, "_back_settle", _die)
        with pytest.raises((Died, UserError)):
            page_restore.go_back(m.ctx, kept.name)
    assert (m.ctx.local / page_restore.BACK_JOURNAL).is_file()

    _state, client = _client(m.ctx)
    home = _text(client.get("/"))
    assert not (m.ctx.local / page_restore.BACK_JOURNAL).exists()
    folders = page_restore.set_aside_folders(m.root)
    if dies_at in ("journal", "deny", 1):
        assert "your records are as they were" in home and folders == [kept]
        assert _tree(m.root) == restored and _tree(kept) == before
        assert m.ctx.load().raw_roots["pa1"] == papers / "pa1"
    else:  # the records in use had moved aside: it is finished, whichever folder the data folder's name went to
        assert "is finished now" in home, home[:3000]
        (parked,) = folders
        assert _tree(m.root) == before and _tree(parked) == restored and parked.name in home
        assert m.ctx.load().raw_roots["pa1"] == m.mine
