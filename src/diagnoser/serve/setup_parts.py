"""Words and small helpers that the Setup page's route modules share."""

from __future__ import annotations

import re
from dataclasses import replace

from fastapi import Request

from diagnoser import inventory, setup_fixes
from diagnoser.layout import DOC_ID
from diagnoser.serve import refill

_AUTHOR_FIELD = re.compile(rf"author-({DOC_ID})")
_KEEP_FIELD = re.compile(rf"keep-({DOC_ID})")
_MARK_FIELD = re.compile(rf"mark-({DOC_ID})")
_SENDING_MSG = {inventory.SEND: "sending_send", inventory.KEEP_NOTE: "sending_note", inventory.LEAVE_OUT: "sending_leave"}


def _parts_message(request: Request) -> tuple[str, str] | None:
    """What was saved for the parts of a long text, from the address the answer led to; None for any other file's."""
    choice = {v: k for k, v in _SENDING_MSG.items()}.get(request.query_params.get("msg", ""))
    said, left = (int(v) if re.fullmatch(r"\d{1,6}", v := request.query_params.get(k, ""), re.ASCII) else None for k in ("parts", "left"))
    if choice is None or not said:
        return None
    one = said == 1
    text = f"Saved for {said} part(s) of that text. " + {
        inventory.SEND: f"{'It is' if one else 'They are'} sent as you saw {'it' if one else 'them'}, the next time you read papers.",
        inventory.KEEP_NOTE: f"{'It stays' if one else 'They stay'} on this computer: the next time you read papers, Diagnoser keeps {'it as a local note' if one else 'them as local notes'}.",
        inventory.LEAVE_OUT: f"{'It is' if one else 'They are'} left out, and nothing reads {'it' if one else 'them'}.",
    }[choice]
    if left is not None:
        text += f" {left} part(s) are still to look at." if left else " No part of it is left to look at."
    return "ok", text


def _logs_hint(state) -> str:
    return f"the demo log folder ({state.ctx.logs_dir})" if state.mode == "fixtures" else ("." + "local/logs")


def _beside_the_form(fixes: list[setup_fixes.FixAction], anchor: str, to: str = f"#{refill.HERE}") -> list[setup_fixes.FixAction]:
    """The buttons beside a refusal that leaves its form filled in: the one to the form's section goes to the form on this
    page, and none opens Setup afresh, which would empty it."""
    return [replace(f, href=to) if f.href == f"/setup{anchor}" else f for f in fixes if f.href != "/setup"]


def _typed_folder(backup_dest: str) -> tuple[str, str, dict] | None:
    """The backup form as it was sent; None when its box was empty, as there is nothing to keep."""
    return ("/setup/run/backup", "#backup", {"backup_dest": backup_dest}) if (backup_dest or "").strip() else None


def _wants_json(request: Request) -> bool:
    return "application/json" in (request.headers.get("accept") or "").lower()
