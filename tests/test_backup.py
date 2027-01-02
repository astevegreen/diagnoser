"""`diagnoser backup` (PLAN §4.4, §7 Drive)."""

import json
import os
import re
import shutil
import sys
import unicodedata

import pytest

from diagnoser import backup, garmin
from diagnoser.backup import _members, decrypt_listing, fingerprint, new_key, run_backup
from diagnoser.errors import UserError
from diagnoser.fixtures import EMAIL
from diagnoser.layout import LayoutReport, check_layout


@pytest.fixture
def keyed(fx):
    import pyrage

    ident = pyrage.x25519.Identity.generate()
    cfg = fx.ctx.load()
    cfg.backup_recipients = [str(ident.to_public())]
    fx.ctx.save(cfg)
    return fx, cfg, str(ident)


@pytest.mark.real_disk_flush
def test_backup_round_trip(keyed, tmp_path):
    fx, cfg, secret = keyed
    dest = tmp_path / "usb"
    dest.mkdir()
    msg = run_backup(fx.ctx, cfg, dest)
    archives = list(dest.iterdir())
    assert len(archives) == 1 and archives[0].name.endswith(".tar.age")
    assert archives[0].read_bytes().startswith(b"age-encryption.org/v1")
    names = decrypt_listing(archives[0], secret)
    assert "manifest.json" in names
    assert "data/private/identities.json" in names
    assert any(n.startswith("raw/pa1/") for n in names)
    assert any(n.startswith("raw/pb1/") for n in names)
    assert not any("refcache" in n or n.split("/")[-1].startswith("._") or n.endswith(".DS_Store") for n in names)
    assert "Testperson" not in msg and str(dest) not in msg
    # A second backup the same day doesn't overwrite the first.
    run_backup(fx.ctx, cfg, dest)
    assert len(list(dest.iterdir())) == 2


def _decrypt(archive, secret) -> dict[str, bytes]:
    import io
    import tarfile

    import pyrage

    plain = pyrage.decrypt(archive.read_bytes(), [pyrage.x25519.Identity.from_str(secret)])
    with tarfile.open(fileobj=io.BytesIO(plain)) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers()}


def test_the_streamed_archive_holds_every_file_and_a_true_manifest(keyed, tmp_path):
    import hashlib
    import json

    fx, cfg, secret = keyed
    big = cfg.raw_roots["pa1"] / "big scan.pdf"
    big.write_bytes(bytes(range(256)) * 20_000)  # 5 MB, many pipe chunks
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    (archive,) = dest.iterdir()  # only the encrypted archive: no plaintext or temporary file left
    files = _decrypt(archive, secret)
    assert files["raw/pa1/big scan.pdf"] == big.read_bytes()
    manifest = json.loads(files["manifest.json"])
    assert {f["name"] for f in manifest["files"]} == set(files) - {"manifest.json"}
    for f in manifest["files"]:
        assert f["size"] == len(files[f["name"]]) and f["sha256"] == hashlib.sha256(files[f["name"]]).hexdigest()


def test_a_file_that_grows_mid_read_is_cut_at_its_size_and_the_manifest_matches(tmp_path):
    import hashlib
    import io
    import json
    import tarfile

    from diagnoser import backup

    f = tmp_path / "growing.pdf"
    f.write_bytes(b"a" * 100_000)
    real_open = open

    class Growing:
        def __init__(self, fh):
            self.fh = fh

        def read(self, n=-1):
            with real_open(f, "ab") as more:
                more.write(b"b" * 1000)
            return self.fh.read(n)

    buf = io.BytesIO()
    orig = backup._Hashing.__init__
    backup._Hashing.__init__ = lambda self, fh: orig(self, Growing(fh))
    try:
        backup.write_tar(buf, [("raw/x/growing.pdf", f)], "desktop")
    finally:
        backup._Hashing.__init__ = orig
    buf.seek(0)
    with tarfile.open(fileobj=buf) as tar:
        data = tar.extractfile("raw/x/growing.pdf").read()
        manifest = json.loads(tar.extractfile("manifest.json").read())
    assert len(data) == 100_000 and manifest["files"][0]["sha256"] == hashlib.sha256(data).hexdigest()


def test_a_file_that_shrinks_mid_read_fails_the_backup(tmp_path):
    import io

    from diagnoser import backup

    f = tmp_path / "shrinking.pdf"
    f.write_bytes(b"a" * 100_000)
    orig = backup._Hashing.read

    def short(self, n=-1):
        data = orig(self, n)
        return data[: len(data) // 2]

    backup._Hashing.read = short
    try:
        with pytest.raises(OSError):
            backup.write_tar(io.BytesIO(), [("raw/x/shrinking.pdf", f)], "desktop")
    finally:
        backup._Hashing.read = orig


def test_a_failure_mid_stream_leaves_no_archive(keyed, tmp_path):
    import pyrage

    from diagnoser.backup import encrypt_stream

    _, cfg, _ = keyed
    recipients = [pyrage.x25519.Recipient.from_str(r) for r in cfg.backup_recipients]
    out = tmp_path / "usb"
    out.mkdir()

    def produce(w):
        w.write(b"x" * 300_000)
        raise OSError("a raw root went offline")

    with pytest.raises(OSError, match="offline"):
        encrypt_stream(produce, out / "b.tar.age", recipients)
    assert list(out.iterdir()) == []


def test_an_encryptor_failure_does_not_hang_the_writer(keyed, tmp_path, monkeypatch):
    import pyrage

    from diagnoser.backup import encrypt_stream

    def broken(reader, writer, recipients):
        reader.read(10)
        raise pyrage.EncryptError("disk full")

    monkeypatch.setattr(pyrage, "encrypt_io", broken)
    out = tmp_path / "usb"
    out.mkdir()
    with pytest.raises(pyrage.EncryptError):
        encrypt_stream(lambda w: w.write(b"x" * 5_000_000), out / "b.tar.age", [])
    assert list(out.iterdir()) == []


def test_memory_stays_small_however_large_the_archive(keyed, tmp_path):
    import tracemalloc

    import pyrage

    from diagnoser.backup import encrypt_stream

    _, cfg, _ = keyed
    recipients = [pyrage.x25519.Recipient.from_str(r) for r in cfg.backup_recipients]
    chunk = b"y" * 65536

    def produce(out):
        for _ in range(480):  # 30 MB
            out.write(chunk)

    tracemalloc.start()
    size = encrypt_stream(produce, tmp_path / "b.tar.age", recipients)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert size > 30_000_000 and peak < 3_000_000


def test_backup_leaves_out_excluded_folders(keyed, tmp_path):
    fx, cfg, secret = keyed
    excluded = fx.files["nfd"].parent  # an NFD folder name, matched in NFC
    root_token, root = next((t, r) for t, r in cfg.raw_roots.items() if excluded.is_relative_to(r))
    rel = excluded.relative_to(root).as_posix()
    cfg.exclude = [excluded]
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    names = decrypt_listing(next(dest.iterdir()), secret)
    assert any(n.startswith(f"raw/{root_token}/") for n in names)  # the rest of that root is still there
    assert not any(n.startswith(f"raw/{root_token}/{rel}/") for n in names)


def _drop_phone(fx, rid, email=EMAIL):
    resp = {"version": 1, "response_id": rid, "submitted_at": "2026-11-20T14:30:00Z", "email": email,
            "section": "checkin", "profile": "pa", "answers": {"issue": "left knee", "severity": "4"}}
    (fx.data_root / "inbox" / "phone" / f"{rid}.json").write_text(json.dumps(resp), encoding="utf-8")


def test_backup_imports_what_waits_in_inbox_before_archiving(keyed, tmp_path, run):
    fx, _, secret = keyed
    _drop_phone(fx, "r-b01")
    shutil.copy2(fx.files["fhir_bundle"], fx.data_root / "inbox" / "health-records.json")
    shutil.copyfile(fx.files["garmin_zip"], fx.data_root / "inbox" / "garmin-export.zip")
    dest = tmp_path / "usb"
    dest.mkdir()
    code, out, err = run(fx.ctx, "backup", str(dest))
    assert code == 0, err
    assert "Imported 1 FHIR bundle(s)" in out and "Imported 1 phone response(s)" in out and "Wrote " in out
    # The inbox is emptied, and the archive holds the imported results.
    inbox = fx.data_root / "inbox"
    assert not list(inbox.glob("*.zip")) and not (inbox / "health-records.json").exists()
    assert not list((inbox / "phone").iterdir())
    assert check_layout(fx.data_root).import_candidates == []
    names = set(decrypt_listing(next(dest.iterdir()), secret))
    assert "data/imports/phone/2026-11/r-b01.json" in names
    assert any(n.startswith("data/events/pa/") for n in names)
    assert any(n.startswith("data/verified/pa/") for n in names)
    assert any(n.startswith("data/imports/pa/fhir/") and n.endswith("health-records.json") for n in names)
    assert any(n.startswith("data/imports/pa/garmin/") and n.endswith("garmin.json") for n in names)
    assert not any(n.startswith("data/inbox/") and n.endswith((".zip", "health-records.json", "r-b01.json")) for n in names)
    # Counts only on the terminal.
    low = (out + err).lower()
    for s in [*fx.planted, EMAIL, "r-b01", "knee", "health-records", "garmin-export", str(tmp_path).lower()]:
        assert s.lower() not in low, s


def test_a_refused_destination_imports_nothing(keyed, tmp_path):
    fx, cfg, _ = keyed
    _drop_phone(fx, "r-b03")
    waiting = fx.data_root / "inbox" / "phone" / "r-b03.json"

    def snapshot():
        return {(p.as_posix(), p.read_bytes()) for d in ("events", "imports") for p in (fx.data_root / d).rglob("*") if p.is_file()}

    before = snapshot()
    for bad in (fx.data_root / "exports", tmp_path.relative_to(tmp_path.anchor)):
        with pytest.raises(UserError, match="destination"):
            run_backup(fx.ctx, cfg, bad)
    assert waiting.exists() and snapshot() == before


def test_a_quarantined_phone_response_does_not_block_the_backup(keyed, tmp_path):
    fx, cfg, secret = keyed
    _drop_phone(fx, "r-b02", email="stranger@example.com")
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    assert "data/imports/phone/quarantine/r-b02.json" in decrypt_listing(next(dest.iterdir()), secret)


def test_a_file_that_cant_be_imported_is_backed_up_and_never_looks_complete(keyed, tmp_path, run):
    fx, _, secret = keyed
    inbox = fx.data_root / "inbox"
    (inbox / "Quillon letter.pdf").write_bytes(b"%PDF stray")
    (inbox / "broken.json").write_text("{", encoding="utf-8")
    (inbox / "Quillon export.zip").write_bytes(b"PK")  # not a readable zip
    (inbox / "list.json").write_text('{"resourceType": "Patient"}', encoding="utf-8")
    (inbox / "a folder").mkdir()
    (inbox / "a folder" / "x.json").write_text("{}", encoding="utf-8")
    dest = tmp_path / "usb"
    dest.mkdir()
    code, out, err = run(fx.ctx, "backup", str(dest))
    assert code == 0, err
    assert "Not everything was imported: 5 file(s)" in out and "Wrote " in out
    assert not any(n in out + err for n in ("Quillon", "broken", "a folder"))  # the terminal gets counts only
    names = set(decrypt_listing(next(dest.iterdir()), secret))
    assert {"data/inbox/Quillon letter.pdf", "data/inbox/broken.json", "data/inbox/a folder/x.json"} <= names
    assert (inbox / "broken.json").exists()

    status = backup.last_status(fx.ctx)
    why = {f["name"]: f["why"] for f in status["not_imported_files"]}
    assert status["not_imported"] == 5 and set(why) == {"Quillon export.zip", "list.json", "Quillon letter.pdf", "broken.json", "a folder/x.json"}
    assert "damaged" in why["broken.json"] and "records folder" in why["Quillon letter.pdf"] and "inside a folder" in why["a folder/x.json"]
    assert "Garmin export" in why["Quillon export.zip"] and "health-records export" in why["list.json"]
    shared = (fx.data_root / "private" / "backup_state.json").read_text(encoding="utf-8")
    assert json.loads(shared)["not_imported"] == 5 and "Quillon" not in shared and "broken" not in shared
    backup.publish_shared(fx.ctx.load())  # a new key says nothing about backups, so the count stays
    assert backup.read_shared(fx.ctx.load())["status"]["not_imported"] == 5

    # Sorted out: the next backup is a complete one again.
    for p in ("Quillon letter.pdf", "Quillon export.zip", "list.json", "broken.json", "a folder/x.json"):
        (inbox / p).unlink()
    (inbox / "a folder").rmdir()
    code, out, err = run(fx.ctx, "backup", str(dest))
    assert code == 0 and "Not everything" not in out
    assert backup.last_status(fx.ctx)["not_imported"] == 0 and backup.last_status(fx.ctx)["not_imported_files"] == []


def test_a_stuck_file_that_cant_be_opened_refuses_the_backup(keyed, tmp_path, monkeypatch):
    fx, cfg, _ = keyed
    (fx.data_root / "inbox" / "Quillon letter.pdf").write_bytes(b"x")
    monkeypatch.setattr(backup, "_opens", lambda path: False)
    assert "Quillon" not in _refused(fx, cfg, tmp_path, "1 file\\(s\\) in inbox/ can't be opened")


def test_every_reason_an_importer_gives_has_plain_words():
    said = ["not JSON", "the patient matches no profile, or more than one; assign it on the page", "a resource isn't shaped as FHIR R4 expects",
            "an identifier survived scrubbing (name); nothing written", "a Garmin export, but no profile has garmin = true in profiles.toml; left in inbox/",
            f"{garmin.NO_KEY}; left in inbox/", f"{garmin.OTHER_KEY}; left in inbox/", "matches no wearable mapping; left in inbox/ (see the Source map page)",
            "matches more than one mapping and none is picked; left in inbox/", "its import folder isn't readable yet; left in inbox/ for the next run",
            "not readable yet; left in inbox/ for the next run"]
    for text in said:
        (got,) = backup.not_imported(["x.y"], [f"x.y: {text}"], [])
        assert got["why"] in {plain for _, plain in backup._WHY}, text
    (got,) = backup.not_imported(["x.y"], ["x.y: something new"], [])
    assert "import log" in got["why"]
    (got,) = backup.not_imported(["x.y"], [], ["OSError"])
    assert "stopped" in got["why"]


def test_a_file_that_only_couldnt_be_moved_was_imported():
    for text in ("imported, but could not be moved out of inbox/; left there for the next run", "could not be removed from inbox/; left there for the next run"):
        assert backup.not_imported(["x.y"], [f"x.y: {text}"], []) == []


def _left(fx, cfg, dest):
    dest.mkdir(exist_ok=True)
    said = run_backup(fx.ctx, fx.ctx.load(), dest)
    status = backup.last_status(fx.ctx)
    assert ("Not everything was imported" in said) is bool(status["not_imported"])
    return {f["name"]: f["why"] for f in status["not_imported_files"]}


def test_a_stuck_file_with_a_name_from_a_mac_is_backed_up(keyed, tmp_path):
    fx, cfg, secret = keyed
    name = "re" + chr(0x301) + "sume" + chr(0x301) + ".pdf"  # the accents apart, as a Mac writes them
    (fx.data_root / "inbox" / name).write_bytes(b"x")
    dest = tmp_path / "usb"
    assert list(_left(fx, cfg, dest)) == [unicodedata.normalize("NFC", name)]
    assert any(n.startswith("data/inbox/r") for n in decrypt_listing(next(dest.iterdir()), secret))


def test_an_answer_from_the_phone_and_an_unfinished_copy_that_stay_are_counted(keyed, tmp_path):
    fx, cfg, _ = keyed
    (fx.data_root / "inbox" / "phone" / "r-b99.json").write_text("{", encoding="utf-8")
    (fx.data_root / "inbox" / "export.tmp").write_bytes(b"x")
    why = _left(fx, cfg, tmp_path / "usb")
    assert set(why) == {"phone/r-b99.json", "export.tmp"}
    assert "couldn't be read" in why["phone/r-b99.json"] and "didn't finish" in why["export.tmp"]


def test_an_answer_from_the_phone_that_only_couldnt_be_moved_was_imported(keyed, tmp_path, monkeypatch):
    from diagnoser import phone

    fx, cfg, _ = keyed

    def held(*a, **k):
        raise OSError("held")

    monkeypatch.setattr(phone, "_archive", held)
    _drop_phone(fx, "r-b01")
    _drop_phone(fx, "r-b02", email="nobody@example.com")  # not accepted, so nothing in it was saved
    why = _left(fx, cfg, tmp_path / "usb")
    assert list(why) == ["phone/r-b02.json"] and "couldn't accept" in why["phone/r-b02.json"]
    # one answer can have several lines, and Drive's second copy has a name of its own
    said = ["r-b03: a quick note, waiting on the Phone queue page", "r-b03: could not be moved out of inbox/phone/; left there for the next run"]
    assert backup.not_imported(["phone/r-b03.json", "phone/r-b03 (1).json"], said, []) == []


def test_a_table_left_because_a_mapping_cant_be_read_isnt_called_a_lab_table(keyed, tmp_path):
    fx, cfg, _ = keyed
    (fx.data_root / "inbox" / "watch.csv").write_text("day,steps\n2026-01-01,10\n", encoding="utf-8")
    broken = fx.data_root / "mappings" / "sources" / "pa" / "watch.toml"
    broken.parent.mkdir(parents=True, exist_ok=True)
    broken.write_text("[[[", encoding="utf-8")
    assert "can't be read, so no table was tried" in _left(fx, cfg, tmp_path / "usb")["watch.csv"]


def test_a_part_of_the_import_that_stopped_is_never_a_complete_backup(keyed, tmp_path, monkeypatch):
    from diagnoser import phone, setup_actions

    fx, cfg, _ = keyed
    assert _left(fx, cfg, tmp_path / "usb") == {} and setup_actions.backup_level(fx.ctx) == "ok"

    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(phone, "run_import", boom)
    assert _left(fx, cfg, tmp_path / "usb") == {} and setup_actions.backup_level(fx.ctx) == "warn"
    _drop_phone(fx, "r-b01")
    assert "stopped" in _left(fx, cfg, tmp_path / "usb")["phone/r-b01.json"]


def test_file_names_in_the_shared_record_never_reach_the_page(keyed):
    fx, cfg, _ = keyed
    status = backup.record_backup_status(fx.ctx, cfg, 1, 1, left=[{"name": "Quillon.json", "why": "x"}])
    (fx.ctx.local / "backup_status.json").unlink()
    (fx.data_root / "private" / "backup_state.json").write_text(json.dumps(status), encoding="utf-8")
    got = backup.last_status(fx.ctx)
    assert got["not_imported"] == 1 and got["not_imported_files"] == []


def test_an_import_that_fails_hard_refuses_the_backup(keyed, tmp_path, run):
    fx, _, _ = keyed
    (fx.data_root / "private" / "import_key.txt").write_text("not hex\n", encoding="utf-8")
    shutil.copyfile(fx.files["garmin_zip"], fx.data_root / "inbox" / "garmin-export.zip")
    dest = tmp_path / "usb"
    dest.mkdir()
    code, out, err = run(fx.ctx, "backup", str(dest))
    assert code != 0
    assert "backup refused: the import stopped" in err and "Nothing was archived" in err and "press Import inbox & Garmin on Setup" in err
    assert not list(dest.iterdir())
    with pytest.raises(UserError, match="the import stopped"):
        run_backup(fx.ctx, fx.ctx.load(), dest)
    assert not list(dest.iterdir())


def test_an_empty_inbox_still_backs_up(keyed, tmp_path, run):
    fx, _, secret = keyed
    dest = tmp_path / "usb"
    dest.mkdir()
    code, out, err = run(fx.ctx, "backup", str(dest))
    assert code == 0, err
    assert "Imported 0 FHIR bundle(s)" in out and "Wrote " in out
    assert "manifest.json" in decrypt_listing(next(dest.iterdir()), secret)


def test_backup_refuses_a_destination_inside_the_data(keyed):
    fx, cfg, _ = keyed
    with pytest.raises(UserError):
        run_backup(fx.ctx, cfg, fx.data_root / "exports")
    with pytest.raises(UserError):
        run_backup(fx.ctx, cfg, cfg.raw_roots["pa1"])


# Written out, not read from layout.BACKED_UP, so that dropping a folder there fails here.
@pytest.mark.parametrize("folder", ["private", "staging", "verified", "events", "differentials", "imports", "inbox", "exports", "mappings"])
@pytest.mark.plants_files
def test_every_managed_folder_is_in_the_archive(fx, folder):
    planted = fx.data_root / folder / "sub" / "x.bin"
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_bytes(b"x")
    assert (f"data/{folder}/sub/x.bin", planted) in _members(fx.cfg)


def _refused(fx, cfg, tmp_path, match):
    dest = tmp_path / "usb"
    dest.mkdir()
    with pytest.raises(UserError, match=match) as exc:
        run_backup(fx.ctx, cfg, dest)
    assert not list(dest.iterdir())
    return str(exc.value)


def test_an_unreachable_raw_root_refuses(keyed, tmp_path):
    fx, cfg, _ = keyed
    cfg.raw_roots["pb1"] = tmp_path / "unplugged"
    assert "unplugged" not in _refused(fx, cfg, tmp_path, "raw root pb1 isn't reachable")


@pytest.mark.parametrize("where", ["raw", pytest.param("data", marks=pytest.mark.plants_files)])
def test_a_folder_that_cant_be_read_refuses(keyed, tmp_path, monkeypatch, where):
    from diagnoser import backup

    fx, cfg, _ = keyed
    blocked = (cfg.raw_roots["pa1"] if where == "raw" else fx.data_root / "exports") / "Blocked by Quillon"
    blocked.mkdir()
    (blocked / "x.pdf").write_bytes(b"x")
    real = os.scandir

    def scandir(path="."):
        if os.path.normcase(os.fspath(path)) == os.path.normcase(str(blocked)):
            raise PermissionError(13, "Access is denied", str(blocked))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    monkeypatch.setattr(backup, "import_inbox", lambda ctx, cfg, say, stopped=None, left=None: None)
    # The allowed-names check would stop the data folder first; the walk itself must refuse too.
    monkeypatch.setattr(backup, "check_layout", lambda root: LayoutReport())
    message = _refused(fx, cfg, tmp_path, "raw root pa1 couldn't be read" if where == "raw" else "exports/ couldn't be read")
    assert "Quillon" not in message and str(fx.base) not in message


@pytest.mark.plants_files
def test_a_failing_layout_refuses(keyed, tmp_path):
    fx, cfg, _ = keyed
    (fx.data_root / "Quillon notes.txt").write_text("x", encoding="utf-8")
    assert "Quillon" not in _refused(fx, cfg, tmp_path, "allowed-names check")


def test_each_key_decrypts_the_archive(keyed, tmp_path):
    import pyrage

    fx, cfg, first = keyed
    second = pyrage.x25519.Identity.generate()
    cfg.backup_recipients.append(str(second.to_public()))
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, cfg, dest)
    (archive,) = dest.iterdir()
    assert "manifest.json" in decrypt_listing(archive, first)
    assert decrypt_listing(archive, first) == decrypt_listing(archive, str(second))


def _secret_of(shown: list[str]) -> str:
    return next(line.strip() for text in shown for line in text.splitlines() if line.strip().startswith("AGE-SECRET-KEY-"))


def _differing(secret: str) -> str:
    return secret[:-1] + ("Q" if secret[-1] != "Q" else "P")


def _paste_back(shown: list[str]):
    return lambda _label: _secret_of(shown)


def test_a_second_new_key_keeps_the_first(keyed, tmp_path):
    from conftest import FakeTTY

    fx, cfg, _ = keyed
    shown: list[str] = []
    msg = new_key(fx.ctx, stdin=FakeTTY(), say=shown.append, prompt=_paste_back(shown), add=True)
    after = fx.ctx.load().backup_recipients
    assert len(after) == 2 and after[0] == cfg.backup_recipients[0] != after[1]
    # named by fingerprint, the same on every machine; "key 2" depended on which machine counted
    first, second = (fingerprint(k) for k in after)
    assert f"added next to {first}." in shown[0] and f"fingerprint {second} " in shown[0]
    assert f"backup key {second} is now in use" in msg and "key 2" not in shown[0] + msg
    assert check_archive_names(fx, after[1], _secret_of(shown), tmp_path) == second


def check_archive_names(fx, public, secret, tmp_path) -> str:
    """The fingerprint `backup --check` prints for a secret."""
    from diagnoser.backup import check_archive

    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(fx.ctx, fx.ctx.load(), dest)
    (archive,) = dest.iterdir()
    msg = check_archive(archive, secret)
    assert secret not in msg and public not in msg
    return msg.split("opens with this key (")[1].split(")")[0]


def test_a_fingerprint_is_letters_only_and_never_the_key():
    a, b = "age1" + "q" * 58, "age1" + "p" * 58
    assert re.fullmatch(r"[a-p]{4}(-[a-p]{4}){3}", fingerprint(a))
    assert fingerprint(a) == fingerprint(a) != fingerprint(b) and fingerprint(a) not in a


def test_a_second_new_key_needs_the_flag(keyed):
    from conftest import FakeTTY

    fx, cfg, _ = keyed
    shown: list[str] = []
    with pytest.raises(UserError, match="already saved.*--add-key"):
        new_key(fx.ctx, stdin=FakeTTY(), say=shown.append, prompt=_paste_back(shown))
    assert shown == [] and fx.ctx.load().backup_recipients == cfg.backup_recipients


def test_backup_needs_a_key(fx, tmp_path):
    with pytest.raises(UserError, match="No backup key"):
        run_backup(fx.ctx, fx.cfg, tmp_path)


def test_new_key_only_in_a_terminal(fx):
    import io

    with pytest.raises(UserError):
        new_key(fx.ctx, stdin=io.StringIO())


def test_new_key_saves_only_the_public_half(fx):
    from conftest import FakeTTY

    shown: list[str] = []
    msg = new_key(fx.ctx, stdin=FakeTTY(), say=shown.append, prompt=_paste_back(shown))
    secret = _secret_of(shown)
    toml = fx.ctx.machine_toml.read_text(encoding="utf-8")
    assert "age1" in toml and secret not in toml and secret not in msg
    assert len(fx.ctx.load().backup_recipients) == 1


def test_a_pasted_secret_that_differs_saves_nothing(fx):
    from conftest import FakeTTY

    shown: list[str] = []
    before = fx.ctx.machine_toml.read_text(encoding="utf-8")
    with pytest.raises(UserError, match="not the secret key.*not saved"):
        new_key(fx.ctx, stdin=FakeTTY(), say=shown.append, prompt=lambda _l: _differing(_secret_of(shown)))
    assert fx.ctx.machine_toml.read_text(encoding="utf-8") == before
    assert fx.ctx.load().backup_recipients == []


def test_an_empty_paste_or_end_of_input_saves_nothing(fx):
    from conftest import FakeTTY

    def eof(_label):
        raise EOFError

    for prompt in (lambda _l: "", eof):
        with pytest.raises(UserError, match="not saved"):
            new_key(fx.ctx, stdin=FakeTTY(), say=lambda _t: None, prompt=prompt)
        assert fx.ctx.load().backup_recipients == []


def test_the_cli_refuses_add_key_alone_and_a_second_key_without_it(keyed, run, monkeypatch):
    from conftest import FakeTTY

    fx, cfg, _ = keyed
    code, _, err = run(fx.ctx, "backup", "--add-key")
    assert code != 0 and "--add-key goes with --new-key" in err
    monkeypatch.setattr("sys.stdin", FakeTTY())
    code, out, err = run(fx.ctx, "backup", "--new-key")
    assert code != 0 and "already saved" in err and "AGE-SECRET-KEY" not in out
    assert fx.ctx.load().backup_recipients == cfg.backup_recipients


def test_the_archive_and_every_small_file_are_flushed_before_they_replace_the_old_one(keyed, tmp_path, monkeypatch):
    from diagnoser.paths import atomic_write_text

    _, cfg, _ = keyed
    steps, replace = [], os.replace
    monkeypatch.setattr(os, "fsync", lambda fd: steps.append("fsync"))
    monkeypatch.setattr(os, "replace", lambda a, b: (steps.append("replace"), replace(a, b))[1])
    atomic_write_text(tmp_path / "a.txt", "x")
    assert steps == ["fsync", "replace"]
    steps.clear()
    dest = tmp_path / "usb"
    dest.mkdir()
    run_backup(keyed[0].ctx, cfg, dest)
    archive = [i for i, s in enumerate(steps) if s == "replace"]
    assert archive and all(steps[i - 1] == "fsync" for i in archive if i)


def test_backup_refuses_symlink_or_junction_inside_raw_root(keyed, tmp_path, monkeypatch):
    from pathlib import Path

    fx, cfg, _ = keyed
    target_dir = cfg.raw_roots["pa1"] / "linked"
    target_dir.mkdir(exist_ok=True)
    monkeypatch.setattr(Path, "is_junction", lambda self: self == target_dir)
    dest = tmp_path / "usb"
    dest.mkdir()
    with pytest.raises(UserError, match="symlink or junction"):
        run_backup(fx.ctx, cfg, dest)


def test_the_cli_saves_the_key_only_after_the_paste_back(fx, run, monkeypatch, capsys):
    import getpass

    from conftest import FakeTTY

    monkeypatch.setattr("sys.stdin", FakeTTY())
    seen: list[str] = []

    def paste(_label):
        seen.append(capsys.readouterr().out)  # the secret was printed before the prompt, and nothing is saved yet
        assert fx.ctx.load().backup_recipients == []
        return _secret_of(seen)

    monkeypatch.setattr(getpass, "getpass", paste)
    code, out, _ = run(fx.ctx, "backup", "--new-key")
    assert code == 0 and "Saved" in out and "AGE-SECRET-KEY" not in out
    assert len(fx.ctx.load().backup_recipients) == 1


def test_a_drive_conflict_copy_of_the_lock_or_form_file_warns_and_backup_proceeds(keyed, tmp_path):
    fx, cfg, _ = keyed
    (fx.data_root / "locks" / "verify (1).lock").write_text("", encoding="utf-8")
    (fx.data_root / "inbox" / "form_choices (1).json").write_text("{}", encoding="utf-8")
    dest = tmp_path / "usb"
    dest.mkdir()
    assert "Wrote" in run_backup(fx.ctx, cfg, dest)
    assert (fx.data_root / "locks" / "verify (1).lock").exists()


@pytest.mark.plants_files
def test_a_conflict_copy_of_another_shared_file_still_refuses_backup(keyed, tmp_path):
    fx, cfg, _ = keyed
    (fx.data_root / "private" / "inventory (1).json").write_text("{}", encoding="utf-8")
    dest = tmp_path / "usb"
    dest.mkdir()
    with pytest.raises(UserError, match="allowed-names"):
        run_backup(fx.ctx, cfg, dest)


def test_rebuild_proceeds_past_a_lock_conflict_copy(fx):
    from diagnoser.rebuild import run_rebuild

    (fx.data_root / "locks" / "verify (1).lock").write_text("", encoding="utf-8")
    run_rebuild(fx.ctx, fx.ctx.load())


def _where(monkeypatch, data_drive, system="C:"):
    from diagnoser import backup, doctor

    monkeypatch.setattr(backup, "_system_drive", lambda: system)
    monkeypatch.setattr(backup, "_drive_of", lambda p: data_drive if "records" in str(p) else str(p)[:2].upper())
    monkeypatch.setattr(doctor, "drive_mode", lambda p: "mirror" if "My Drive" in str(p) else "local")


def test_backup_folder_warnings(tmp_path, monkeypatch):
    from pathlib import Path

    from diagnoser.backup import dest_warnings
    from diagnoser.config import MachineConfig

    cfg = MachineConfig(data_root=Path("G:/My Drive/records"))
    _where(monkeypatch, "G:")
    assert "Google Drive" in dest_warnings(cfg, Path("G:/My Drive/backups"))[0]
    assert "same disk" in dest_warnings(cfg, Path("G:/elsewhere"))[0]  # mirrored My Drive: outside it is only the same disk
    assert "C: drive" in dest_warnings(cfg, Path("C:/backups"))[0]
    assert dest_warnings(cfg, Path("E:/backups")) == []  # another drive

    cfg = MachineConfig(data_root=Path("D:/records"))
    _where(monkeypatch, "D:")
    assert "same disk" in dest_warnings(cfg, Path("D:/backups"))[0]
    assert dest_warnings(cfg, Path("E:/backups")) == []

    cfg = MachineConfig(data_root=Path("C:/x/My Drive/records"))  # a mirrored My Drive folder
    _where(monkeypatch, "C:")
    assert "same disk" in dest_warnings(cfg, Path("C:/backups"))[0]
    assert "Google Drive" not in dest_warnings(cfg, Path("C:/backups"))[0]
    assert "Google Drive" in dest_warnings(cfg, Path("C:/x/My Drive/backups"))[0]

    _where(monkeypatch, "G:")
    monkeypatch.setattr("diagnoser.doctor.drive_mode", lambda p: "stream")  # Drive's own virtual drive
    cfg = MachineConfig(data_root=Path("G:/records"))
    assert "Google Drive" in dest_warnings(cfg, Path("G:/elsewhere"))[0]


def test_the_backup_message_carries_the_folder_warning(keyed, tmp_path, monkeypatch):
    from diagnoser import backup

    fx, cfg, _ = keyed
    dest = tmp_path / "usb"
    dest.mkdir()
    drive = os.path.splitdrive(str(dest))[0].upper()
    monkeypatch.setattr(backup, "_system_drive", lambda: drive)
    monkeypatch.setattr(backup, "_drive_of", lambda p: drive if "usb" in str(p) else "Z:")
    assert "Warning:" in run_backup(fx.ctx, cfg, dest)


def test_the_next_backup_removes_only_its_own_unfinished_files(fx, tmp_path):
    dest, cfg = tmp_path / "usb", fx.ctx.load()
    dest.mkdir()
    cfg.backup_recipients = [backup.make_key()[1]]
    mine = f"diagnoser-backup-2026-01-02-{cfg.machine_id}"
    ours = [f"{mine}.tar.age.0123abcd.tmp", f"{mine}.tar.age.{cfg.machine_id}.0123abcd.tmp", f"{mine}-2.tar.age.{cfg.machine_id}.0123abcd.tmp"]
    others = [f"{mine}.tar.age", f"{mine}.tar.age.tmp", f"{mine}.tar.age.0123ABCE.tmp", f"{mine}.tar.age.0123abcd.tmp.txt", f"x{mine}.tar.age.0123abcd.tmp",
              "diagnoser-backup-2026-01-02-otherpc.tar.age.0123abcd.tmp", "notes.0123abcd.tmp"]
    fresh = f"{mine}.tar.age.89abcdef.tmp"  # another backup may be giving it its real name just now
    for name in (*ours, *others, fresh):
        (dest / name).write_bytes(b"x")
        if name != fresh:
            os.utime(dest / name, (1_700_000_000, 1_700_000_000))
    (dest / "deeper").mkdir()
    (dest / "deeper" / ours[0]).write_bytes(b"x")
    msg = backup.run_backup(fx.ctx, cfg, dest)
    assert "Removed 3 unfinished file(s)" in msg
    left = {p.name for p in dest.iterdir()}
    assert not left & set(ours) and left >= {*others, fresh, "deeper"} and (dest / "deeper" / ours[0]).exists()
    assert "unfinished" not in backup.run_backup(fx.ctx, cfg, dest)


@pytest.mark.parametrize("version", ["now", "before"])
def test_a_computer_leaves_the_unfinished_file_of_one_named_like_its_second_backup(tmp_path, version):
    names = {}
    for machine, second in (("pc", False), ("pc", True), ("pc-2", False)):
        target = tmp_path / f"diagnoser-backup-2026-01-02-{machine}{'-2' if second else ''}.tar.age"
        path = target.with_name(f"{target.name}.{machine}.0123abcd.tmp" if version == "now" else f"{target.name}.{'0' if second else '1'}123abcd.tmp")
        path.write_bytes(b"x")
        os.utime(path, (1_700_000_000, 1_700_000_000))
        names[machine, second] = path
    assert backup.clear_leftovers(tmp_path, "pc") == (2 if version == "now" else 1)
    assert not names["pc", False].exists() and names["pc-2", False].exists()
    assert backup.clear_leftovers(tmp_path, "pc-2") == (1 if version == "now" else 0)  # from before: nobody can tell whose it is


def test_the_unfinished_file_of_a_backup_names_its_computer(fx, tmp_path, monkeypatch):
    dest, cfg, seen = tmp_path / "usb", fx.ctx.load(), []
    dest.mkdir()
    cfg.backup_recipients = [backup.make_key()[1]]
    real = backup.write_tar
    monkeypatch.setattr(backup, "write_tar", lambda *a, **k: (seen.extend(p for p in dest.iterdir()), real(*a, **k))[1])
    backup.run_backup(fx.ctx, cfg, dest)
    (tmp,) = seen
    tmp.write_bytes(b"x")  # as if it had been cut short
    os.utime(tmp, (1_700_000_000, 1_700_000_000))
    assert f".tar.age.{cfg.machine_id}." in tmp.name and backup.clear_leftovers(dest, cfg.machine_id) == 1


@pytest.mark.skipif(sys.platform != "win32", reason="Windows keeps a file that another program holds open")
def test_a_file_that_another_backup_is_writing_stays(tmp_path):
    path = tmp_path / "diagnoser-backup-2026-01-02-desktop.tar.age.0123abcd.tmp"
    with open(path, "wb") as fh:
        fh.write(b"x")
        fh.flush()
        os.utime(path, (1_700_000_000, 1_700_000_000))  # a long file is copied into it, slowly
        assert backup.clear_leftovers(tmp_path, "desktop") == 0 and path.exists()
    os.utime(path, (1_700_000_000, 1_700_000_000))
    assert backup.clear_leftovers(tmp_path, "desktop") == 1 and not path.exists()
