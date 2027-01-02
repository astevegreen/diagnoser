"""One row of the review form: what the person typed becomes the row that is saved, or the reason it can't be.

Split from review.py."""

from __future__ import annotations

import math

from diagnoser import cultures, family, measurements, questionnaires
from diagnoser.checks import comparator, is_number, measured_fields, parse_range, to_number
from diagnoser.dates import date_precision, is_ahead, normalize_compact_date, normalize_valid_compact_date, resolve_date_form
from diagnoser.errors import UserError
from diagnoser.records import HAPPENED
from diagnoser.regimen import CONTEXTS as _CONTEXTS
from diagnoser.review_words import (
    _ANY_PARTIAL, _BASIS, CHOICES, _DATE, _DATED, _DAY_FIELDS, LAB_FIELDS, labels, LONG_FIELDS, OTHER_TABLES, _PICK, _real_date, _REQUIRED, _SCORED,
    STATUS_LABELS, _text, _WHEN,
)

_VALUE_COLS = ("comparator", "value_num", "value_text")
_RANGE_COLS = ("ref_low", "ref_high")


def _lab_from_form(lab: dict, form: dict[str, str], i: int, where: str | None = None) -> dict | None:
    """One lab row from the form. The derived columns are kept when the text they came from is unchanged.

    A FHIR row carries structured bounds and a typed number, often with no range text, so recomputing
    them from the text alone would lose them on a reopen. They are recomputed only when the owner
    changed `value_raw` or `ref_text` (or the row never had them).
    """
    where = where or f"lab row {i + 1}"
    if form.get(f"lab-{i}-drop") == "on":
        return None
    out = {k: v for k, v in lab.items() if k not in (*_VALUE_COLS, *_RANGE_COLS)}
    for f in LAB_FIELDS:
        if f"lab-{i}-{f}" in form:
            val = form[f"lab-{i}-{f}"].strip()
            if f == "collected_at":
                val = normalize_compact_date(val) or ""
            out[f] = val
    if isinstance(out.get("collected_at"), str) and out["collected_at"]:
        out["collected_at"] = normalize_compact_date(out["collected_at"]) or ""
    value = out.get("value_raw", "")
    if _text(value) == _text(lab.get("value_raw")) and any(lab.get(k) is not None for k in ("value_num", "value_text")):
        out |= {k: lab.get(k) for k in _VALUE_COLS}
    elif is_number(value):
        out |= {"value_num": to_number(value), "comparator": comparator(value)}
    elif value:
        out["value_text"] = value
    if _text(out.get("ref_text")) == _text(lab.get("ref_text")) and any(lab.get(k) is not None for k in _RANGE_COLS):
        out |= {k: lab.get(k) for k in _RANGE_COLS}
    else:
        low, high = parse_range(out.get("ref_text"))
        out |= {"ref_low": low, "ref_high": high}
    if not out.get("analyte_raw"):
        raise UserError(f"{where} has no test name; type one or tick Drop")
    if out.get("collected_at") and not _WHEN.fullmatch(out["collected_at"]):
        raise UserError(f"{where}: the collection date isn't YYYY-MM-DD, or YYYY-MM-DDTHH:MM with a time")
    if out.get("collected_at") and not _real_date(out["collected_at"]):
        raise UserError(f"{where}: the collection date isn't a real date")
    if any(isinstance(v, float) and not math.isfinite(v) for v in out.values()):  # JSON has no Infinity
        raise UserError(f"{where}: a number is too large; type it as the page prints it")
    return {k: v for k, v in out.items() if v not in (None, "")}


def _measured(out: dict, item: dict, where: str) -> dict:
    """A measurement's derived columns, read again from the value and the range only where the owner changed them."""
    for f, cols in (("value_raw", _VALUE_COLS), ("ref_text", _RANGE_COLS)):
        if _text(out.get(f)) == _text(item.get(f)) and any(item.get(k) is not None for k in cols):
            out |= {k: item.get(k) for k in cols}
        else:
            read = measured_fields(_text(out.get("value_raw")) or None, _text(out.get("ref_text")) or None)
            out |= {k: read[k] for k in cols}
    if measurements.is_pressure_half(out) and "/" in _text(out.get("ref_text")):
        out |= {"ref_low": None, "ref_high": None}  # a range printed for the pair bounds neither half
    if isinstance(out.get("measured_at"), str) and out["measured_at"]:
        out["measured_at"] = normalize_compact_date(out["measured_at"]) or ""
        if not _WHEN.fullmatch(out["measured_at"]):
            raise UserError(f"{where}: the date it was measured isn't YYYY-MM-DD")
        if not _real_date(out["measured_at"]):
            raise UserError(f"{where}: the date it was measured isn't a real date")
    if any(isinstance(v, float) and not math.isfinite(v) for v in out.values()):  # JSON has no Infinity
        raise UserError(f"{where}: a number is too large; type it as the page prints it")
    if out.get("kind") and out["kind"] not in measurements.KINDS:
        raise UserError(f"{where}: pick one of the kinds in the list")
    if out.get("setting") and out["setting"] not in measurements.SETTINGS:
        raise UserError(f"{where}: where it was taken is a clinic, home or not stated")
    return out


def _happened(table: str, out: dict, where: str) -> dict:
    """A vaccination or a procedure must say whether it happened, and only one that did has a date."""
    day, happened = HAPPENED[table]
    choices = dict(STATUS_LABELS[table])
    if out.get("status") not in choices:
        raise UserError(f"{where}: pick a status ({', '.join(choices.values())})")
    if out.get(day):
        if out["status"] != happened:
            raise UserError(f"{where} has a date but isn't marked {choices[happened].lower()}; clear the date or change the status")
        if not date_precision(out[day]):
            raise UserError(f"{where}: the date isn't a real date as YYYY-MM-DD, YYYY-MM or YYYY")
        if is_ahead(out[day]):
            raise UserError(f"{where}: the date is in the future, so it can't be marked {choices[happened].lower()}")
    return out


def _relative(out: dict, where: str) -> dict:
    """A relative by relation alone, whether they have the illness, and ages that are ages (family.py)."""
    relation = family.relation(out.get("relation"))
    if relation is None:
        raise UserError(f"{where}: type which relative by relation only, as mother or maternal aunt; never a name")
    choices = dict(STATUS_LABELS["family_history"])
    if out.get("status") not in choices:
        raise UserError(f"{where}: pick whether they have it ({', '.join(choices.values())})")
    for key in family.AGES:
        if out.get(key) and family.age(out[key]) is None:
            raise UserError(f"{where}: type an age, as 52 or 40s; never a date or a year")
    if any(family.undated(out.get(key)) != out.get(key) for key in ("condition", "detail")):
        raise UserError(f"{where}: leave dates and years out of the illness and the detail; type an age instead")
    return out | {"relation": relation}


def _scored(table: str, out: dict, where: str) -> dict:
    """A questionnaire's score, a culture or an antibiotic as typed, with the numbers read from the text. Nothing is worked out."""
    if table == "questionnaires":
        if not out.get("score_raw"):
            raise UserError(f"{where} has no score; type it as the page prints it, or tick Drop")
        if questionnaires.one_answer(out):
            raise UserError(f"{where} reads as the answer to one question, and those aren't kept; tick Drop, or name the part it is the score of")
        if out.get("score_max") and questionnaires.maximum(out["score_max"]) != out["score_max"]:
            raise UserError(f"{where}: the highest possible score isn't a number")
        out |= questionnaires.score_fields(out["score_raw"], out.get("score_max"))
    else:
        if table == "susceptibilities":
            if not out.get("organism"):
                raise UserError(f"{where} has no organism; type the one this antibiotic was tested against, or tick Drop")
            out |= cultures.value_fields(out.get("value_raw"))
        if cultures.says_nothing(table, out):
            need = "an organism or a result in words" if table == "cultures" else "a value or a result"
            raise UserError(f"{where} needs {need}; type what the page says or tick Drop")
    day = out.get(_DATED[table])
    if day and not (_WHEN.fullmatch(day) and _real_date(day)):
        raise UserError(f"{where}: the date isn't a real date as YYYY-MM-DD")
    if any(isinstance(v, float) and not math.isfinite(v) for v in out.values()):  # JSON has no Infinity
        raise UserError(f"{where}: a number is too large; type it as the page prints it")
    return out


def _item_from_form(table: str, item: dict, form: dict[str, str], i: int, where: str | None = None) -> dict | None:
    prefix, heading, fields = OTHER_TABLES[table]
    if form.get(f"{prefix}-{i}-drop") == "on":
        return None
    out = dict(item)
    for f in fields:
        key = f"{prefix}-{i}-{f}"
        if f in _ANY_PARTIAL.get(table, ()):
            if key in form or f"{key}_partial" in form:
                val = " ".join(resolve_date_form(form, key).split())
                out[f] = normalize_valid_compact_date(val) or ""
        elif key in form:
            val = form[key].strip() if f in LONG_FIELDS else " ".join(form[key].split())
            if f == _DAY_FIELDS.get(table):
                val = normalize_compact_date(val) or ""
            out[f] = val
    if table == "follow_ups" and isinstance(out.get("due_by"), str) and out["due_by"]:
        out["due_by"] = normalize_compact_date(out["due_by"]) or ""
    where = where or f"{heading.lower()} row {i + 1}"
    if table == "measurements":
        out = _measured(out, item, where)
    need = _REQUIRED.get(table)
    if table in HAPPENED and (not need or out.get(need)):
        out = _happened(table, out, where)
    if table == "family_history" and out.get(need):
        out = _relative(out, where)
    if need and not out.get(need):
        raise UserError(f"{where} has no {labels(table)[need].lower()}; type one or tick Drop")
    if not any(out.get(f) for f in fields):
        raise UserError(f"{where} is empty; type what the page says or tick Drop")
    if table in _SCORED:
        out = _scored(table, out, where)
    if out.get("due_by") and not _DATE.fullmatch(out["due_by"]):
        raise UserError(f"{where}: the due date isn't YYYY-MM-DD")
    if out.get("due_by") and not _real_date(out["due_by"]):
        raise UserError(f"{where}: the due date isn't a real date")
    if out.get("basis") and out["basis"] not in _BASIS:
        raise UserError(f"{where}: the basis is test, clinician or self")
    if out.get("context") and out["context"] not in _CONTEXTS:
        raise UserError(f"{where}: where named is {', '.join(_CONTEXTS[:-1])} or {_CONTEXTS[-1]}")
    for f, (empty, choices) in CHOICES.get(table, {}).items():
        if out.get(f) not in dict(choices) and (out.get(f) or empty == _PICK):
            raise UserError(f"{where}: pick {labels(table)[f].lower()} from its list")
    return {k: v for k, v in out.items() if v not in (None, "")}
