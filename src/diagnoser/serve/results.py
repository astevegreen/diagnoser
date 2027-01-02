"""The routes of "Read results from this" (note_reading.py): the confirm screen, the reading itself, and setting one aside.

Opening the confirm screen reads the note, its original file and the cost, and starts nothing. Only its button sends
the document to Gemini, as one background task under the same lock, gates, limits and cache as any extract. The form
carries the page count the screen showed, so a POST that didn't come from the screen is refused.

For a paper the owner keeps on this computer (`Entry.kept_as_note`) the screen says so, and that its button sends it after
all: the button is the newer word, and nothing else here lifts that.

The screen asks who wrote the document when nobody has said (sending.py). For one the owner or an AI chat wrote it shows
the masked lines, or the pages and pictures, that would be sent, and the form carries their mark: the button is the
owner's approval of those."""

from __future__ import annotations

import dataclasses
import re
import threading
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser import (
    cli, extract, gates, inventory, keystore, long_texts, note_reading, review_files, review_trust, sending,
    sent_papers, setup_checklist, setup_fixes, setup_reading, setup_waiting, transcribe, verifylock,
)
from diagnoser.errors import GateRefused, UserError, log_exception
from diagnoser.layout import DOC_ID, PROFILE
from diagnoser.pages import SCAN, SCAN_TEXT, TEXT
from diagnoser.records import AUTHORS
from diagnoser.serve import tasks

_DOC = re.compile(rf"{PROFILE}/{DOC_ID}")
DEMO = ("Demo mode never calls the live Gemini API, so nothing is read here. "
        "Start Diagnoser normally when you're ready to read your own documents.")
NO_KEY = "no Gemini API key is stored; add one under AI reader key on Setup"


def read_note(state, cfg, note: note_reading.Held, transcriber, *, on_progress=None, cancel=None) -> str:
    """Read one local note for results and stage them for review. Returns plain-English counts; raises with the note untouched."""
    with sent_papers.told(cfg.data_root, str(cfg.machine_id)):
        return _read_note(state, cfg, note, transcriber, on_progress=on_progress, cancel=cancel)


def _read_note(state, cfg, note: note_reading.Held, transcriber, *, on_progress, cancel) -> str:
    reading = note_reading.Reading(cfg, note, still_wanted=lambda: cancel is None or not cancel.is_set())
    doubted = review_trust.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
    rep = extract.run_extract(
        cfg, transcriber, [note.doc_id], on_error=lambda exc: log_exception(state.ctx.logs_dir, exc),
        on_progress=on_progress, cancel=cancel, reading=reading,
    )
    if rep.problems or rep.usage:
        setup_fixes._write_action_log(state.ctx.logs_dir, "extract", "\n".join(rep.problems + rep.usage))
    if rep.cancelled or (not rep.staged and cancel is not None and cancel.is_set()):
        raise tasks.TaskCancelled("Cancelled. The note is as it was. If Gemini had already answered, its reply is kept and reading again is free.")
    if not rep.staged:
        if trouble := setup_reading.gemini_trouble(rep):
            why, fix = trouble[0]  # one document, so one reason
            if fix.href == "/setup/run/extract":  # a note is read again from its own page
                fix = setup_fixes.FixAction("Back to this document", f"/review/{note.profile}/{note.doc_id}")
            raise setup_reading.NotAllRead(f"The document wasn't read. {why} The note is as it was.", fix, 0, 1)
        reason = next(iter(rep.skipped), "the document was not read")
        if "paid once" in reason:
            reason = "Gemini's reply didn't fit, so no results were read. It was charged once; reading again sends the document again"
        raise UserError(f"{reason.rstrip('.')}. The note is as it was")
    dates_note = setup_reading.hold_doubted_dates(state, cfg, doubted) if cfg.auto_read_digital_labs else ""
    verified = note.revision is not None
    tail = "The note stays in force until you verify them." if verified else "Nothing counts until you verify the document."
    return f"Read {rep.rows_read()} from this document. Check the rows on Review. {tail}{dates_note}"


def would_send(cfg, entry, path, author: str) -> sending.Outgoing | None:
    """What a personal note would send under `author`, or None for a clinic's."""
    if author not in inventory.PERSONAL:
        return None
    return sending.outgoing(path, dataclasses.replace(entry, author=author), setup_waiting.personal_masker(cfg.data_root))


def as_sent(cfg, entry, author: str | None):
    """The note's inventory entry as if the owner had just allowed it: the button is a newer word than any before. A
    refusal for one of more pages than a run may send."""
    entry = dataclasses.replace(entry, author=author, sending=None)
    if extract.too_long(entry, ceiling := extract.page_ceiling(cfg)):
        raise UserError(f"it is {extract.split_reason(ceiling)}")
    return entry


def router(state) -> APIRouter:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import _load, _render

    r = APIRouter()

    def page(request: Request, cfg, profile: str, doc_id: str, status: int = 200, error: str | None = None, fixes=(), author: str = ""):
        """The confirm screen; `blocked` says why there is nothing to confirm. `author` is the one just picked on it."""
        model = {"blocked": None, "filename": doc_id, "doc_type": None, "doc_date": None, "lines": 0, "pages": 0, "estimate": "",
                 "kept": None, "kept_here": False, "verified": False, "reading_open": False, "asks_whose": False, "author": None, "out": None, "paged": False, "scans": 0,
                 "place": None, "labels": setup_waiting.AUTHOR_LABELS}
        try:
            note = note_reading.require(cfg.data_root, profile, doc_id)
            model |= {"doc_type": note.record.get("doc_type"), "doc_date": note.record.get("doc_date"),
                      "lines": note.record.get("lines") or 0, "verified": note.revision is not None}
            entry, path = note_reading.source(cfg, profile, doc_id)
            note_reading.check_identities(cfg.data_root, note)
            known = (author, note.drafted_author, entry.author, note.record.get("authored_by"))
            author = next((a for a in known if a in AUTHORS), None)
            out = would_send(cfg, entry, path, author)
            pages = extract.pages_sent(as_sent(cfg, entry, author))
            model |= {"paged": entry.source_kind != TEXT, "scans": sum(k in (SCAN, SCAN_TEXT) for k in entry.page_kinds),
                      "place": long_texts.where(entry), "kept_here": entry.kept_as_note}
            model |= {"filename": Path(entry.path).name, "pages": pages, "estimate": extract.estimate(pages), "author": author, "out": out,
                      "kept": extract.kept_reply(cfg.data_root, profile, entry, transcribe.DEFAULT_MODEL, out) if author else None}
        except AssertionError:  # the tests' network guard
            raise
        except Exception as exc:
            blocked = str(exc) if isinstance(exc, UserError) else "a file couldn't be read; try again"
            if not isinstance(exc, (UserError, OSError)):  # a damaged PDF or picture
                state.log(exc)
                blocked = "the original file couldn't be read"
            model["blocked"] = setup_fixes.redact_message(state.ctx, cfg, blocked)
            model["reading_open"] = review_files.open_reading(note_reading._staging(cfg.data_root, profile, doc_id) or {}) is not None
            note = note_reading.held(cfg.data_root, profile, doc_id)
            model["asks_whose"] = note is not None and note_reading.asks_whose(cfg.data_root, note)
        low, high = extract.PAGE_COST_USD
        return _render(
            "review_results.html", status, mode=state.mode, profile=profile, doc_id=doc_id, error=error, error_fixes=list(fixes),
            has_gemini_key=setup_checklist._has_gemini_key(state)[0], page_cost=f"${low:.2f} to ${high:.2f}",
            nav=build_nav_context(state, request, cfg, profile), **model,
        )

    def config(profile: str, doc_id: str):
        cfg = _load(state)
        return cfg if cfg is not None and cfg.data_root and _DOC.fullmatch(f"{profile}/{doc_id}") else None

    @r.get("/review/{profile}/{doc_id}/results")
    def results_confirm(request: Request, profile: str, doc_id: str, author: str = ""):
        cfg = config(profile, doc_id)
        if cfg is None:
            return RedirectResponse("/review", status_code=303)
        return page(request, cfg, profile, doc_id, author=author)

    @r.get("/review/{profile}/{doc_id}/results/page/{n}.jpg")
    def results_picture(profile: str, doc_id: str, n: int):
        """A page that goes as its picture: the same JPEG the reading sends, made in memory."""
        cfg = config(profile, doc_id)
        if cfg is None:
            return PlainTextResponse("Not found.", status_code=404)
        try:
            note_reading.require(cfg.data_root, profile, doc_id)
            entry, path = note_reading.source(cfg, profile, doc_id)
            picture = setup_waiting.page_picture(path, entry, n)
        except UserError as exc:
            return PlainTextResponse(setup_fixes.redact_message(state.ctx, cfg, f"This picture can't be shown: {exc}."), status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This picture can't be shown: its file couldn't be read.", status_code=404)
        return Response(picture, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @r.post("/review/{profile}/{doc_id}/results")
    def results_start(request: Request, profile: str, doc_id: str, confirm_pages: str = Form(""), author: str = Form(""), mark: str = Form(""),
                      kept_here: str = Form("")):
        cfg = config(profile, doc_id)
        if cfg is None:
            return RedirectResponse("/review", status_code=303)

        def plain(exc: Exception, status: int):
            return setup_fixes.explain_error(state.ctx, cfg, str(exc), action="extract", status_code=status, is_fixtures=state.mode == "fixtures")

        def refused(exc: Exception, status: int):
            text, fixes = plain(exc, status)
            return page(request, cfg, profile, doc_id, status, text, fixes, author)

        if not state.run_lock.acquire(blocking=False):
            return refused(UserError("Another setup task is already running. Wait a moment and try again."), 409)
        try:
            gates.check_encryption(state.ctx, cfg, what="Read results")
            note = note_reading.require(cfg.data_root, profile, doc_id)
            entry, path = note_reading.source(cfg, profile, doc_id)
            note_reading.check_identities(cfg.data_root, note)
            if author not in AUTHORS:
                raise UserError("say who wrote this document first")
            if setup_reading.parse_confirm_pages(confirm_pages) != extract.pages_sent(as_sent(cfg, entry, author)):
                raise UserError("check the pages and the estimate below, then press the button to send them")
            if entry.kept_as_note and kept_here != "1":  # kept since the page was opened, which didn't say so
                raise UserError("you said that this paper stays on this computer. Read what it says about that below, then press the button to go ahead")
            out = would_send(cfg, entry, path, author)
            if out is not None and out.mark != mark:
                raise UserError("what would be sent isn't what this page showed; look at it below, then press the button to send it")
            if state.mode == "fixtures":
                raise UserError(DEMO)
            transcriber = cli.make_transcriber()
            if isinstance(transcriber, transcribe.GeminiTranscriber) and transcriber._client is None and not keystore.has_gemini_key():
                raise UserError(NO_KEY)
            if out is None:  # this button is the newer word on a paper that was kept here
                sending.decide(cfg.data_root, doc_id, None, author=author)
            else:
                sending.decide(cfg.data_root, doc_id, inventory.SEND, out.mark, author)
            task = tasks.create_task(state, "extract", label="Read results from a note",
                                     next_href=f"/review/{profile}/{doc_id}", next_label="Open the document on Review")
        except GateRefused as exc:
            state.run_lock.release()
            return refused(exc, 403)
        except UserError as exc:
            state.run_lock.release()
            return refused(exc, 422)
        except Exception as exc:
            state.run_lock.release()
            state.log(exc)
            return refused(UserError("the reading couldn't start; look for the newest error file in the logs folder"), 500)

        def work() -> None:
            try:
                summary = read_note(
                    state, cfg, note, transcriber, cancel=task.cancel_event,
                    on_progress=lambda done, total, read: tasks.update_progress(state, task.task_id, done, total, read),
                )
            except tasks.TaskCancelled as exc:
                tasks.finish_task(state, task.task_id, status="cancelled", summary=str(exc))
            except setup_reading.NotAllRead as exc:
                tasks.finish_task(state, task.task_id, status="failed", error=str(exc) + sent_papers.after(exc), next_step=(exc.fix.href, exc.fix.label), papers=(0, 1))
            except UserError as exc:
                tasks.finish_task(state, task.task_id, status="failed", error=plain(exc, 422)[0] + sent_papers.after(exc))
            except Exception as exc:
                state.log(exc)
                tasks.finish_task(state, task.task_id, status="failed",
                                  error="The reading couldn't finish; look for the newest error file in the logs folder. The note is as it was." + sent_papers.after(exc))
            else:
                tasks.finish_task(state, task.task_id, status="completed", summary=summary)
            finally:
                state.run_lock.release()

        try:
            threading.Thread(target=work, name="diagnoser-task-results", daemon=True).start()
        except Exception:
            tasks.finish_task(state, task.task_id, status="failed", error="Could not start background task.")
            state.run_lock.release()
            raise
        return RedirectResponse(f"/setup/tasks/{task.task_id}", status_code=303)

    @r.post("/review/{profile}/{doc_id}/results/set-aside")
    def results_set_aside(request: Request, profile: str, doc_id: str):
        cfg = config(profile, doc_id)
        if cfg is None:
            return RedirectResponse("/review", status_code=303)
        verifylock.hold(cfg.data_root, cfg.machine_id)
        try:
            status = note_reading.set_aside(cfg.data_root, profile, doc_id, cfg.machine_id)
        except (UserError, OSError) as exc:
            # An OSError's text can hold a path, so it gets a fixed message.
            reason = str(exc) if isinstance(exc, UserError) else "a file couldn't be written; try again"
            return page(request, cfg, profile, doc_id, 422, setup_fixes.redact_message(state.ctx, cfg, reason))
        back = "/review" if status == "verified" else f"/review/{profile}/{doc_id}"
        return RedirectResponse(f"{back}?msg=reading_set_aside", status_code=303)

    return r
