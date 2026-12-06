"""Lab normalization in `rebuild` (PLAN §5.1 `lab_results`, §6 M1 Normalization).

Three passes over the cache's `lab_results`, after the verified records and the
events are loaded. Files stay the source of truth; nothing here writes them.

1. **LOINC:** a row without a code takes one from `mappings/loinc_map.json`,
   the owner-confirmed map, keyed by the test name as printed, normalized by
   `analyte_key` ("Hemoglobin A1c" -> "hemoglobin a1c"). A code already on the
   row (FHIR carries its own) is kept. The owner confirms map entries on the
   page; agents only propose (PLAN §4.5). `dump_map` is the one writer's format.
2. **Units:** a row with a code and a number gets `value_std` and `unit_std`
   from the unit table: one standard unit per code and a factor for each unit
   it is printed in. The same factor converts the reference bounds. A unit the
   table doesn't know leaves the standard columns empty, for review. The
   comparator is never touched: `<0.5` stays `<`.
3. **De-duplication:** two rows are the same result when their profile, code,
   collection day and comparator match and `value_std` is equal within the
   rounding of the less precise one (a FHIR value has none: JSON may write 2.0
   as 2, so its digits don't say). The canonical copy is the vendor's lab
   report, then FHIR, then a summary (a visit note, a letter); the others get
   `duplicate_of`. The owner's `dedup_override` events, made on the page, win:
   `separate` keeps two rows apart, `same` joins them with `a` canonical
   while both have the same LOINC code.
   Rows are named in events by document and row key (rowkey.py), because
   cache ids change on every rebuild; older events name them by position.

Output is counts only.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from diagnoser import rowkey
from diagnoser.errors import UserError

MAP_PATH = ("mappings", "loinc_map.json")
COUNTS = ("loinc_mapped", "units_standard", "units_unknown", "duplicates")
_LOINC = re.compile(r"\d{1,7}-\d")


# ---- the LOINC map -----------------------------------------------------------------


def analyte_key(name: str | None) -> str:
    """A test name as the map keys it: case-folded, punctuation as spaces, spaces collapsed."""
    return " ".join(re.sub(r"[^\w%]+", " ", (name or "").casefold()).split())


def loinc_ok(code: str) -> bool:
    """A LOINC code with a correct mod-10 check digit, as `4548-4`."""
    if not isinstance(code, str) or not _LOINC.fullmatch(code):
        return False
    body, check = code.split("-")
    digits = [int(d) for d in body]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:  # from the right: double every other digit, starting with the last
            d *= 2
            d = d // 10 + d % 10
        total += d
    return (10 - total % 10) % 10 == int(check)


def read_map(text: str) -> dict[str, str]:
    """The map's entries, refusing a file that isn't `{test name: LOINC code}`. Errors name no entries."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise UserError("mappings/loinc_map.json isn't JSON") from None
    if not isinstance(data, dict):
        raise UserError("mappings/loinc_map.json isn't an object of test name to LOINC code")
    out: dict[str, str] = {}
    for n, (name, code) in enumerate(sorted(data.items()), 1):
        if not isinstance(code, str) or not loinc_ok(code):
            raise UserError(f"mappings/loinc_map.json entry {n} isn't a valid LOINC code")
        key = analyte_key(name)
        if not key or key != name:
            raise UserError(f"mappings/loinc_map.json entry {n} isn't keyed by the normalized test name")
        out[key] = code
    return out


def dump_map(entries: dict[str, str]) -> str:
    """The map file's canonical text: `read_map(dump_map(m)) == m`, and dumping it again changes nothing."""
    clean = {analyte_key(k): v for k, v in entries.items()}
    if len(clean) != len(entries):
        raise UserError("two test names in the map are one name once case and punctuation are set aside")
    read_map(json.dumps(clean))  # refuse what read_map would
    return json.dumps(dict(sorted(clean.items())), indent=2, ensure_ascii=False) + "\n"


def load_map(root: Path) -> dict[str, str]:
    path = root.joinpath(*MAP_PATH)
    try:
        return read_map(path.read_text(encoding="utf-8")) if path.exists() else {}
    except UnicodeDecodeError:
        raise UserError("mappings/loinc_map.json isn't saved as UTF-8") from None


# ---- the unit table ---------------------------------------------------------------
# One standard unit per LOINC code, and the factor from each unit it is printed in
# (value_std = value * factor). Only the tests the synthetic fixtures carry; real
# entries are added with the owner's map, one test at a time.

UNITS: dict[str, tuple[str, dict[str, float]]] = {
    "4548-4": ("%", {"%": 1.0}),  # hemoglobin A1c (NGSP); mmol/mol is affine, not a factor
    "13457-7": ("mg/dL", {"mg/dl": 1.0, "mmol/l": 38.67}),  # LDL cholesterol
    "3016-3": ("mIU/L", {"miu/l": 1.0, "uiu/ml": 1.0, "mu/l": 1.0}),  # TSH
    "1988-5": ("mg/L", {"mg/l": 1.0, "mg/dl": 10.0}),  # C reactive protein
}


def unit_key(unit: str | None) -> str:
    """`µIU/mL`, `uIU/ml` and `μIU/mL` are one unit."""
    return (unit or "").strip().casefold().replace("µ", "u").replace("μ", "u").replace("mcg", "ug").replace(" ", "")


def factor(loinc: str | None, unit: str | None) -> tuple[str, float] | None:
    entry = UNITS.get(loinc or "")
    if not entry:
        return None
    std, factors = entry
    f = factors.get(unit_key(unit))
    return (std, f) if f is not None else None


# ---- the passes -------------------------------------------------------------------


def _decimals(raw: str | None, value: float) -> int:
    m = re.search(r"[.,](\d+)", raw or "")
    return len(m.group(1)) if m else (0 if float(value).is_integer() else len(repr(value).split(".")[1]))


def _same_value(a: sqlite3.Row, b: sqlite3.Row) -> bool:
    """Equal within the rounding of the less precise reading (5.4 and 5.40, 0.98 and 1.0), in standard units."""

    def half_step(r: sqlite3.Row) -> float:
        if r["source_kind"] == "fhir":
            return 0.0
        got = factor(r["loinc"], r["unit_raw"])
        return 0.5 * 10 ** -_decimals(r["value_raw"], r["value_num"]) * (got[1] if got else 1.0)

    return abs(a["value_std"] - b["value_std"]) <= max(half_step(a), half_step(b)) + 1e-9


def _rank(row: sqlite3.Row) -> int:
    kind = row["source_kind"]
    if kind == "fhir":
        return 1
    if kind == "tabular":
        return 2
    if kind == "text":
        return 3
    if (row["doc_type"] or "").startswith("lab_"):
        return 0
    return 3


def _overrides(conn: sqlite3.Connection) -> dict[frozenset, tuple[str, int]]:
    """The owner's last word on each pair of cached rows: frozenset of ids -> (decision, canonical id)."""
    out: dict[frozenset, tuple[str, int]] = {}
    named = rowkey.Resolver(conn, "lab_results")
    rows = conn.execute(
        "SELECT profile_id, payload FROM events WHERE kind = 'dedup_override' ORDER BY ts, day, machine, seq, id").fetchall()
    for pid, payload in rows:
        ev = json.loads(payload)
        a, b = (named.row_id(ev[side], pid) if isinstance(ev.get(side), dict) else None for side in ("a", "b"))
        if ev.get("decision") in ("separate", "same") and a is not None and b is not None and a != b:
            key = frozenset((a, b))
            out.pop(key, None)  # re-inserted, so the dict's order is the order of each pair's last word
            out[key] = (ev["decision"], a)
    return out


def apply(conn: sqlite3.Connection, root: Path) -> dict[str, int]:
    """Fill `loinc`, the standard units and `duplicate_of`. Returns counts."""
    n = dict.fromkeys(COUNTS, 0)
    conn.execute("UPDATE lab_results SET value_std = NULL, unit_std = NULL, ref_low_std = NULL, ref_high_std = NULL, duplicate_of = NULL")
    loinc_map = load_map(root)
    for rid, name in conn.execute("SELECT id, analyte_raw FROM lab_results WHERE loinc IS NULL ORDER BY id").fetchall():
        code = loinc_map.get(analyte_key(name))
        if code:
            conn.execute("UPDATE lab_results SET loinc = ? WHERE id = ?", (code, rid))
            n["loinc_mapped"] += 1

    rows = conn.execute(
        "SELECT id, loinc, unit_raw, value_num, ref_low, ref_high FROM lab_results WHERE loinc IS NOT NULL AND value_num IS NOT NULL ORDER BY id"
    ).fetchall()
    for rid, code, unit, value, low, high in rows:
        got = factor(code, unit)
        if got is None:
            n["units_unknown"] += 1
            continue
        std, f = got
        conn.execute(
            "UPDATE lab_results SET value_std = ?, unit_std = ?, ref_low_std = ?, ref_high_std = ? WHERE id = ?",
            (value * f, std, None if low is None else low * f, None if high is None else high * f, rid),
        )
        n["units_standard"] += 1

    n["duplicates"] = _dedup(conn)
    return n


def _dedup(conn: sqlite3.Connection) -> int:
    before = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT r.id, r.doc_id, r.loinc, r.analyte_raw, r.comparator, r.value_raw, r.value_num, r.value_text,
                   r.value_std, r.unit_raw, substr(r.collected_at, 1, 10) AS day,
                   d.profile_id, d.source_kind, d.doc_type, d.mapping,
                   ROW_NUMBER() OVER (PARTITION BY r.doc_id ORDER BY r.id) - 1 AS row
            FROM lab_results r JOIN documents d ON d.doc_id = r.doc_id
            ORDER BY r.id
            """
        ).fetchall()
    finally:
        conn.row_factory = before
    overrides = _overrides(conn)
    apart = [tuple(pair) for pair, (d, _) in overrides.items() if d == "separate"]

    code = {r["id"]: r["loinc"] for r in rows}
    parent = {r["id"]: r["id"] for r in rows}
    members = {r["id"]: {r["id"]} for r in rows}

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def join(a: int, b: int) -> bool:
        """Merge two groups unless a `separate` pair would end up inside one (no joining around it through a third row)."""
        ra, rb = find(a), find(b)
        if ra == rb:
            return True
        ga, gb = members[ra], members[rb]
        if any((x in ga and y in gb) or (x in gb and y in ga) for x, y in apart):
            return False
        parent[rb] = ra
        members[ra] = ga | members.pop(rb)
        return True

    chosen: list[int] = []  # canonical ids the owner named, in event order
    for pair, (decision, canonical) in overrides.items():
        # Only while both have one code (a correction or the LOINC map can change it): else one hides behind another test.
        if decision == "same" and code[canonical] and len({code[i] for i in pair}) == 1 and join(*pair):
            chosen.append(canonical)

    groups: dict[tuple, list[sqlite3.Row]] = {}
    for r in rows:
        if r["value_std"] is not None and r["day"] and r["profile_id"] is not None:
            groups.setdefault((r["profile_id"], r["loinc"], r["day"], r["comparator"]), []).append(r)
    for rs in groups.values():
        for i, a in enumerate(rs):
            for b in rs[i + 1 :]:
                if a["doc_id"] != b["doc_id"] and _same_value(a, b):
                    join(a["id"], b["id"])

    # Cumulative exports from one mapping table repeat earlier rows, even when a test has no LOINC code yet.
    cum: dict[tuple, list[sqlite3.Row]] = {}
    for r in rows:
        if r["mapping"] and r["day"] and r["profile_id"] is not None:
            key = (r["profile_id"], r["mapping"], analyte_key(r["analyte_raw"]), r["day"], r["comparator"], unit_key(r["unit_raw"]))
            cum.setdefault(key, []).append(r)
    for rs in cum.values():
        for i, a in enumerate(rs):
            for b in rs[i + 1 :]:
                if a["doc_id"] == b["doc_id"]:
                    continue
                if a["value_num"] is not None and b["value_num"] is not None:
                    tol = max(0.5 * 10 ** -_decimals(a["value_raw"], a["value_num"]), 0.5 * 10 ** -_decimals(b["value_raw"], b["value_num"]))
                    if abs(a["value_num"] - b["value_num"]) <= tol + 1e-9:
                        join(a["id"], b["id"])
                elif a["value_num"] is None and b["value_num"] is None:
                    ta = (a["value_text"] or a["value_raw"] or "").strip()
                    tb = (b["value_text"] or b["value_raw"] or "").strip()
                    if ta and ta == tb:
                        join(a["id"], b["id"])

    by_id = {r["id"]: r for r in rows}
    n = 0
    for root_id in sorted(members):
        group = members[root_id]
        if len(group) < 2:
            continue
        named = [c for c in chosen if c in group]
        canon = named[-1] if named else min((by_id[i] for i in group), key=lambda r: (_rank(r), r["doc_id"], r["row"]))["id"]
        for rid in sorted(group - {canon}):
            conn.execute("UPDATE lab_results SET duplicate_of = ? WHERE id = ?", (canon, rid))
            n += 1
    return n


def summary(counts: dict[str, int]) -> str:
    return (
        f"Labs: {counts.get('loinc_mapped', 0)} mapped to LOINC by the map, {counts.get('units_standard', 0)} in standard units "
        f"({counts.get('units_unknown', 0)} unit(s) not in the table), {counts.get('duplicates', 0)} duplicate(s)."
    )
