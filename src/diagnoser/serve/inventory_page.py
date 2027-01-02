"""The Inventory page: every file in the record folders, whose it is, and what a picture shows."""

from __future__ import annotations

import re

from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse, RedirectResponse, Response

from diagnoser.errors import UserError
from diagnoser.serve.messages import MESSAGES
from diagnoser.serve.nav import build_nav_context
from diagnoser.serve.page_base import _DOC_FIELD, _PICTURE_FIELD, MAX_FIELDS, ServeState, _auto_rebuild, _load, _profiles, _render


def _why_empty(cfg, inv) -> str:
    """Why the inventory lists nothing, the first cause that holds: the list itself is out of reach, no folder is connected,
    one can't be opened, or there was no scan. "" when it lists something."""
    from diagnoser import inventory

    if inv.entries:
        return ""
    if not cfg.data_root.is_dir():
        return "records_gone"
    if not cfg.raw_roots:
        return "no_folder"
    if not all(p.is_dir() for p in cfg.raw_roots.values()):
        return "folder_gone"
    return "none_found" if inventory.ever_scanned(cfg.data_root / "private" / "inventory.json") else "not_scanned"


def inventory_model(cfg, *, listings: bool = True) -> dict:
    """The inventory as the page shows it: totals, the documents needing a profile, every file."""
    from diagnoser import formats, inventory, long_texts, pages

    root = cfg.data_root
    try:
        inv = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
        owners = inventory.root_owners(root)
    except UserError as exc:
        return {"error": str(exc)}
    names = dict(_profiles(root))
    rows = []
    for e in inv.entries.values():
        profile = inventory.profile_of(e, owners)
        rows.append({
            "e": e,
            "profile": profile,
            "kinds": inventory.kinds_brief(e),
            "choices": [*owners.get(e.root, [])] if len(owners.get(e.root, [])) >= 2 else [],
            "web_asset": pages.is_web_asset(e.kind, e.format),
        })
    rows.sort(key=lambda r: (r["profile"] or "", r["e"].root, r["e"].path))
    active_rows = [r for r in rows if not r["e"].missing]
    doc_rows = [r for r in active_rows if not r["web_asset"]]
    web_asset_rows = [r for r in active_rows if r["web_asset"]]
    missing_rows = [r for r in rows if r["e"].missing]
    missing_by_folder: dict[tuple[str, str], list[dict]] = {}
    for r in missing_rows:
        folder = inventory.folder_of(r["e"].path)
        missing_by_folder.setdefault((r["e"].root, folder), []).append(r)
    pictures: dict[tuple[str, str], list[dict]] = {}
    for r in active_rows:
        if r["e"].kind == pages.IMAGE:
            pictures.setdefault((r["e"].root, inventory.folder_of(r["e"].path)), []).append(r)
    picture_groups = [
        {"root": root_tok, "folder": folder, "entries": items, "undecided": sum(1 for r in items if r["e"].undecided_picture)}
        for (root_tok, folder), items in sorted(pictures.items())
    ]
    missing_groups = [
        {"root": root_tok, "folder": folder, "entries": items}
        for (root_tok, folder), items in sorted(
            missing_by_folder.items(),
            key=lambda kv: (kv[0][0], "" if kv[0][1] == "(top folder)" else kv[0][1]),
        )
    ]
    model = {
        "error": None,
        "count": len(inv.entries),
        "empty": _why_empty(cfg, inv),
        "classified": sum(1 for e in inv.entries.values() if e.classifier),
        "totals": inventory.totals(inv, owners),
        "kind_labels": inventory.KIND_LABELS,
        "names": names,
        "rows": doc_rows,
        "web_assets_count": len(web_asset_rows),
        "folders": inventory.folder_summary(inv, owners),
        "mixed": long_texts.one_a_file([r for r in doc_rows if r["choices"] and (r["e"].kind != pages.IMAGE or r["e"].is_document)]),
        "pending": len(inventory.needs_profile(inv, owners)),
        "one_listed": [
            {"root": tok, "name": cfg.raw_roots[tok].name if tok in cfg.raw_roots else tok, "person": who,
             "others": [t for t in owners[tok] if t != who]}
            for tok, who in sorted(owners.nobody_said.items()) if any(r["e"].root == tok and r["profile"] is None for r in doc_rows)
        ],
        "unowned": [
            {"root": tok, "name": cfg.raw_roots[tok].name if tok in cfg.raw_roots else tok, "files": n}
            for tok, n in inventory.unowned_folders(inv, owners).items()
        ],
        "picture_groups": picture_groups,
        "undecided_pictures": inventory.undecided_pictures(inv),
        "missing": missing_rows,
        "missing_groups": missing_groups,
        "listings": [],
    }
    if listings:
        model["listings"] = [
            x for x in [formats.describe_genome(cfg.genome_reports, cfg.exclude, cfg.exclude_patterns), *formats.describe_inbox(root)] if x
        ]
    return model


def router(state: ServeState) -> APIRouter:
    r = APIRouter()

    def next_for_papers(cfg) -> tuple[str, str] | None:
        """(address, button) to go on with new papers after an answer on Inventory, or None when none waits."""
        from diagnoser import inventory, setup_waiting

        try:
            inv = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json")
            owners = inventory.root_owners(cfg.data_root)
            papers = setup_waiting.new_papers(cfg, inv, owners)
            if papers.unread or papers.unmapped:
                return "/setup/run/extract", "Next: go on to your new papers"
            if inventory.unowned_folders(inv, owners):
                return "/inventory#whose-folder", "Next: say whose folder it is"
            if inventory.needs_profile(inv, owners):
                return "/inventory#assign", "Next: say whose each paper is"
            if inventory.undecided_pictures(inv):
                return "/inventory#pictures", "Next: say which pictures are papers"
        except (UserError, OSError, AttributeError):  # no data root, or a file that can't be read
            pass
        return None

    @r.get("/inventory")
    def inventory_page(request: Request, msg: str = "", move: str = "", who: str = ""):
        cfg = _load(state)
        message = MESSAGES.get(msg)
        if msg == "folder_header" and cfg is not None and cfg.data_root and re.fullmatch(r"[a-z0-9]{1,16}", who):
            from diagnoser import setup_add_person

            said = setup_add_person.header_problem(cfg.data_root, who)  # read again: it may be corrected already
            message = ("fail", f"Whose papers are in that folder wasn't saved. {said}") if said else MESSAGES["folder_failed"]
        model = {"mode": state.mode, "cfg": cfg, "inv": None, "picked": move}
        if cfg is not None and cfg.data_root:
            from diagnoser import whose_peek

            inv = model["inv"] = inventory_model(cfg)
            if not inv.get("error"):
                model["printed"] = whose_peek.look(cfg, [r["e"] for r in inv["mixed"] if r["profile"] is None])
        return _render("inventory.html", message=message, next_step=next_for_papers(cfg) if msg in ("assigned", "papers_moved", "papers_back", "papers_mixed", "papers_partly", "pictures_saved", "folder_saved") else None, nav=build_nav_context(state, request, cfg), **model)

    def give_papers(cfg, choices: dict[str, str], picked: bool = False) -> str:
        """Whose papers are, as the person said it on Inventory. Returns the message to show."""
        from diagnoser import not_mine, verifylock

        done = not_mine.give(cfg.data_root, choices, cfg.machine_id, picked=picked, failed=state.log)
        if done.moved or done.back:  # whatever happened to the others
            verifylock.hold(cfg.data_root, cfg.machine_id)
            _auto_rebuild(state, cfg)
        if done.refused:
            return "papers_partly" if done.changed else "papers_stay"
        if done.moved:
            return "papers_moved" if not done.back else "papers_mixed"
        return "papers_back" if done.back else "assigned" if done.changed else "unchanged"

    @r.post("/inventory/move")
    async def move_papers(request: Request):
        """Papers of the "Every file" list to another person, read or not."""
        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        picked = [v for v in form.getlist("pick") if isinstance(v, str)]
        to = str(form.get("to") or "")
        if not picked or not to:
            return RedirectResponse("/inventory?msg=papers_unpicked#files", status_code=303)
        try:
            msg = await run_in_threadpool(give_papers, cfg, dict.fromkeys(picked, to), True)
        except (UserError, OSError) as exc:
            state.log(exc)
            msg = "papers_failed"
        return RedirectResponse(f"/inventory?msg={msg}", status_code=303)

    @r.post("/inventory/one-persons")
    async def one_persons_folder(request: Request):
        """A folder that one person listed holds nobody else's papers: its papers aren't asked about."""
        from diagnoser import setup_add_person, setup_people

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        try:
            setup_add_person.one_persons_folder(cfg.data_root, str(form.get("root") or ""))
        except setup_people.HeaderNotFound as exc:
            return RedirectResponse(f"/inventory?msg=folder_header&who={exc.token}", status_code=303)
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/inventory?msg=folder_failed", status_code=303)
        return RedirectResponse("/inventory?msg=folder_saved", status_code=303)

    @r.post("/inventory/assign")
    async def assign_profiles(request: Request):
        from diagnoser import inventory

        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        rest = str(form.get("rest") or "")  # whose the papers are that no answer of their own was given for
        choices: dict[str, str | None] = {}
        for key, value in form.multi_items():
            m = _DOC_FIELD.fullmatch(key)
            if m and isinstance(value, str):
                choices[m.group(1)] = value or rest or None
        try:
            cleared = inventory.assign_profiles(cfg.data_root, {d: None for d, who in choices.items() if who is None})
            msg = await run_in_threadpool(give_papers, cfg, {d: who for d, who in choices.items() if who is not None})
        except UserError:
            return RedirectResponse("/inventory", status_code=303)
        except OSError as exc:
            state.log(exc)
            return RedirectResponse("/inventory?msg=papers_failed", status_code=303)
        return RedirectResponse(f"/inventory?msg={'assigned' if cleared and msg == 'unchanged' else msg}", status_code=303)

    @r.post("/inventory/whose-folder")
    async def whose_folder(request: Request):
        """Whose papers are in a folder that is nobody's yet. Like whose a document is, only the page records it."""
        from diagnoser import setup_add_person, setup_people

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        people = [v for v in form.getlist("person") if isinstance(v, str)]
        if not people:
            return RedirectResponse("/inventory?msg=folder_unpicked#whose-folder", status_code=303)
        try:
            setup_add_person.give_folder(cfg.data_root, cfg, str(form.get("root") or ""), people)
        except setup_people.HeaderNotFound as exc:
            return RedirectResponse(f"/inventory?msg=folder_header&who={exc.token}#whose-folder", status_code=303)
        except (UserError, OSError) as exc:
            state.log(exc)
            return RedirectResponse("/inventory?msg=folder_failed#whose-folder", status_code=303)
        return RedirectResponse("/inventory?msg=folder_saved", status_code=303)

    @r.post("/inventory/pictures")
    async def decide_pictures(request: Request):
        """The owner's word on which pictures are documents. Only this route records it: until then nothing reads one."""
        from diagnoser import inventory

        form = await request.form(max_fields=MAX_FIELDS)
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        rest = inventory.PICTURE_OTHER if form.get("rest") == inventory.PICTURE_OTHER else None
        choices: dict[str, str | None] = {}
        for key, value in form.multi_items():
            m = _PICTURE_FIELD.fullmatch(key)
            if m and isinstance(value, str):
                choices[m.group(1)] = value or rest
        try:
            changed = inventory.decide_pictures(cfg.data_root, choices)
        except (UserError, OSError):
            return RedirectResponse("/inventory?msg=unchanged#pictures", status_code=303)
        return RedirectResponse(f"/inventory?msg={'pictures_saved' if changed else 'unchanged'}#pictures", status_code=303)

    @r.get("/inventory/picture/{doc_id}.png")
    async def inventory_picture(doc_id: str):
        """A picture's first page, redrawn from its pixels on this computer, so the owner can tell what it is."""
        from diagnoser import inventory, pages, review_pages

        cfg = _load(state)
        try:
            entry = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id) if cfg and cfg.data_root else None
            if entry is None or entry.kind != pages.IMAGE:
                return PlainTextResponse("Not found.", status_code=404)
            png = review_pages.page_png(cfg, doc_id, 1)
        except UserError as exc:
            return PlainTextResponse(f"This picture can't be shown: {exc}.", status_code=404)
        except Exception as exc:
            state.log(exc)
            return PlainTextResponse("This picture can't be shown: its file couldn't be read.", status_code=404)
        return Response(png, media_type="image/png")

    @r.post("/inventory/forget-missing")
    async def forget_missing_files(request: Request):
        from diagnoser import inventory

        form = await request.form()
        cfg = _load(state)
        if cfg is None or cfg.data_root is None:
            return RedirectResponse("/inventory?msg=noconfig", status_code=303)
        scope = str(form.get("scope") or "")
        root_token = str(form.get("root") or "")
        folder = str(form.get("folder") or "")
        doc_id = str(form.get("doc_id") or "")
        try:
            if scope == "all":
                removed = inventory.forget_missing(cfg.data_root, all_missing=True)
            elif scope == "folder" and root_token and folder:
                removed = inventory.forget_missing(cfg.data_root, root_token=root_token, folder=folder)
            elif doc_id:
                removed = inventory.forget_missing(cfg.data_root, doc_ids=[doc_id])
            else:
                removed = 0
        except (UserError, OSError):
            return RedirectResponse("/inventory?msg=unchanged#missing", status_code=303)
        return RedirectResponse(f"/inventory?msg={'missing_forgotten' if removed else 'unchanged'}#missing", status_code=303)

    return r
