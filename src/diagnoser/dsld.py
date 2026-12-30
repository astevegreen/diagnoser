"""Supplement ingredients from NIH's Dietary Supplement Label Database (PLAN §5.2 reference data).

- **`Supplements`** is the protocol: `ingredient(name) -> dict | None`. It
  returns the ingredient's group, `{}` when DSLD has none by that name, or None
  when the service couldn't answer (nothing is cached; the next run asks again).
- **`DSLDClient`** is the real one. It sends only the ingredient name as logged
  (the item's own name when no ingredients were given), as the `term` of one
  ingredient-group lookup (`method=factsheet`, which matches the groups'
  synonyms), never a profile, date or logged dose. Tests replace its transport
  with made-up JSON in the documented shape; it has not been called for real.
- **The cache** is `refcache/dsld/<sha256 of the folded name, 32 hex>.json`. It
  keeps the group's id, name and categories, and the NIH fact sheets it links.

DSLD's search is loose, so a group counts only when its name or one of its
synonyms is the name that was asked. A synonym that two groups share counts for
neither. A reply in a shape we don't know, or one cut short, is a failure, so it
is never cached as "no group".

Only the ingredients of items logged as a vitamin or a supplement are asked.
`diagnoser import --refs` is the one fetcher, and `diagnoser label <item>`
prints what the cache holds. DSLD records what product labels list. It has no
interaction data, and the output says so.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import date
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from diagnoser.paths import atomic_write_text
from diagnoser.rxnorm import fold, no_match_expired
from diagnoser.scrub import NOT_SENT, sendable

BASE_URL = "https://api.ods.od.nih.gov/dsld/v9"
CACHE = "dsld"
VERSION = 1
KINDS = ("vitamin", "supplement")
HITS = 1000  # the API's own default page
MAX_PER_RUN = 100
PAUSE = 0.5  # the API's documentation gives no limit, so go slowly

THIN = "Interaction data for supplements is thin: DSLD has none, so an empty result here is not evidence that there are no interactions."


class Supplements(Protocol):
    def ingredient(self, name: str) -> dict | None: ...


def cache_path(root: Path, name: str) -> Path:
    return root / "refcache" / CACHE / f"{hashlib.sha256(fold(name).encode('utf-8')).hexdigest()[:32]}.json"


def cached(root: Path, name: str, today: str | None = None) -> dict | None:
    """The cached group for a name ({} for "no group"), or None when it isn't cached (or unreadable, or a "no group" has expired)."""
    try:
        data = json.loads(cache_path(root, name).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("query") != fold(name) or not isinstance(data.get("group"), dict):
        return None
    group = _keep(data["group"])
    if not group and no_match_expired(data, today):
        return None
    return group


def store(root: Path, name: str, group: dict, today: str | None = None) -> Path:
    path = cache_path(root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {"version": VERSION, "query": fold(name), "group": group, "fetched": today or date.today().isoformat()}
    atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    return path


def _strings(value) -> list[str]:
    return [" ".join(v.split()) for v in value if isinstance(v, str) and v.strip()] if isinstance(value, list) else []


def _nih(link) -> bool:
    try:
        url = urlsplit(link) if isinstance(link, str) else None
        return url is not None and url.scheme == "https" and (url.hostname or "").endswith(".nih.gov")
    except ValueError:
        return False


def _keep(doc: dict) -> dict:
    """Only the fields we use, in a fixed shape; {} when the group has no name."""
    name = doc.get("groupName")
    if not isinstance(name, str) or not name.strip():
        return {}
    sheets = doc.get("factsheets") if isinstance(doc.get("factsheets"), list) else []
    return {
        "groupId": str(doc.get("groupId", "")),
        "groupName": " ".join(name.split()),
        "category": _strings(doc.get("category")),
        "factsheets": [
            {"name": " ".join(str(s.get("name") or "").split()), "link": s["link"]} for s in sheets if isinstance(s, dict) and _nih(s.get("link"))
        ],
    }


class DSLDClient:
    """The real DSLD client. Pass `transport` (an httpx transport) to replay responses."""

    def __init__(self, transport=None, timeout: float = 15.0):
        import httpx

        self._http = httpx.Client(base_url=BASE_URL, transport=transport, timeout=timeout, headers={"User-Agent": "diagnoser"})

    def ingredient(self, name: str) -> dict | None:
        import httpx

        term = fold(name)
        try:
            r = self._http.get("/ingredient-groups", params={"method": "factsheet", "term": term, "size": str(HITS)})
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        hits = data.get("hits") if isinstance(data, dict) else None
        if not isinstance(hits, list):
            return None
        docs = [h["_source"] for h in hits if isinstance(h, dict) and isinstance(h.get("_source"), dict)]
        docs = [d for d in docs if _keep(d) and isinstance(d.get("synonyms"), list)]
        if hits and not docs:
            return None  # not the documented shape
        for doc in docs:
            if fold(doc["groupName"]) == term:
                return _keep(doc)
        found = [doc for doc in docs if term in {fold(n) for n in _strings(doc["synonyms"])}]
        if len(found) == 1:
            return _keep(found[0])
        total = data.get("total")
        total = total.get("value") if isinstance(total, dict) else total
        if isinstance(total, int) and total > len(hits):
            return None  # the match may be past this page
        return {}

    def close(self) -> None:
        self._http.close()


def pending_names(root: Path) -> list[str]:
    """Each vitamin's and supplement's ingredients that the cache lacks (read from the events)."""
    from diagnoser import events, regimen

    names: dict[str, str] = {}
    wanted: set[tuple[object, str]] = set()  # an item's kind is in its first event only
    for who, ev in events.read(root, (regimen.ADDED, regimen.RENAMED)):
        if ev.get("kind") == regimen.ADDED and ev.get("item_kind") in KINDS:
            wanted.add((who, str(ev.get("item_id"))))
        if (who, str(ev.get("item_id"))) not in wanted:
            continue
        for ing in ev.get("ingredients") or []:
            if isinstance(ing, str) and ing.strip():
                names.setdefault(fold(ing), " ".join(ing.split()))
    return [n for _, n in sorted(names.items()) if cached(root, n) is None]


def refresh(root: Path, client: Supplements, names: list[str], limit: int = MAX_PER_RUN, pause: float = PAUSE) -> dict[str, int]:
    """Look up names the cache lacks; returns counts (fetched, missing, failed, left, not_sent)."""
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
        got = client.ingredient(name)
        if got is None:
            n["failed"] += 1
            continue
        store(root, name, got)
        n["fetched" if got else "missing"] += 1
    return n


def summary(n: dict[str, int]) -> str:
    line = f"Supplements: {n['fetched']} found in DSLD, {n['missing']} not found, {n['failed']} failed (asked again next run)."
    if n["left"]:
        line += f" {n['left']} left for the next run."
    if n["not_sent"]:
        line += NOT_SENT.format(n["not_sent"])
    return line


def render(root: Path, names: list[str]) -> str:
    """Plain text for `diagnoser label`: what the cache holds on each ingredient of a vitamin or supplement."""
    lines = ["", "== NIH supplement database (DSLD) =="]
    for name in names:
        got = cached(root, name)
        if got is None:
            lines.append(f"{name}: not in the cache yet: run `uv run diagnoser import --refs`.")
        elif not got:
            lines.append(f"{name}: DSLD has no single ingredient group by this name.")
        else:
            lines.append(f"{name}: {got['groupName']}" + (f" ({', '.join(got['category'])})" if got["category"] else ""))
            lines += [f"  NIH fact sheet: {s['name'] or 'untitled'} {s['link']}" for s in got["factsheets"]]
    return "\n".join([*lines, THIN])
