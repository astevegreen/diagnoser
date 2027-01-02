"""Shared fixtures. Everything runs against synthetic data in pytest's tmp_path."""

from __future__ import annotations

import copy
import dataclasses
import html
import io
import os
import re
import sys
from pathlib import Path

import pytest

from event_kinds import why_not

from diagnoser import events

_append = events.append


def _append_known(root, profile, machine, event):
    """Every entry a test writes is of a listed kind, and holds words only where the list says so. Put in place before any
    module that takes `append` by name is imported."""
    if wrong := why_not(event):
        pytest.fail(wrong, pytrace=False)
    return _append(root, profile, machine, event)


events.append = _append_known

from diagnoser import gates, inventory, rebuild
from diagnoser.config import Context
from diagnoser.fixtures import Fixture, build_fixtures
from diagnoser.layout import check_layout

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def bitlocker(monkeypatch):
    """Fake BitLocker readings. Call it with a value (default 2, "off") or a dict by drive."""

    def set_value(value=2):
        def reader(drives):
            if isinstance(value, dict):
                return {d: value.get(d) for d in drives}
            return {d: value for d in drives}

        monkeypatch.setattr(gates, "reader", reader)

    set_value(2)
    return set_value


class FileTree:
    """A folder's files and empty-or-leaf folders, held in memory, to write again elsewhere."""

    def __init__(self, base: Path, skip=()):
        self.base, self.dirs, self.files = base, [], []
        for root, dirs, files in os.walk(base):
            here = Path(root)
            if not dirs:
                self.dirs.append(here.relative_to(base))
            for name in files:
                if here / name not in skip:
                    self.files.append((here.relative_to(base) / name, (here / name).read_bytes()))

    def write(self, base: Path) -> None:
        for rel in self.dirs:
            os.makedirs(base / rel, exist_ok=True)
        for rel, data in self.files:
            with open(base / rel, "wb") as f:
                f.write(data)


def _rebase(value, old: Path, new: Path):
    if isinstance(value, Path):
        return new / value.relative_to(old) if value.is_relative_to(old) else value
    if isinstance(value, dict):
        return {k: _rebase(v, old, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_rebase(v, old, new) for v in value]
    return value


class _FixtureTemplate:
    """`build_fixtures` once per worker, then its tree written again for each test.

    Building wrote each file through the app's own writers (atomic replace, a hash of each raw PDF, a mkdir per
    level); writing the finished tree back takes about half the time, and file creation was most of a test's setup.
    The tree is the same bytes, folders and names; machine.toml is saved from the config with its paths moved,
    as `build_fixtures` saves it. Each test gets its own copy of the config, and of `files`."""

    def __init__(self, base: Path, **kwargs):
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(os, "fsync", lambda fd: None)
            self.fx = build_fixtures(base, **kwargs)
        self.tree = FileTree(base, skip={self.fx.ctx.machine_toml})

    def write(self, base: Path) -> Fixture:
        old = self.fx.base
        self.tree.write(base)
        cfg = copy.deepcopy(self.fx.cfg)
        for f in dataclasses.fields(cfg):
            setattr(cfg, f.name, _rebase(getattr(cfg, f.name), old, base))
        ctx = Context(repo=base / "repo", app_data=base / "appdata", home=base / "home")
        ctx.save(cfg)
        return Fixture(base=base, ctx=ctx, cfg=cfg, files=_rebase(self.fx.files, old, base))


# Session-scoped, so each template is built before any test's own fixtures and monkeypatches are in place.
@pytest.fixture(scope="session")
def _fx_template(tmp_path_factory):
    return _FixtureTemplate(tmp_path_factory.mktemp("fx-template") / "fx")


@pytest.fixture(scope="session")
def _portable_fx_template(tmp_path_factory):
    return _FixtureTemplate(tmp_path_factory.mktemp("fx-template") / "fx", machine_id="laptop", portable=True)


def _only_known_files(request, root: Path) -> None:
    """Fail a test whose data folder ends with a file or folder that `layout.py` doesn't know (ARCHITECTURE 4.7): on a real
    computer, that would stop the next rebuild. `plants_files` tests put one there on purpose, or leave a write cut short."""
    if not request.node.get_closest_marker("plants_files"):
        if unknown := check_layout(root).unexpected:
            pytest.fail(f"layout.py doesn't know these in the data folder (ARCHITECTURE 4.7): {unknown}", pytrace=False)


@pytest.fixture
def fx(request, tmp_path, bitlocker, _fx_template):
    made = _fx_template.write(tmp_path / "fx")
    root = made.data_root
    yield made
    _only_known_files(request, root)


@pytest.fixture
def portable_fx(request, tmp_path, bitlocker, _portable_fx_template):
    made = _portable_fx_template.write(tmp_path / "fx")
    root = made.data_root
    yield made
    _only_known_files(request, root)


@pytest.fixture(autouse=True)
def no_disk_flush(request, monkeypatch):
    """Don't wait for the disk: the flushes only matter after a power cut, and they took most of the suite's time.
    The cache's schema runs as one transaction per statement, so each `run_rebuild` waited for every one of them.
    What is written, and in which order, stays the same. `real_disk_flush` tests keep the real flushes."""
    if request.node.get_closest_marker("real_disk_flush"):
        return
    monkeypatch.setattr(os, "fsync", lambda fd: None)
    build = rebuild.build

    def build_unflushed(conn, root, *args, **kwargs):
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA journal_mode = MEMORY")  # neither setting is stored in the file
        return build(conn, root, *args, **kwargs)

    monkeypatch.setattr(rebuild, "build", build_unflushed)


@pytest.fixture(autouse=True)
def clinic_authors(request, monkeypatch):
    """A file nobody gave an author counts as a clinic's, so a test about reading documents needn't say it each time.
    The `asks_author` tests keep the real rule: such a file is never sent (sending.py)."""
    if request.node.get_closest_marker("asks_author"):
        return
    real = inventory.Entry.from_json.__func__

    def from_json(cls, doc_id, v):
        entry = real(cls, doc_id, v)
        entry.author = entry.author or "provider"
        return entry

    monkeypatch.setattr(inventory.Entry, "from_json", classmethod(from_json))


def pressed(client, **choices) -> dict[str, str]:
    """What the New papers page's form sends when its button is pressed: its hidden fields, and the owner's `choices`."""
    page = client.get("/setup/run/extract", params={k: v for k, v in choices.items() if k in ("file_type", "batch_limit", "text_as_note")}).text
    page = re.sub(r'<section id="send-again".*?</section>', "", page, flags=re.DOTALL)  # its button is another form
    return {n: html.unescape(v) for n, v in re.findall(r'name="(shown_\w+)" value="([^"]*)"', page)} | choices


@pytest.fixture
def steady_day(monkeypatch):
    """The app's clock is the one of `steady_clock.py`, which never passes midnight; that file says how to use it."""
    import steady_clock

    for module, name, stand_in in steady_clock.places():
        monkeypatch.setattr(module, name, stand_in)


@pytest.fixture
def no_battery(monkeypatch):
    from diagnoser import winsys

    monkeypatch.setattr(winsys, "has_battery", lambda: False)


class FakeTTY(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def run(capsys):
    """Run the CLI in-process against a context; returns (code, stdout, stderr)."""
    from diagnoser.cli import main

    def _run(ctx, *argv):
        code = main(list(argv), ctx=ctx)
        cap = capsys.readouterr()
        return code, cap.out, cap.err

    return _run


def confirm_settings(fx):
    cfg = fx.ctx.load()
    cfg.agent_settings.claude_training_off = True
    cfg.agent_settings.antigravity_telemetry_off = True
    cfg.agent_settings.confirmed_at = "2026-11-29T12:00:00+00:00"
    fx.ctx.save(cfg)


@pytest.fixture(autouse=True)
def no_real_transcriber(monkeypatch):
    """No test may reach Gemini: building a real client fails. Tests pass their own fake client."""
    from diagnoser import transcribe

    def refuse(api_key):
        raise AssertionError("a test tried to build the real Gemini client")

    monkeypatch.setattr(transcribe, "_make_client", refuse)


@pytest.fixture(autouse=True)
def no_real_keyring(monkeypatch):
    """No test sees this computer's own key store, so none passes only where a reader key is saved. It starts empty;
    `reader_key` saves a made-up key in it."""
    import types

    from diagnoser import keystore

    store: dict[tuple[str, str], str] = {}
    kr = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, v: store.__setitem__((s, a), v),
        get_keyring=lambda: object(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    return store


@pytest.fixture
def reader_key(no_real_keyring):
    """A reader key is saved, so the New papers page offers to send."""
    from diagnoser import keystore

    no_real_keyring[(keystore.SERVICE, keystore.ACCOUNT)] = "synthetic-key-for-tests-only"


class _NoWordsEngine:
    name = "no-words"

    def version(self):
        return "0"

    def read(self, png):
        return []


@pytest.fixture(autouse=True)
def fast_local_engine(monkeypatch):
    """`extract`'s default local engine reads nothing, so a full run doesn't spend seconds per scan in RapidOCR.
    Tests of the real engine construct `ocr.RapidOCREngine()` themselves."""
    from diagnoser import extract

    monkeypatch.setattr(extract, "make_engine", _NoWordsEngine)


def _part(text: str) -> tuple[int, int]:
    """`2/3` as (2, 3)."""
    m = re.fullmatch(r"(\d+)/(\d+)", text)
    if not m or not 1 <= int(m[1]) <= int(m[2]):
        raise pytest.UsageError(f"--part takes K/N with K from 1 to N, not {text!r}")
    return int(m[1]), int(m[2])


def pytest_addoption(parser):
    parser.addoption("--part", type=_part, metavar="K/N", help="run only the Kth of N equal parts of the tests (CI runs all N side by side)")


def in_part(tests: list[tuple[str, bool]], k: int, n: int) -> set[str]:
    """The ids that part `k` of `n` runs, from every test's (id, is it slow). Dealt out like cards, the slow ones on
    their own, so each part gets its share of the real-Edge prints. Sorted by id first, so every machine deals alike."""
    return {i for slow in (False, True) for i in sorted(i for i, s in tests if s is slow)[k - 1 :: n]}


def pytest_collection_modifyitems(config, items):
    """With `--part`, keep only that part. Under xdist, run the `slow` tests last.

    Each starts a real program (Edge, RapidOCR, a Python process) that slows down several times over while the
    other workers keep the machine busy: in file order, three real-Edge prints took three minutes on one worker and
    set the suite's wall time. Last, they run as the other workers finish. Every worker sorts the same way, as
    xdist requires; a run without `-n` keeps file order."""
    if part := config.getoption("--part"):
        mine = in_part([(item.nodeid, item.get_closest_marker("slow") is not None) for item in items], *part)
        config.hook.pytest_deselected(items=[item for item in items if item.nodeid not in mine])
        items[:] = [item for item in items if item.nodeid in mine]
    if int(os.environ.get("PYTEST_XDIST_WORKER_COUNT") or 1) < 2:
        return
    slow = [item for item in items if item.get_closest_marker("slow")]
    items[:] = [item for item in items if not item.get_closest_marker("slow")] + slow


def drawn(root, doc_id: str, profile: str = "pa") -> dict[str, str]:
    """What Review's forms post beside the fields: which record the page was drawn from."""
    from diagnoser import review

    return {"drawn_from": review.record_hash(review.load(root, profile, doc_id)["record"])}
