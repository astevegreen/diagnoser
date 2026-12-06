"""The Gemini API key, held by `keyring` in Windows Credential Manager (PLAN §3).

The key is typed by the owner at a hidden prompt in their own terminal. It is
never read from an argument, a pipe or a file, and never printed. Agents run
commands without a terminal, so they can't set it.
"""

from __future__ import annotations

import getpass
import sys

SERVICE = "diagnoser"
ACCOUNT = "gemini_api_key"


def _keyring():
    import keyring

    return keyring


def has_gemini_key() -> bool:
    return bool(_keyring().get_password(SERVICE, ACCOUNT))


def get_gemini_key() -> str | None:
    """For `diagnoser extract` (M1). Never print the result."""
    return _keyring().get_password(SERVICE, ACCOUNT)


def backend_name() -> str:
    kr = _keyring().get_keyring()
    return type(kr).__name__


def _validate_gemini_key(raw: str) -> str:
    from diagnoser.errors import UserError

    key = (raw or "").strip()
    if len(key) < 20 or any(c.isspace() for c in key):
        raise UserError("That doesn't look like an API key, so nothing was stored.")
    return key


def store_gemini_key(key: str) -> str:
    """Validate and store a Gemini API key in the system keyring. Never echo the key."""
    clean = _validate_gemini_key(key)
    _keyring().set_password(SERVICE, ACCOUNT, clean)
    return (
        "Stored the Gemini API key in the system keyring "
        f"({backend_name()}, service '{SERVICE}'). It is never printed or written to a file. "
        "If this machine is lost, rotate the key in Google AI Studio."
    )


def set_gemini_key(stdin=None, prompt=getpass.getpass) -> str:
    from diagnoser.errors import UserError

    stdin = sys.stdin if stdin is None else stdin
    if stdin is None or not stdin.isatty():
        raise UserError(
            "set-gemini-key reads the key only from your own terminal, at a hidden prompt. "
            "Run `uv run diagnoser set-gemini-key` there."
        )
    key = _validate_gemini_key(prompt("Gemini API key (hidden): "))
    if prompt("Paste it again to confirm (hidden): ").strip() != key:
        raise UserError("The two entries differ, so nothing was stored.")
    return store_gemini_key(key)
