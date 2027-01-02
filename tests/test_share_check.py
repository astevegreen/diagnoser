"""share-check: what must not be in the copy, what to review, and what history holds (PLAN §6 M6, §7 Share check).

Every repo here is made in tmp_path, from the synthetic fixtures' identities and cache.
"""

import gzip
import io
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FakeTTY, FileTree
from fastapi.testclient import TestClient

from diagnoser import fixtures, share_check
from diagnoser.errors import UserError
from diagnoser.serve.app import create_app
from diagnoser.serve.page_base import ServeState

REPO = Path(__file__).resolve().parents[1]
# Spelled in two parts: CI skips the tests for a docs-only change unless a test names the doc (tools/ci-docs-only.mjs),
# and these tests only plant a file of that name.
FOLLOW_UPS = "docs/follow-ups" + ".md"
USER, COMPUTER = "zorvexuser", "QUIXBOX-77"


def _git(repo, *args):
    proc = subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *args], check=True, capture_output=True)
    return proc.stdout.decode().strip()


class Share:
    """The fixture machine's repo as a git checkout, with a rebuilt cache to take health terms from."""

    def __init__(self, fx, start):
        """`start` is the first commit's checkout, `_first_commit`, written into the fixture repo."""
        self.fx, self.repo = fx, fx.ctx.repo
        start.write(self.repo)

    @classmethod
    def first_commit(cls, repo):
        """A new repo with this repo's .gitattributes and one source file, committed."""
        _git(repo, "init", "-q")
        shutil.copy(REPO / ".gitattributes", repo / ".gitattributes")
        cls.commit(SimpleNamespace(repo=repo), {"src/ok.py": "print('hello')\n"})

    def commit(self, files: dict, remove=()):
        for rel, text in files.items():
            path = self.repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        if files:
            _git(self.repo, "add", "-f", ".gitattributes", *files)
        if remove:
            _git(self.repo, "rm", "-q", *remove)
        _git(self.repo, "commit", "-qm", "x", "--no-verify", "--allow-empty")
        return _git(self.repo, "rev-parse", "HEAD")

    def check(self):
        return share_check.run(self.fx.ctx, self.fx.ctx.load(), user=USER, computer=COMPUTER)


@pytest.fixture(scope="module")
def _first_commit(tmp_path_factory):
    """The first commit made once, and its checkout and .git written into each test's repo: four git processes
    a test fewer. The fixture repo holds only .local/, which the first commit leaves alone."""
    repo = tmp_path_factory.mktemp("share-start")
    Share.first_commit(repo)
    return FileTree(repo)


@pytest.fixture
def share(fx, run, _first_commit, monkeypatch, tmp_path):
    """Git's own settings are the runner's, so a test never sees the real user name, email or remote owner."""
    empty = tmp_path / "empty-gitconfig"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    assert run(fx.ctx, "rebuild")[0] == 0
    return Share(fx, _first_commit)


def _found(hits):
    return {(h.kind, h.path) for h in hits}


def test_a_clean_copy_passes(share):
    rep = share.check()
    assert (rep.hard, rep.review, rep.history, rep.not_checked) == ([], [], [], [])
    assert rep.ok and rep.files == 2


# ---- hard fails ---------------------------------------------------------------------


def test_every_identifier_and_display_name_fails(share):
    """As listed, and in the other spellings a file could hold; one file each, so one miss shows."""
    spellings = [
        fixtures.OWNER, fixtures.OWNER_FORMER, fixtures.SPOUSE, fixtures.SPOUSE_FIRST, fixtures.SSN, fixtures.MRN, fixtures.MRN_2,
        fixtures.PHONE, fixtures.ADDRESS, fixtures.EMAIL, fixtures.SPOUSE_EMAIL, fixtures.PASSPORT,
        "quillon_testperson", "Quillon\nTestperson", "quillon%20testperson", "quillontestperson2", "Testperson, Quillon",
        "923 45 6789", "923_45_6789", "923\u201145\u20116789", "923\u00a045\u00a06789", "923 - 45 - 6789", "923-45-\n6789", "id923456789x",
        "555.0142", "zz88213",
    ]
    files = {f"docs/{i}.md": f"first line\nsee {text} here\n" for i, text in enumerate(spellings)}
    share.commit(files)
    rep = share.check()
    hits = [h for h in rep.hard if h.kind == share_check.IDENTIFIER]
    assert {h.path for h in hits} == set(files) and {h.line for h in hits} == {2} and not rep.ok


@pytest.mark.parametrize(
    "text", ["MRN_4417093", "MRN #4417093", "A*4417093", "4417093|22", "(000)  555  -  0142", "D:\\20232024", "000\u2013555\u20130142", "+1 (000) 555-0142",
             "O'Quill -- -- Zo", "\\\\srv\\share 1\\x"],
)
def test_a_string_always_matches_its_own_spelling(text):
    n = share_check.needle("k", text)
    assert share_check._search([n], "a", f"x {text} y".encode())


def test_a_short_string_does_not_match_inside_a_word_or_a_hash():
    assert not share_check._search([share_check.needle("k", "Abe")], "a", b"label 9abe4 babel")


def test_identifiers_only_in_profiles_toml_fail(share):
    toml = share.fx.data_root / "private" / "profiles.toml"
    text = toml.read_text(encoding="utf-8")
    toml.write_text(text.replace("[profiles.pa]", '[profiles.pa]\nbrief_name = "Thessaly Vorn"\nbirth_date = 1979-04-07', 1), encoding="utf-8")
    share.commit({"a.md": "Thessaly Vorn\n", "b.md": "born April 7, 1979\n", "c.md": "04/07/1979\n", "d.md": "1979-04-07\n", "e.md": "Apr 7, 1979"})
    assert {h.path for h in share.check().hard} == {"a.md", "b.md", "c.md", "d.md", "e.md"}


@pytest.mark.parametrize("value, found", [('"1979-04-07"', True), ('" 1979-04-07 "', True), ('"7 April 1979"', False), ("1979-04-07T00:00:00", False)])
def test_a_birth_date_written_another_way_is_searched_or_named_as_not_checked(share, value, found):
    toml = share.fx.data_root / "private" / "profiles.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace("[profiles.pa]", f"[profiles.pa]\nbirth_date = {value}", 1), encoding="utf-8")
    share.commit({"b.md": "born April 7, 1979\n"})
    rep = share.check()
    assert [h.path for h in rep.hard] == (["b.md"] if found else [])
    assert any("birth date" in x for x in rep.not_checked) is not found
    assert not any("1979" in x for x in rep.not_checked)


def test_other_encodings_and_numbers_stored_whole_are_still_found(share):
    private = share.fx.data_root / "private"
    (private / "identities.json").write_text(
        '{"profiles": {"pa": {"names": ["Zoë Quillfeather"], "identifiers": [4417093], "phones": ["+1 212 555 0187"],'
        ' "addresses": ["77 Larkmoor Row, Sampleton, ZZ 00000"]}}}', encoding="utf-8")
    (private / "import_key.txt").write_text("0f0f0f0f0f0f0f0f0f0f\n", encoding="utf-8")
    share.commit({
        "utf16.txt": "Zoë Quillfeather".encode("utf-16"), "cp1252.txt": "Zoë Quillfeather".encode("cp1252"),
        "escaped.json": '"Zo\\u00eb Quillfeather"', "nfd.txt": "Zoë Quillfeather", "number.txt": "4417093",
        "phone.txt": "(212) 555-0187", "street.txt": "77 Larkmoor Row", "key.txt": "0f0f0f0f0f0f0f0f0f0f",
        "zoë quillfeather.txt": "x",
    })
    hits = [h for h in share.check().hard if h.kind == share_check.IDENTIFIER]
    assert {h.path for h in hits} == {
        "utf16.txt", "cp1252.txt", "escaped.json", "nfd.txt", "number.txt", "phone.txt", "street.txt", "key.txt", "zoë quillfeather.txt"}
    assert [h.line for h in hits if h.path == "zoë quillfeather.txt"] == [None]


def test_every_machine_toml_value_fails(share):
    cfg = share.fx.ctx.load()
    cfg.extra_denied = [share.fx.base / "extra denied"]
    cfg.exclude = [share.fx.base / "skipped here"]
    cfg.backup_recipients = ["age1examplerecipient"]
    cfg.agent_settings.confirmed_at = "2026-11-29T12:34:56+00:00"
    share.fx.ctx.save(cfg)
    values = [cfg.data_root, cfg.genome_reports, *cfg.raw_roots.values(), *cfg.extra_denied, *cfg.exclude]
    files = {f"v{i}.md": f"see {str(v).replace(chr(92), '/')}/x\n" for i, v in enumerate(values)}
    files |= {"age.md": "age1examplerecipient", "ts.md": "2026-11-29T12:34:56+00:00", "escaped.py": repr(str(cfg.data_root))}
    share.commit(files)
    assert {p for k, p in _found(share.check().hard) if k == share_check.MACHINE_VALUE} == set(files)


@pytest.mark.plants_files
def test_user_name_home_path_and_machine_names_fail(share):
    cfg = share.fx.ctx.load()
    cfg.machine_id = "glimmerbox"
    share.fx.ctx.save(cfg)
    other = share.fx.data_root / "events" / "pa" / "2026-11" / "attic-pc-2026-11-30 (1).jsonl"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("", encoding="utf-8")
    share.commit({
        "user.md": f"ask {USER}", "home.md": str(share.fx.ctx.home), "box.md": "quixbox-77", "id.md": "on glimmerbox", "other.md": "attic-pc",
        "default.md": "the desktop and the laptop",
    })
    found = _found(share.check().hard)
    assert {
        (share_check.USER_NAME, "user.md"), (share_check.HOME, "home.md"), (share_check.MACHINE_NAME, "box.md"),
        (share_check.MACHINE_NAME, "id.md"), (share_check.MACHINE_NAME, "other.md"),
    } == found


def test_data_files_and_local_fail(share):
    share.commit({
        "labs.pdf": b"%PDF-1.7", "renamed.txt": b"%PDF-1.7", ".local/machine2.toml": "x", "verified/pa/x.json": "{}",
        "cache.bin": b"SQLite format 3\0", ".agents/hooks.json": "{}",
    })
    rep = share.check()
    assert {p for k, p in _found(rep.hard) if k == share_check.DATA_FILE} == {
        "labs.pdf", "renamed.txt", ".local/machine2.toml", "verified/pa/x.json", "cache.bin", ".agents/hooks.json"}


def _zip(member: str, text: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(member, text)
    return buf.getvalue()


def test_an_archive_fails_and_its_members_are_searched(share):
    """A zip or gzip file is a data file, and what it holds, names included, is searched (PRV-5)."""
    share.commit({
        "notes/export.zip": _zip(f"{fixtures.OWNER}.txt", f"Dear {fixtures.OWNER},\nresult 5.4 mmol/L\n" * 20),
        "notes/letter.txt.gz": gzip.compress((f"Dear {fixtures.OWNER},\n" * 20).encode(), mtime=0),
    })
    rep = share.check()
    assert not rep.ok
    assert {("notes/export.zip", "data file, by its content (a zip archive)"),
            ("notes/letter.txt.gz", "data file, by its content (a gzip archive)")} <= {(h.path, h.term) for h in rep.hard}
    member = f"notes/export.zip:{fixtures.OWNER}.txt"
    assert {(h.path, h.line) for h in rep.hard if h.kind == share_check.IDENTIFIER} >= {
        (member, None), (member, 1), ("notes/letter.txt.gz:letter.txt", 1)}


def test_an_archive_is_read_only_up_to_the_cap(monkeypatch):
    monkeypatch.setattr(share_check, "MAX_INSIDE", 100)
    big = b"z" * 5000
    [(name, body)] = share_check._inside("a/b.txt.gz", gzip.compress(big))
    assert (name, body) == ("b.txt", b"z" * 100)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("one.txt", big)
        z.writestr("two.txt", big)
    assert share_check._inside("a.zip", buf.getvalue()) == [("one.txt", b"z" * 100), ("two.txt", b"")]


def test_a_member_that_cannot_be_read_leaves_the_others_searched():
    """An encrypted member is searched by its name; the members after it are searched in full."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("locked.txt", "secret")
        z.writestr(f"{fixtures.OWNER}.txt", "x")
        z.writestr("after.txt", f"Dear {fixtures.OWNER}\n")
    data = bytearray(buf.getvalue())
    data[6] |= 1  # the first member's local header and central record say it is encrypted
    data[data.index(b"PK\x01\x02") + 8] |= 1
    assert share_check._inside("a.zip", bytes(data)) == [
        ("locked.txt", b""), (f"{fixtures.OWNER}.txt", b"x"), ("after.txt", f"Dear {fixtures.OWNER}\n".encode())]
    hits = share_check._scan([share_check.needle(share_check.IDENTIFIER, fixtures.OWNER)], "a.zip", bytes(data))
    assert {(h.path, h.line) for h in hits if ":" in h.path} == {(f"a.zip:{fixtures.OWNER}.txt", None), ("a.zip:after.txt", 1)}


def test_images_and_a_pdf_with_bytes_before_its_header_fail(share):
    """A scan is a data file by its first bytes, whatever its name (PRV-5)."""
    share.commit({
        "docs/img/scan-page-1.png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + b"\x00" * 64,
        "docs/img/scan-page-2.jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 64,
        "docs/img/scan-page-3.heic": b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64,
        "notes/scan": b"\x00\x00junk\n%PDF-1.7\n1 0 obj\n<< /Filter /FlateDecode >>\nstream\n\x78\x9c\x00\x01endstream\n%%EOF\n",
    })
    rep = share.check()
    assert {p for k, p in _found(rep.hard) if k == share_check.DATA_FILE} == {
        "docs/img/scan-page-1.png", "docs/img/scan-page-2.jpg", "docs/img/scan-page-3.heic", "notes/scan"}
    assert not rep.ok


def test_any_other_file_that_is_not_text_fails_unless_the_repo_ships_it(share, monkeypatch):
    share.commit({"x.bin": b"\x00\x01", "utf16.txt": "plain words\n".encode("utf-16"), "quote.md": "A PDF starts `%PDF-1.7`.\n"})
    rep = share.check()
    assert _found(rep.hard) == {(share_check.BINARY, "x.bin")} and not rep.ok
    monkeypatch.setattr(share_check, "SHIPPED_BINARIES", frozenset({"x.bin"}))
    assert share.check().ok


def test_the_shipped_list_names_only_what_the_repo_ships():
    """Every file in this repo's own share is text and isn't data: a binary added later needs a line in the list."""
    files = share_check._archive(REPO)
    assert [(p, h.kind) for p, data in files.items() for h in share_check._data_file(p, data)] == []
    assert share_check.SHIPPED_BINARIES <= set(files)


def test_diagnoser_data_fails_by_its_shape_under_any_name(share):
    """A record, an event or a run saved under another name is a data file by its keys (PRV-6)."""
    record = {"doc_id": "0123456789abcdef", "profile": "pa", "revision": 1, "doc_date": "2026-01-02",
              "results": [{"analyte_raw": "Zorvex index", "value_raw": "5.4", "unit_raw": "mmol/L"}]}
    hand_event = {"kind": "regimen_added", "profile": "pa", "machine": "desktop", "ts": "2026-01-02T00:00:00Z"}
    event = {"id": "ev-0123456789abcdef", "ts": "2026-01-02T00:00:00Z", "kind": "regimen_added", "item": {"name": "Zorvexil"}}
    run = {"run_id": "20260102T000000Z-abc123", "context_hash": "f" * 64}
    share.commit({
        "notes/record.json": json.dumps(record), "notes/events.txt": f"{json.dumps(hand_event)}\n{json.dumps(event)}\n",
        "notes/event.log": json.dumps(event), "notes/wrapped.json": json.dumps({"rows": [run]}),
        "notes/ps.json": json.dumps(record).encode("utf-16"),
        # Not Diagnoser's shape: other JSON, and a record written as code.
        "notes/other.json": json.dumps({"doc_id": "x", "kind": "y"}), "src/rec.py": f"RECORD = {json.dumps(record)}\n",
    })
    rep = share.check()
    assert {p for k, p in _found(rep.hard) if k == share_check.DATA_FILE} == {
        "notes/record.json", "notes/events.txt", "notes/event.log", "notes/wrapped.json", "notes/ps.json"}
    assert not rep.ok


def test_planning_docs_stay_out_of_the_archive_and_fail_if_they_get_in(share):
    share.commit({"PLAN.md": "p\n", "docs/plans/a.md": "p\n", "docs/owner/b.md": "p\n", FOLLOW_UPS: "p\n",
                  "docs/plans-kept.md": "p\n"})
    rep = share.check()
    assert rep.ok and rep.files == 3
    share.commit({".gitattributes": "# no export-ignore lines\n"})
    assert _found(share.check().hard) == {(share_check.PLANNING_DOC, p)
                                          for p in ("PLAN.md", "docs/plans/a.md", "docs/owner/b.md", FOLLOW_UPS)}


def _set_identity(share, name="Quillan Frobisher", email="someone@example.org", url="https://example.org/example-handle/repo.git"):
    for key, value in (("user.name", name), ("user.email", email), ("remote.origin.url", url)):
        subprocess.run(["git", "-C", str(share.repo), "config", key, value], check=True, capture_output=True)


def test_the_git_user_email_and_origin_owner_fail_by_kind_only(share):
    _set_identity(share)
    share.commit({"a.md": "by EXAMPLE-handle", "b.md": "mail someone@Example.org", "c.md": "by quillan frobisher", "d.md": "fine"})
    rep = share.check()
    assert _found(rep.hard) == {(share_check.GIT_OWNER, "a.md"), (share_check.GIT_EMAIL, "b.md"), (share_check.GIT_NAME, "c.md")}
    assert not any("handle" in line.lower() or "example.org" in line.lower() for line in share_check.summary_lines(rep))


def test_git_values_that_are_not_set_or_not_a_remote_are_skipped(share):
    _set_identity(share, name="", email="", url="C:/work/example-handle")
    share.commit({"a.md": "example-handle, someone@example.org"})
    assert _found(share.check().hard) == set()
    assert [share_check._origin_owner(u) for u in (
        "git@example.org:example-handle/repo.git", "ssh://git@example.org/example-handle/repo", "file:///example-handle/repo")] == [
        "example-handle", "example-handle", ""]


@pytest.mark.parametrize("url, owner", [
    ("alias:example-handle/repo.git", "example-handle"), ("gh:example-handle/repo", "example-handle"),
    ("https://example.org/repo.git", ""), ("https://example.org/", ""), ("alias:repo.git", ""), ("C:/example-handle/repo", ""),
    ("https://example.org/a/example-handle/repo.git", "example-handle"), ("", ""),
])
def test_the_origin_owner_is_the_segment_before_the_repo(url, owner):
    assert share_check._origin_owner(url) == owner


def test_a_short_git_user_name_is_for_review_not_a_hard_fail(share):
    _set_identity(share, name="Zq", email="", url="")
    share.commit({"a.md": "by zq"})
    rep = share.check()
    assert _found(rep.hard) == set() and _found(rep.review) == {(share_check.SHORT_GIT_NAME, "a.md")}


def test_a_claude_folder_stays_out_of_the_archive_and_fails_if_it_gets_in(share):
    share.commit({".claude/settings.json": "{}", ".claude/agents/a.md": "x", "AGENTS.md": "rules\n", ".agents/rules.md": "x"})
    rep = share.check()
    assert rep.ok and rep.files == 4
    share.commit({".gitattributes": "# no export-ignore lines\n"})
    assert {p for k, p in _found(share.check().hard) if k == share_check.PLANNING_DOC} == {".claude/settings.json", ".claude/agents/a.md"}


def test_it_reads_the_commit_not_the_working_folder(share):
    (share.repo / "untracked.md").write_text(fixtures.OWNER, encoding="utf-8")
    (share.repo / "src" / "ok.py").write_text(fixtures.OWNER, encoding="utf-8")
    assert share.check().ok


# ---- for review ---------------------------------------------------------------------


def test_health_terms_from_the_cache_are_listed_for_review(share):
    import sqlite3

    with sqlite3.connect(share.fx.ctx.cache_db) as conn:
        pid = conn.execute("SELECT min(profile_id) FROM profiles").fetchone()[0]
        for table, column, value in (
            ("issues", "title", "Left glorbosis flare"), ("conditions", "label", "Wibblitis, chronic"), ("allergies", "substance", "Snarkberry"),
            ("regimen_items", "name_entered", "Fenwidol 20"),
        ):
            _insert(conn, table, column, value, pid)
        conn.execute("UPDATE regimen_items SET rxcui_ingredients = ?", ('[{"name": "quandrine", "rxcui": "1"}]',))
    share.commit({
        "issue.md": "a left glorbosis flare", "word.md": "glorbosis", "condition.md": "wibblitis chronic", "allergen.md": "snarkberry",
        "item.md": "Fenwidol 20", "ingredient.md": "Quandrine", "fine.md": "left",
    })
    rep = share.check()
    assert rep.ok  # for the owner to judge, never a hard fail
    whole = {p for k, p in _found(rep.review) if k == share_check.HEALTH}
    assert whole == {"issue.md", "condition.md", "allergen.md", "item.md", "ingredient.md"}
    assert (share_check.HEALTH_WORD, "word.md") in _found(rep.review)
    assert not any(p == "fine.md" for _, p in _found(rep.review))


@pytest.mark.parametrize(("table", "column", "label"), [
    ("hypotheses", "label", "Suspected plorvish syndrome"),  # a suspected condition
    ("exclusions", "match_label", "Ruled-out quorvane palsy"),  # a ruled-out one
])
def test_differential_labels_are_listed_for_review(share, table, column, label):
    """A suspected or ruled-out condition is health information too."""
    import sqlite3

    with sqlite3.connect(share.fx.ctx.cache_db) as conn:
        pid = conn.execute("SELECT min(profile_id) FROM profiles").fetchone()[0]
        _insert(conn, table, column, label, pid)
    share.commit({"planted.md": label.lower(), "word.md": label.split()[1]})
    rep = share.check()
    assert rep.ok
    assert {(share_check.HEALTH, "planted.md"), (share_check.HEALTH_WORD, "word.md")} <= _found(rep.review)


def _insert(conn, table, column, value, pid):
    """One row with `value` in `column`, and a filler in every other column that may not be empty."""
    row = {}
    for _, name, kind, notnull, default, pk in conn.execute(f"PRAGMA table_info({table})"):
        if name == column:
            row[name] = value
        elif name == "profile_id":
            row[name] = pid
        elif (notnull and default is None) or pk:
            row[name] = 900 if "INT" in kind.upper() else "[]"
    conn.execute("PRAGMA ignore_check_constraints = ON")
    conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", list(row.values()))


def test_name_parts_and_raw_file_names_are_for_review(share):
    share.commit({"part.md": "Testperson", "raw.md": "open Scanned referral now", "folder.md": fixtures.HOUSEHOLD_FOLDER})
    rep = share.check()
    assert rep.ok
    assert {(share_check.NAME_PART, "part.md"), (share_check.RAW_NAME, "raw.md"), (share_check.RAW_NAME, "folder.md")} <= _found(rep.review)


# ---- history --------------------------------------------------------------------------


def test_an_identifier_only_in_an_old_commit_is_listed_under_history(share):
    planted = share.commit({"src/ok.py": f"# {fixtures.OWNER}\n"})
    share.commit({"src/ok.py": "print('hello')\n"})
    rep = share.check()
    assert rep.ok
    assert [(h.kind, h.path, h.line, h.commit) for h in rep.history] == [(share_check.IDENTIFIER, "src/ok.py", 1, planted)]


def test_deleted_data_files_other_branches_and_merges_are_history_too(share):
    main = _git(share.repo, "branch", "--show-current")
    added = share.commit({"old.pdf": b"%PDF-1.7"})
    share.commit({}, remove=["old.pdf"])
    _git(share.repo, "switch", "-qc", "side")
    side = share.commit({"side.md": fixtures.SSN})
    share.commit({}, remove=["side.md"])
    _git(share.repo, "switch", "-q", main)
    share.commit({"b.md": "x"})
    _git(share.repo, "merge", "-q", "--no-ff", "--no-commit", "side")
    merged = share.commit({"evil.md": fixtures.PASSPORT})  # added by the merge commit itself
    share.commit({}, remove=["evil.md"])
    rep = share.check()
    assert rep.ok
    assert {(h.path, h.commit) for h in rep.history} == {("old.pdf", added), ("side.md", side), ("evil.md", merged)}


def test_archives_shaped_data_and_binaries_in_an_old_commit_are_history(share):
    """The rules for the copy hold in history: an archive's members, Diagnoser's data by shape, a binary."""
    files = {
        "notes/a.zip": _zip(f"{fixtures.OWNER}.txt", f"Dear {fixtures.OWNER}\n"),
        "notes/record.txt": json.dumps({"doc_id": "0123456789abcdef", "revision": 1}),
        "notes/x.bin": b"\x00\x01",
    }
    planted = share.commit(files)
    share.commit({}, remove=list(files))
    rep = share.check()
    assert rep.ok and {h.commit for h in rep.history} == {planted}
    member = f"notes/a.zip:{fixtures.OWNER}.txt"
    # The zip's own bytes hold its member names in clear, so it may also be hit as a file; its members must be.
    assert {(h.kind, h.path, h.line) for h in rep.history} >= {
        (share_check.DATA_FILE, "notes/a.zip", None), (share_check.IDENTIFIER, member, None), (share_check.IDENTIFIER, member, 1),
        (share_check.DATA_FILE, "notes/record.txt", None), (share_check.BINARY, "notes/x.bin", None)}


def test_a_planning_doc_in_the_repo_is_history_not_a_hard_fail(share):
    commit = share.commit({"PLAN.md": fixtures.OWNER})
    rep = share.check()
    assert rep.ok and [(h.path, h.commit) for h in rep.history] == [("PLAN.md", commit)]


# ---- never clean by accident ------------------------------------------------------------


def test_what_could_not_be_checked_is_never_clean(share):
    private = share.fx.data_root / "private"
    share.fx.ctx.cache_db.unlink()
    (private / "identities.json").write_text('{"version": 1, "profiles": {}}', encoding="utf-8")
    (private / "profiles.toml").write_text("", encoding="utf-8")
    (share.repo / ".git" / "shallow").write_text(_git(share.repo, "rev-parse", "HEAD") + "\n", encoding="utf-8")
    rep = share.check()
    assert not rep.hard and not rep.ok
    assert [n.split(" (")[0] for n in rep.not_checked] == ["all of the history", "identifiers", "display names", "health terms"]


def test_unreadable_private_files_and_a_missing_checkout_stop_it(share, fx):
    (fx.data_root / "private" / "identities.json").write_text("{", encoding="utf-8")
    with pytest.raises(UserError, match="identities.json"):
        share.check()
    nested = share.repo / "inner"
    nested.mkdir()
    fx.ctx.repo = nested
    with pytest.raises(UserError, match="top of its own git checkout"):
        share.check()


# ---- output and the page ----------------------------------------------------------------


def _plant(share):
    old = share.commit({"notes Averlyn.md": "\n".join(fixtures.PLANTED) + f"\n{USER} {COMPUTER} {share.fx.data_root}\npenicillin\n"})
    return old, share.commit({"src/ok.py": "x = 1\n"}, remove=["notes Averlyn.md"]), share.commit({"again.md": "\n".join(fixtures.PLANTED)})


def test_the_command_prints_only_counts_and_commit_hashes(share, run, monkeypatch):
    old, _, head = _plant(share)
    monkeypatch.setenv("USERNAME", USER)
    monkeypatch.setenv("COMPUTERNAME", COMPUTER)
    monkeypatch.setattr(sys, "stdin", FakeTTY())
    code, out, err = run(share.fx.ctx, "share-check")
    assert code == 1
    assert old[:12] in out and head[:12] in out and "in 1 commit(s)" in out
    low = (out + err).lower()
    for s in [*share.fx.planted, USER, COMPUTER, str(share.fx.base), "penicillin", "again.md", ".md", "src/"]:
        assert s.lower() not in low, s


def test_the_command_runs_only_in_a_terminal(share, run, monkeypatch):
    import io

    monkeypatch.setattr(share_check, "run", lambda *a, **k: pytest.fail("it ran"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    code, out, err = run(share.fx.ctx, "share-check")
    assert code == 2 and "your own terminal" in err


def test_the_command_refuses_on_a_portable_machine_without_bitlocker(portable_fx, run, monkeypatch):
    monkeypatch.setattr(sys, "stdin", FakeTTY())
    assert run(portable_fx.ctx, "share-check")[0] == 3


def test_the_page_shows_the_details_and_keeps_nothing(share):
    old, *_ = _plant(share)
    origin = "http://127.0.0.1:54321"
    client = TestClient(create_app(ServeState(ctx=share.fx.ctx, port=54321, mode="fixtures")), base_url=origin, follow_redirects=False)
    before = {p: p.stat().st_mtime_ns for p in share.fx.base.rglob("*") if p.is_file() and ".git" not in p.parts}
    assert client.post("/share-check").status_code == 403  # no Origin
    r = client.post("/share-check", headers={"Origin": origin})
    assert r.status_code == 200 and "<script" not in r.text
    assert fixtures.OWNER in r.text and "again.md" in r.text and "notes Averlyn.md" in r.text and old[:12] in r.text
    assert fixtures.OWNER not in client.get("/share-check").text.split("<main", 1)[1]
    assert 'href="/share-check"' in client.get("/records").text
    assert before == {p: p.stat().st_mtime_ns for p in share.fx.base.rglob("*") if p.is_file() and ".git" not in p.parts}


def test_the_page_says_why_it_cannot_run(fx):
    origin = "http://127.0.0.1:54321"
    client = TestClient(create_app(ServeState(ctx=fx.ctx, port=54321, mode="fixtures")), base_url=origin)
    r = client.post("/share-check", headers={"Origin": origin})
    assert r.status_code == 422 and "Not checked" in r.text and str(fx.base) not in r.text
