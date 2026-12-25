"""What a checked paper says about a medicine and the person's list doesn't, as one plain question each.

The differences are the reconciliation queue's open rows (`reconcile.py`). Here the rows about one medicine become one
question, asked after Verify (`/review/<profile>/<doc_id>/medicines`) and on the Medications page: what the latest
paper says, what the list says, and what the person can answer. Nothing here writes; `medications.act` does, only
what the person sends:

- **Yes, update my list** writes the one log event the question names (`EVENTS`), then the row's `update` answer;
- **No, keep my list** leaves the log as it is (`dismiss`);
- **Decide later** writes nothing: the question stays on the Medications page and on Home's to-do list.

A question's `kind`:

- `change`: another dose, or how often, than the list's, or a dose where the list gives none;
- `stop`: the paper says it was stopped, and the list has it as taken;
- `again`, `start`: the paper has it as taken, and the list has it as stopped, or without a start;
- `earlier`: the paper has it as taken before the list's start;
- `new`, `past`: a medicine that isn't on the list, taken or stopped by the paper;
- `keep`: the paper and the list differ about a time that one new entry can't settle, such as a dose before the
  latest change. It has no Yes;
- `unnamed`: a prescription on the list that no checked paper names.

What fills a form is only what the paper states outright: a dose or a frequency that can be read two ways is left empty
beside the paper's own words (`dosetext.stated`, `dosetext.often`), and a paper that only lists a medicine as taken gives
no start date. A question never says which of the two is right.
"""

from __future__ import annotations

from diagnoser import dosetext, reconcile, regimen
from diagnoser.phone import fold

EVENTS = {"change": regimen.CHANGED, "stop": regimen.STOPPED, "again": regimen.STARTED, "start": regimen.STARTED,
          "earlier": regimen.START_CORRECTED}
_BEGAN = ("started", "prescribed")  # contexts whose paper gives a day it began; `med_list` only says it is taken


def _about(row: dict) -> tuple:
    """The medicine a row is about: its item, or the name of one that isn't on the list."""
    if row["kind"] == "unlogged_mention":
        return "name", fold(reconcile.plain_name(row["name_raw"] or ""))
    return "item", row["item_id"]


def _claim(row: dict) -> tuple:
    """What a row's paper says, so that an answer settles every paper that says the same. For a medicine that isn't on the list the
    answer is about the medicine, whatever each paper says of it."""
    if row["kind"] == "unlogged_mention":
        return (row["kind"],)
    stopped = row["context"] == "stopped"
    dose = dosetext.stated(reconcile.dose_said(row["name_raw"] or "", row["dose_raw"], row["sig_raw"]), row["sig_raw"])
    often = dosetext.often(row["dose_raw"], row["sig_raw"])
    said = () if stopped else (dose, fold(row["dose_raw"] or "") if not dose[0] else "", str(often))
    return row["kind"], stopped, said


def _groups(rows: list[dict]) -> list[list[dict]]:
    """The rows about each medicine, the latest paper first; in one paper, a line that has it as taken before one that
    has it as stopped (an old dose stopped beside the new one)."""
    out: dict[tuple, list[dict]] = {}
    for row in rows:
        if row["kind"] != "proposed":
            out.setdefault(_about(row), []).append(row)
    for group in out.values():
        group.sort(key=lambda r: r["context"] == "stopped")
        group.sort(key=lambda r: (r["doc_date"] or "", r["doc_id"] or ""), reverse=True)
    return list(out.values())


def build(rows: list[dict], log: regimen.Log, today: str) -> list[dict]:
    """One question per medicine for the queue's open rows (an agent's proposals aside), in the queue's order."""
    return [_question(group[0], group[1:], log, today) for group in _groups(rows)]


def one(rows: list[dict], key: str, log: regimen.Log, today: str) -> dict | None:
    """The question that the row of this key leads, as `build` would ask it; None when no open row has the key."""
    for group in _groups(rows):
        for row in group:
            if row["key"] == key:
                return _question(row, [r for r in group if r is not row], log, today)
    return None


def after_verify(rows: list[dict], doc_id: str, log: regimen.Log, today: str) -> list[dict]:
    """What the paper just checked asks, one question per medicine: its own rows alone, even where another paper is later."""
    return build([r for r in rows if r["doc_id"] == doc_id], log, today)


def refill(q: dict, form: dict) -> dict:
    """A question whose answer was refused, with what the person had typed in place of the paper's."""
    from diagnoser.dates import resolve_date_form

    if form.get("key") != q["key"] or form.get("action") not in ("reconcile_update", "reconcile_add"):
        return q
    typed = {k: str(form.get(k) or "") for k in ("dose_amount", "dose_unit", "frequency", "name", "item_kind", "stop_reason", "side_effect")}
    date = resolve_date_form(form, "date")
    if q["kind"] == "past":
        typed |= {"start": date, "date": resolve_date_form(form, "stop_date")}
    else:
        typed["date"] = date
    return q | {"pre": q["pre"] | typed}


def _dose_words(amount: str, unit: str, freq: dict | None) -> str:
    label = next((k for k, v in regimen.FREQUENCIES.items() if v and v == freq), "")
    return " ".join(x for x in (amount, unit, label) if x)


def _question(row: dict, others: list[dict], log: regimen.Log, today: str) -> dict:
    from diagnoser.medications import _dose_text, _when

    raw = row["name_raw"] or ""
    amount, unit = dosetext.stated(reconcile.dose_said(raw, row["dose_raw"], row["sig_raw"]), row["sig_raw"])
    freq = dosetext.often(row["dose_raw"], row["sig_raw"])
    label = next((k for k, v in regimen.FREQUENCIES.items() if v and v == freq), "")
    own_words = ", ".join(x for x in (row["dose_raw"], row["sig_raw"]) if x)
    name = reconcile.plain_name(raw)
    day = row["doc_date"] or ""
    item = log.items.get(row["item_id"] or "")
    q = {
        "key": row["key"], "row_key": row["row_key"], "doc_id": row["doc_id"], "doc_date": day,
        "item_id": item["item_id"] if item else None, "item_name": item["name_entered"] if item else (row["name_entered"] or ""),
        "also": [(r["key"], r["row_key"]) for r in others if _claim(r) == _claim(row)],
        "units_iu": row.get("units_iu"), "units_iu_several": row.get("units_iu_several"),
        "pre": {"dose_amount": amount, "dose_unit": unit, "frequency": label, "date": day},
        "own_words": own_words, "often_unsaid": not label, "list_often": "", "match": None,
    }
    paper = f"This paper, dated {day}," if day else "This paper"
    if amount:
        dose = _dose_words(amount, unit, freq)
    else:
        dose = f"\u201c{own_words}\u201d" if own_words else ""
    if row["kind"] == "rx_without_record":
        return q | {"kind": "unnamed", "title": q["item_name"],
                    "text": f"{q['item_name']} is on your list as a prescription, but none of your checked papers names it. "
                    "That can be right. If you no longer take it, stop it on Medications.", "ask": ""}
    if row["kind"] == "unlogged_mention":
        whole = dosetext.split_name(raw)
        # a strength that isn't one dose ("5/325 mg") stays in the name: dropping it would lose it
        q["pre"]["name"] = name if amount or whole[1] or whole[0] == raw else raw
        q["match"] = reconcile.match_item({k: v for k, v in log.items.items() if v["profile"] == _profile(row)}, {"name": raw})
        q |= {"title": name}
        if row["context"] == "stopped":
            return q | {"kind": "past", "text": f"{paper} says {name} was stopped. It isn\u2019t on your list.",
                        "ask": "Do you want to add it as a medicine you took before?"}
        verb = {"started": "says you started", "prescribed": "says you were prescribed"}.get(row["context"], "lists")
        if row["context"] not in _BEGAN:
            q["pre"]["date"] = ""
        return q | {"kind": "new", "text": f"{paper} {verb} {name}{', ' + dose if dose else ''}. It isn\u2019t on your list.",
                    "ask": "Do you take it now?"}

    q["title"] = q["item_name"] or name
    state, piece = log.state(q["item_id"], today) if item else (None, None)
    same_name = fold(name) in {fold(reconcile.plain_name(q["item_name"])), fold(q["item_name"])}
    it = "it" if same_name else q["item_name"]
    mine = [p for p in log.periods if p["item_id"] == q["item_id"]]
    open_ = log.open.get(q["item_id"])
    if row["kind"] == "dose_mismatch":
        then = next((p for p in reversed(mine) if regimen.bounds(p["start_date"], p["start_precision"])[0] <= day and (
            p["stop_precision"] is None or regimen.bounds(p["stop_date"], p["stop_precision"])[1] > day)), piece or open_ or {})
        has = _dose_text(then)
        q["list_often"] = _dose_words("", "", _freq(then))
        said = f"{paper} says {name} {'is' if amount else 'is taken as'} {dose}."
        if fits(log, q, "change"):
            if then.get("dose_amount") is None:
                return q | {"kind": "change", "text": f"{said} Your list doesn\u2019t give a dose for {it}.", "ask": "Is that the dose you take now?"}
            return q | {"kind": "change", "text": f"{said} Your list says {has}{'' if same_name else ' for ' + it}.",
                        "ask": "Is that your new dose?"}
        return q | {"kind": "keep", "text": f"{said} For that day, your list says {has}{'' if same_name else ' for ' + it}.",
                    "ask": ""}

    if row["context"] == "stopped":
        said = f"{paper} says {name} was stopped."
        if state == "current" and fits(log, q, "stop"):
            return q | {"kind": "stop", "text": f"{said} Your list says you still take {it}.", "ask": "Have you stopped it?"}
        return q | {"kind": "keep", "text": f"{said} Your list says you took {it} on that day.", "ask": ""}
    verb = {"started": "says you started", "prescribed": "says you were prescribed"}.get(row["context"], "lists")
    said = f"{paper} {verb} {name}{', ' + dose if dose else ''}."
    if row["context"] not in _BEGAN:
        q["pre"]["date"] = ""
    if not mine:
        return q | {"kind": "start", "text": f"{said} Your list has {it}, but doesn\u2019t say that you take it.", "ask": "Do you take it now?"}
    if open_ is None or state == "ended":
        last, end = mine[-1], log.plan_end(q["item_id"])
        stopped = (end, "day") if end else (last["stop_date"], last["stop_precision"])
        if state in (None, "ended") and regimen.bounds(*stopped)[0] <= day and fits(log, q, "again"):
            how = "the dates you planned for it have ended" if end else f"you stopped {it} ({_when(*stopped)})"
            return q | {"kind": "again", "text": f"{said} Your list says {how}.", "ask": "Are you taking it again now?"}
    elif day < regimen.bounds(log.course(q["item_id"])[0]["start_date"], log.course(q["item_id"])[0]["start_precision"])[0] and fits(log, q, "earlier"):
        began = log.course(q["item_id"])[0]["start_date"]
        return q | {"kind": "earlier", "text": f"{said} Your list says you started {it} later, on {began}." if len(began) == 10 else
                    f"{said} Your list says you started {it} later, in {began}.", "ask": "Did you start it earlier than your list says?"}
    return q | {"kind": "keep", "text": f"{said} Your list says you weren\u2019t taking {it} on that day.", "ask": ""}


def _profile(row: dict) -> str:
    return row["key"].split(":", 2)[1]


def _freq(p: dict) -> dict | None:
    return reconcile._often(p)


def fits(log: regimen.Log, q: dict, kind: str) -> bool:
    """Whether the log can take the question's event on the paper's day, or, where the paper gives none, on an unknown one."""
    day = q["pre"]["date"]
    ev = {"kind": EVENTS[kind], "item_id": q["item_id"], "date": day or None, "precision": "day" if day else "unknown"}
    if kind == "earlier" and not day:
        ev |= {"date": q["doc_date"], "precision": "day"}
    try:
        log.check(log.items[q["item_id"]]["profile"], ev)
    except regimen.Skip:
        return False
    return True
