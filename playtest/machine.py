"""Build one practice machine, and describe it, for a program outside this repo.

    uv run python -m playtest.machine build <folder> <person> [--first-day YYYY-MM-DD]
    uv run python -m playtest.machine arrive <folder> <visit>

`build` makes the machine in a new or empty folder, ready for visit 0; `arrive` puts the next visit's papers there. Each
prints one JSON object on stdout. When something is wrong it prints one line on stderr instead, and exits with 2.
`python -m playtest.practice <folder> <starts>` then serves the machine.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
from datetime import date
from pathlib import Path

from diagnoser.errors import UserError
from playtest.people import PEOPLE, sitter
from playtest.world import SHOWN, World, arrive, build


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):  # one line, without the usage before it
        self.exit(2, f"{self.prog}: {message}\n")


def details(world: World) -> dict:
    """What a program needs to know to seat somebody at the machine, for the visit it is ready for."""
    person, notes = world.person, world.notes()
    visit = notes["visit"]
    return {
        "folder": str(world.base),
        "person": person.key,
        "name": person.name,
        "first_day": notes["first_day"],
        "visits": len(person.visits),
        "visit": visit,
        "sitter": sitter(person, visit).name,  # somebody else sits down for the person in a few visits
        "starts": world.start(visit).isoformat(timespec="minutes"),
        "story": person.visits[visit].story,
        "folders": {name: str(world.shown(name)) for name in SHOWN},
    }


def new_machine(folder: Path, person: str, first_day: date) -> World:
    if person not in PEOPLE:
        raise UserError(f"nobody is called {person}; the people are {', '.join(PEOPLE)}")
    if folder.exists() and not folder.is_dir():
        raise UserError(f"{folder} is not a folder")
    if folder.exists() and any(folder.iterdir()):
        raise UserError(f"{folder} already holds something; give a new or empty folder")
    return build(folder, person, first_day)


def next_visit(folder: Path, visit: int) -> World:
    world = World(folder)
    try:
        notes = world.notes()
        person, ready = world.person, notes["visit"]
        world.start(ready)
        if not (world.medical.is_dir() and all(isinstance(notes[k], dict) for k in ("replies", "papers", "keyring"))):
            raise ValueError
    except (OSError, ValueError, LookupError, TypeError):
        raise UserError(f"{folder} is not a practice machine") from None
    if not 0 <= visit < len(person.visits):
        raise UserError(f"{person.key} has no visit {visit}; the visits are 0 to {len(person.visits) - 1}")
    if visit != ready + 1:  # a later paper can be a copy of an earlier one, and a paper that is there stays as it is
        raise UserError(f"the machine is ready for visit {ready}, and visits come in order, so visit {visit} can't be prepared now")
    arrive(world, visit)
    return world


def main(argv: list[str] | None = None) -> int:
    ap = _Parser(prog="playtest.machine", description="Build a practice machine for one invented person, and print its details as JSON.")
    commands = ap.add_subparsers(dest="command", required=True)
    b = commands.add_parser("build", help="make a machine in a new or empty folder, ready for visit 0")
    b.add_argument("folder", type=Path)
    b.add_argument("person", help=", ".join(PEOPLE))
    b.add_argument("--first-day", type=date.fromisoformat, default=None, metavar="YYYY-MM-DD", help="the day of visit 0 (default: today)")
    a = commands.add_parser("arrive", help="put the next visit's papers in a machine")
    a.add_argument("folder", type=Path)
    a.add_argument("visit", type=int, help="the visit's number, counted from 0")
    opts = ap.parse_args(argv)
    folder = opts.folder.resolve()
    try:
        with contextlib.redirect_stdout(sys.stderr):  # stdout holds the JSON and nothing else
            world = new_machine(folder, opts.person, opts.first_day or date.today()) if opts.command == "build" else next_visit(folder, opts.visit)
    except (UserError, OSError) as exc:
        print(f"{ap.prog}: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2
    print(json.dumps(details(world)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
