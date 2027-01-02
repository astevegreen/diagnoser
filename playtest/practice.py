"""The practice copy of the page: the real app in its normal mode, sealed off from the machine it runs on.

    python -m playtest.practice <world folder> <YYYY-MM-DDTHH:MM>

It prints one JSON line per window the app opens (`{"open": url, "kind": "app" | "tour"}`) and runs until the page is
stopped or the process is ended. `seal` closes these before the app starts:

- the config, records, cache and logs come from the world folder only;
- the keyring is a dictionary in world.json, never Windows Credential Manager;
- Gemini, RxNav, openFDA and DSLD are stand-ins, and this process opens no connection off this computer (the browser
  that prints the brief is a process of its own, with a local file that may load nothing);
- a backup folder typed on Setup must be one of the practice machine's;
- the disk reads as encrypted, and the date and time are the visit's.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

SILENT_SECONDS = 240  # how long the reading service stays away when a visit has that trouble
READ_SECONDS = 1.5  # how long the stand-in reader takes per call, so that progress screens are seen

KNOWN_DRUGS = {
    "atorvastatin": "83367", "lisinopril": "29046", "metformin": "6809", "levothyroxine": "10582", "omeprazole": "7646",
    "ferrous sulfate": "24947", "magnesium": "6574", "vitamin d": "11253", "famotidine": "4278", "furosemide": "4603",
    "bisoprolol": "19484", "sacubitril": "1656328", "valsartan": "69749", "ramipril": "35296", "spironolactone": "9997",
    "empagliflozin": "1545653", "apixaban": "1364430", "allopurinol": "519", "tamsulosin": "77492", "warfarin": "11289",
    "ibuprofen": "5640", "pantoprazole": "40790", "niacin": "7393", "carbidopa": "2019", "levodopa": "6375",
    "pramipexole": "746741", "amantadine": "620", "trihexyphenidyl": "10811", "entacapone": "60307", "simvastatin": "36567",
    "amlodipine": "17767", "clopidogrel": "32968", "colchicine": "2683", "sertraline": "36437", "tramadol": "10689",
    "sumatriptan": "37418", "labetalol": "6185", "folic acid": "4511", "canakinumab": "853491", "candesartan": "214354",
    "hydrochlorothiazide": "5487", "propranolol": "8787",
}


def _emit(url: str, kind: str) -> None:
    print(json.dumps({"open": url, "kind": kind}), flush=True)


def make_reader(world):
    """Answers for Gemini, from the replies written with the papers. It is a `GeminiTranscriber`, so the app checks for a
    missing key first, as it does for the real one."""
    from diagnoser import keystore
    from diagnoser.transcribe import KEY_REJECTED, UNAVAILABLE, FakeTranscriber, GeminiError, GeminiTranscriber
    from playtest.world import PRACTICE_KEY

    first: dict[str, float] = {}

    class Reader(GeminiTranscriber):
        def prepare(self):
            if not keystore.get_gemini_key():
                super().prepare()  # says that there is no key, in the app's own words
            # With one there is nothing to make ready: `seal` refuses a real client, and `transcribe` below judges the key.

        def transcribe(self, request):
            notes = world.notes()
            trouble = notes.get("trouble", [])
            if keystore.get_gemini_key() != PRACTICE_KEY or "key refused" in trouble:  # as Gemini answers a mistyped key
                raise GeminiError("the key was rejected (401)", KEY_REJECTED, 401)
            time.sleep(READ_SECONDS)
            if "no answer" in trouble:
                first.setdefault("asked", time.monotonic())
                if time.monotonic() - first["asked"] < SILENT_SECONDS:
                    raise GeminiError(UNAVAILABLE, UNAVAILABLE, 503)
            return FakeTranscriber(notes["replies"], model=self.model).transcribe(request)

    return Reader()


class Names:
    """Answers for RxNav, openFDA and DSLD: it knows the drugs in the stories, and finds nothing else."""

    def ingredients(self, name: str):
        name = name.lower().replace("co-careldopa", "carbidopa/levodopa")  # one medicine, two names
        return [{"rxcui": code, "name": k} for k, code in KNOWN_DRUGS.items() if re.search(rf"\b{k}", name)]

    def label(self, ingredient: str):
        return {}

    def ingredient(self, name: str):
        return {}


def _seal_network() -> None:
    import socket

    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def check(host) -> None:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise OSError("the practice copy has no internet")

    def local_connect(self, address):
        check(address[0])
        return connect(self, address)

    def local_connect_ex(self, address):
        check(address[0])
        return connect_ex(self, address)

    def local_getaddrinfo(host, *args, **kwargs):
        check(host)
        return getaddrinfo(host, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex = local_connect, local_connect_ex
    socket.getaddrinfo = local_getaddrinfo


def _seal_keyring(world) -> None:
    import keyring
    from keyring.backend import KeyringBackend

    lock = threading.Lock()

    class PracticeKeyring(KeyringBackend):
        priority = 1

        def get_password(self, service, username):
            return world.notes()["keyring"].get(f"{service}/{username}")

        def set_password(self, service, username, password):
            self._change(lambda keys: keys.update({f"{service}/{username}": password}))

        def delete_password(self, service, username):
            self._change(lambda keys: keys.pop(f"{service}/{username}", None))

        def _change(self, change):
            with lock:
                notes = world.notes()
                change(notes["keyring"])
                world.save(notes)

    keyring.set_keyring(PracticeKeyring())


def _seal_backup_folder(world) -> None:
    """The paths a person types. They are compared as text, so that a real drive or network folder isn't even looked at."""
    from diagnoser import page_restore, setup_actions
    from diagnoser.errors import UserError

    real, base = setup_actions.backup_folder, os.path.normcase(os.path.abspath(world.base))

    def backup_folder(ctx, cfg, raw_dest):
        typed = (raw_dest or "").strip()
        if typed and not os.path.normcase(os.path.abspath(typed)).startswith(base + os.sep):
            raise UserError("Enter an existing absolute folder path on an external disk.")
        return real(ctx, cfg, raw_dest)

    setup_actions.backup_folder = backup_folder  # its only readers are in that module
    any_path = page_restore.typed_path

    def typed_path(text):  # where a backup is, and the folder for its papers
        path = any_path(text)
        return path if path is not None and os.path.normcase(os.path.abspath(path)).startswith(base + os.sep) else None

    page_restore.typed_path = typed_path


def seal(world) -> None:
    """Replace everything that would reach past the world folder. Call it before serving."""
    from diagnoser import cli, gates, transcribe
    from diagnoser.config import Context

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the practice copy may not reach the real machine")

    os.environ.update(USERNAME="home", COMPUTERNAME="HOME-PC")  # never this machine's names
    _seal_network()
    _seal_keyring(world)
    _seal_backup_folder(world)
    transcribe._make_client = refuse
    Context.discover = classmethod(refuse)
    cli.make_transcriber = lambda: make_reader(world)
    cli.make_second_transcriber = lambda cfg: None
    cli.rxnav_client = cli.label_client = cli.dsld_client = Names
    gates.reader = lambda drives: {d: 1 for d in drives}


def _tour_window(ctx) -> None:
    """The guided tour as the real page starts it, but in this process and in the tester's own browser."""
    from diagnoser.fixtures import demo_fixtures
    from diagnoser.serve.page_base import ServeState
    from diagnoser.serve.launcher import Server, bind_local

    base = Path(tempfile.mkdtemp(prefix="tour-", dir=ctx.app_data))
    sock = bind_local()
    state = ServeState(ctx=demo_fixtures(base).ctx, port=sock.getsockname()[1], mode="fixtures", opener=lambda url: _emit(url, "tour"))
    state.demo_base = base
    Server(state, sock, ctx.local / "serve-fixtures.lock", "fixtures", start="/tour").run()


def main(argv: list[str]) -> int:
    base, start = Path(argv[0]).resolve(), datetime.fromisoformat(argv[1])
    from playtest import clock

    clock.install(start)
    from playtest.world import World

    world = World(base)
    if not world.notes_file.is_file():
        print("not a practice world", file=sys.stderr)
        return 2
    seal(world)
    from diagnoser.serve.page_base import ServeState
    from diagnoser.serve.launcher import Server, bind_local, lock_path, try_reopen

    ctx = world.context()
    if try_reopen(lock_path(ctx, False)):  # already running: it opens another window itself
        return 0
    sock = bind_local()
    state = ServeState(ctx=ctx, port=sock.getsockname()[1], mode="real", opener=lambda url: _emit(url, "app"))
    state.launch_tour = lambda: threading.Thread(target=_tour_window, args=(ctx,), daemon=True).start()
    Server(state, sock, lock_path(ctx, False), "real").run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
