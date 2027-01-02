"""Reading new papers from the page: what is checked again before anything is sent, the run itself, and what it says afterwards."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from diagnoser import (
    cli, extract, gates, keystore, rebuild, review_trust, sending, sent_papers, transcribe,
)
from diagnoser.config import MachineConfig
from diagnoser.errors import UserError, log_exception
from diagnoser.serve.tasks import TaskCancelled
from diagnoser.setup_fixes import FixAction, _write_action_log
from diagnoser.setup_papers import SEND_AGAIN, ExtractPreview, ReadyFile, select_extract_candidates, whose_doubts


def is_fixtures_extract_allowed(
    file_type: str,
    preview: ExtractPreview,
    *,
    text_as_note: bool,
) -> bool:
    """In --fixtures mode, only explicitly local-only batches (CSVs, or text notes with text_as_note) are allowed."""
    if file_type == "csv":
        return preview.ready_pdf == 0 and preview.ready_text == 0
    if text_as_note and file_type == "text":
        return preview.ready_pdf == 0
    if text_as_note and preview.ready_pdf == 0 and preview.ready_text > 0:
        return True
    return preview.kept_notes > 0 and preview.uses_gemini_count == 0  # the owner's own files, kept on this computer


class PagesOverCeiling(UserError):
    """A batch over the page ceiling that the owner hasn't confirmed at its own page count.

    `href` opens the confirm screen on that batch, with its pages, the estimate and the go-ahead box."""

    def __init__(self, message: str, href: str):
        super().__init__(message)
        self.href = href


class PagesChanged(PagesOverCeiling):
    """A batch that would send more than the New papers page showed when the owner pressed its button."""


@dataclass(frozen=True)
class ShownPages:
    """What the New papers page said it would send at most: its pages in all, and the second model it named."""

    pages: int
    second_model: str = ""
    files: dict[str, str] | None = None  # doc_id -> how it goes (sending.way), for each file it named; None for a form without them
    doubts: frozenset[str] = frozenset()  # the papers it said may be somebody else's
    batch: bool = False  # it named one batch ("This batch: ..."), so any other file is outside it, one that stays here too
    mark: str = ""  # the `again_mark` of a form that sends papers again
    note: bool = False  # its "store locally as notes" box was ticked when it opened, so it said text files stay here


def parse_shown(pages: str | None, second_model: str | None, files: str | None = None, batch: str | None = None,
                mark: str | None = None, doubts: str | None = None, note: str | None = None) -> ShownPages:
    """The page's own counts from its hidden fields. A missing or garbled count is none shown, and without its files the
    batch is refused (`check_extract_pages`)."""
    named = None if files is None else {doc_id: how for doc_id, _, how in (f.partition(":") for f in files.split())}
    return ShownPages(parse_confirm_pages(pages) or 0, str(second_model or ""), named if pages is not None else None,
                      frozenset((doubts or "").split()), bool(batch), str(mark or ""), note == "1")


def model_of(transcriber) -> str:
    """The model the page checks refused replies under: the transcriber's, or the one a run makes by default."""
    return getattr(transcriber, "model", None) or transcribe.DEFAULT_MODEL


def extract_batch_href(file_type: str, batch_limit: int | None, text_as_note: bool) -> str:
    """The confirm screen for one batch (the type and number are form choices, never a name)."""
    from urllib.parse import urlencode

    if file_type == SEND_AGAIN:
        return _SEND_AGAIN.href
    query = {"file_type": file_type, "batch_limit": batch_limit or "", "text_as_note": "1" if text_as_note else ""}
    return "/setup/run/extract?" + urlencode(query) + "#extract-confirm"


def parse_confirm_pages(raw: str | None) -> int | None:
    """The page count the owner's go-ahead was given for, or None without one."""
    try:
        return int(str(raw or "").strip())
    except ValueError:
        return None


def extract_plan(cfg: MachineConfig, doc_ids: list[str] | None, *, text_as_note: bool, model: str) -> extract.DryRun:
    """What a batch would send, counted as the run itself chooses its documents (extract.dry_run)."""
    return extract.dry_run(cfg, model, doc_ids, text_as_note=text_as_note)


def check_extract_pages(
    cfg: MachineConfig,
    doc_ids: list[str] | None,
    *,
    text_as_note: bool,
    confirmed_pages: int | None,
    model: str,
    file_type: str = "all",
    batch_limit: int | None = None,
    shown: ShownPages | None = None,
    files: list[ReadyFile] | None = None,
) -> None:
    """Refuse a batch over the machine's page ceiling unless the owner's go-ahead was given for its own page count, and
    any batch that would send more than the page it was started from had `shown`, or one of the batch's
    `files` that it hadn't named or that would go another way than it said. A file it hadn't named that stays here is fine,
    unless the page named one batch.

    The confirm screen sends the count it showed; a different batch, or one that changed since, asks again."""
    plan = extract_plan(cfg, doc_ids, text_as_note=text_as_note, model=model)
    if not plan.over or confirmed_pages == plan.pages:
        if shown is None:
            return
        new_second = bool(plan.second_pages) and plan.second_model != shown.second_model
        if plan.pages <= shown.pages and not new_second:
            named, batch = shown.files, files or []
            if named is None:
                raise PagesChanged(
                    "Nothing was sent: the page you pressed the button on didn't say which files it would send. "
                    "Look at the list here, then start it.",
                    extract_batch_href(file_type, batch_limit, text_as_note),
                )
            unnamed = sum(1 for f in batch if (f.pages or shown.batch) and f.doc_id not in named)
            other = sum(1 for f in batch if f.doc_id in named and not sending.same_way(named[f.doc_id], f.way, sent=f.pages > 0))
            if not unnamed and not other:
                return
            which = "the batch on this page didn't name" if shown.batch else "this page didn't name"
            why = [f"{unnamed} file(s) that {which} would {'be read' if shown.batch else 'go to Gemini'} now"] if unnamed else []
            why += [f"{other} file(s) would now go another way than this page said, because the file, whose it is, who wrote it, "
                    "what you allowed or your privacy list changed"] if other else []
            raise PagesChanged(
                f"Nothing was sent: {', and '.join(why)}. Look at the new list, then start it.",
                extract_batch_href(file_type, batch_limit, text_as_note),
            )
        most = "up to " if plan.second_pages else ""
        raise PagesChanged(
            f"Nothing was sent: what waits for Gemini changed since this page was opened. This batch would now send {most}"
            f"{plan.pages} pages, {plan.estimate} (an estimate)"
            + (f", {plan.second_pages} of them to the second model" if plan.second_pages else "")
            + f". The page had shown {shown.pages} pages in all{', and not that model' if new_second else ''}. "
            "Look at the new count, then start it.",
            extract_batch_href(file_type, batch_limit, text_as_note),
        )
    asked = (f"The go-ahead was for {confirmed_pages} pages, but this batch" if confirmed_pages is not None
             else "This batch")
    raise PagesOverCeiling(
        f"{asked} would send {plan.pages} pages to Gemini, {plan.estimate} (an estimate), over this machine's limit "
        f"of {plan.ceiling} pages. Check this batch's pages and tick its box to send them, or pick a smaller batch.",
        extract_batch_href(file_type, batch_limit, text_as_note),
    )


def check_whose(cfg: MachineConfig, files: list[ReadyFile], shown: ShownPages, href: str) -> None:
    """Finish the look at the names on the papers that are about to be sent, however long it takes, and refuse when one may
    be somebody else's and the page didn't say so: it had no time to look at all of them, or something changed since."""
    found = whose_doubts(cfg, [f for f in files if f.pages], seconds=None)
    if new := len(found.keys() - shown.doubts):
        raise PagesChanged(
            f"Nothing was sent: {new} paper(s) may be somebody else's, and the page you started from didn't say so yet. "
            "Look for the words Look first in the list here, then start it.", href)


class NotAllRead(UserError):
    """A run that stopped early or read nothing, in plain words. `read` of the `total` papers it set out to read were read, and
    `fix` is the one place to go on from."""

    def __init__(self, message: str, fix: FixAction, read: int = 0, total: int = 0):
        super().__init__(message)
        self.fix, self.read, self.total = fix, read, total


_AGAIN = FixAction("Back to New papers", "/setup/run/extract")
# Without a "#": from New papers itself, a link to a place on it would only scroll, and leave the old list and its old button standing.
_SEND_AGAIN = FixAction("Go to New papers", "/setup/run/extract?look=again")
_NEW_KEY = FixAction("Put in a new AI reader key", "/setup#gemini-key")
_NO_ANSWER = ("The AI reader is too busy or isn't answering just now. Wait a while, then try again.", _AGAIN)
# Why Gemini read nothing more, in ordinary words, and where to go. The first kind that a run met is said, in this order.
_GEMINI_TROUBLE = {
    transcribe.KEY_REJECTED: ("The AI reader key saved on this computer was refused, so no paper can be read with it. "
                              "Put in a new key on Setup, then read the papers again.", _NEW_KEY),
    transcribe.QUOTA_REACHED: ("The AI reader has reached its limit for now. Wait a few minutes, then try again. If it says the same, try again tomorrow. "
                               "If it still says so then, ask the person who set this up to look at the limit.", _AGAIN),
    "network": ("This computer couldn't reach the AI reader over the internet, or the connection broke off. Check that the internet works, then try again. "
                "A paper that was being read may be charged again.", _AGAIN),
    transcribe.UNAVAILABLE: _NO_ANSWER,
    # A reply that didn't come in time may still have been charged (owner, 26 Dec 2026); a reader that is too busy says no at once.
    "timeout": (_NO_ANSWER[0] + " A paper that was being read may be charged again.", _AGAIN),
    "request": ("The AI reader refused what was sent. Try again. If it says the same, ask the person who set this up.", _AGAIN),
}


def gemini_trouble(rep: extract.ExtractReport) -> list[tuple[str, FixAction]]:
    """Why Gemini left papers unread, for the page, each reason once with the one thing that helps; none when it answered for each."""
    kinds = set(rep.unanswered) - ({transcribe.UNAVAILABLE} if "timeout" in rep.unanswered else set())  # the longer one says both
    return list(dict.fromkeys(said for kind, said in _GEMINI_TROUBLE.items() if kind in kinds))


def again_mark(state: Any, cfg: MachineConfig, doc_ids: list[str]) -> str:
    """What a "Send again" form was made for: the unusable answers kept for its papers, and that nothing was sent again since.
    The second part changes with each such run (`run_extract_action`) and with each start of the page, as a connection that
    broke off, or the same answer once more, leaves the kept answers as they were."""
    kept = []
    for doc_id in sorted(doc_ids):
        for path in sorted((cfg.data_root / "staging").glob(f"*/{doc_id}.json")):
            try:
                transcripts = json.loads(path.read_text(encoding="utf-8"))["transcripts"]
                kept.append([doc_id, {slot: entry for slot, entry in transcripts.items() if slot.startswith(transcribe.REJECTED)}])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                kept.append([doc_id, None])
    return hashlib.sha256(json.dumps([getattr(state, "again_round", ""), kept], sort_keys=True).encode()).hexdigest()


def check_again(state: Any, cfg: MachineConfig, doc_ids: list[str] | None, shown: ShownPages | None) -> None:
    """Refuse a "Send again" form that was used already, or whose papers or kept answers changed since: each sends at most once."""
    if shown is not None and shown.mark != again_mark(state, cfg, doc_ids or []):
        raise NotAllRead("This list has changed. Look at it again before sending.", replace(_SEND_AGAIN, label="Look at the list again"))


def _skip_hints(skipped: dict[str, int]) -> list[tuple[str, FixAction]]:
    """What the person can do about the files a run skipped, each with its page."""
    reasons = " ".join(skipped).lower()
    hints: list[tuple[str, FixAction]] = []
    if "paid once" in reasons:  # transcribe_cached's words for a reply that was kept and can't be used
        hints.append(("The AI reader answered, but its answer couldn't be used. New papers has a button to send such a paper again. "
                      "Sending a paper again may cost money again", _SEND_AGAIN))
    if "no profile" in reasons:
        hints.append(("Some skipped files need a person assigned on Inventory", FixAction("Assign profiles on Inventory", "/inventory#assign")))
    if any(why.lower() in reasons for why in (*sending.WAITING, sending.UNREADABLE, sending.LEFT_OUT)):
        hints.append(("Some wait for you on Read new papers: say who wrote them, or check what would be sent", FixAction("Open New papers", "/setup/run/extract")))
    if "it changed since" in reasons or "changed while this run" in reasons:
        hints.append(("Some weren't on the page you started from, or changed since: press Add new papers to see them", FixAction("Back to Setup", "/setup#checklist")))
    if "source mapping" in reasons:
        hints.append(("Some spreadsheets need column mapping on Source map", FixAction("Open column mappings", "/sources")))
    if "gemini api key" in reasons:
        hints.append(("Add an AI reader key on Setup (or extract text files as local scrubbed notes)", FixAction("Add AI reader key", "/setup#gemini-key")))
    if "file not found" in reasons or "file changed" in reasons or "not classified" in reasons:
        hints.append(("Run Scan record folders again to refresh changed files", FixAction("Scan record folders", "/setup#checklist")))
    return hints


def _unexplained(rep: extract.ExtractReport, missed: int) -> int:
    """How many of the `missed` papers none of the reasons said covers. A key or quota stop counts the paper it hit in `left`."""
    known = rep.left + sum(n for kind, n in rep.unanswered.items() if kind not in (transcribe.KEY_REJECTED, transcribe.QUOTA_REACHED))
    return max(0, missed - known - sum(n for why, n in rep.unread.items() if _skip_hints({why: n})))


def _read_elsewhere(rep: extract.ExtractReport) -> str:
    n = rep.elsewhere
    return f" {n} {'was' if n == 1 else 'were'} already read in the meantime." if n else ""


def _not_all_read(rep: extract.ExtractReport, more: str) -> NotAllRead | None:
    """What to say of a run that didn't read every paper it set out to, or None for one that did. `more` is said of the papers read.

    The main reason and its page come first, then the other reasons, then how many papers none of them covers, then what to do
    about files it never set out to read."""
    total = rep.to_read - rep.elsewhere  # a paper read elsewhere during the run is no failure of this one
    read = min(rep.staged, total)
    hints = _skip_hints(rep.skipped)
    if read == total and (total or not hints):
        return None
    if not total:
        first = "No papers were read."
    elif read:
        first = f"{read} of {total} papers {'was' if read == 1 else 'were'} read, and {total - read} {'was' if total - read == 1 else 'were'} not."
    else:
        first = "The paper wasn't read." if total == 1 else f"None of the {total} papers were read."
    trouble, of_these = gemini_trouble(rep), _skip_hints(rep.unread) if total else hints
    reasons = trouble + [(f"{h}.", fix) for h, fix in of_these]
    unknown = ""
    if (rest_of := _unexplained(rep, total - read)) or not reasons:
        them = ("the other one" if rest_of == 1 else f"the other {rest_of}") if reasons else "it" if rest_of == 1 else "them"
        unknown = f"Something went wrong while reading {them}. Try again. If it says the same, ask the person who set this up."
        if not reasons:
            reasons, unknown = [(unknown, _AGAIN)], ""
    (why, fix), others = reasons[0], " ".join(said for said, _ in reasons[1:])
    if others:
        why += f" For some of them it was something else: {others}" if trouble else f" {others}"
    if unknown:
        why += f" {unknown}"
    if left_out := [f"{h}." for h, fix_ in hints if (h, fix_) not in of_these]:
        why += f" Other papers were left out from the start: {' '.join(left_out)}"
    why += _read_elsewhere(rep)
    rest = f"What was read is ready for your review.{more} The rest stay on the list, so nothing is lost." if read else "Nothing is lost: what wasn't read stays on the list."
    return NotAllRead(f"{first} {why} {rest}", fix, read, total)


def run_extract_action(
    state: Any,
    cfg: MachineConfig,
    transcriber=None,
    *,
    text_as_note: bool = False,
    file_type: str = "all",
    batch_limit: int | None = None,
    confirm_pages: int | None = None,
    shown: ShownPages | None = None,
    on_progress=None,
    cancel=None,
    counted=None,
) -> str:
    """Extract pending documents (optionally filtered/limited) and return plain-English counts. Raises `NotAllRead` for a run
    that stopped early or read nothing. `counted(read, total)` is told how many papers were read of those it set out to read.

    A run over the page ceiling needs `confirm_pages`: the confirm screen's go-ahead, for this batch's page count.
    `shown` is what the page it was started from said it would send; a run never sends more."""
    gates.check_encryption(state.ctx, cfg, what="Read new papers")
    again = file_type == SEND_AGAIN
    text_as_note = text_as_note and not again
    model = model_of(transcriber)  # one model for the candidates and the page count, as the run uses
    doc_ids, preview = select_extract_candidates(
        cfg, file_type=file_type, batch_limit=batch_limit, text_as_note=text_as_note, model=model
    )
    needs_gemini = preview.ready_pdf > 0 or (preview.ready_text > 0 and not text_as_note)
    if shown is not None and shown.note and not text_as_note and not again and preview.ready_text:
        raise PagesChanged(
            "Nothing was sent: the page said text, Word and web-page files stay on this computer as notes, and the box that "
            "keeps them here was unticked since. To send them to Gemini, look at what would go first, with the box unticked, "
            "then start it there.", extract_batch_href(file_type, batch_limit, False))
    if transcriber is None:
        if getattr(state, "mode", "real") == "fixtures" and (
            needs_gemini or not is_fixtures_extract_allowed(file_type, preview, text_as_note=text_as_note)
        ):
            raise UserError(
                "Demo mode never calls the live Gemini API or reads your real password vault. "
                "Start Diagnoser normally when you're ready to extract your own files."
            )
        tr = cli.make_transcriber() if needs_gemini else None
        if isinstance(tr, transcribe.GeminiTranscriber) and tr._client is None and not keystore.has_gemini_key():
            raise UserError("no Gemini API key is stored; add one under AI reader key on Setup")
    else:
        tr = transcriber
    if again:
        check_again(state, cfg, doc_ids, shown)
    check_extract_pages(cfg, doc_ids, text_as_note=text_as_note, confirmed_pages=confirm_pages, model=model,
                        file_type=file_type, batch_limit=batch_limit, shown=shown, files=preview.files)
    if shown is not None:
        check_whose(cfg, preview.files, shown, extract_batch_href(file_type, batch_limit, text_as_note))
    if again and not doc_ids:
        raise NotAllRead("Nothing was sent: none of these papers can be sent again as things are now. New papers shows how each one stands.", _AGAIN)
    # Held to what was checked just now, whatever the pages change while the run goes on.
    extra: dict[str, Any] = {"promised": preview.ways}
    if again:
        extra["again"] = True
    if text_as_note:
        extra["text_as_note"] = True
    if on_progress is not None:
        extra["on_progress"] = on_progress
    if cancel is not None:
        extra["cancel"] = cancel
    if preview.second_pages and getattr(state, "mode", "real") != "fixtures":
        extra["second_transcriber"] = cli.make_second_transcriber(cfg)
    doubted = review_trust.dates_in_doubt(cfg.data_root) if cfg.auto_read_digital_labs else {}
    if again:
        state.again_round = secrets.token_hex(8)  # from here on papers may go out, so no form made before now is good again
    with sent_papers.told(cfg.data_root, str(cfg.machine_id)):
        rep = extract.run_extract(
            cfg,
            tr,
            doc_ids,
            on_error=lambda exc: log_exception(state.ctx.logs_dir, exc),
            **extra,
        )
        dates_note = hold_doubted_dates(state, cfg, doubted) if cfg.auto_read_digital_labs else ""
        if rep.problems or rep.usage:
            _write_action_log(state.ctx.logs_dir, "extract", "\n".join(rep.problems + rep.usage))

        if getattr(rep, "cancelled", False):
            raise TaskCancelled(
                f"Extract cancelled after staging {rep.staged} file(s) ({rep.rows_read()}).{dates_note}"
            )

        if preview.refused and extract.REJECTED_SKIP not in rep.skipped:  # a batch never held them, but no run says nothing of them
            rep.skipped[extract.REJECTED_SKIP] = preview.refused
        skipped_count = sum(rep.skipped.values()) - rep.elsewhere
        said = f" {second}" if (second := extract.second_summary(rep)) else ""
        if (unread := _not_all_read(rep, said + dates_note)) is not None:
            raise unread
    if counted is not None and (total := rep.to_read - rep.elsewhere):
        counted(min(rep.staged, total), total)
    msg = (f"Extracted {rep.staged} file(s) ({rep.rows_read()}) ready for your review." if rep.staged
           else "No papers were read." if rep.elsewhere
           else "No new files were read, so there is nothing new to review.")
    msg += _read_elsewhere(rep) + said + dates_note
    if skipped_count:
        msg += f" {skipped_count} file(s) skipped."
        if hints := _skip_hints(rep.skipped):
            msg += " " + "; ".join(h for h, _ in hints) + "."
    return msg


def hold_doubted_dates(state: Any, cfg: MachineConfig, before: dict[str, str]) -> str:
    """After a run: when a report just read casts doubt on the dates of ones already counted, update the database at once,
    so that their results are held. Returns what to say of it, "" when no report's dates came into doubt."""
    after = review_trust.dates_in_doubt(cfg.data_root)
    note = review_trust.doubts_note(before, after)
    if not note:
        return ""
    try:
        rebuild.run_rebuild(state.ctx, cfg)
    except (UserError, OSError, sqlite3.DatabaseError) as exc:
        if not isinstance(exc, UserError):
            log_exception(state.ctx.logs_dir, exc)
        return f" {note}. The database couldn't be updated with this yet, so Trends still counts them: press Update database on Setup."
    return f" {note}."


def reextract_state(root: Path, profile: str, doc_id: str) -> dict[str, Any] | None:
    """What the review page offers for one staged document: None unless it is a staged table or local text note.

    `text_as_note` picks the run's route; `stale` marks a table staged under a mapping that has since changed."""
    from diagnoser import review_files, sources

    try:
        staging = review_files.load(root, profile, doc_id)
    except UserError:
        return None
    if staging.get("status") != "staged":
        return None
    rec = staging.get("record") or {}
    kind, version = rec.get("source_kind"), str(rec.get("extractor_version") or "")
    if kind == "text" and version.startswith("text-note-"):
        return {"text_as_note": True, "stale": False, "missing": False}
    if kind != "tabular":
        return None
    stale, found = False, True
    try:
        found = False
        for tbl in sources.load_profile_tables(root, profile, layout="labs"):
            if tbl.mapping_id == rec.get("mapping"):
                found = True
                stale = version != f"tabular-{tbl.mapping_hash}"
                break
    except (UserError, OSError):
        found = True  # the mappings couldn't be read: say nothing rather than guess
    return {"text_as_note": False, "stale": stale, "missing": not found}


def run_reextract_action(state: Any, cfg: MachineConfig, profile: str, doc_id: str) -> str:
    """Read one staged table or local text note again under the current mapping. Local and free: never Gemini."""
    gates.check_encryption(state.ctx, cfg, what="Re-extract")
    offer = reextract_state(cfg.data_root, profile, doc_id)
    if offer is None:
        raise UserError("only a staged table or a local text note can be re-extracted here; a PDF or image needs a paid extract")
    rep = extract.run_extract(
        cfg, None, [doc_id], text_as_note=offer["text_as_note"],
        on_error=lambda exc: log_exception(state.ctx.logs_dir, exc),
    )
    if not rep.staged:
        reason = next(iter(rep.skipped), "it was not read")
        raise UserError(reason)
    return "Re-extracted under the current mapping; check the rows below."
