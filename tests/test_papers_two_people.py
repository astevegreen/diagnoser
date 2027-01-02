"""Two people and a few papers, whatever happens to them, in any order: read, checked, corrected, half typed, moved one by
one or together, taken out, put back, dismissed, restored, with the computer going off or a file held in the middle of it,
and a second computer whose database is older. After each step a paper is in one person's records or in nobody's, the
database can be built, nothing of a paper stands under anybody else, and an undo gives back the files as they were.

A few seeds run here. For more, set PAPER_SEEDS to the first one and the one to stop before ("100 400")."""

from __future__ import annotations

import json
import os
import random
import shutil
import sqlite3
from pathlib import Path

import pymupdf
import pytest

from diagnoser import (
    brief, events, evidence, extract, inventory, not_mine, paths, rebuild, review_files, review_form,
    review_mask, review_queue, review_save, review_screen, sending, trust,
)
from diagnoser.contract import PROMPT_VERSION
from diagnoser.errors import UserError
from diagnoser.inventory import sha256_file
from diagnoser.transcribe import FakeTranscriber
from test_review import _form

PEOPLE = ("pa", "pb")
SEEDS, STEPS, PAPERS = range(*map(int, os.environ.get("PAPER_SEEDS", "0 6").split())), 22, 3


class Crash(BaseException):
    """The computer went off: nothing after it runs, no clearing up either."""


class Papers:
    def __init__(self, fx, seed: int):
        self.fx, self.root, self.rng = fx, fx.data_root, random.Random(seed)
        for path in [*(self.root / "verified").glob("*/*.json"), *(self.root / "staging").glob("*/*.json")]:
            path.unlink()
        for folder in fx.cfg.raw_roots.values():
            for p in [p for p in folder.rglob("*") if p.is_file()]:
                p.unlink()
        if self.rng.random() < 0.4:
            fx.cfg.auto_read_digital_labs = True
            trust.record_qualification(self.root, reader="gemini", model="fake", prompt_version=PROMPT_VERSION, checks_version=trust.CHECKS_VERSION, passed=True)
        self.docs, self.replies, self.name = [], {}, {}
        for n in range(PAPERS):
            self._paper(n)
        inventory.write(fx.cfg, inventory.scan(fx.cfg).inventory)
        sending.set_authors(self.root, dict.fromkeys(self.docs, "provider"))
        not_mine.give(self.root, {d: self.rng.choice(PEOPLE) for d in self.docs}, "desktop")  # one folder for both: "whose is this?"
        for d in self.docs[1:]:
            self.read(d, "")
        self.first: dict[tuple[str, str], dict] = {}  # (person, paper) -> their files as they were when it left them
        self.cut: dict[tuple[str, str], tuple[dict, dict]] = {}  # what a step that was cut short left, and what was there before
        self.said: list[str] = []
        self.old = fx.ctx.cache_db.with_name("second computer.sqlite")
        self.check()
        shutil.copy(fx.ctx.cache_db, self.old)

    def _paper(self, n: int) -> None:
        path = self.fx.cfg.raw_roots["hh1"] / f"paper {n}.pdf"
        printed = [["Synth Lab"], [f"Report number {n}"], ["Collected: 2025-03-1%d" % n], [f"Marker{n}x", "91", "mg/dL", "70-99"], ["Sodium", f"14{n}", "mmol/L", "136-145"]]
        with pymupdf.open() as doc:
            page = doc.new_page(width=612, height=792)
            for i, row in enumerate(printed):
                for x, text in zip((40, 200, 280, 380), row, strict=False):
                    page.insert_text((x, 60 + 22 * i), text, fontsize=10)
            doc.save(path)
        sha = sha256_file(path)
        rows = [{"page": 1, "analyte": a, "value": v, "unit": u, "ref_range": r, "collected_at": f"2025-03-1{n}"} for a, v, u, r in printed[3:]]
        self.replies[sha] = {"doc_type": "lab_report", "doc_date": f"2025-03-1{n}", "facility": "Synth Lab", "lab_results": rows}
        self.docs.append(sha[:16])
        self.name[sha[:16]] = f"Marker{n}x"

    # ---- what is there ----

    def files(self, who: str, doc: str) -> dict[str, bytes]:
        at = {"staging": review_files.staging_path(self.root, who, doc), "verified": review_files.verified_path(self.root, who, doc)}
        return {k: p.read_bytes() for k, p in at.items() if p.exists()}

    def status(self, who: str, doc: str) -> str:
        path = review_files.staging_path(self.root, who, doc)
        return json.loads(path.read_bytes()).get("status", "") if path.exists() else ""

    def checked(self, who: str, doc: str) -> bool:
        return review_files.verified_path(self.root, who, doc).exists()

    def whose(self) -> dict[str, str]:
        """Read off the folders and the Review queue, not off the module that is tested."""
        waits = review_queue.queue(self.root, auto_read=True)
        out = {}
        for doc in self.docs:
            has = [p for p in PEOPLE if self.checked(p, doc) or (p, doc) in waits]
            assert len(has) <= 1, f"{self.name[doc]} is in the records of both"
            out[doc] = has[0] if has else ""
        return out

    def check(self) -> None:
        now = self.whose()
        assert all(not_mine.holder(self.root, d) == who for d, who in now.items())
        rebuild.run_rebuild(self.fx.ctx, self.fx.cfg)
        conn = sqlite3.connect(self.fx.ctx.cache_db)
        try:
            for doc, who in conn.execute("SELECT DISTINCT doc_id, token FROM lab_results JOIN documents USING (doc_id) JOIN profiles USING (profile_id)"):
                assert doc not in now or now[doc] == who and self.checked(who, doc)
            for doc, who, status in conn.execute("SELECT doc_id, token, status FROM documents JOIN profiles USING (profile_id)"):
                assert doc not in now or status in ("inventoried", "skipped") or now[doc] == who, (self.name[doc], status, who)
        finally:
            conn.close()
        for who in PEOPLE:
            said = json.dumps(brief.current(self.root, self.fx.ctx.cache_db, who), default=str)
            assert not [self.name[d] for d in self.docs if self.name[d] in said and now[d] != who]

    def second_computer(self) -> None:
        """Its files are the same by now and its database isn't: it counts nothing that has left somebody since."""
        now = self.whose()
        conn = sqlite3.connect(self.old)
        try:
            for who in PEOPLE:
                pid = conn.execute("SELECT profile_id FROM profiles WHERE token = ?", (who,)).fetchone()[0]
                try:
                    evidence.check_current(conn, self.root, pid, who)
                except UserError:
                    continue
                for (doc,) in conn.execute("SELECT DISTINCT doc_id FROM lab_results JOIN documents USING (doc_id) WHERE profile_id = ?", (pid,)):
                    assert doc not in now or now[doc] == who and self.checked(who, doc), f"the older database still counts {self.name[doc]} for {who}"
        finally:
            conn.close()

    # ---- what a person does ----

    def read(self, doc: str, who: str) -> None:
        extract.run_extract(self.fx.cfg, FakeTranscriber(self.replies), [doc])

    def verify(self, doc: str, who: str, **typed) -> None:
        form = _form(review_screen.screen(self.root, who, doc, cfg=self.fx.cfg)) | {"authored_by": "provider", "whose": "mine", "date_order_said": "on"} | typed
        review_save.verify(self.root, who, doc, form, self.machine)

    def correct(self, doc: str, who: str) -> None:
        if self.status(who, doc) != "reopened":
            review_save.reopen(self.root, who, doc, self.machine)
        if self.rng.random() < 0.5:
            self.verify(doc, who, **{"lab-1-value_raw": str(self.rng.randint(137, 144))})

    def draft(self, doc: str, who: str) -> None:
        review_form.save_draft(self.root, who, doc, _form(review_screen.screen(self.root, who, doc), **{"lab-1-value_raw": str(self.rng.randint(100, 200))}))

    def move(self, doc: str, who: str) -> None:
        not_mine.take_out(self.root, who, doc, self.machine, to=PEOPLE[who == "pa"])

    def take_out(self, doc: str, who: str) -> None:
        not_mine.take_out(self.root, who, doc, self.machine)

    def move_several(self, doc: str, who: str) -> None:
        some = self.rng.sample(self.docs, self.rng.randint(1, len(self.docs)))
        self.told = not_mine.give(self.root, dict.fromkeys(some, self.rng.choice(PEOPLE)), self.machine, picked=self.rng.random() < 0.8)

    def undo(self, doc: str, who: str) -> None:
        not_mine.put_back(self.root, who, doc, self.machine)

    def dismiss(self, doc: str, who: str) -> None:
        review_save.dismiss(self.root, who, doc, self.machine)

    def restore(self, doc: str, who: str) -> None:
        review_save.restore(self.root, who, doc, self.machine)

    WHAT = ("read", "read", "verify", "verify", "correct", "draft", "move", "move", "move_several", "take_out", "undo", "undo", "undo", "dismiss", "restore", "restore")

    # ---- one step ----

    def step(self) -> None:
        what, doc = self.rng.choice(self.WHAT), self.rng.choice(self.docs)
        self.machine = self.rng.choice(("desktop", "laptop"))
        before, was = {(p, d): self.files(p, d) for p in PEOPLE for d in self.docs}, self.whose()
        who = was[doc]
        if what == "undo" and self.rng.random() < 0.8:
            left = [k for k in self.first if was[k[1]] != k[0]]
            if left:
                who, doc = self.rng.choice(left)
            elif self.rng.random() < 0.8:
                what = "take_out"
        if what == "restore" and self.rng.random() < 0.9:
            out = [d for d in self.docs if not was[d] and "skipped" in [self.status(p, d) for p in PEOPLE] and not self.first.keys() & {(p, d) for p in PEOPLE}]
            what, doc = ("restore", self.rng.choice(out)) if out else ("dismiss", doc)
            who = was[doc]
        if what in ("undo", "restore"):
            who = next((p for p in PEOPLE if self.status(p, doc) == "skipped"), "") if what == "restore" else who
            who = who or self.rng.choice(PEOPLE)
        elif what in ("verify", "correct", "draft", "move", "take_out", "dismiss") and not who:
            what = "read"
        if what == "correct" and not self.checked(who, doc) or what == "read" and who and self.rng.random() < 0.7:
            what = "verify"
        if what == "verify" and self.checked(who, doc) and self.status(who, doc) != "reopened":
            what = self.rng.choice(("correct", "move", "take_out"))
        if what == "draft" and self.checked(who, doc) and self.status(who, doc) != "reopened":
            what = "correct"
        how = self.rng.choice(("", "", "", "off", "off", "held")) if what != "read" or self.rng.random() < 0.3 else ""
        self.said.append(f"{what} {self.name[doc]} of {who or 'nobody'}{' ' + how if how else ''}")
        refused = None
        try:
            if how:
                with pytest.MonkeyPatch.context() as m:
                    self._cut(m, how)
                    getattr(self, what)(doc, who)
            else:
                getattr(self, what)(doc, who)
        except UserError as exc:
            refused = str(exc)
        except (Crash, OSError):
            refused = how
        self.said[-1] += f" -> {refused}" if refused else ""
        now, after = self.whose(), {(p, d): self.files(p, d) for p in PEOPLE for d in self.docs}
        if refused and refused != "off" and what != "move_several":
            assert now == was  # nothing happened: a file that is held undoes the rest of it
            if what in ("move", "take_out", "undo"):
                assert after == before, "something was left behind"
        for d in self.docs:
            self._undoable(what, d, was[d], now[d], before, after, cut=refused == "off")
        if what == "undo" and not refused:
            assert now[doc] == who
        if what == "undo" and refused and (who, doc) in self.first and refused not in ("off", "held"):
            other = PEOPLE[who == "pa"]
            assert self.checked(other, doc) and "has checked this paper since" in refused, refused
        self.check()
        self.second_computer()
        if self.rng.random() < 0.3:
            shutil.copy(self.fx.ctx.cache_db, self.old)

    def _undoable(self, what: str, doc: str, was: str, now: str, before: dict, after: dict, cut: bool) -> None:
        """Keep what each person had, and hold what they get back against it."""
        returns, held = (now, doc) in self.first, [k for k in self.first if k[1] == doc]  # in the order they had it
        for p in PEOPLE:
            key, had, has = (p, doc), before[p, doc], after[p, doc]
            whole = self.cut[key][0] if key in self.cut and self.cut[key][1] == had else had
            if cut and now == p and has != had and (was == p or key in self.first) and what in ("move", "take_out", "undo", "move_several"):
                self.cut[key] = (self.first[key] if was != p and key in self.first else whole, has)
            elif has != had:
                self.cut.pop(key, None)
            if was == p and now != p and what in ("move", "take_out", "move_several", "undo"):
                if not returns:  # else it only went back, and there is nothing to undo
                    self.first[key] = whole
            elif was != p and now == p and key in self.first:
                whole = self.first.pop(key)
                if what in ("undo", "move", "move_several") and not cut:
                    assert has == whole, f"{self.name[doc]} didn't come back as it was"
            elif was == now == p and has != had and what == "undo" and key in self.cut and self.cut[key][1] == had and not cut:
                assert has == self.cut.pop(key)[0]
        if returns:  # whoever had it after them never checked it
            for key in held[held.index((now, doc)) + 1:]:
                self.first.pop(key, None)
        other = {q: PEOPLE[q == "pa"] for q in PEOPLE}
        for p in PEOPLE:
            if (p, doc) in self.first and self.checked(other[p], doc) and what in ("verify", "read"):
                del self.first[p, doc]  # theirs to give away now, and then to be checked again

    def _cut(self, m, how: str) -> None:
        """Before or after the n-th file that the step writes, adds to or removes, the computer goes off, or that file is held."""
        left, late = [self.rng.randint(0, 6)], self.rng.random() < 0.5

        def on(real):
            def write(*a, **k):
                path = str(a[0])
                if "cache" in path or path.endswith(".tmp"):
                    return real(*a, **k)
                left[0] -= 1
                if left[0] == -1:
                    if how == "held":
                        raise PermissionError(13, "held")
                    if late:
                        real(*a, **k)
                    raise Crash
                return real(*a, **k)
            return write

        m.setattr(paths, "atomic_write_bytes", on(paths.atomic_write_bytes))
        m.setattr(Path, "unlink", on(Path.unlink))
        append = on(events.append)
        for module in (events, review_mask, review_save, not_mine):
            m.setattr(module, "append" if module is events else "append_event", append)


def run(fx, seed: int) -> list[str]:
    world = Papers(fx, seed)
    try:
        for _ in range(STEPS):
            world.step()
    except BaseException as exc:
        exc.add_note(f"seed {seed}: " + "; ".join(world.said))
        raise
    return world.said


@pytest.mark.parametrize("seed", SEEDS)
def test_whatever_happens_to_the_papers_of_two_people(fx, seed):
    run(fx, seed)
