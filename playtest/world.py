"""A person's own practice machine: a folder with their papers, an app folder, and nothing of the real machine.

`build` writes it once per tester; `arrive` adds the papers of a later visit. The layout:

    <base>/home/Documents/Medical    the papers (the raw root)
    <base>/home/Documents/Diagnoser  the data root `init` makes
    <base>/home/Downloads            what the browser saves
    <base>/usb                       a folder that plays an external disk
    <base>/app, <base>/appdata       the app's own folders, never shown to the tester
    <base>/browser-state.json        the browser's cookies and saved settings, kept between visits
    <base>/world.json                the harness's notes: the person, the first day, the visit, the stand-in's replies, the keyring
"""

from __future__ import annotations

import hashlib
import json
import shutil
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from playtest.people import PEOPLE, Person
from playtest.records import PAPERS, draw, paper_date, reply, sheets

PRACTICE_KEY = "practice-reader-key-not-real-0001"
SHOWN = ("Documents", "Downloads", "USB drive")  # the folders a tester can look in


@dataclass
class World:
    base: Path

    @property
    def home(self) -> Path:
        return self.base / "home"

    @property
    def medical(self) -> Path:
        return self.home / "Documents" / "Medical"

    @property
    def data_root(self) -> Path:
        return self.home / "Documents" / "Diagnoser"

    @property
    def notes_file(self) -> Path:
        return self.base / "world.json"

    @property
    def browser_state(self) -> Path:
        """The tester's browser (cookies, saved settings), kept from one visit to the next; the app never sees this file."""
        return self.base / "browser-state.json"

    def notes(self) -> dict:
        return json.loads(self.notes_file.read_text(encoding="utf-8"))

    def save(self, notes: dict) -> None:
        self.notes_file.write_text(json.dumps(notes, indent=1), encoding="utf-8")

    @property
    def person(self) -> Person:
        return PEOPLE[self.notes()["person"]]

    def day(self, visit: int) -> date:
        return date.fromisoformat(self.notes()["first_day"]) + timedelta(days=self.person.visits[visit].day)

    def start(self, visit: int) -> datetime:
        """When the person sits down."""
        return datetime.combine(self.day(visit), time.fromisoformat(self.person.visits[visit].at))

    def context(self):
        from diagnoser.config import Context

        return Context(repo=self.base / "app", app_data=self.base / "appdata", home=self.home)

    def shown(self, name: str) -> Path | None:
        """The real path of a folder or file the tester names, or None when it isn't one of theirs."""
        parts = [p for p in name.replace("\\", "/").split("/") if p and p != "."]
        if not parts or parts[0] not in SHOWN:
            return None
        root = self.base / "usb" if parts[0] == "USB drive" else self.home / parts[0]
        path = root.joinpath(*parts[1:]).resolve()
        return path if path.is_relative_to(root.resolve()) else None


def arrive(world: World, visit: int) -> None:
    """Put a visit's papers in the Medical folder, and teach the stand-in reader to read them."""
    notes, person = world.notes(), world.person
    first = date.fromisoformat(notes["first_day"])
    notes["visit"] = visit  # the last one whose papers are here
    notes["trouble"] = list(person.visits[visit].trouble)
    for i, key in enumerate(person.visits[visit].papers):
        paper, at = PAPERS[key], person.visits[visit].day
        day = paper_date(first, at, i) if paper.ago is None else first + timedelta(days=at - paper.ago)
        path = world.medical / paper.file_name
        if paper.copy_of:
            day = date.fromisoformat(notes["papers"][paper.copy_of]["day"])
        if paper.copy_of and not paper.scan:  # the same file saved twice
            shutil.copyfile(world.medical / PAPERS[paper.copy_of].file_name, path)
        else:
            draw(path, sheets(paper, person, day), paper.scan, paper.crooked, paper.locked)
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        notes["replies"][sha] = reply(paper, person, day)
        notes["papers"][key] = {"file": paper.file_name, "day": day.isoformat(), "sha": sha}
    world.save(notes)


def build(base: Path, person_key: str, first_day: date) -> World:
    """The machine as a helper would leave it: installed, pointed at the Medical folder, and nothing else done."""
    from diagnoser.datainit import init_root

    world = World(base)
    for folder in (world.medical, world.home / "Downloads", base / "usb", base / "app", base / "appdata"):
        folder.mkdir(parents=True)
    world.save({"person": person_key, "first_day": first_day.isoformat(), "replies": {}, "papers": {}, "keyring": {}})
    (world.home / "Documents" / "AI key.txt").write_text(f"Key for the reading service:\n{PRACTICE_KEY}\n", encoding="utf-8")
    for name, words in PEOPLE[person_key].files:
        (world.home / "Documents" / name).write_text(words, encoding="utf-8")
    ctx = world.context()
    init_root(ctx, world.data_root, machine_id="desktop")
    cfg = ctx.require()
    cfg.portable = False
    cfg.raw_roots = {"r1": world.medical}
    ctx.save(cfg)
    arrive(world, 0)
    return world
