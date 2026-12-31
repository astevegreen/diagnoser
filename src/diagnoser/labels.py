"""Drug labels from openFDA, cached and filtered (PLAN §5.2 reference data, §6 M2a).

- **`Labels`** is the protocol: `label(ingredient) -> dict | None`. It returns
  the label's sections, `{}` when openFDA has no label for the name, or None
  when the service couldn't answer (nothing is cached; the next run asks again).
- **`OpenFDAClient`** is the real one. It sends only the ingredient name, as a
  `generic_name` search, never a profile, date or dose. Tests replace its
  transport with recorded JSON; this run never calls it for real.
- **The cache** is `refcache/openfda/<sha256 of the folded name, 32 hex>.json`.
  It keeps only the sections listed in `SECTIONS`, plus the label's
  `effective_time`, so a cached file holds public label text and nothing else.

`excerpt` makes what an agent reads about one ingredient:

- the **boxed warning in full**;
- **`drug_interactions`**, filtered to the paragraphs that name another active
  or recent ingredient of the same profile, or a CYP enzyme that is one of the
  profile's PGx genes;
- **adverse reactions and warnings**, filtered by a term list for the issue's
  body system. Those lists are medical, so they wait for the owner
  (`BODY_SYSTEM_TERMS` is empty): until then the sections are left out, and
  the excerpt says so;
- each kept paragraph is capped at `PARAGRAPH_CAP` characters, and each
  section at `MAX_PARAGRAPHS` paragraphs.

`diagnoser label <item>` (cli.py) prints the excerpt for each of an item's
ingredients, or the whole cached label with `--full`. It reads the cache only;
`diagnoser import --refs` is the one fetcher.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

from diagnoser.paths import atomic_write_text
from diagnoser.rxnorm import fold, no_match_expired
from diagnoser.scrub import not_sent, sendable

BASE_URL = "https://api.fda.gov"
CACHE = "openfda"
VERSION = 1
SECTIONS = ("boxed_warning", "drug_interactions", "adverse_reactions", "warnings", "warnings_and_cautions")
FILTERED_BY_BODY_SYSTEM = ("adverse_reactions", "warnings", "warnings_and_cautions")
PARAGRAPH_CAP = 600
MAX_PARAGRAPHS = 8
RECENT_DAYS = 90  # "recent": stopped within this many days
MAX_PER_RUN = 100
PAUSE = 0.3  # openFDA allows 240 requests a minute without a key

# Body system -> the terms that keep an adverse-reaction or warning paragraph.
# Medical: the owner fills it (docs/follow-ups.md). Empty means those sections are left out.
BODY_SYSTEM_TERMS: dict[str, tuple[str, ...]] = {}

# "CYP2C19", "CYP 3A4", "CYP3A" (a family), and lists such as "CYP2C9/2C19".
_CYP = re.compile(r"\bCYP\s?(\d[A-Z]\d{0,2}(?:\s?/\s?(?:CYP)?\d[A-Z]\d{0,2})*)(?![A-Za-z0-9])", re.I)
# A numbered subsection heading, as "7.2 Warfarin"; `_heading_starts` decides where one can start.
_SUBSECTION = re.compile(r"(?<!\S)\d{1,2}\.\d{1,2}\s+[A-Z]")


class Labels(Protocol):
    def label(self, ingredient: str) -> dict | None: ...


def cache_path(root: Path, name: str) -> Path:
    return root / "refcache" / CACHE / f"{hashlib.sha256(fold(name).encode('utf-8')).hexdigest()[:32]}.json"


def cached(root: Path, name: str, today: str | None = None) -> dict | None:
    """The cached label sections for a name ({} for "no label"), or None when it isn't cached or a "no label" has expired."""
    try:
        data = json.loads(cache_path(root, name).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("query") != fold(name) or not isinstance(data.get("label"), dict):
        return None
    if not data["label"] and no_match_expired(data, today):
        return None
    return data["label"]


def store(root: Path, name: str, label: dict, today: str | None = None) -> Path:
    path = cache_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": VERSION, "query": fold(name), "label": label, "fetched": today or date.today().isoformat()}
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return path


def _keep(result: dict) -> dict:
    """Only the sections we use, each as a list of strings, and the label's date."""
    out: dict = {}
    for s in SECTIONS:
        v = result.get(s)
        if isinstance(v, list) and all(isinstance(x, str) for x in v) and v:
            out[s] = v
    if isinstance(result.get("effective_time"), str):
        out["effective_time"] = result["effective_time"]
    return out


class OpenFDAClient:
    """The real openFDA client. Pass `transport` (an httpx transport) to replay recorded responses."""

    def __init__(self, transport=None, timeout: float = 15.0):
        import httpx

        self._http = httpx.Client(base_url=BASE_URL, transport=transport, timeout=timeout, headers={"User-Agent": "diagnoser"})

    def label(self, ingredient: str) -> dict | None:
        import httpx

        name = fold(ingredient).replace('"', "")
        try:
            r = self._http.get("/drug/label.json", params={"search": f'openfda.generic_name:"{name}"', "limit": "1"})
            if r.status_code == 404:  # openFDA's "no matches"
                return {}
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list):
            return None
        return _keep(results[0]) if results and isinstance(results[0], dict) else {}

    def close(self) -> None:
        self._http.close()


def refresh(root: Path, client: Labels, names: list[str], limit: int = MAX_PER_RUN, pause: float = PAUSE) -> dict[str, int]:
    """Fetch labels the cache lacks; returns counts (fetched, missing, failed, left, not_sent)."""
    n = {"fetched": 0, "missing": 0, "failed": 0, "left": 0, "not_sent": 0}
    wanted = list(dict.fromkeys(name for name in names if cached(root, name) is None))
    todo = sendable(root, wanted)
    n["not_sent"] = len(wanted) - len(todo)
    for i, name in enumerate(todo):
        if i >= limit:
            n["left"] = len(todo) - limit
            break
        if i and pause:
            time.sleep(pause)
        got = client.label(name)
        if got is None:
            n["failed"] += 1
            continue
        store(root, name, got)
        n["fetched" if got else "missing"] += 1
    return n


def summary(n: dict[str, int]) -> str:
    line = f"Labels: {n['fetched']} fetched, {n['missing']} with no openFDA label, {n['failed']} failed (asked again next run)."
    if n["left"]:
        line += f" {n['left']} left for the next run."
    if n["not_sent"]:
        line += " " + not_sent(n["not_sent"])
    return line


# ---- the excerpt ----------------------------------------------------------------------


def paragraphs(texts: list[str]) -> list[str]:
    """A section's text split into paragraphs: by line, then by numbered subsection (7.1, 7.2, ...)."""
    out = []
    for text in texts:
        for line in re.split(r"\n\s*\n|\n", text):
            cuts = [0, *_heading_starts(line), len(line)]
            for a, b in zip(cuts, cuts[1:], strict=False):
                part = " ".join(line[a:b].split())
                if part:
                    out.append(part)
    return out


def _heading_starts(line: str) -> list[int]:
    """Where numbered subsections start: at a sentence end or after an all-caps heading, not mid-sentence ("rose 1.5 Fold")."""
    starts = []
    for m in _SUBSECTION.finditer(line):
        before = line[: m.start()].rstrip()
        last = before.split()[-1] if before.split() else ""
        if m.start() and (not before or before[-1] in ".:;)" or (len(last) > 1 and last.isupper())):
            starts.append(m.start())
    return starts


def _cap(p: str) -> str:
    return p if len(p) <= PARAGRAPH_CAP else p[: PARAGRAPH_CAP - 1].rstrip() + "…"


def _names(text: str, terms: list[str]) -> bool:
    low = text.casefold()
    return any(re.search(rf"(?<!\w){re.escape(t.casefold())}(?!\w)", low) for t in terms if t.strip())


def _cyps(text: str) -> set[str]:
    out = set()
    for m in _CYP.findall(text):
        for part in re.split(r"\s?/\s?", m.upper()):
            out.add("CYP" + part.removeprefix("CYP"))
    return out


def _cyp_hit(text: str, genes: set[str]) -> bool:
    """A named enzyme is one of the genes, or a family that holds one ("CYP3A" holds CYP3A5)."""
    return any(g == c or (c[-1].isalpha() and g.startswith(c)) for c in _cyps(text) for g in genes)


def excerpt(label: dict, others: list[str], cyp_genes: list[str], body_system: str | None = None) -> dict:
    """The filtered sections for one ingredient's label (see the module docstring)."""
    out: dict = {"boxed_warning": [" ".join(t.split()) for t in label.get("boxed_warning", [])]}
    genes = {g.upper() for g in cyp_genes if g.upper().startswith("CYP")}
    kept = []
    for p in paragraphs(label.get("drug_interactions", [])):
        if _names(p, others) or _cyp_hit(p, genes):
            kept.append(_cap(p))
    out["drug_interactions"] = kept[:MAX_PARAGRAPHS]
    out["drug_interactions_more"] = max(0, len(kept) - MAX_PARAGRAPHS)
    terms = list(BODY_SYSTEM_TERMS.get(body_system or "", ()))
    for section in FILTERED_BY_BODY_SYSTEM:
        hits = [_cap(p) for p in paragraphs(label.get(section, [])) if terms and _names(p, terms)]
        out[section] = hits[:MAX_PARAGRAPHS]
    out["note"] = (
        "Label sections were filtered: drug_interactions to paragraphs naming another active or recent ingredient "
        "or a CYP enzyme among the profile's PGx genes"
        + ("; adverse reactions and warnings by the body system's term list." if terms else
           "; adverse reactions and warnings are left out until the owner sets the body-system term lists.")
    )
    return out


# ---- what the CLI reads from the cache ------------------------------------------------


def item_context(conn, item_id: str, today: str | None = None) -> dict | None:
    """The item, its profile, the other active or recent ingredients, and the profile's CYP genes; None if unknown."""
    row = conn.execute(
        "SELECT i.kind, p.token, i.name_entered, i.rxcui_ingredients FROM regimen_items i JOIN profiles p USING (profile_id) WHERE i.item_id = ?",
        (item_id,),
    ).fetchone()
    if row is None:
        return None
    kind, profile, name, raw = row
    ingredients = [i["name"] for i in json.loads(raw)] or [name]
    since = (date.fromisoformat(today) if today else date.today()) - timedelta(days=RECENT_DAYS)
    others: set[str] = set()
    for other_raw, stop_date, stop_precision in conn.execute(
        "SELECT i.rxcui_ingredients, per.stop_date, per.stop_precision FROM regimen_periods per JOIN regimen_items i USING (item_id) "
        "JOIN profiles p USING (profile_id) WHERE p.token = ? AND i.item_id != ?",
        (profile, item_id),
    ):
        # Active (an open period has no stop precision), or recent: stopped on or after `since`. Both err towards
        # keeping: a month or year stop date compares by its text prefix, and a stop on an unknown day (no date) may
        # be any day up to now (`regimen.bounds`), so it counts as recent.
        active = stop_precision is None
        recent = stop_date is None or stop_date >= since.isoformat()[: len(stop_date)]
        if active or recent:
            others.update(i["name"] for i in json.loads(other_raw))
    genes = [g for (g,) in conn.execute(
        "SELECT DISTINCT g.gene FROM pgx_phenotypes g JOIN profiles p USING (profile_id) WHERE p.token = ? ORDER BY g.gene", (profile,)
    )]
    return {"profile": profile, "name": name, "kind": kind, "ingredients": ingredients, "others": sorted(others - set(ingredients)), "genes": genes}


def pending_names(root: Path) -> list[str]:
    """Each regimen item's ingredients that the label cache lacks, for `import --refs` (read from the events)."""
    from diagnoser import events, regimen

    names: dict[str, str] = {}
    for _profile, ev in events.read(root, (regimen.ADDED, regimen.RENAMED)):
        for ing in ev.get("ingredients") or []:
            if isinstance(ing, str) and ing.strip():
                names.setdefault(fold(ing), " ".join(ing.split()))
    return [n for _, n in sorted(names.items()) if cached(root, n) is None]


def render(ctx: dict, sections: list[tuple[str, dict | None]], full: bool) -> str:
    """Plain text for the CLI: one block per ingredient."""
    lines = [f"Item {ctx['name']} (profile {ctx['profile']}): {len(sections)} ingredient(s)."]
    for name, label in sections:
        lines.append("")
        lines.append(f"== {name} ==")
        if label is None:
            lines.append("Not in the label cache yet: run `uv run diagnoser import --refs`.")
            continue
        if not label:
            lines.append("openFDA has no label for this name.")
            continue
        if full:
            for s in SECTIONS:
                if label.get(s):
                    lines.append(f"-- {s} --")
                    lines += [" ".join(t.split()) for t in label[s]]
            continue
        ex = excerpt(label, ctx["others"], ctx["genes"])
        lines.append("-- boxed_warning --")
        lines += ex["boxed_warning"] or ["(none)"]
        lines.append("-- drug_interactions (filtered) --")
        lines += ex["drug_interactions"] or ["(no paragraph names another active or recent ingredient or a PGx CYP enzyme)"]
        if ex["drug_interactions_more"]:
            lines.append(f"(+{ex['drug_interactions_more']} more; see --full)")
        lines.append(ex["note"])
    return "\n".join(lines)
