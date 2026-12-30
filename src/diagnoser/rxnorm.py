"""RxNorm normalization through NLM's RxNav (PLAN §5.2 reference data, §6 M2a).

A drug or supplement name, as typed or as a card writes it, resolves to its
RxNorm ingredients: `[{"rxcui": "...", "name": "..."}]`, one per active
ingredient (a combination product has several).

- **`RxNorm`** is the protocol: `ingredients(name) -> list | None` (None when the
  service couldn't answer, so nothing is cached and the next run asks again).
- **`RxNavClient`** is the real one. It sends only the drug name (and then the
  RxCUIs RxNav itself returned), never a profile, date, dose or anything else.
  Tests replace its transport with recorded JSON; this run never calls it for
  real.
- **The cache** is `refcache/rxnav/<sha256 of the folded name, 32 hex>.json`:
  the folded name, the ingredients (an empty list for "no match", so a miss
  isn't asked again) and the day it was fetched. `refcache/` is re-fetchable,
  so it isn't backed up.

`rebuild` never touches the network: `apply` fills `pgx_drug_links.rxcui` from
the cache alone, when a drug resolves to exactly one ingredient. `refresh`, run
by `diagnoser import --refs`, is the only fetcher; it asks for names the cache
lacks (Genome card drugs and regimen ingredients), a capped number per run.
`apply` also fills each regimen item ingredient's `rxcui` in `rxcui_ingredients`.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import time
import unicodedata
from datetime import date
from pathlib import Path
from typing import Protocol

from diagnoser import events, genome, regimen
from diagnoser.paths import atomic_write_text
from diagnoser.scrub import NOT_SENT, sendable

BASE_URL = "https://rxnav.nlm.nih.gov/REST"
CACHE = "rxnav"
VERSION = 1
MAX_PER_RUN = 200
PAUSE = 0.1  # NLM asks for at most 20 requests a second


class RxNorm(Protocol):
    def ingredients(self, name: str) -> list[dict] | None: ...


def fold(name: str) -> str:
    """The cache key's text: NFC, trimmed, single spaces, casefolded."""
    return " ".join(unicodedata.normalize("NFC", name).split()).casefold()


def cache_path(root: Path, name: str) -> Path:
    return root / "refcache" / CACHE / f"{hashlib.sha256(fold(name).encode('utf-8')).hexdigest()[:32]}.json"


NO_MATCH_DAYS = 30  # a cached "no match" is asked again after this many days; a match is kept


def no_match_expired(data: dict, today: str | None = None) -> bool:
    """True when a cached no-match is older than NO_MATCH_DAYS. A file with no readable `fetched` date counts as expired:
    one extra lookup is cheaper than a miss that never clears (old files written before the date existed are retried once)."""
    try:
        fetched = date.fromisoformat(str(data.get("fetched")))
        now = date.fromisoformat(today) if today else date.today()
    except ValueError:
        return True
    return (now - fetched).days >= NO_MATCH_DAYS


def cached(root: Path, name: str, today: str | None = None) -> list[dict] | None:
    """The cached ingredients for a name, or None when it isn't cached (or the file is unreadable, or a no-match has expired)."""
    path = cache_path(root, name)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("query") != fold(name) or not isinstance(data.get("ingredients"), list):
        return None  # a hash collision or a hand-edited file: ask again
    if not data["ingredients"] and no_match_expired(data, today):
        return None
    return [i for i in data["ingredients"] if isinstance(i, dict) and isinstance(i.get("rxcui"), str)]


def store(root: Path, name: str, ingredients: list[dict], today: str | None = None) -> Path:
    path = cache_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": VERSION, "query": fold(name), "ingredients": ingredients, "fetched": today or date.today().isoformat()}
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return path


class RxNavClient:
    """The real RxNav client. Pass `transport` (an httpx transport) to replay recorded responses."""

    def __init__(self, transport=None, timeout: float = 10.0):
        import httpx

        self._http = httpx.Client(base_url=BASE_URL, transport=transport, timeout=timeout, headers={"User-Agent": "diagnoser"})

    def _get(self, path: str, params: dict | None = None) -> dict | None:
        import httpx

        try:
            r = self._http.get(path, params=params)
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def ingredients(self, name: str) -> list[dict] | None:
        found = self._get("/rxcui.json", {"name": fold(name), "search": "2"})
        if found is None:
            return None
        ids = (found.get("idGroup") or {}).get("rxnormId") or []
        if not ids:
            return []
        rxcui = str(ids[0])
        props = self._get(f"/rxcui/{rxcui}/properties.json")
        if props is None:
            return None
        p = props.get("properties") or {}
        if p.get("tty") == "IN":
            return [{"rxcui": rxcui, "name": str(p.get("name", ""))}]
        related = self._get(f"/rxcui/{rxcui}/related.json", {"tty": "IN"})
        if related is None:
            return None
        out = []
        for group in (related.get("relatedGroup") or {}).get("conceptGroup") or []:
            if group.get("tty") != "IN":
                continue
            for c in group.get("conceptProperties") or []:
                if isinstance(c, dict) and c.get("rxcui"):
                    out.append({"rxcui": str(c["rxcui"]), "name": str(c.get("name", ""))})
        return sorted(out, key=lambda i: (i["name"].casefold(), i["rxcui"]))

    def close(self) -> None:
        self._http.close()


def pending_names(root: Path, profile: str | None = None) -> list[str]:
    """Names the cache lacks: the drugs on each profile's newest Genome card, and each regimen item's ingredients;
    with `profile`, that profile's only (the cache is shared, so a name either profile looked up counts for both)."""
    names: dict[str, str] = {}
    for who, card in genome.latest_cards(root).items():
        if profile is not None and who != profile:
            continue
        for row in genome.read_card(card.read_text(encoding="utf-8")):
            for drug in genome.split_drugs(row["drugs"]):
                names.setdefault(fold(drug), drug)
    for _profile, ev in events.read(root, (regimen.ADDED, regimen.RENAMED), profile):
        for ing in ev.get("ingredients") or []:
            if isinstance(ing, str) and ing.strip():
                names.setdefault(fold(ing), " ".join(ing.split()))
    return [n for key, n in sorted(names.items()) if cached(root, n) is None]


def refresh(root: Path, client: RxNorm, names: list[str], limit: int = MAX_PER_RUN, pause: float = PAUSE) -> dict[str, int]:
    """Look up names the cache lacks; returns counts (fetched, unmatched, failed, left, not_sent)."""
    n = {"fetched": 0, "unmatched": 0, "failed": 0, "left": 0, "not_sent": 0}
    wanted = [name for name in names if cached(root, name) is None]
    todo = sendable(root, wanted)
    n["not_sent"] = len(wanted) - len(todo)
    for i, name in enumerate(todo):
        if i >= limit:
            n["left"] = len(todo) - limit
            break
        if i and pause:
            time.sleep(pause)
        got = client.ingredients(name)
        if got is None:
            n["failed"] += 1
            continue
        store(root, name, got)
        n["fetched" if got else "unmatched"] += 1
    return n


def _one(root: Path, name) -> str | None:
    """The RxCUI when the cached lookup for this name is exactly one ingredient."""
    got = cached(root, name) if isinstance(name, str) and name.strip() else None
    return got[0]["rxcui"] if got and len(got) == 1 else None


def apply(conn: sqlite3.Connection, root: Path) -> dict[str, int]:
    """Fill pgx_drug_links.rxcui and each regimen item ingredient's rxcui from the cache (no network)."""
    n = {"pgx_rxcui_filled": 0, "regimen_rxcui_filled": 0}
    rows = conn.execute("SELECT rowid, drug_raw FROM pgx_drug_links WHERE rxcui IS NULL ORDER BY rowid").fetchall()
    for rowid, drug in rows:
        rxcui = _one(root, drug)
        if rxcui:
            conn.execute("UPDATE pgx_drug_links SET rxcui = ? WHERE rowid = ?", (rxcui, rowid))
            n["pgx_rxcui_filled"] += 1
    for item_id, raw in conn.execute("SELECT item_id, rxcui_ingredients FROM regimen_items ORDER BY item_id").fetchall():
        ingredients = json.loads(raw)
        changed = False
        for ing in ingredients:
            # a corrected name not looked up yet, or not found, keeps what its earlier name was looked up as
            rxcui = None if ing.get("rxcui") else next((x for n in (ing.get("name"), *ing.get("aka", ())) if (x := _one(root, n))), None)
            if rxcui:
                ing["rxcui"] = rxcui
                changed = True
                n["regimen_rxcui_filled"] += 1
        if changed:
            text = json.dumps(ingredients, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            conn.execute("UPDATE regimen_items SET rxcui_ingredients = ? WHERE item_id = ?", (text, item_id))
    return n


def summary(n: dict[str, int]) -> str:
    line = f"RxNorm: {n['fetched']} name(s) resolved, {n['unmatched']} with no match, {n['failed']} failed (asked again next run)."
    if n["left"]:
        line += f" {n['left']} left for the next run."
    if n["not_sent"]:
        line += NOT_SENT.format(n["not_sent"])
    return line
