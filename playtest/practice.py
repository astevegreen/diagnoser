"""The practice copy of the page: the real app in its normal mode, sealed off from the machine it runs on.

    python -m playtest.practice <world folder> <YYYY-MM-DD>

It prints one JSON line per window the app opens (`{"open": url, "kind": "app" | "tour"}`) and runs until the page is
stopped or the process is ended. `seal` closes these before the app starts:

- the config, records, cache and logs come from the world folder only;
- the keyring is a dictionary in world.json, never Windows Credential Manager;
- Gemini, RxNav, openFDA and DSLD are stand-ins, and this process opens no connection off this computer;
- the disk reads as encrypted, and the date is the visit's.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from datetime import date
from pathlib import Path

READ_SECONDS = 1.5  # how long the stand-in reader takes per call, so that progress screens are seen

KNOWN_DRUGS = {
    "atorvastatin": "83367", "lisinopril": "29046", "metformin": "6809", "levothyroxine": "10582", "omeprazole": "7646",
    "ferrous sulfate": "24947", "magnesium": "6574", "vitamin d": "11253",
}


def _emit(url: str, kind: str) -> None:
    print(json.dumps({"open": url, "kind": kind}), flush=True)


class Reader:
    """Answers for Gemini, from the replies written with the papers."""

    def __init__(self, world):
        from diagnoser.transcribe import DEFAULT_MODEL, FakeTranscriber

        self.model, self.usage = DEFAULT_MODEL, []
        self._fake = FakeTranscriber(world.notes()["replies"], model=DEFAULT_MODEL)

    def transcribe(self, request):
        from diagnoser import keystore
        from diagnoser.errors import UserError
        from diagnoser.transcribe import KEY_REJECTED, GeminiError
        from playtest.world import PRACTICE_KEY

        key = keystore.get_gemini_key()
        if not key:
            raise UserError("no Gemini API key is stored; add it on Setup")
        if key != PRACTICE_KEY:  # as Gemini answers a mistyped key
            raise GeminiError("the key was rejected (401)", KEY_REJECTED, 401)
        time.sleep(READ_SECONDS)
        return self._fake.transcribe(request)


class Names:
    """Answers for RxNav, openFDA and DSLD: it knows the drugs in the stories, and finds nothing else."""

    def ingredients(self, name: str):
        known = next((k for k in KNOWN_DRUGS if k in name.lower()), None)
        return [{"rxcui": KNOWN_DRUGS[known], "name": known}] if known else []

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


def seal(world) -> None:
    """Replace everything that would reach past the world folder. Call it before serving."""
    from diagnoser import cli, gates, transcribe
    from diagnoser.config import Context

    def refuse(*_args, **_kwargs):
        raise RuntimeError("the practice copy may not reach the real machine")

    os.environ.update(USERNAME="home", COMPUTERNAME="HOME-PC")  # never this machine's names
    _seal_network()
    _seal_keyring(world)
    transcribe._make_client = refuse
    Context.discover = classmethod(refuse)
    cli.make_transcriber = lambda: Reader(world)
    cli.rxnav_client = cli.label_client = cli.dsld_client = Names
    gates.reader = lambda drives: {d: 1 for d in drives}


def _tour_window(ctx) -> None:
    """The guided tour as the real page starts it, but in this process and in the tester's own browser."""
    from diagnoser.fixtures import demo_fixtures
    from diagnoser.serve.app import ServeState
    from diagnoser.serve.launcher import Server, bind_local

    base = Path(tempfile.mkdtemp(prefix="tour-", dir=ctx.app_data))
    sock = bind_local()
    state = ServeState(ctx=demo_fixtures(base).ctx, port=sock.getsockname()[1], mode="fixtures", opener=lambda url: _emit(url, "tour"))
    state.demo_base = base
    Server(state, sock, ctx.local / "serve-fixtures.lock", "fixtures", start="/tour").run()


def main(argv: list[str]) -> int:
    base, day = Path(argv[0]).resolve(), date.fromisoformat(argv[1])
    from playtest import clock

    clock.install(day)
    from playtest.world import World

    world = World(base)
    if not world.notes_file.is_file():
        print("not a practice world", file=sys.stderr)
        return 2
    seal(world)
    from diagnoser.serve.app import ServeState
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
