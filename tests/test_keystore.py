"""The Gemini key goes into keyring, only from the owner's own terminal (PLAN §3)."""

import io
import types

import pytest
from conftest import FakeTTY

from diagnoser import keystore
from diagnoser.errors import UserError

KEY = "AIzaFAKEfakeFAKEfakeFAKEfake0123456789"


@pytest.fixture
def fake_keyring(monkeypatch):
    store = {}

    class Backend:
        pass

    kr = types.SimpleNamespace(
        get_password=lambda s, a: store.get((s, a)),
        set_password=lambda s, a, v: store.__setitem__((s, a), v),
        get_keyring=lambda: Backend(),
    )
    monkeypatch.setattr(keystore, "_keyring", lambda: kr)
    return store


def test_refuses_without_a_terminal(fake_keyring):
    with pytest.raises(UserError, match="your own terminal"):
        keystore.set_gemini_key(stdin=io.StringIO(KEY + "\n"))
    assert not fake_keyring


def test_stores_after_two_matching_entries(fake_keyring):
    answers = iter([KEY, KEY])
    msg = keystore.set_gemini_key(stdin=FakeTTY(), prompt=lambda _: next(answers))
    assert fake_keyring[(keystore.SERVICE, keystore.ACCOUNT)] == KEY
    assert KEY not in msg
    assert keystore.has_gemini_key()


def test_mismatch_or_junk_stores_nothing(fake_keyring):
    answers = iter([KEY, KEY + "x"])
    with pytest.raises(UserError):
        keystore.set_gemini_key(stdin=FakeTTY(), prompt=lambda _: next(answers))
    with pytest.raises(UserError):
        keystore.set_gemini_key(stdin=FakeTTY(), prompt=lambda _: "short")
    assert not fake_keyring


def test_cli_refuses_when_stdin_is_not_a_terminal(fx, run, monkeypatch, fake_keyring):
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO(KEY))
    code, out, err = run(fx.ctx, "set-gemini-key")
    assert code == 2 and "own terminal" in err and KEY not in out + err
