"""Setup's pages for making a backup key and for restoring a backup, by the rules `diagnoser backup --new-key` and
`diagnoser restore` follow (`backup.py`, `page_restore.py`).

The secret key:
- A new one is in one response only, the answer to the button that made it. It is kept in memory until the owner pastes it
  back, for half an hour at most; anything but a match forgets it, and only the public half is ever saved.
- One pasted to open a backup goes from its password box to memory, and is forgotten when the restore is done, when the
  owner leaves it, or after half an hour.
- No key is put in an address, a message, a log, a task or a file, and `app.py` tells the browser to store no page.
"""

from __future__ import annotations

import secrets
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import backup, cli, page_restore, setup_actions, setup_fixes, setup_waiting
from diagnoser.config import ConfigError, Context
from diagnoser.doctor import drive_mode
from diagnoser.errors import GateRefused, UserError
from diagnoser.serve import tasks, upkeep

HOLD_SECONDS = 30 * 60
DEMO = "Demo mode has no backups of its own. Start Diagnoser normally to do this for your own records."

UNREADABLE = "What is on this computer couldn't be read just now, so nothing was changed. Check that its disk or Google Drive is ready, then try again."


@dataclass
class _Held:
    """A key in memory between two pages. Its fields stay out of any printed form of it."""

    expires: float
    ticket: str = field(default_factory=lambda: secrets.token_hex(8))
    secret: str = field(default="", repr=False)
    public: str = field(default="", repr=False)
    identity: Any = field(default=None, repr=False)
    archive: Path | None = field(default=None, repr=False)
    counts: dict | None = field(default=None, repr=False)
    apart: int | None = None  # page_restore.not_in_backup when the comparison was last opened


def backup_router(state, render, load) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _logs_hint

    if state.mode != "fixtures":
        cut_short = page_restore.recover(state.ctx)  # before anything reads the records
        if cut_short is not None:
            state.set_home_notice(*cut_short)
        cut_short = page_restore.recover_back(state.ctx)
        if cut_short is not None:
            state.set_home_notice(*cut_short)

    router = APIRouter()
    held: dict[str, _Held] = {}  # "key": a new key waiting to be pasted back; "backup": an opened backup

    def _keep(kind: str, **what) -> _Held:
        mine = held[kind] = _Held(expires=state.clock() + HOLD_SECONDS, **what)
        timer = threading.Timer(HOLD_SECONDS, lambda: held.pop(kind, None) if held.get(kind) is mine else None)
        timer.daemon = True  # so it is forgotten even when no page is opened again
        timer.start()
        return mine

    def _waiting(kind: str) -> _Held | None:
        for k in [k for k, h in held.items() if h.expires < state.clock()]:
            held.pop(k, None)
        return held.get(kind)

    def _page(request: Request, name: str, status: int = 200, **model):
        return render(name, status, mode=state.mode, nav=build_nav_context(state, request, model.get("cfg")),
                      **{"error": None, **model})

    def _config():
        cfg = load(state)
        return cfg if cfg is not None and cfg.data_root is not None else None

    async def _form(request: Request) -> dict[str, str]:
        return {k: v for k, v in (await request.form()).items() if isinstance(v, str)}

    def _said(cfg, exc: Exception) -> str:
        return setup_fixes.redact_message(state.ctx, cfg, page_restore.plain(exc) if isinstance(exc, UserError) else str(exc))

    def no_config():
        return RedirectResponse("/setup?msg=noconfig", status_code=303)

    # ---- the backup key ---------------------------------------------------------------

    def _key_page(request: Request, cfg, status: int = 200, **model):
        return _page(request, "backup_key.html", status, cfg=cfg, **{
            "secret": "", "ticket": "", "short_name": "", "adding": False,
            "in_use": [backup.fingerprint(k) for k in backup.effective_recipients(cfg)],
            "unconfirmed": [backup.fingerprint(k) for k in backup.unconfirmed_recipients(cfg)],
            **model,
        })

    @router.get("/setup/backup/key")
    def key_page(request: Request):
        cfg = _config()
        return no_config() if cfg is None else _key_page(request, cfg)

    @router.post("/setup/backup/key")
    async def key_make(request: Request):
        cfg = _config()
        if cfg is None:
            return no_config()
        if state.mode == "fixtures":
            return _key_page(request, cfg, 422, error=DEMO)
        adding = (await _form(request)).get("add") == "1"
        if backup.known_recipients(cfg) and not adding:  # `--new-key` without `--add-key`
            return _key_page(request, cfg, 422, error="There is already a backup key, so no new one was made. Read below before you add another.")
        secret, public = backup.make_key()
        new = _keep("key", secret=secret, public=public)
        return _key_page(request, cfg, secret=secret, ticket=new.ticket, short_name=backup.fingerprint(public), adding=adding)

    @router.post("/setup/backup/key/save")
    async def key_save(request: Request):
        cfg = _config()
        if cfg is None:
            return no_config()
        form, new = await _form(request), _waiting("key")
        if new is None or form.get("ticket") != new.ticket:
            return _key_page(request, cfg, 422, error="That key is no longer waiting to be saved, so nothing was saved. Delete it from where you keep it, and make a new one.")
        if form.get("understood") != "1":
            return _key_page(request, cfg, 422, ticket=new.ticket, short_name=backup.fingerprint(new.public),
                             error="Nothing is saved yet. Tick the box to say you have kept the key safe, and paste the key again.")
        held.pop("key", None)
        if form.get("again", "").strip() != new.secret:
            return _key_page(request, cfg, 422, error=(
                "What you pasted is not the key that was shown, so it was not saved. Delete it from where you keep it, and make a new one. "
                "This time, copy it back from the place where you saved it."
            ))
        try:
            backup.save_key(state.ctx, new.public)
        except (OSError, ConfigError):
            return _key_page(request, cfg, 422, error="The key couldn't be saved on this computer, so it isn't in use. Make a new one, and delete the one you kept.")
        state.set_setup_notice("ok", (
            f"Your backup key is ready. Its short name is {backup.fingerprint(new.public)}. Next, choose a backup folder on Setup under Encrypted backup "
            "and run your first backup."
        ))
        return RedirectResponse("/setup", status_code=303)

    # ---- restoring ----------------------------------------------------------------------

    def _restore_page(request: Request, cfg, status: int = 200, *, where: str = "", archives: list[Path] | None = None, **model):
        saved = cfg.backup_destination
        if archives is None and saved is not None and state.mode != "fixtures":
            archives, where = page_restore.find_archives(saved), where or str(saved)
        found = [a.name for a in archives or []]
        folder = str(archives[0].parent) if archives else ""
        aside = [] if state.mode == "fixtures" else [
            {"name": p.name, "when": page_restore.set_aside_when(p)} for p in page_restore.set_aside_folders(cfg.data_root)]
        return _page(request, "restore.html", status, cfg=cfg, where=where, folder=folder, archives=found, set_aside=aside, **model)

    @router.get("/setup/restore")
    def restore_page(request: Request):
        cfg = _config()
        return no_config() if cfg is None else _restore_page(request, cfg)

    @router.post("/setup/restore")
    async def restore_find(request: Request):
        cfg = _config()
        if cfg is None:
            return no_config()
        if state.mode == "fixtures":
            return _restore_page(request, cfg, 422, error=DEMO)
        where = (await _form(request)).get("where", "")
        place = page_restore.typed_path(where)
        archives = page_restore.find_archives(place) if place is not None else []
        if not archives:
            return _restore_page(request, cfg, 422, where=where, archives=[], error=(
                "No backup was found there. Check that the disk is plugged in and that the whole path is there, "
                "such as E:\\Diagnoser backups. A backup's name ends in .tar.age."
            ))
        return _restore_page(request, cfg, where=where, archives=archives)

    def _start(request: Request, cfg, label: str, next_link: tuple[str, str], work, on_refused):
        """Run `work(tick)` as a background task with its own page; it returns what to tell the owner."""
        if not state.run_lock.acquire(blocking=False):
            return on_refused(409, "Another setup task is already running. Wait until it is done, then try again.")
        try:
            task = tasks.create_task(state, "restore", unit="percent", label=label, next_href=next_link[0], next_label=next_link[1])
        except BaseException:
            state.run_lock.release()
            raise

        def tick(share: float) -> None:
            if task.cancel_event.is_set():
                raise tasks.TaskCancelled("Cancelled. Nothing was changed.")
            tasks.update_progress(state, task.task_id, int(share * 100), 100)

        def worker() -> None:
            try:
                done = {"status": "completed", "summary": work(tick)}
            except tasks.TaskCancelled as exc:
                done = {"status": "cancelled", "summary": str(exc)}
            except (UserError, GateRefused) as exc:
                done = {"status": "failed", "error": _said(cfg, exc)}
            except Exception as exc:
                state.log(exc)
                done = {"status": "failed", "error": f"That couldn't finish. For details, look for the newest error file in {_logs_hint(state)}."}
            state.run_lock.release()  # first, so the page never says "done" while the next task would be refused
            upkeep.forget(state)
            tasks.finish_task(state, task.task_id, **done)

        try:
            threading.Thread(target=worker, name="diagnoser-task-restore", daemon=True).start()
        except BaseException:
            tasks.finish_task(state, task.task_id, status="failed", error="It could not be started. Nothing was changed.")
            state.run_lock.release()
            raise
        return RedirectResponse(f"/setup/tasks/{task.task_id}", status_code=303)

    def _gate(cfg, what: str, root: Path | None = None, raw_to: Path | None = None) -> None:
        cli._restore_gate(state.ctx, what, lambda *_a, **_k: None, root or cfg.data_root, raw_to)

    @router.post("/setup/restore/look")
    async def restore_look(request: Request):
        cfg = _config()
        if cfg is None:
            return no_config()
        if state.mode == "fixtures":
            return _restore_page(request, cfg, 422, error=DEMO)
        form = await _form(request)
        folder, name = page_restore.typed_path(form.get("folder", "")), form.get("archive", "")
        archives = page_restore.find_archives(folder) if folder is not None else []
        def again(status, error):
            return _restore_page(request, cfg, status, where=form.get("folder", ""), archives=archives or None, error=error)
        archive = next((a for a in archives if a.name == name), None)
        if archive is None:
            return again(422, "Choose which backup to open.")
        try:
            identity = backup.identity_from(form.get("secret_key", ""))
            _gate(cfg, "Opening a backup")
        except UserError:
            return again(422, "That isn't a backup key. It is one long line that starts with AGE-SECRET-KEY-. Paste all of it.")
        except GateRefused as exc:
            return again(403, _said(cfg, exc))
        held.pop("backup", None)

        if form.get("only_check") == "1":  # `backup --check`: the same look, and the key is forgotten at once
            def check(tick) -> str:
                counts = page_restore.look(archive, identity, tick)
                made = f", made on {counts['created']}," if counts["created"] else ""
                return (f"The key opens this backup{made} and all {counts['files']} files in it are whole. "
                        "Nothing was changed, and the key you pasted is forgotten.")

            return _start(request, cfg, "Checking the backup", ("/setup/restore", "Check or restore another backup"), check, again)

        def work(tick) -> str:
            counts = page_restore.look(archive, identity, tick)
            _keep("backup", identity=identity, archive=archive, counts=counts)
            return f"The key opens this backup, and all {counts['files']} files in it are whole. Nothing has been changed yet."

        return _start(request, cfg, "Looking inside the backup", ("/setup/restore/review", "See what would come in"), work, again)

    def _review_page(request: Request, cfg, opened: _Held, status: int = 200, **model):
        coming = page_restore.in_backup(opened.counts)
        try:
            now = page_restore.here(cfg.data_root)
            newer = bool(now.files and coming.last_change and max(now.last_entry, now.last_change) > coming.last_change)
            if not newer and (status == 200 or opened.apart is None):  # a refused form shows the last answer: it reads every file
                opened.apart = page_restore.not_in_backup(cfg.data_root, opened.counts)
            reads = any(page_restore.holds_papers(p) for p in cfg.raw_roots.values())
        except (UserError, OSError):
            return _restore_page(request, cfg, 422, error=UNREADABLE)
        return _page(request, "restore_review.html", status, cfg=cfg, **{
            "ticket": opened.ticket, "now": now, "coming": coming, "papers": opened.counts["raw"],
            "made_on": opened.counts["machine"], "in_drive": drive_mode(cfg.data_root) != "local",
            "newer_here": newer, "apart": opened.apart,
            "reads_papers": reads, "take_papers": not reads, "papers_folder": str(_new_folder(state.ctx.home / "Restored papers")),
            "set_aside": False, **model,
        })

    @router.get("/setup/restore/review")
    def restore_review(request: Request):
        cfg, opened = _config(), _waiting("backup")
        if cfg is None:
            return no_config()
        return RedirectResponse("/setup/restore", status_code=303) if opened is None else _review_page(request, cfg, opened)

    @router.post("/setup/restore/run")
    async def restore_run(request: Request):
        cfg, opened, form = _config(), _waiting("backup"), await _form(request)
        if cfg is None:
            return no_config()
        if opened is None or form.get("ticket") != opened.ticket:
            return _restore_page(request, cfg, 422, error="That backup isn't open any more, so nothing was changed. Open it again.")
        set_aside, papers = form.get("existing") == "aside", form.get("papers", "")
        typed = form.get("papers_folder", "")
        def again(status, error):
            return _review_page(
                request, cfg, opened, status, error=error, set_aside=set_aside, take_papers=papers == "bring", papers_folder=typed)
        raw_to = page_restore.typed_path(typed) if papers == "bring" else None
        try:
            has_records = bool(page_restore.records_in(cfg.data_root))
        except (UserError, OSError):
            return _restore_page(request, cfg, 422, error=UNREADABLE)
        if has_records and not set_aside:
            return again(422, "Nothing was changed. To restore, tick the box that sets aside the records already here.")
        if opened.counts["raw"] and papers not in ("bring", "leave"):
            return again(422, "Nothing was changed. Say whether to bring the papers back too.")
        if papers == "bring" and raw_to is None:
            return again(422, "Nothing was changed. Give the whole path of a new folder for the papers, such as C:\\Restored papers.")
        try:
            _gate(cfg, "Restore", raw_to=raw_to)
        except (UserError, GateRefused) as exc:
            return again(403, _said(cfg, exc))

        def work(tick) -> str:
            try:
                done = page_restore.restore(state.ctx, opened.archive, opened.identity, opened.counts,
                                            raw_to=raw_to, set_aside=set_aside, tick=tick)
            except UserError as exc:
                raise UserError(f"{page_restore.plain(exc)} Open Restore a backup to look again.") from None
            held.pop("backup", None)
            return f"{_told(state.ctx, done, opened.counts, raw_to)} {_refresh()}"

        return _start(request, cfg, "Restoring the backup", ("/", "Open Home"), work, again)

    def _refresh() -> str:
        """Update the database, so the page never shows the old records beside the restored ones."""
        try:
            return setup_actions.run_rebuild_action(state, state.ctx.require())
        except Exception as exc:
            if not isinstance(exc, (UserError, GateRefused)):
                state.log(exc)
            try:
                state.ctx.cache_db.unlink(missing_ok=True)  # it is made from the records, and these were the old ones
            except OSError:
                pass
            return "The last step is left to you: press Update database on Setup."

    @router.post("/setup/restore/forget")
    def restore_forget():
        if not state.run_lock.acquire(blocking=False):  # the restore may be the task that runs
            state.set_setup_notice("warn", "Another setup task is still running. If it is the restore, press Cancel on its page to stop it.")
            return RedirectResponse("/setup", status_code=303)
        state.run_lock.release()
        if held.pop("backup", None) is None:  # restored already, in another tab, or forgotten after half an hour
            state.set_setup_notice("warn", "No backup is open any more. If you already restored it, that restore stays.")
            return RedirectResponse("/setup", status_code=303)
        state.set_setup_notice("ok", "Nothing was restored, and your records are as they were. The backup key you pasted is forgotten.")
        return RedirectResponse("/setup", status_code=303)

    # ---- going back to records a restore set aside ----------------------------------------

    def _back_page(request: Request, cfg, name: str, status: int = 200, **model):
        try:
            root, aside = page_restore.check_go_back(state.ctx, name)
            facts = {"now": page_restore.here(root), "then": page_restore.here(aside),
                     "since": page_restore.changed_since(state.ctx, root, aside)}
        except (UserError, OSError) as exc:
            return _restore_page(request, cfg, 422, error=_said(cfg, exc) if isinstance(exc, UserError) else UNREADABLE)
        return _page(request, "restore_back.html", status, cfg=cfg, folder=name, when=page_restore.set_aside_when(aside),
                     in_drive=drive_mode(root) != "local", **facts, **model)

    @router.post("/setup/restore/back")
    async def back_look(request: Request):
        cfg = _config()
        if cfg is None:
            return no_config()
        if state.mode == "fixtures":
            return _restore_page(request, cfg, 422, error=DEMO)
        return _back_page(request, cfg, (await _form(request)).get("folder", ""))

    @router.post("/setup/restore/back/run")
    async def back_run(request: Request):
        cfg = _config()
        if cfg is None:
            return no_config()
        if state.mode == "fixtures":
            return _restore_page(request, cfg, 422, error=DEMO)
        form = await _form(request)
        name = form.get("folder", "")
        if form.get("understood") != "1":
            return _back_page(request, cfg, name, 422, error="Nothing was changed. Tick the box to say which records to use.")
        try:
            page_restore.check_go_back(state.ctx, name)
            _gate(cfg, "Going back to records set aside")
        except (UserError, GateRefused) as exc:
            return _restore_page(request, cfg, 422, error=_said(cfg, exc))

        def work(tick) -> str:
            return f"{page_restore.go_back(state.ctx, name, tick)} {_refresh()}"

        return _start(request, cfg, "Going back to the records set aside", ("/", "Open Home"), work,
                      lambda status, error: _restore_page(request, cfg, status, error=error))

    @router.get("/setup/backup/key/save")
    def key_reload():
        """A reload or profile switch after a form lands on its first page."""
        return RedirectResponse("/setup/backup/key", status_code=303)

    @router.get("/setup/restore/look")
    @router.get("/setup/restore/run")
    @router.get("/setup/restore/forget")
    @router.get("/setup/restore/back")
    @router.get("/setup/restore/back/run")
    def restore_reload():
        return RedirectResponse("/setup/restore/review", status_code=303)

    return router


def _new_folder(folder: Path) -> Path:
    n = 1
    place = folder
    while place.exists():
        n += 1
        place = folder.with_name(f"{folder.name} {n}")
    return place


def _named(ctx: Context, folders: list[Path]) -> str:
    """Folders as the owner finds them in File Explorer."""
    return ", ".join(f'"{setup_waiting.folder_words(ctx, p)}"' for p in folders)


def _inside(counts: dict, tokens: list[str]) -> str:
    """The folders among the backup's papers of these roots, a few of them, to know the papers by."""
    parts = [n.split("/") for n in counts["names"] if n.startswith("raw/")]
    names = sorted({p[2] for p in parts if p[1] in tokens and len(p) > 3})
    more = f" and {len(names) - 5} more" if len(names) > 5 else ""
    return f", from the folder(s) {', '.join(f'"{n}"' for n in names[:5])}{more}" if names else ""


def _told(ctx: Context, done: page_restore.Outcome, counts: dict, raw_to: Path | None) -> str:
    folders = ctx.require().raw_roots
    made = f" made on {counts['created']}" if counts["created"] else ""
    parts = [f"Restored the backup{made}: {page_restore.in_backup(counts).files} file(s) of records."]  # counted as the comparison counts
    if done.kept:
        parts.append(f"The records that were here are kept, unchanged, in the folder \"{done.kept}\" next to the data folder.")
    if done.papers:
        parts.append(f"{done.papers} paper(s) are back, in the folder you chose.")
        if done.papers_left:
            still = _named(ctx, [folders[t] for t in done.papers_left if t in folders])
            parts.append(
                f"Diagnoser still reads your papers from the folder it already used here, because that one holds papers: {still}. "
                f"If a paper can't be opened, copy it there from the folder you chose, {_named(ctx, [raw_to])}."
            )
        else:
            parts.append("Diagnoser reads your papers from there now, so put new papers in that folder too.")
    elif counts["raw"]:
        parts.append(f"The {counts['raw']} paper(s) in the backup were left out.")
        if done.papers_missing:
            lost = sum(1 for n in counts["names"] if n.startswith("raw/") and n.split("/")[1] in done.papers_missing)
            parts.append(
                f"{lost} of them can't be opened on this computer{_inside(counts, done.papers_missing)}. What was read from them is in your records. "
                "To get the papers too, do it now, before you add anything new: open Restore a backup again, choose the same backup, "
                "tick the box that sets aside the records already here, and choose to bring the papers back into a new folder."
            )
        if there := [folders[t] for t in counts["raw_tokens"] if t in folders]:
            parts.append(f"Diagnoser looks for {'the others' if done.papers_missing else 'them'} in {_named(ctx, there)}. If one can't be opened, put it there.")
    if done.key_added:
        parts.append("New backups on this computer use the same backup key.")
    elif done.key_unused:
        parts.append("New backups on this computer use another backup key, so keep both keys.")
    return " ".join(parts)
