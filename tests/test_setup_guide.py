"""The Windows setup guide: its commands exist, its links resolve, and it covers PLAN's M6 list."""

import re
import shlex
from pathlib import Path

import pytest

from diagnoser import cli

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "setup-windows.md"
TEXT = GUIDE.read_text(encoding="utf-8")
COMMANDS = sorted(set(re.findall(r"uv run diagnoser ([^`\n]+)", TEXT)))


@pytest.mark.parametrize("command", COMMANDS)
def test_every_command_in_the_guide_parses(command):
    cli.build_parser().parse_args(shlex.split(command.replace("\\", "/")))


def test_the_guide_covers_the_m6_list():
    for part in (
        "uv sync", "serve --fixtures", "BitLocker", "diagnoser init", "set-gemini-key", "ai.google.dev/gemini-api/terms", "guard --apply",
        "phone/Code.gs", "AGPL-3.0", "Personal use, not medical advice", "macOS is untested", "share-check", "git archive",
    ):
        assert part in TEXT, part


def test_the_guide_s_files_exist():
    links = [x for x in re.findall(r"\]\(([^)]+)\)", TEXT) if not x.startswith("https://")]
    assert links
    for link in links:
        assert (GUIDE.parent / link).exists(), link
    assert (GUIDE.parents[1] / "phone" / "Code.gs").exists()
