"""The New papers page's answers: who wrote each file, what a personal document would send, new copies and what stays here."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from fastapi import APIRouter, Form, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser import extract, inventory, long_texts, review_queue, sending, setup_fixes, setup_waiting
from diagnoser.errors import UserError
from diagnoser.layout import DOC_ID
from diagnoser.records import AUTHORS
from diagnoser.serve.setup_parts import _AUTHOR_FIELD, _KEEP_FIELD, _MARK_FIELD, _SENDING_MSG, _parts_message


def sending_router(state, render, load, messages: dict[str, tuple[str, str]]) -> tuple[APIRouter, Callable, Callable]:
    from diagnoser.serve.nav import build_nav_context
    from diagnoser.serve.page_base import MAX_FIELDS

    router = APIRouter()

    def _authors(cfg) -> dict:
        """The New papers page's files and what the owner said of each, one row for a long text."""
        return long_texts.by_file(setup_waiting.authors_model(cfg), inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json"))

    def _for_whole_files(root: Path, choices: dict[str, str]) -> dict[str, str]:
        """An answer for a long text's row goes for every part that the row stood for."""
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        out = dict(choices)
        for doc_id, author in choices.items():
            e = inv.entries.get(doc_id)
            if e is not None and e.part:
                read = extract.is_staged(root, doc_id)
                out |= {p.doc_id: author for p in inv.parts_of(doc_id) if p.author == e.author and extract.is_staged(root, p.doc_id) == read}
        return out

    def _next_check(cfg, choice: str, doc_id: str, said: int = 0) -> RedirectResponse:
        """On to the next file that waits for the owner's look, the same long text's next parts first. `said` is how many
        of its parts were answered for just now."""
        saved = f"?msg={_SENDING_MSG[choice]}"
        if said:
            saved += f"&parts={said}"
            try:
                left = len(_waiting(cfg, _parts(cfg, doc_id)[1])[0])
            except (UserError, OSError):  # the parts page says why
                left = None
            if left is not None:
                saved += f"&left={left}"
            if left != 0:
                return RedirectResponse(f"/setup/run/extract/check/{doc_id}/all{saved}", status_code=303)
        waiting = [r for r in _authors(cfg)["personal"] if r["state"] in ("check", "changed") and (r["doc_id"] != doc_id or r.get("parts"))]
        if not waiting:
            return RedirectResponse(f"/setup/run/extract{saved}", status_code=303)  # its top: what is ready, and the button
        return RedirectResponse(f"/setup/run/extract/check/{waiting[0]['doc_id']}{'/all' if waiting[0].get('parts') else ''}"
                                f"{saved}", status_code=303)

    @router.post("/setup/run/extract/authors")
    async def setup_authors(request: Request):
        """Who wrote each file, for one folder at a time. Only this page and Review record it."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        folder = form.get("folder") if form.get("folder") in AUTHORS else None
        root_token = str(form.get("root_token") or "")
        folder_name = str(form.get("folder_name") or "")
        remember = form.get("remember_folder") == "1"
        choices: dict[str, str] = {}
        for key, value in form.multi_items():
            m = _AUTHOR_FIELD.fullmatch(key)
            if m and (author := value if value in AUTHORS else folder):
                choices[m.group(1)] = author
        choices = _for_whole_files(cfg.data_root, choices)
        keep = [m.group(1) for k, v in form.multi_items() if v == "1" and (m := _KEEP_FIELD.fullmatch(k))]
        kept = changed = 0
        try:
            kept = sending.keep_here(cfg.data_root, keep, True) if keep else 0  # first, so that nothing is ever ready to send in between
            changed = sending.set_authors(cfg.data_root, choices)
            if folder in AUTHORS and remember and root_token and folder_name:
                changed += sending.set_folder_author(cfg.data_root, root_token, folder_name, folder, apply_undecided=False)
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/setup/run/extract?msg=authors_failed#authors", status_code=303)
        left = _authors(cfg)
        at = "#authors" if left["undecided"] or left["to_check"] else ""  # else the page's top: what is ready, and the button
        return RedirectResponse(f"/setup/run/extract?msg={'authors_kept' if kept and changed else 'paper_kept' if kept else 'authors_saved' if changed else 'unchanged'}{at}", status_code=303)

    @router.post("/setup/run/extract/folder-authors")
    async def setup_folder_authors(request: Request):
        """Update or clear saved default authors for folders."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        choices: dict[tuple[str, str], str | None] = {}
        for key, value in form.multi_items():
            if not key.startswith("fa-") or not isinstance(value, str):
                continue
            rest = key[3:]
            if "\x1f" not in rest:
                continue
            r_tok, folder_name = rest.split("\x1f", 1)
            choices[(r_tok, folder_name)] = value if value in AUTHORS else None
        try:
            changed = sending.set_folder_authors(cfg.data_root, choices)
        except (UserError, OSError) as exc:
            state.log(exc)
            changed = 0
        return RedirectResponse(f"/setup/run/extract?msg={'folder_authors_saved' if changed else 'unchanged'}#folder-defaults", status_code=303)

    @router.get("/setup/run/extract/folder-authors")
    def setup_folder_authors_reload():
        return RedirectResponse("/setup/run/extract#folder-defaults", status_code=303)

    @router.get("/setup/run/extract/authors")
    def setup_authors_reload():
        return RedirectResponse("/setup/run/extract#authors", status_code=303)

    def _check_page(request: Request, cfg, doc_id: str, status: int = 200, error: str | None = None, msg: str = ""):
        """What one personal document would send, exactly, with the owner's three choices."""
        out = entry = None
        try:
            entry, path = setup_waiting.personal_file(cfg, doc_id)
            out = sending.outgoing(path, entry, setup_waiting.personal_masker(cfg.data_root))
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "the file couldn't be opened; close it in other programs and try again"
            error = setup_fixes.redact_message(state.ctx, cfg, reason)
        except Exception as exc:  # a damaged PDF or picture
            state.log(exc)
            error = "the file couldn't be read, so there is nothing to show. Leave it out, or replace it and press Scan record folders on Setup"
        return render(
            "setup_sending.html", status, mode=state.mode, cfg=cfg, doc_id=doc_id, entry=entry, out=out, error=error,
            filename=entry.name if entry else doc_id, place=long_texts.where(entry), labels=setup_waiting.AUTHOR_LABELS,
            message=_parts_message(request) or messages.get(msg),
            nav=build_nav_context(state, request, cfg),
        )

    @router.get("/setup/run/extract/check/{doc_id}")
    def setup_check(request: Request, doc_id: str, msg: str = ""):
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id):
            return RedirectResponse("/setup/run/extract", status_code=303)
        return _check_page(request, cfg, doc_id, msg=msg)

    @router.get("/setup/run/extract/check/{doc_id}/page/{n}.jpg")
    def setup_check_picture(doc_id: str, n: int):
        """A page that goes as its picture: the same JPEG `extract` sends, made in memory."""
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id):
            return PlainTextResponse("Not found.", status_code=404)
        try:
            entry, path = setup_waiting.personal_file(cfg, doc_id)
            picture = setup_waiting.page_picture(path, entry, n)
        except UserError as exc:
            return PlainTextResponse(setup_fixes.redact_message(state.ctx, cfg, f"This picture can't be shown: {exc}."), status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This picture can't be shown: its file couldn't be read.", status_code=404)
        return Response(picture, media_type="image/jpeg", headers={"Cache-Control": "no-store"})

    @router.post("/setup/run/extract/check/{doc_id}")
    def setup_check_decide(request: Request, doc_id: str, choice: str = Form(""), mark: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id) or choice not in _SENDING_MSG:
            return RedirectResponse("/setup/run/extract", status_code=303)
        try:
            entry, path = setup_waiting.personal_file(cfg, doc_id)
            if choice == inventory.SEND:
                if sending.outgoing(path, entry, setup_waiting.personal_masker(cfg.data_root)).mark != mark:
                    return _check_page(request, cfg, doc_id, 409, "What would be sent changed since you opened this page, so nothing was "
                                                                  "approved. Look at it again below")
            sending.decide(cfg.data_root, doc_id, choice, mark if choice == inventory.SEND else None)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "your choice couldn't be saved; try again"
            return _check_page(request, cfg, doc_id, 422, setup_fixes.redact_message(state.ctx, cfg, reason))
        except Exception as exc:  # a damaged PDF or picture, which the page then says
            state.log(exc)
            return _check_page(request, cfg, doc_id, 422)
        return _next_check(cfg, choice, doc_id, 1 if entry.part else 0)

    def _parts(cfg, doc_id: str) -> tuple[inventory.Entry | None, list[inventory.Entry], list[tuple[int, str]]]:
        """The long text that `doc_id` is a part of; its parts that are looked through together, in order: the ones still
        to be read with that part's author; and how many it has besides, with why each is not among them."""
        inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
        e = inv.entries.get(doc_id)
        if e is None or e.part is None or e.author not in inventory.PERSONAL:
            return None, [], []
        unread = {u.doc_id for staged in (False, True) for u in setup_waiting.unread_documents(cfg.data_root, inv, staged)}
        whole, all_parts = inv.whole_of(doc_id), inv.parts_of(doc_id)
        parts = [p for p in all_parts if p.author == e.author and p.doc_id in unread]
        if whole is None:
            return None, [], []
        read = sum(any((cfg.data_root / "verified").glob(f"*/{p.doc_id}.json")) for p in all_parts)
        others = sum(p.author != e.author and p.doc_id in unread for p in all_parts)
        rest = len(whole.parts) - len(parts) - read - others
        apart = [(read, "you have checked on Review"), (others, "with another author, or none yet"), (rest, "the same as another part, or not found")]
        return whole, parts, [(n, why) for n, why in apart if n > 0]

    def _waiting(cfg, parts: list[inventory.Entry]) -> tuple[list[inventory.Entry], dict[str, Path]]:
        """The parts that wait for the owner's look, and where each of `parts` is read: one shared with an older export
        is read there."""
        masker = setup_waiting.personal_masker(cfg.data_root)
        paths = {p.doc_id: setup_waiting.personal_file(cfg, p.doc_id)[1] for p in parts}
        return [p for p in parts if sending.undecided(p) != sending.LEFT_OUT and not p.kept_as_note
                and sending.blocked(p, paths[p.doc_id], masker) is not None], paths

    def _check_parts(request: Request, cfg, doc_id: str, status: int = 200, error: str | None = None, msg: str = ""):
        """What a long text's next parts would send, exactly: the ones that wait for the owner, or all once none does."""
        whole, parts, apart = _parts(cfg, doc_id)
        if whole is None or not parts:
            return RedirectResponse("/setup/run/extract", status_code=303)
        masker = setup_waiting.personal_masker(cfg.data_root)
        shown, waiting = [], []
        places = {p.doc_id: long_texts.where(p, whole) for p in parts}  # in the text that was opened, whichever a part is read from
        try:
            waiting, paths = _waiting(cfg, parts)
            shown = [{"entry": p, "out": sending.outgoing(paths[p.doc_id], p, masker), "place": places[p.doc_id]}
                     for p in (waiting or parts)[:long_texts.SHOWN_TOGETHER]]
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "the file couldn't be opened; close it in other programs and try again"
            error = setup_fixes.redact_message(state.ctx, cfg, reason)
        return render(
            "setup_sending_parts.html", status, mode=state.mode, cfg=cfg, doc_id=doc_id, parts=parts, shown=shown, waiting=len(waiting),
            places=places, total=len(whole.parts), apart=apart, shared=sum(p.file_sha256 != whole.sha256 for p in parts),
            error=error, filename=Path(whole.path).name, author=setup_waiting.AUTHOR_LABELS[parts[0].author],
            estimate=extract.estimate(len(shown)), message=_parts_message(request) or messages.get(msg), nav=build_nav_context(state, request, cfg),
        )

    @router.get("/setup/run/extract/check/{doc_id}/all")
    def setup_check_parts(request: Request, doc_id: str, msg: str = ""):
        cfg = load(state)
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id):
            return RedirectResponse("/setup/run/extract", status_code=303)
        return _check_parts(request, cfg, doc_id, msg=msg)

    @router.post("/setup/run/extract/check/{doc_id}/all")
    async def setup_check_parts_decide(request: Request, doc_id: str):
        """One answer for the parts shown together. Each is approved by the mark of what this page showed of it, and one
        that would send anything else now stops them all. A note and a part left out need no look, so those answers go for
        every part that waits."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg, choice = load(state), str(form.get("choice") or "")
        if cfg is None or cfg.data_root is None or not re.fullmatch(DOC_ID, doc_id) or choice not in _SENDING_MSG:
            return RedirectResponse("/setup/run/extract", status_code=303)
        marks = {m.group(1): str(v) for k, v in form.multi_items() if (m := _MARK_FIELD.fullmatch(k))}
        try:
            parts = {p.doc_id: p for p in _parts(cfg, doc_id)[1]}
            if choice == inventory.SEND:
                masker = setup_waiting.personal_masker(cfg.data_root)
                if not marks or any(
                        d not in parts or sending.outgoing(setup_waiting.personal_file(cfg, d)[1], parts[d], masker).mark != mark for d, mark in marks.items()):
                    return _check_parts(request, cfg, doc_id, 409, "What would be sent changed since you opened this page, so nothing was "
                                                                   "approved. Look at it again below")
                sending.decide_each(cfg.data_root, marks, choice)
                said = len(marks)
            else:
                waiting = [d for d, p in parts.items() if p.sending is None or d in marks] or list(parts)
                sending.decide_each(cfg.data_root, dict.fromkeys(waiting), choice)
                said = len(waiting)
        except (UserError, OSError) as exc:
            reason = str(exc) if isinstance(exc, UserError) else "your choice couldn't be saved; try again"
            return _check_parts(request, cfg, doc_id, 422, setup_fixes.redact_message(state.ctx, cfg, reason))
        return _next_check(cfg, choice, doc_id, said)

    @router.post("/setup/run/extract/new-copy")
    def setup_new_copy(doc_id: str = Form(""), choice: str = Form("")):
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if choice in ("apart", "flag"):
            try:
                inventory.set_kept_apart(cfg.data_root, doc_id, choice == "apart")
            except (UserError, OSError) as exc:
                state.log(exc)  # the page then shows the file as it still is
        return RedirectResponse("/setup/run/extract#new-copies", status_code=303)

    @router.get("/setup/run/extract/new-copy")
    def setup_new_copy_reload():
        return RedirectResponse("/setup/run/extract#new-copies", status_code=303)

    @router.post("/setup/run/extract/keep")
    def setup_keep_here(doc_id: str = Form(""), choice: str = Form("")):
        """Keep one paper on this computer, whoever wrote it, or take that back. For a long text, all of it."""
        cfg = load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/setup?msg=noconfig", status_code=303)
        if choice not in ("keep", "back") or not re.fullmatch(DOC_ID, doc_id):
            return RedirectResponse("/setup/run/extract", status_code=303)
        try:
            changed = sending.keep_here(cfg.data_root, [doc_id], choice == "keep")
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/setup/run/extract?msg=keep_failed", status_code=303)
        said = ("paper_kept" if choice == "keep" else "paper_not_kept") if changed else "unchanged"
        return RedirectResponse(f"/setup/run/extract?msg={said}", status_code=303)

    @router.get("/setup/run/extract/keep")
    def setup_keep_here_reload():
        return RedirectResponse("/setup/run/extract", status_code=303)

    def _to_review(cfg) -> tuple[str, str] | None:
        """Where a finished run sends the owner: the first paper to check, when one waits."""
        try:
            waiting = review_queue.queue(cfg.data_root, auto_read=bool(cfg.auto_read_digital_labs))
        except (UserError, OSError):
            return None
        return ("/review/next", "Next: check what was read") if waiting else None

    return router, _authors, _to_review
