"""What a checked paper says about a medicine and the person's list doesn't, as one plain question each.

The differences are the reconciliation queue's open rows (`reconcile.py`). Here the rows about one medicine become one
question, asked after Verify (`/review/<profile>/<doc_id>/medicines`) and on the Medications page: what the latest
paper says, what the list says, and what the person can answer. All that one paper says about one medicine makes one question
(`reconcile._weigh`). Nothing here writes; `medications.act` does, only what the person sends:

- **Yes, update my list** writes the one log event the question names (`EVENTS`), then the row's `update` answer;
- **No, keep my list** leaves the log as it is (`dismiss`);
- **Decide later** writes nothing: the question stays on the Medications page and on Home's to-do list.

A Yes is offered only when all the paper says about the medicine plainly means one change to one entry. Otherwise the
question quotes the paper's lines and the person says which it is (`choose`), with nothing picked for them.
An answer just given can be taken back (`medications.undo`).

A question's `kind`:

- `change`: another dose, or how often, than the list's, or a dose where the list gives none;
- `stop`: the paper says it was stopped, and the list has it as taken;
- `again`, `start`: the paper has it as taken, and the list has it as stopped, or without a start;
- `earlier`: the paper has it as taken before the list's start;
- `new`, `past`: a medicine that isn't on the list, taken or stopped by the paper;
- `choose`: the paper isn't plain. `choices` holds what the person may say, each a question of its own to fill in: `stop`,
  `change` or `again` of an entry (the person picks which, where there are several), `new` or `past` for another medicine, `link` for one already listed;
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


def _groups(rows: list[dict]) -> list[list[dict]]:
    """The rows about each medicine, the latest paper first."""
    out: dict[tuple, list[dict]] = {}
    for row in rows:
        if row["kind"] != "proposed":
            out.setdefault(_about(row), []).append(row)
    for group in out.values():
        group.sort(key=lambda r: (r["doc_date"] or "", r["doc_id"] or ""), reverse=True)
    return list(out.values())


def build(rows: list[dict], log: regimen.Log, today: str) -> list[dict]:
    """The questions the queue's open rows make (an agent's proposals aside), those about one medicine together, the latest
    paper first. Earlier starts are asked one at a time: each older paper has one."""
    out = []
    for group in _groups(rows):
        early = [r for r in group if str(r.get("claim")).startswith("earlier:")]
        for r in group:
            if r in early[1:] or (r in early and len(group) > len(early)):
                continue
            q = _question(r, log, today)
            if any(o["doc_date"] == r["doc_date"] and o["doc_id"] != r["doc_id"] and r["doc_date"] for o in group):
                q["text"] += " Another paper of the same day says something else about it."
            out.append(q)
    return out


def one(rows: list[dict], key: str, log: regimen.Log, today: str) -> dict | None:
    """The question the row of this key makes, as `build` would ask it; None when no open row has the key."""
    return next((_question(r, log, today) for r in rows if r["key"] == key and r["kind"] != "proposed"), None)


def after_verify(rows: list[dict], doc_id: str, log: regimen.Log, today: str) -> list[dict]:
    """What the paper just checked asks, one question per medicine: its own rows alone, even where another paper is later."""
    return build([r for r in rows if r["doc_id"] == doc_id], log, today)


def refill(q: dict, form: dict) -> dict:
    """A question whose answer was refused, with what the person had typed in place of the paper's."""
    from diagnoser.dates import resolve_date_form

    if form.get("key") != q["key"] or form.get("action") not in ("reconcile_update", "reconcile_add", "reconcile_link"):
        return q
    if q["kind"] == "choose":
        return q | {"choices": [_typed(c, form, resolve_date_form) | {"open": True} if c["kind"] == form.get("choice") else c for c in q["choices"]]}
    return _typed(q, form, resolve_date_form) if form["action"] != "reconcile_link" else q


def _typed(q: dict, form: dict, date_of) -> dict:
    typed = {k: str(form.get(k) or "") for k in ("dose_amount", "dose_unit", "frequency", "name", "item_kind", "stop_reason", "side_effect", "item_id")}
    date = date_of(form, "date")
    if q["kind"] == "past":
        typed |= {"start": date, "date": date_of(form, "stop_date")}
    else:
        typed["date"] = date
    return q | {"pre": q["pre"] | typed}


def _dose_words(amount: str, unit: str, freq: dict | None) -> str:
    label = next((k for k, v in regimen.FREQUENCIES.items() if v and v == freq), "")
    return " ".join(x for x in (amount, unit, label) if x)


def _called(raw: str) -> str:
    """A paper's name for a medicine, without a strength that is said beside it. A bare number stays: it may be part of the name."""
    name, amount, unit = dosetext.split_name(raw)
    return raw if amount and not unit else name


def _line_words(line: dict, first: bool = True) -> str:
    """What one line of a paper says of a medicine, dose and all."""
    raw = line["name_raw"] or ""
    name = _called(raw)
    amount, unit = dosetext.stated(reconcile.dose_said(raw, line["dose_raw"], line["sig_raw"]), line["sig_raw"])
    own = ", ".join(x for x in (line["dose_raw"], line["sig_raw"]) if x)
    dose = _dose_words(amount, unit, dosetext.often(line["dose_raw"], line["sig_raw"])) if amount else f"\u201c{own}\u201d" if own else ""
    if amount and dosetext.rate(line["dose_raw"], line["sig_raw"]) and not dosetext.often(line["dose_raw"], line["sig_raw"]):
        dose += f" (\u201c{own}\u201d)"  # how often is asked about, so its words are said
    if line["context"] == "stopped":
        return f"says {name}{' ' + dose if dose else ''} was stopped"
    verb = {"started": "says you started", "prescribed": "says you were prescribed"}.get(line["context"], "lists")
    return f"{verb} {name}{', ' + dose if dose else ''}"


def _all_said(paper: str, row: dict) -> str | None:
    """What the paper's lines say of the medicine, when they say more than one thing; else None."""
    said = list(dict.fromkeys(_line_words(x) for x in row.get("lines") or []))
    return f"{paper} {', '.join(said[:-1])}, and {said[-1]}." if len(said) > 1 else None


def _same_name(log: regimen.Log, item: dict) -> bool:
    """Whether the list has another entry of the same medicine, in another strength."""
    name = fold(reconcile.plain_name(item["name_entered"]))
    return any(i is not item and i["profile"] == item["profile"] and fold(reconcile.plain_name(i["name_entered"])) == name for i in log.items.values())


def _entry(log: regimen.Log, item_id: str, today: str) -> dict:
    """An entry as a question names it: its name, and its dose now or when it was last taken."""
    from diagnoser.medications import _dose_text

    state, piece = log.state(item_id, today)
    p = piece or next((p for p in reversed(log.periods) if p["item_id"] == item_id), None)
    dose = _dose_text(p) if p else "not started"
    return {"item_id": item_id, "name": log.items[item_id]["name_entered"], "dose": dose if state else f"{dose}, not taken now" if p else dose}


def _listed(entries: list[dict]) -> str:
    said = [f"{e['name']} ({e['dose']})" for e in entries]
    return said[0] if len(said) == 1 else f"{', '.join(said[:-1])} and {said[-1]}"


def _question(row: dict, log: regimen.Log, today: str) -> dict:
    q = _asked(row, log, today)
    if row.get("newer"):
        q["text"] += " You kept your list when an earlier paper said this. This paper is newer."
    return q


def _asked(row: dict, log: regimen.Log, today: str) -> dict:
    from diagnoser.medications import _dose_text

    raw = row["name_raw"] or ""
    amount, unit = dosetext.stated(reconcile.dose_said(raw, row["dose_raw"], row["sig_raw"]), row["sig_raw"])
    freq = dosetext.often(row["dose_raw"], row["sig_raw"])
    label = next((k for k, v in regimen.FREQUENCIES.items() if v and v == freq), "")
    own_words = ", ".join(x for x in (row["dose_raw"], row["sig_raw"]) if x)
    name = _called(raw)
    day = row["doc_date"] or ""
    item = log.items.get(row["item_id"] or "")
    q = {
        "key": row["key"], "row_key": row["row_key"], "doc_id": row["doc_id"], "doc_date": day,
        "item_id": item["item_id"] if item else None, "item_name": item["name_entered"] if item else (row["name_entered"] or ""),
        # what an answer settles, and what a "keep my list" keeps it against (reconcile.py)
        "answer": {"settles": row.get("settles") or None, "claim": row.get("claim"), "about": row.get("about") or None,
                   "doc_date": day if row.get("claim") else None},
        "units_iu": row.get("units_iu"), "units_iu_several": row.get("units_iu_several"),
        "pre": {"dose_amount": amount, "dose_unit": unit, "frequency": label, "date": day},
        "own_words": own_words, "often_unsaid": not label, "list_often": "", "match": None, "picks": [], "choices": [], "why": "",
    }
    paper = f"This paper, dated {day}," if day else "This paper"
    several = _all_said(paper, row)
    if amount:
        dose = _dose_words(amount, unit, freq)
    else:
        dose = f"\u201c{own_words}\u201d" if own_words else ""
    if row["kind"] == "rx_without_record":
        return q | {"kind": "unnamed", "title": q["item_name"],
                    "text": f"{q['item_name']} is on your list as a prescription, but none of your checked papers names it. "
                    "That can be right. If you no longer take it, stop it on Medications.", "ask": ""}
    if row["context"] not in _BEGAN and row["context"] != "stopped":
        q["pre"]["date"] = "" if row["kind"] != "dose_mismatch" else day
    if row["kind"] == "unlogged_mention":
        whole = dosetext.split_name(raw)
        # a strength that isn't one dose ("5/325 mg") stays in the name: dropping it would lose it
        q["pre"]["name"] = name if amount or whole[1] or whole[0] == raw else raw
        match = reconcile.match_item({k: v for k, v in log.items.items() if v["profile"] == _profile(row)}, {"name": raw})
        # offered as the same one only when it is called the same: "Losartan-HCTZ" isn't Losartan
        q["match"] = match if match and reconcile.product(log.items[match]["name_entered"]) == reconcile.product(raw) else None
        q |= {"title": name}
        said = several or f"{paper} {_line_words(row)}."
        if row.get("unclear"):
            return _choose(q, row, log, today, f"{said} It isn\u2019t on your list.", [])
        if row["context"] == "stopped":
            return q | {"kind": "past", "text": f"{said} It isn\u2019t on your list.", "ask": "Do you want to add it as a medicine you took before?"}
        return q | {"kind": "new", "text": f"{said} It isn\u2019t on your list.", "ask": "Do you take it now?"}

    q["title"] = q["item_name"] or name
    if row.get("unclear"):
        entries = [i for i in row["about"] if i in log.items]
        q["title"] = name
        said = several or f"{paper} {_line_words(row)}."
        return _choose(q, row, log, today, f"{said} Your list has {_listed([_entry(log, i, today) for i in entries])}." if entries else said, entries)

    if item is None:
        return q | {"kind": "keep", "text": several or f"{paper} {_line_words(row)}.", "ask": ""}
    kind, more = _kind(row, item["item_id"], log, q, today)
    same_name = fold(name) in {fold(reconcile.plain_name(q["item_name"])), fold(q["item_name"])}
    it = "it" if same_name else q["item_name"]
    if row["kind"] == "dose_mismatch":
        then = more
        has = _dose_text(then)
        q["list_often"] = _dose_words("", "", _freq(then))
        said = several or f"{paper} says {name} {'is' if amount else 'is taken as'} {dose}."
        if kind == "change":
            ask = f"Is {dose} your new dose?" if several and amount else "Is that your new dose?"
            if then.get("dose_amount") is None:
                return q | {"kind": "change", "text": f"{said} Your list doesn\u2019t give a dose for {it}.",
                            "ask": f"Is {dose} the dose you take now?" if several and amount else "Is that the dose you take now?"}
            return q | {"kind": "change", "text": f"{said} Your list says {has}{'' if same_name else ' for ' + it}.", "ask": ask}
        return q | {"kind": "keep", "text": f"{said} For that day, your list says {has}{'' if same_name else ' for ' + it}.", "ask": ""}

    said = several or f"{paper} {_line_words(row)}."
    if row["context"] == "stopped":
        if kind == "stop":
            # which one, said by its dose: when the paper gives one, or the list has the medicine twice
            dosed = f"{it} ({_entry(log, item['item_id'], today)['dose']})" if dose or _same_name(log, item) else it
            return q | {"kind": "stop", "text": f"{said} Your list says you still take {dosed}.", "ask": "Have you stopped it?"}
        return q | {"kind": "keep", "text": f"{said} Your list says you took {it} on that day.", "ask": ""}
    if kind == "start":
        return q | {"kind": "start", "text": f"{said} Your list has {it}, but doesn\u2019t say that you take it.", "ask": "Do you take it now?"}
    if kind == "again":
        how = "the dates you planned for it have ended" if more[2] else f"you stopped {it} ({more[0] or 'date unknown'})"
        return q | {"kind": "again", "text": f"{said} Your list says {how}.", "ask": "Are you taking it again now?"}
    if kind == "earlier":
        return q | {"kind": "earlier", "text": f"{said} Your list says you started {it} later, {'on' if len(more) == 10 else 'in'} {more}.",
                    "ask": "Did you start it earlier than your list says?"}
    return q | {"kind": "keep", "text": f"{said} Your list says you weren\u2019t taking {it} on that day.", "ask": ""}


def _choose(q: dict, row: dict, log: regimen.Log, today: str, text: str, about: list[str]) -> dict:
    """What a paper says that isn't plainly one change, quoted, with what the person may say of it. Each choice is a question
    of its own to fill in. It holds only what the paper states: a dose when its lines give one and the entries' can be
    compared with it, a date when a line says what the choice says."""
    lines = row.get("lines") or [row]
    stops, taken = [x for x in lines if x["context"] == "stopped"], [x for x in lines if x["context"] != "stopped"]
    began = q["doc_date"] if any(x["context"] in _BEGAN for x in taken) else ""
    doses = {dosetext.stated(reconcile.dose_said(x["name_raw"] or "", x["dose_raw"], x["sig_raw"]), x["sig_raw"]) for x in taken}
    amount, unit = doses.pop() if len(doses) == 1 else ("", "")
    often = {next((k for k, v in regimen.FREQUENCIES.items() if v and v == dosetext.often(x["dose_raw"], x["sig_raw"])), "") for x in taken}
    dose = {"dose_amount": amount, "dose_unit": unit, "frequency": often.pop() if len(often) == 1 else ""}
    none = {"dose_amount": "", "dose_unit": "", "frequency": ""}
    names = {reconcile.product(x["name_raw"] or ""): x["name_raw"] or "" for x in taken or stops}
    raw = next(iter(names.values())) if len(names) == 1 else ""  # two names on the paper: the person types the one they mean
    given = dosetext.split_name(raw)
    pre_new = {"name": given[0] if given[1] and given[2] else raw}
    own = ", ".join(dict.fromkeys(", ".join(p for p in (x["dose_raw"], x["sig_raw"]) if p) for x in taken if x["dose_raw"] or x["sig_raw"]))
    base = q | {"asked": "choose", "own_words": own, "title": q["title"], "text": "", "ask": "", "open": False}

    def pick(kind: str, label: str, ids: list[str]) -> dict:
        entries = [_entry(log, i, today) for i in ids]
        last = [next((p for p in reversed(log.periods) if p["item_id"] == i), {}) for i in ids]
        got = dosetext.read(f"{amount} {unit}") if amount else None
        # another name's dose, or one that can't be held against the list's, is left for the person to fill in
        fits_all = got and not row.get("near") and all(p.get("dose_amount") is None or dosetext.base_unit(p.get("dose_unit")) in {u for _v, u in got} for p in last)
        date = q["doc_date"] if kind == "stop" and stops or kind == "change" and taken else began if kind == "again" else ""
        return base | {"kind": kind, "label": label, "item_id": ids[0], "picks": entries if len(entries) > 1 else [],
                       "pre": (dose if fits_all else none) | {"date": date}}

    on = [i for i in about if i in log.open]
    away = [i for i in about if i not in log.open]
    one = f" {log.items[about[0]]['name_entered']}" if len(about) == 1 else " one on my list"
    choices = []
    if on:
        choices += [pick("stop", f"I stopped{one}", on), pick("change", f"I take{one}, at another dose", on)]
    if away:
        choices.append(pick("again", f"I take{one} now", away))
    another = "a different medicine" if about else "a medicine"
    if taken:
        choices.append(base | {"kind": "new", "label": f"It is {another} to add to my list", "picks": [],
                               "pre": (none if about and not row.get("near") else dose) | pre_new | {"date": began}})
    if stops and (not taken or not about):
        choices.append(base | {"kind": "past", "label": f"It is {another} that I took before", "picks": [], "pre": none | pre_new | {"date": q["doc_date"]}})
    if not about:
        choices.append(base | {"kind": "link", "label": "It is one on my list, under another name", "picks": [], "pre": {}})
    return q | {"kind": "choose", "text": text, "ask": "What is right?", "pre": none | {"date": ""}, "choices": choices,
                "why": "The paper may mean a different medicine from the one on your list." if row.get("near") else
                "The paper doesn\u2019t plainly say one thing to change, so nothing is picked for you."}


def _kind(row: dict, item_id: str, log: regimen.Log, q: dict, today: str) -> tuple[str, object]:
    """(what a row asks of its entry, what the list says of it): "keep" when no one entry in the log could settle it."""
    day, at = q["doc_date"], q
    state, piece = log.state(item_id, today)
    mine = [p for p in log.periods if p["item_id"] == item_id]
    if row["kind"] == "dose_mismatch":
        then = next((p for p in reversed(mine) if regimen.bounds(p["start_date"], p["start_precision"])[0] <= day and (
            p["stop_precision"] is None or regimen.bounds(p["stop_date"], p["stop_precision"])[1] > day)), piece or log.open.get(item_id) or {})
        return "change" if fits(log, at, "change") else "keep", then
    if row["context"] == "stopped":
        return "stop" if state == "current" and fits(log, at, "stop") else "keep", None
    if not mine:
        return "start", None
    if log.open.get(item_id) is None or state == "ended":
        last, end = mine[-1], log.plan_end(item_id)
        stopped = (end, "day") if end else (last["stop_date"], last["stop_precision"])
        if state in (None, "ended") and regimen.bounds(*stopped)[0] <= day and fits(log, at, "again"):
            return "again", (*stopped, bool(end))
        return "keep", None
    first = log.course(item_id)[0]
    if day < regimen.bounds(first["start_date"], first["start_precision"])[0] and fits(log, at, "earlier"):
        return "earlier", first["start_date"]
    return "keep", None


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
