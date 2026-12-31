"""Background task state, progress tracking, and cooperative cancellation for `/setup`."""

from __future__ import annotations

import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from diagnoser.serve import banner_links
from diagnoser.serve.page_words import page_words

TASK_ID_RE = re.compile(r"^[0-9a-f]{16}$")
TASK_ACTIONS = frozenset({"inventory", "extract", "import", "refs", "backup", "reading-test"})
_MAX_RETAINED_TASKS = 50


class TaskCancelled(Exception):
    """Raised by a long-running setup action when the owner cancels it."""


@dataclass
class TaskState:
    task_id: str
    kind: str  # one of TASK_ACTIONS
    status: str = "running"  # "running" | "completed" | "cancelled" | "failed"
    done: int = 0
    total: int = 0
    read: int = 0  # for a reading: how many of the `done` papers were read, where the others were only tried
    unit: str = "file"  # "file" | "step" | "report" | "percent"
    label: str = ""
    summary: str = ""
    error: str = ""
    level: str = "ok"  # how a completed run's message is shown: "ok", or "warn" when it finished with something left to do
    next_href: str = ""  # where the task page sends the owner next, with its label (serve/results.py)
    next_label: str = ""
    ended: str = ""  # what the run came to, where "3 of 3 files done" would count files that were only tried
    cancel_event: threading.Event = field(default_factory=threading.Event)
    started_at: float = field(default_factory=time.monotonic)

    def progress_text(self) -> str:
        if self.ended:
            return self.ended
        if self.unit == "percent":
            return f"{self.done}% done"
        if self.total == 0:  # nothing counted yet, or it ended before there was anything to count
            return {"running": "Starting\u2026", "completed": "Finished"}.get(self.status, "Stopped")
        if self.kind == "extract":
            return f"{self.done} of {self.total} paper{'' if self.total == 1 else 's'} tried, {self.read} read{' so far' if self.status == 'running' else ''}"
        unit_word = self.unit if self.total == 1 else f"{self.unit}s"
        return f"{self.done} of {self.total} {unit_word} done"

    def to_dict(self, redact_fn: Callable[[str], str] | None = None) -> dict[str, Any]:
        def _red(text: str) -> str:
            return page_words(redact_fn(text) if (redact_fn is not None and text) else text)

        return {
            "task_id": self.task_id,
            "kind": self.kind,
            "status": self.status,
            "done": self.done,
            "total": self.total,
            "unit": self.unit,
            "label": _red(self.label),
            "next_href": self.next_href,
            "next_label": self.next_label,
            "progress_text": _red(self.progress_text()),
            "message": _red(self.summary),
            "level": self.level,
            "error": _red(self.error),
            "links": banner_links.find(_red(self.error or self.summary)),  # the pages the text names, for enhance.js
            "cancelling": self.status == "running" and self.cancel_event.is_set(),
        }


def create_task(state: Any, kind: str, *, unit: str = "file", label: str = "", total: int = 0, next_href: str = "", next_label: str = "") -> TaskState:
    """Create and register a new TaskState under `state._lock`."""
    task = TaskState(
        task_id=secrets.token_hex(8),
        kind=kind,
        unit=unit,
        total=total,
        label=label,
        next_href=next_href,
        next_label=next_label,
        started_at=state.clock(),
    )
    with state._lock:
        if len(state.tasks) >= _MAX_RETAINED_TASKS:
            finished = [tid for tid, t in state.tasks.items() if t.status != "running"]
            for tid in finished[: len(state.tasks) - (_MAX_RETAINED_TASKS - 1)]:
                del state.tasks[tid]
        state.tasks[task.task_id] = task
    state.touch()
    return task


def get_task(state: Any, task_id: str) -> TaskState | None:
    if not TASK_ID_RE.fullmatch(task_id or ""):
        return None
    with state._lock:
        return state.tasks.get(task_id)


def update_progress(state: Any, task_id: str, done: int, total: int, read: int = 0) -> None:
    with state._lock:
        task = state.tasks.get(task_id)
        if task is not None:
            task.done = max(0, int(done))
            task.total = max(0, int(total))
            task.read = max(0, int(read))
    state.touch()


def finish_task(state: Any, task_id: str, *, status: str, summary: str = "", error: str = "", next_step: tuple[str, str] | None = None,
                papers: tuple[int, int] | None = None, level: str = "ok") -> None:
    """`next_step`: (address, label) of the page to go on to, when how it ended decides that. `papers`: how many were read, and
    of how many, for a run that reads them: the page then counts those, not the files it tried."""
    with state._lock:
        task = state.tasks.get(task_id)
        if task is not None:
            task.status = status
            task.summary = summary
            task.error = error
            task.level = level
            if next_step is not None:
                task.next_href, task.next_label = next_step
            if papers is not None and papers[1]:
                task.done, task.total = papers
                task.ended = f"{papers[0]} of {papers[1]} paper{'' if papers[1] == 1 else 's'} read"
            elif status == "completed" and task.total > 0 and task.done < task.total:
                task.done = task.total
    state.touch()


def cancel_task(state: Any, task_id: str) -> TaskState | None:
    if not TASK_ID_RE.fullmatch(task_id or ""):
        return None
    with state._lock:
        task = state.tasks.get(task_id)
        if task is None:
            return None
        if task.status == "running":
            task.cancel_event.set()
        return task


def snapshot_task(
    state: Any,
    task_id: str,
    redact_fn: Callable[[str], str] | None = None,
) -> dict[str, Any] | None:
    if not TASK_ID_RE.fullmatch(task_id or ""):
        return None
    with state._lock:
        task = state.tasks.get(task_id)
        if task is None:
            return None
        snap = task.to_dict(redact_fn)
    state.touch()
    return snap
