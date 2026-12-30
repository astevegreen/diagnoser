"""The routes of the My set range page (`/ranges`, PLAN §6.5 M3).

The owner accepts a drafted range for each profile as written or with changed numbers, withdraws one, keeps a test
on the lab's printed range, enters pregnancy and menopause periods from the owner's vocabularies, and marks fasting
per draw. These routes are the only callers of `set_ranges`' writers: no CLI command writes a decision, and no agent
does. Every form names its profile, and every value it posts is checked against what the page offered before
anything is written. `create_app`'s middleware guards the routes like every other (Host, Origin, session).
"""

from __future__ import annotations

import math
import re
import sqlite3
import tomllib
from collections import Counter
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from diagnoser import address, range_drafts, trends
from diagnoser import set_ranges as sr
from diagnoser.dates import day_words, local_day, normalize_compact_date, resolve_date_form
from diagnoser.errors import UserError

MESSAGES = {
    "range_accepted": ("ok", "Accepted as written."),
    "range_changed": ("ok", "Accepted with your numbers; it's marked as changed by you."),
    "range_withdrawn": ("ok", "Withdrawn. The test goes back to the lab's printed range."),
    "printed_kept": ("ok", "The test keeps the lab's printed range."),
    "printed_saved": ("ok", "Saved who keeps the lab's printed range for the test."),
    "printed_undone": ("ok", "The test no longer keeps the lab's printed range."),
    "period_added": ("ok", "Period saved."),
    "period_removed": ("ok", "Period removed."),
    "fasting_marked": ("ok", "Draw marked."),
    "fasting_cleared": ("ok", "The draw's mark is cleared."),
}

_WRITE_FAILED = "the event file couldn't be written; try again"  # an OSError's text can hold a path
_SHAPES = (("day", re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")), ("month", re.compile(r"[0-9]{4}-[0-9]{2}")),
           ("year", re.compile(r"[0-9]{4}")))
_URL = re.compile(r"https?://\S+")
_NUMBER_MAX = 32  # characters a typed bound may have
_FASTING_MARKS = {"yes": True, "no": False, "clear": None}


# ---- reading what the page shows ------------------------------------------------------------------------------


def _people(root: Path) -> list[dict]:
    """profiles.toml's profiles: token, display name and `sex` as the verdicts read it (None: not set)."""
    try:
        data = tomllib.loads((root / "private" / "profiles.toml").read_text(encoding="utf-8"))
        entries = sorted((data.get("profiles") or {}).items())
    except (OSError, ValueError, AttributeError):  # Setup says what is wrong with the file
        return []
    return [{"token": t, "name": str(e.get("display_name") or t) if isinstance(e, dict) else t,
             "sex": sr.sex_of(e) if isinstance(e, dict) else None} for t, e in entries]


def _fmt(x: float) -> str:
    """A bound as typed: every digit it has, without a trailing ".0", so posting it back unchanged keeps the number."""
    text = repr(float(x))
    return text[:-2] if text.endswith(".0") else text


def numbers_text(low: float | None, high: float | None, low_inclusive: bool, high_inclusive: bool) -> str:
    """A range's numbers and bound rule as the source states them: "≥ 70 and < 100"."""
    parts = []
    if low is not None:
        parts.append(f"{'≥' if low_inclusive else '>'} {_fmt(low)}")
    if high is not None:
        parts.append(f"{'≤' if high_inclusive else '<'} {_fmt(high)}")
    return " and ".join(parts) or "no numbers: the lab's printed range stands"


def conditions_text(c: dict) -> str:
    """A range's conditions, as its source states them; "no conditions" when it applies to anyone."""
    out = []
    lo, hi = c.get("age_min"), c.get("age_max")  # age_max is exclusive
    if lo is not None and hi is not None:
        out.append(f"age {lo}–{hi - 1}")
    elif lo is not None:
        out.append(f"age {lo} and over")
    elif hi is not None:
        out.append(f"age under {hi}")
    if c.get("sex"):
        out.append(str(c["sex"]))
    for variable in sr.CONDITION_VARIABLES:
        if c.get(variable) is not None:
            out.append(f"{variable}: {sr.period_label(variable, c[variable])}")
    if c.get("fasting") is not None:
        out.append("fasting" if c["fasting"] else "not fasting")
    return ", ".join(out) or "no conditions"


def _source(body: str, document: str, year: int, url: str, locator: str = "") -> dict:
    return {"body": body, "document": document, "year": year, "locator": locator,
            "url": url if isinstance(url, str) and _URL.fullmatch(url) else ""}


def _fits(draft: range_drafts.Draft, sex: str | None) -> bool:
    """Whether the accept form pre-ticks a profile: the draft's sex condition fits the profile's sex (PLAN 9a.2).
    A sex-specific draft is not pre-ticked for a profile whose sex isn't set; the owner can still tick it."""
    if draft.sex is not None:
        return sex == draft.sex
    female_only = any(getattr(draft, k) is not None for k in sr.FEMALE_ONLY)
    return not (female_only and sex == "male")


def _names(conn: sqlite3.Connection | None) -> dict[str, str]:
    """Each LOINC code's most common printed name in the cache, so a test reads as the lab prints it; a code the
    records lack takes its plain name from `range_drafts.NAMES`."""
    if conn is None:
        return dict(range_drafts.NAMES)
    counts: dict[str, Counter] = {}
    for loinc, name, n in conn.execute(
        "SELECT loinc, analyte_raw, COUNT(*) FROM lab_results WHERE loinc IS NOT NULL GROUP BY loinc, analyte_raw"
    ):
        counts.setdefault(loinc, Counter())[name] += n
    return range_drafts.NAMES | {loinc: max(c.items(), key=lambda kv: (kv[1], kv[0]))[0] for loinc, c in counts.items()}


def fasting_draws(conn: sqlite3.Connection | None, token: str, decided: sr.Decisions) -> list[dict]:
    """The draws (a document's results of one day) that need a fasting mark: those holding a test for which the
    profile accepted a range with a fasting condition, unless its code itself says fasting. Draws already marked stay listed, so a mark can be changed
    or cleared. Newest first."""
    need = sorted({r["loinc"] for r in decided.ranges.values() if r["conditions"]["fasting"] is not None}
                  - sr.FASTING_LOINCS)  # a code that itself says fasting needs no mark
    draws: dict[tuple[str, str], dict] = {}
    if conn is not None and need:
        rows = conn.execute(
            f"""SELECT l.doc_id, l.collected_at, d.doc_date, l.analyte_raw
                FROM lab_results l JOIN documents d USING (doc_id) JOIN profiles p USING (profile_id)
                WHERE p.token = ? AND l.duplicate_of IS NULL AND l.loinc IN ({', '.join('?' * len(need))})""",
            (token, *need),
        )
        for doc_id, collected_at, doc_date, name in rows:
            day = sr.draw_day(collected_at, doc_date)
            if day is not None:  # an undated reading is judged against the printed range: nothing to mark
                draws.setdefault((doc_id, day), {"doc_id": doc_id, "day": day, "tests": set()})["tests"].add(name)
    for doc_id, day in decided.fasting:
        draws.setdefault((doc_id, day), {"doc_id": doc_id, "day": day, "tests": set()})
    out = []
    for key, draw in sorted(draws.items(), key=lambda kv: (kv[0][1], kv[0][0]), reverse=True):
        out.append(draw | {"tests": sorted(draw["tests"]), "mark": decided.fasting.get(key)})
    return out


def _accepted_view(rid: str, r: dict, names: dict[str, str], drafts: dict[str, range_drafts.Draft]) -> dict:
    draft = drafts.get(r["based_on"]) if r["based_on"] else None
    return {
        "range_id": rid, "loinc": r["loinc"], "unit": r["unit"], "name": names.get(r["loinc"], ""),
        "numbers": numbers_text(r["low"], r["high"], r["low_inclusive"], r["high_inclusive"]),
        "numberless": r["kind"] in sr.NUMBERLESS_KINDS,
        "conditions": conditions_text(r["conditions"]), "kind": r["kind"].replace("_", " "),
        "source": _source(r["body"], r["document"], r["source_year"], r["source_url"]),
        "day": local_day(r["accepted_at"]), "changed": r["changed"],
        "draft_gone": bool(r["based_on"]) and draft is None,
        "draft_moved": draft is not None and range_drafts.draft_hash(draft) != r["draft_hash"],
    }


def _status(draft: range_drafts.Draft, decided: sr.Decisions) -> tuple[str, str]:
    """(badge level, text) for one profile's answer to one draft."""
    held = decided.ranges.get(draft.draft_id)
    if held is None:
        if (draft.loinc, draft.unit) in decided.printed:
            return "calm", "test kept on the lab's printed range"
        return "calm", "not accepted"
    day = day_words(local_day(held["accepted_at"]))
    if held["draft_hash"] != range_drafts.draft_hash(draft):
        return "warn", f"accepted {day}; the draft has changed since"
    return "ok", f"changed by you {day}" if held["changed"] else f"accepted as written {day}"


def page_model(state, cfg) -> dict:
    root = cfg.data_root
    people = _people(root)
    tokens = [p["token"] for p in people]
    decided: dict[str, sr.Decisions] = {}
    unreadable = None
    for t in tokens:
        try:
            decided[t] = sr.decisions_now(root, t)
        except (UserError, OSError, ValueError):  # a file that doesn't fit; its text can hold a path
            decided[t], unreadable = sr.Decisions(), "a decision file couldn't be read, so some decisions may be missing below"

    conn = cache = None
    try:
        conn = trends.open_cache(state.ctx.cache_db)
        names = _names(conn)
        cache = "none" if conn is None else ("stale" if sr.stale(conn, root, tokens) else "current")
        draws = {t: fasting_draws(conn, t, decided[t]) for t in tokens}
    except (sqlite3.Error, UserError):  # a cache of another layout, or a profile token stale() refuses
        names, cache, draws = dict(range_drafts.NAMES), "stale", {t: fasting_draws(None, t, decided[t]) for t in tokens}
    finally:
        if conn is not None:
            conn.close()

    drafts = {d.draft_id: d for d in range_drafts.DRAFTS}
    groups: dict[tuple[str, str], dict] = {}
    for d in range_drafts.DRAFTS:
        g = groups.setdefault((d.loinc, d.unit), {
            "loinc": d.loinc, "unit": d.unit, "name": names.get(d.loinc, ""), "drafts": [],
            "printed": [{"token": p["token"], "name": p["name"], "on": (d.loinc, d.unit) in decided[p["token"]].printed}
                        for p in people],
        })
        g["drafts"].append({
            "id": d.draft_id, "kind": d.kind.replace("_", " "), "numberless": d.kind in sr.NUMBERLESS_KINDS,
            "numbers": numbers_text(d.low, d.high, d.low_inclusive, d.high_inclusive),
            "low": "" if d.low is None else _fmt(d.low), "high": "" if d.high is None else _fmt(d.high),
            "low_inclusive": d.low_inclusive, "high_inclusive": d.high_inclusive,
            "conditions": conditions_text({k: getattr(d, k) for k in sr.CONDITION_KEYS}),
            "source": _source(d.body, d.document, d.source_year, d.source_url, d.locator), "note": d.note,
            "profiles": [{"token": p["token"], "name": p["name"], "ticked": _fits(d, p["sex"]),
                          "status": _status(d, decided[p["token"]])} for p in people],
        })

    per_person = []
    for p in people:
        d = decided[p["token"]]
        per_person.append(p | {
            "accepted": [_accepted_view(rid, r, names, drafts) for rid, r in sorted(d.ranges.items())],
            "printed": [{"loinc": loinc, "unit": unit, "name": names.get(loinc, "")} for loinc, unit in sorted(d.printed)],
            "periods": sorted(({"event_id": eid, "label": sr.period_label(period["variable"], period["value"]), **period}
                               for eid, period in d.periods.items()),
                              key=lambda x: (x["start"], x["event_id"])),
            "draws": draws[p["token"]],
        })

    return {
        "people": per_person,
        "groups": sorted(groups.values(), key=lambda g: (g["name"].casefold() or "~", g["loinc"])),
        "vocabularies": {variable: [(v, sr.period_label(variable, v)) for v in values]
                         for variable, values in (("pregnancy", sr.PREGNANCY_VALUES), ("menopause", sr.MENOPAUSE_VALUES))},
        "cache": cache,
        "unreadable": unreadable,
        "any_fasting_condition": any(r["conditions"]["fasting"] is not None
                                     for d in decided.values() for r in d.ranges.values()),
    }


# ---- reading what the forms post ---------------------------------------------------------------------------------


def _text(form, key: str) -> str:
    v = form.get(key)
    return v.strip() if isinstance(v, str) else ""


def _profile(form, tokens: list[str]) -> str:
    t = _text(form, "profile")
    if t not in tokens:
        raise UserError("that profile isn't in your profile settings")
    return t


def _ticked(form, tokens: list[str]) -> list[str]:
    picked = [v for v in form.getlist("profiles") if isinstance(v, str)]
    if not picked:
        raise UserError("tick at least one profile")
    if any(t not in tokens for t in picked):
        raise UserError("that profile isn't in your profile settings")
    return [t for t in tokens if t in picked]


def _draft(form) -> range_drafts.Draft:
    wanted = _text(form, "draft_id")
    for d in range_drafts.DRAFTS:
        if d.draft_id == wanted:
            return d
    raise UserError("that draft isn't in the table")


def _bound(form, key: str) -> float | None:
    raw = _text(form, key)
    if not raw:
        return None
    try:
        x = float(raw) if len(raw) <= _NUMBER_MAX else math.nan
    except ValueError:
        x = math.nan
    if not math.isfinite(x):
        raise UserError(f"enter the {key} as a number, such as 70 or 5.5, or leave it empty")
    return x


def _date(form, key: str) -> tuple[str | None, str | None]:
    """(date, precision) from a picker date or a typed YYYY-MM-DD, YYYY-MM or YYYY; (None, None) when empty."""
    raw = normalize_compact_date(resolve_date_form(form, key)) or ""
    if not raw:
        return None, None
    for precision, shape in _SHAPES:
        if shape.fullmatch(raw):
            return raw, precision
    raise UserError("type the date as YYYY-MM-DD, YYYY-MM or YYYY")


# ---- the routes ------------------------------------------------------------------------------------------------


def router(state) -> APIRouter:
    from diagnoser.serve.app import _auto_rebuild, _load, _render, build_nav_context

    r = APIRouter()

    def page(request: Request, cfg, status: int = 200, message=None, error=None):
        return _render(
            "ranges.html",
            status,
            mode=state.mode,
            message=message,
            error=error,
            rebuild_notice=state.pop_rebuild_notice() if status == 200 else None,
            nav=build_nav_context(state, request, cfg),
            **page_model(state, cfg),
        )

    @r.get("/ranges")
    async def ranges_page(request: Request, msg: str = ""):
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/", status_code=303)
        return page(request, cfg, message=MESSAGES.get(msg))

    async def act(request: Request, action):
        """Run one owner decision; refuse it whole (422, nothing written) or refresh the cache and go back."""
        cfg = _load(state)
        if cfg is None or not cfg.data_root:
            return RedirectResponse("/ranges", status_code=303)
        form = await request.form()
        tokens = [p["token"] for p in _people(cfg.data_root)]
        try:
            msg, anchor = action(cfg, form, tokens)
        except (UserError, OSError) as exc:
            return page(request, cfg, 422, error=str(exc) if isinstance(exc, UserError) else _WRITE_FAILED)
        _auto_rebuild(state, cfg)
        return RedirectResponse(f"/ranges?msg={msg}#{anchor}", status_code=303)

    def write_each(picked, write) -> None:
        done: list[str] = []
        for t in picked:
            try:
                write(t)
            except OSError:
                if not done:
                    raise
                raise UserError(  # a write failed part way: say which profiles were saved, never the error's text
                    f"saved for {', '.join(done)} only: the event file couldn't be written for the rest; try again for them"
                ) from None
            done.append(t)

    def accept(cfg, form, tokens, *, change: bool):
        draft, picked = _draft(form), _ticked(form, tokens)
        if not change:
            rng = range_drafts.accepted(draft)
        elif draft.kind in sr.NUMBERLESS_KINDS:
            raise UserError("this draft carries no numbers to change")
        else:
            rng = range_drafts.accepted(
                draft, low=_bound(form, "low"), high=_bound(form, "high"),
                low_inclusive=_text(form, "low_inclusive") == "1", high_inclusive=_text(form, "high_inclusive") == "1",
            )
        for t in picked:  # every profile is checked before any is written, so a refusal writes nothing
            sr.check_accept(cfg.data_root, t, rng)
        write_each(picked, lambda t: sr.accept(cfg.data_root, t, cfg.machine_id, rng))
        return ("range_changed" if rng["changed"] else "range_accepted"), f"draft-{address.code('range', draft.draft_id)}"

    def withdraw(cfg, form, tokens):
        t, rid = _profile(form, tokens), _text(form, "range_id")
        if rid not in sr.decisions_now(cfg.data_root, t).ranges:
            raise UserError("that range isn't accepted for this profile")
        sr.withdraw(cfg.data_root, t, cfg.machine_id, rid)
        return "range_withdrawn", f"accepted-{t}"

    def printed(cfg, form, tokens):
        t, loinc, unit, on = _profile(form, tokens), _text(form, "loinc"), _text(form, "unit"), _text(form, "on")
        if on not in ("1", "0"):
            raise UserError("keeping the printed range is on or off")
        decided = sr.decisions_now(cfg.data_root, t)
        offered = ({(d.loinc, d.unit) for d in range_drafts.DRAFTS} | decided.printed
                   | {(x["loinc"], x["unit"]) for x in decided.ranges.values()})
        if (loinc, unit) not in offered:
            raise UserError("that test isn't on this page")
        sr.keep_printed(cfg.data_root, t, cfg.machine_id, loinc, unit, on == "1")
        return ("printed_kept" if on == "1" else "printed_undone"), f"printed-{t}"

    def printed_test(cfg, form, tokens):
        """One test's ticks: who keeps the lab's printed range. `shown` names the profiles ticked when the page was
        drawn, so only a tick the owner changed is written, never one changed elsewhere since."""
        loinc, unit = _text(form, "loinc"), _text(form, "unit")
        if (loinc, unit) not in {(d.loinc, d.unit) for d in range_drafts.DRAFTS}:
            raise UserError("that test isn't on this page")
        picked, shown = ({v for v in form.getlist(k) if isinstance(v, str)} for k in ("profiles", "shown"))
        if (picked | shown) - set(tokens):
            raise UserError("that profile isn't in your profile settings")
        changes = [t for t in tokens if (t in picked) != (t in shown)
                   and (t in picked) != ((loinc, unit) in sr.decisions_now(cfg.data_root, t).printed)]
        write_each(changes, lambda t: sr.keep_printed(cfg.data_root, t, cfg.machine_id, loinc, unit, t in picked))
        return "printed_saved", f"test-{address.code('lab', loinc)}"

    def condition(cfg, form, tokens):
        t, how = _profile(form, tokens), _text(form, "action")
        if how == "remove":
            target = _text(form, "target")
            if target not in sr.decisions_now(cfg.data_root, t).periods:
                raise UserError("that period isn't recorded for this profile")
            sr.remove_condition(cfg.data_root, t, cfg.machine_id, target)
            return "period_removed", f"periods-{t}"
        if how != "add":
            raise UserError("a period is added or removed")
        if {p["token"]: p["sex"] for p in _people(cfg.data_root)}.get(t) == "male":
            raise UserError("pregnancy and menopause periods aren't asked of a profile whose sex is male on Setup")
        start, start_precision = _date(form, "start")
        if start is None:
            raise UserError("enter the date the period started")
        end, end_precision = _date(form, "end")
        if _text(form, "end_unknown") == "1":
            if end is not None:
                raise UserError("give the end date, or tick that it ended on a date not known, not both")
            end_precision = "unknown"
        sr.set_condition(cfg.data_root, t, cfg.machine_id, _text(form, "variable"), _text(form, "value"),
                         start, start_precision, end, end_precision)
        return "period_added", f"periods-{t}"

    def fasting(cfg, form, tokens):
        t, doc_id, day, mark = _profile(form, tokens), _text(form, "doc_id"), _text(form, "day"), _text(form, "fasting")
        if mark not in _FASTING_MARKS:
            raise UserError("a draw is marked fasting, not fasting, or cleared")
        decided, conn = sr.decisions_now(cfg.data_root, t), None
        try:
            conn = trends.open_cache(state.ctx.cache_db)
            listed = {(d["doc_id"], d["day"]) for d in fasting_draws(conn, t, decided)}
        except sqlite3.Error:
            listed = set(decided.fasting)
        finally:
            if conn is not None:
                conn.close()
        if (doc_id, day) not in listed:
            raise UserError("that draw isn't on this page")
        sr.set_fasting(cfg.data_root, t, cfg.machine_id, doc_id, day, _FASTING_MARKS[mark])
        return ("fasting_cleared" if mark == "clear" else "fasting_marked"), f"fasting-{t}"

    @r.post("/ranges/accept")
    async def ranges_accept(request: Request):
        return await act(request, lambda cfg, form, tokens: accept(cfg, form, tokens, change=False))

    @r.post("/ranges/change")
    async def ranges_change(request: Request):
        return await act(request, lambda cfg, form, tokens: accept(cfg, form, tokens, change=True))

    @r.post("/ranges/withdraw")
    async def ranges_withdraw(request: Request):
        return await act(request, withdraw)

    @r.post("/ranges/printed")
    async def ranges_printed(request: Request):
        return await act(request, printed)

    @r.post("/ranges/printed/test")
    async def ranges_printed_test(request: Request):
        return await act(request, printed_test)

    @r.post("/ranges/condition")
    async def ranges_condition(request: Request):
        return await act(request, condition)

    @r.post("/ranges/fasting")
    async def ranges_fasting(request: Request):
        return await act(request, fasting)

    return r
