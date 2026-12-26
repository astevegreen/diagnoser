"""A value typed on Review over one that stands on the paper: asked about once, before it is saved.

A slip of the hand looks the same as a correction. So when the value read for a test or a measurement does stand on the
paper and the one typed doesn't, Verify asks which of the two is meant ("The paper seems to say 21. You typed 12."). It never
picks: the person keeps what they typed or takes the paper's.

Where the paper has text of its own, its lines are read again on this computer: nothing is asked when they show what was
typed on that test's line, or when they don't show what was read. A scan has no such text, so there the checks made when it
was read speak for it: a row with a doubt about its value is asked nothing. A correction of a checked scan isn't asked about
either, since the value in it is one the person settled before. Nothing is sent anywhere, and nothing is kept but the answer
in the form. The answer names the typed value, so a value changed after it is asked about anew.
"""

from __future__ import annotations

import re
from pathlib import Path

from diagnoser import inventory, pages
from diagnoser.checks import comparator, is_number, printed_lines, to_number

TABLES = {"lab_results": ("lab", "analyte_raw"), "measurements": ("meas", "name")}  # table -> form prefix, the field that names the row
SAY_FIRST = ("a value you typed isn't the one the paper seems to show. Look at the question at the top of this page, pick one of the two, "
             "then press Verify")
TYPED, PAPER = "typed", "paper"
LONGEST = 40  # characters of a value: a longer one is a sentence, not a slip of the hand
# The checks that leave it open whether the value read is the one on the paper.
_IN_DOUBT = {"value_not_on_row", "value_from_other_row", "value_from_other_column", "value_is_ref_bound", "value_not_first_on_row",
             "engines_disagree", "passes_disagree", "page_has_no_words", "test_name_not_on_page", "second_model_differs", "second_model_missed"}
# A number that isn't part of a date, a time, a range or a code.
_NUMBER = re.compile(r"(?<![\w./:-])[<>≤≥]?=?\s?[-−+]?\d[\d,.]*(?![\d,.]*[\w/:-]*\d)")


def _flat(text) -> str:
    return " ".join(str(text or "").casefold().split())


def _same(a: str, b: str) -> bool:
    if _flat(a).replace(" ", "") == _flat(b).replace(" ", ""):
        return True
    return is_number(a) and is_number(b) and to_number(a) == to_number(b) and comparator(a) == comparator(b)


def _shows(line: str, value: str) -> bool:
    """Whether a printed line shows this value, as a number of its own or as words."""
    if is_number(value):
        return any(_same(m.group().strip().rstrip(".,"), value) for m in _NUMBER.finditer(line))
    return re.search(rf"(?<!\w){re.escape(_flat(value))}(?!\w)", _flat(line)) is not None


def _names(line: str, name: str) -> bool:
    words = [w for w in re.findall(r"\w+", name.casefold()) if len(w) > 1]
    return bool(words) and set(words) <= set(re.findall(r"\w+", line.casefold()))


def on_paper(lines: list[str], name: str, value: str, ref_text: str = "") -> bool:
    """Whether the paper shows `value` for the row called `name`: on a line with that name, or on the line under a name that
    stands there without a number. The range printed beside a result is not the result."""
    near = {n + (0 if _NUMBER.search(line) or _shows(line, value) else 1) for n, line in enumerate(lines) if _names(line, name)}
    cut = [lines[n].replace(ref_text, " ") if ref_text else lines[n] for n in sorted(near) if n < len(lines)]
    return any(_shows(line, value) for line in cut)


def paper_lines(cfg, doc_id: str) -> dict[int, list[str]] | None:
    """page -> the lines the paper prints, for its pages with text of their own ({0: lines} for a text document). None when
    the file can't be opened, or there is nothing to open it with."""
    from diagnoser import textdoc
    from diagnoser.extract import locate, page_words
    from diagnoser.pdflib import pymupdf

    if cfg is None:
        return None
    try:
        e = inventory.Inventory.load_or_empty(cfg.data_root / "private" / "inventory.json").entries.get(doc_id)
        base = cfg.raw_roots.get(e.root) if e is not None else None
        path = locate(base, e.path) if base else None
        if path is None:
            return None
        if e.source_kind == pages.TEXT:
            return {0: list(textdoc.read_entry(path, e).lines)}
        with pymupdf.open(path) as doc:
            return {n + 1: [" ".join(words) for words in printed_lines({n: page_words(doc[n])})]
                    for n, kind in enumerate(e.page_kinds) if kind == pages.DIGITAL and n < len(doc)}
    except Exception:  # noqa: BLE001 - a file no reader can open: the checks made when it was read speak for it
        return None


def _typed(staging: dict, form: dict[str, str]) -> list[dict]:
    """The values of the form that differ from what was read, for the rows that are kept."""
    out = []
    for table, (prefix, name) in TABLES.items():
        for i, row in enumerate(staging["record"].get(table) or []):
            key = f"{prefix}-{i}-value_raw"
            read, typed = str(row.get("value_raw") or "").strip(), " ".join(str(form.get(key) or "").split())
            if not read or not typed or form.get(f"{prefix}-{i}-drop") == "on" or _same(read, typed) or max(len(read), len(typed)) > LONGEST:
                continue
            out.append({"table": table, "i": i, "key": key, "field": f"over-{prefix}-{i}", "name": str(row.get(name) or ""), "read": read,
                        "typed": typed, "page": row.get("page"), "ref": str(row.get("ref_text") or "")})
    return out


def questions(staging: dict, form: dict[str, str], *, cfg=None, doc_id: str = "", reopened: bool = False) -> list[dict]:
    """One question per value typed over one that stands on the paper, with `said`: "typed", "paper" or ""."""
    if staging["record"].get("source_kind") in ("fhir", pages.TABULAR) or not (rows := _typed(staging, form)):
        return []
    own = paper_lines(cfg, doc_id)
    doubted = {(c.get("table"), c.get("index")) for c in staging.get("checks") or [] if isinstance(c, dict) and c.get("kind") in _IN_DOUBT}
    out = []
    for q in rows:
        lines = None if own is None else own.get(0, own.get(q["page"]))
        if lines is not None:
            asks = on_paper(lines, q["name"], q["read"], q["ref"]) and not on_paper(lines, q["name"], q["typed"], q["ref"])
        else:
            asks = not reopened and (q["table"], q["i"]) not in doubted
        if asks:
            answer, _, about = str(form.get(q["field"]) or "").partition(":")
            out.append(q | {"said": answer if answer in (TYPED, PAPER) and about == q["typed"] else ""})
    return out


def settled(form: dict[str, str], asked: list[dict]) -> dict[str, str]:
    """The form with the paper's value where that was picked."""
    return form | {q["key"]: q["read"] for q in asked if q["said"] == PAPER}
