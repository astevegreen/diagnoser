"""The CLI holds no owner-only action: its subcommands are exactly the allowlist (PLAN §4.5, §7)."""

import argparse
import subprocess
import sys

from diagnoser.cli import ALLOWLIST, build_parser, subcommands
from diagnoser.config import Context

# Owner-only actions live on the page or the Form. None of these words may
# appear as a subcommand or a flag (PLAN §4.5), and there's no flag to show paths.
FORBIDDEN = (
    "confirm", "acknowledge", "ack", "approve", "unlock", "lift", "override", "rule-out", "ruled-out",
    "reconcile", "close", "medication", "med-log", "settings", "agent-data", "gate", "dedup",
    "show-paths", "paths", "verbose", "debug", "unredact", "raw",
)


def _all_options(parser):
    for action in parser._actions:
        yield from action.option_strings
        if isinstance(action, argparse._SubParsersAction):
            for sub in action.choices.values():
                yield from _all_options(sub)


def _all_choices(parser):
    """The fixed words a positional takes (`map propose`, `source headers`, `brief show`), in every subcommand, and the
    names of subcommands at any depth."""
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            yield from action.choices
            for sub in action.choices.values():
                yield from _all_choices(sub)
        elif not action.option_strings and action.choices:
            yield from (str(c) for c in action.choices)


def test_subcommands_are_exactly_the_allowlist():
    assert subcommands() == set(ALLOWLIST)


def test_no_owner_only_actions_in_names_or_flags():
    names = subcommands()
    flags = {o.lstrip("-") for o in _all_options(build_parser())}
    for word in FORBIDDEN:
        assert not any(word == n or word in n.split("-") for n in names), word
        assert not any(word == f or word in f.split("-") for f in flags), word


def test_no_owner_only_actions_in_a_subcommands_own_actions():
    """A second word such as `map confirm` would be an owner-only action as surely as a subcommand of that name."""
    choices = set(_all_choices(build_parser()))
    assert {"propose", "headers", "render", "show", "questions"} <= choices  # the walk reaches every subcommand
    for word in FORBIDDEN:
        assert not any(word == c or word in c.split("-") for c in choices), word


def test_the_walk_yields_a_nested_subparsers_own_names():
    parser = argparse.ArgumentParser()
    nested = parser.add_subparsers().add_parser("map").add_subparsers()
    nested.add_parser("confirm").add_argument("how", choices=["quietly"])
    assert set(_all_choices(parser)) == {"map", "confirm", "quietly"}


def test_brief_actions_are_only_render_show_and_questions():
    parser = build_parser()
    sub = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    brief = sub.choices["brief"]
    choices = next(a for a in brief._actions if a.dest == "brief_action").choices
    assert set(choices) == {"render", "show", "questions"}


def test_help_lists_only_allowlisted_subcommands():
    proc = subprocess.run([sys.executable, "-m", "diagnoser", "--help"], capture_output=True, text=True, check=True)
    lines = proc.stdout.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip().startswith("<command>"))
    listed = set()
    for line in lines[start + 1 :]:
        if line and not line.startswith(" "):
            break
        if line.startswith("    ") and not line.startswith("     "):
            listed.add(line.split()[0])
    assert listed == set(ALLOWLIST)


def test_unknown_subcommand_is_a_usage_error(run, tmp_path):
    ctx = Context(repo=tmp_path / "r", app_data=tmp_path / "a", home=tmp_path / "h")
    code, _, _ = run(ctx, "confirm-settings")
    assert code == 2


def test_version_flag_matches_pyproject(capsys):
    import tomllib
    from pathlib import Path

    from diagnoser import __version__
    from diagnoser.cli import main

    project = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
    assert __version__ == project["project"]["version"]
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == f"diagnoser {__version__}"
