"""The reading test and the second reading model, as Setup shows them and runs them."""

from __future__ import annotations

import contextlib
import sqlite3
from pathlib import Path
from typing import Any

from diagnoser import date_settle, extract, rebuild, transcribe
from diagnoser.config import SECOND_MODEL_RE, MachineConfig, same_model
from diagnoser.errors import UserError, log_exception
from diagnoser.serve.tasks import TaskCancelled


def _load_qualified_models(root: Path) -> list[dict]:
    """The readers that passed the test set by themselves, as the app reads today: another prompt or set of checks needs a
    new pass. A pair's pass isn't one of them: nothing is read automatically without the first reader's own."""
    from diagnoser import trust
    from diagnoser.contract import PROMPT_VERSION

    return [e for e in trust.load_qualifications(root) if e.get("passed") is True and e.get("prompt_version") == PROMPT_VERSION
            and e.get("checks_version") == trust.CHECKS_VERSION and not e.get("second_model")]


def parse_second_model(raw: str) -> str:
    """The second reading model as typed on Setup, or "" for none."""
    name = str(raw or "").strip().lower()
    if not name:
        return ""
    if not SECOND_MODEL_RE.fullmatch(name):
        raise UserError("Not saved: the second model has to be another Gemini model, by the exact name Google lists it under. The name starts with gemini-.")
    if same_model(name, transcribe.DEFAULT_MODEL):
        raise UserError("Not saved: that is the model Diagnoser already reads with, or could be under another name. A second opinion needs a different model.")
    return name


def second_model_view(cfg: MachineConfig) -> dict[str, Any]:
    """The second model as Setup shows it: its name, whether it is the first one, and whether a run would use it."""
    return {"name": cfg.second_model, "same": bool(cfg.second_model) and not transcribe.second_model(cfg),
            "in_use": bool(cfg.data_root and extract.pair_ready(cfg, transcribe.DEFAULT_MODEL))}


def reading_test_model(root: Path, second: str = "") -> dict[str, Any]:
    """The reading test as Setup shows it: what a run sends and costs, and the last verdict on the model the app reads with,
    alone and together with the `second` model when there is one."""
    from diagnoser import reading_testset, trust
    from diagnoser.contract import PROMPT_VERSION

    done = trust.load_qualifications(root)

    def verdict(second_model: str | None) -> dict[str, Any]:
        mine = (transcribe.READER, transcribe.DEFAULT_MODEL, PROMPT_VERSION, trust.CHECKS_VERSION, second_model)
        last = next((e for e in done if tuple(
            e.get(k) or None for k in ("reader", "model", "prompt_version", "checks_version", "second_model")) == mine), None)
        return {"last": last, "test_changed": last is not None and last.get("test_set") != reading_testset.TEST_SET}

    pages_sent = reading_testset.PAGES * (2 if second else 1)
    return {
        "model": transcribe.DEFAULT_MODEL, "reports": len(reading_testset.CASES), "pages": pages_sent,
        "cost": extract.estimate(pages_sent), **verdict(None),
        "second": {"model": second, "each": reading_testset.PAGES, **verdict(second)} if second else None,
    }


_TEST_STOPPED = {
    transcribe.KEY_REJECTED: "Gemini rejected the key",
    transcribe.QUOTA_REACHED: "the Gemini quota is used up",
    transcribe.UNAVAILABLE: "Gemini is unavailable right now",
    "timeout": "Gemini didn't answer in time",
    "network": "Gemini couldn't be reached",
}


def run_reading_test_action(state: Any, cfg: MachineConfig, transcriber, *, second=None, on_progress=None, cancel=None) -> str:
    """Send the invented lab reports to the reading model, and to the `second` one, keep the verdict, and say it in plain
    English. Two models give two verdicts: the first one's own, which auto-read needs in any case, and the pair's.

    Only the owner starts it, on Setup: it costs money. A run that stops early keeps nothing, so the verdict before it stands."""
    from diagnoser import reading_testset, trust

    kept = "Nothing was saved, so the result from before still counts. Reports already sent were still paid for."
    for reader in (transcriber, second):
        if cancel is not None and hasattr(reader, "cancel"):
            reader.cancel = cancel  # Gemini checks it between attempts too
    pair = {"second_transcriber": second, "second_model": second.model} if second is not None else {}
    try:
        both = reading_testset.qualify_transcriber(transcriber, model=transcriber.model, on_progress=on_progress, cancel=cancel, **pair)
    except transcribe.Cancelled:
        raise TaskCancelled(f"The reading test was stopped. {kept}") from None
    except reading_testset.SameModel as exc:
        raise UserError(f"The reading test stopped: {exc}. Name a different model under Second model, or empty the box. "
                        "Nothing was saved. Reports already sent were still paid for.") from None
    except transcribe.GeminiError as exc:
        why = _TEST_STOPPED.get(exc.kind, "Gemini refused a request")
        whose = f", reading with {exc.model}" if pair and exc.model else ""
        if pair and exc.model == second.model and exc.code in (400, 404):
            whose += ": check that model's name under Second model"
        raise UserError(f"The reading test stopped: {why}{f' (HTTP {exc.code})' if exc.code else ''}{whose}. {kept}") from None
    result = both.first_alone()
    for verdict in (result, both) if pair else (result,):
        trust.record_qualification(
            cfg.data_root, reader=transcribe.READER, model=verdict.model, prompt_version=verdict.prompt_version,
            checks_version=verdict.checks_version, passed=verdict.passed, silent_errors=len(verdict.silent_errors),
            caught_errors=len(verdict.caught_errors), false_alarms=len(verdict.false_alarms),
            mistakes=(*verdict.silent_errors, *verdict.caught_errors, *verdict.false_alarms), test_set=reading_testset.TEST_SET,
            **({"second_reader": transcribe.READER, "second_model": verdict.second_model} if verdict.second_model else {}),
        )
    said = f"{result.model}: {result.reason}"
    if pair:
        said += f" Together with {both.second_model}: {both.reason}"
        if result.passed and not both.passed:
            said += " So the second model isn't used."
    if not cfg.auto_read_digital_labs:
        return said + (" Auto-read is off; you can turn it on under Auto-read on Setup." if result.passed else " Every result still waits in Review.")
    if result.passed:  # reports that waited only for a model that passes are decided on again, with no model asked
        with contextlib.suppress(OSError):
            date_settle.decide_again(cfg.data_root, cfg)
    try:  # the verdict decides which values already read count
        rebuild.run_rebuild(state.ctx, cfg)
    except (UserError, OSError, sqlite3.DatabaseError) as exc:
        if not isinstance(exc, UserError):
            log_exception(state.ctx.logs_dir, exc)
        return said + " The database couldn't be updated with this yet: press Update database on Setup."
    return said + (" Auto-read uses it from now on." if result.passed else " Every result this model reads waits in Review.")
