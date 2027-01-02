"""PubMed searches for `/differential`, and the papers the owner gave (PLAN §6 M3, §3; the owner's rules of 8 Dec 2026).

**What a search may hold.** `uv run diagnoser literature` builds the query in code from
named parts, never from text the model passes through whole:

- `label`: the hypothesis's label. The model writes it, so it is free text and
  the scrub below is its only guard (with a length cap, and no four-digit
  number or date shape, so no year or day goes out);
- `icd10`: a code; the query takes the name the context's `conditions` give
  that code, never the model's. The records wrote that name, so it must pass
  the label's checks and be a bare name: at most `WORDS_MAX` words of letters,
  digits, hyphens and apostrophes, with no comma, bracket or other mark that
  could carry a clinician, a clinic or a town on after it. One that isn't is
  refused ("search by the label"), never sent;
- `ingredients`: ingredients of the context's `medications`, given by any name
  the context prints, and sent by their RxNorm name from the RxNav cache, never
  as the owner typed them. An ingredient RxNorm hasn't resolved (no `rxcui`, or
  no cached name for it) is left out of the query, and `ingredients_left_out`
  counts it;
- `tests`: tests of the context's `labs` that carry a LOINC code, given by
  code or by any name the records print, and sent by the code's standard name
  (`search_name`, from `range_drafts.NAMES`), never as the records print it. A
  test whose code has no standard name is left out of the query, and
  `tests_left_out` counts it.

Notes, check-ins, dates and places have no part to go in. The whole query then
goes through `for_agents`: a query with anything masked is refused and never
sent, with or without the mask.

**What leaves the machine.** One E-utilities `esearch` with the query, then one
`esummary` with the PMIDs it returned (for their titles). The requests carry
the tool name `TOOL` and nothing else of ours: no email, key or account.
Replies are cached in `refcache/pubmed/` (re-fetchable, not backed up) for
`CACHE_DAYS`, so the same query isn't sent again within that time.

**What is recorded.** Every search, sent or answered from the cache, is a
`literature_search` event under `events/<profile>/`: `search_id`, `issue_id`,
`context_hash` (the bundle it was built from), `query` (exactly what was or
would have been sent), its `terms`, `pmids`, `count`, `sent` and `failed`. A
query that went out and got no answer is recorded too: it still left the
machine. `record-differential` copies the run's searches (same issue, same
`context_hash`) into the run file, and the Possibilities page shows them.

**The owner's papers.** The owner lists the PMIDs of papers they gave for an
issue on the Issues page: `owner_paper` (`issue_id`, `pmid`), and
`owner_paper_removed` to take one off. `record-differential` takes `literature`
evidence only with a PMID that one of the run's searches returned, or one on
this list.
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import unicodedata
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

from diagnoser import events, range_drafts
from diagnoser.errors import UserError
from diagnoser.paths import atomic_write_text
from diagnoser.signals import fold

BASE_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
TOOL = "diagnoser"  # NCBI asks for a tool name; no email or key is sent with it
CACHE = "pubmed"
VERSION = 1
CACHE_DAYS = 30
RETMAX = 20
LABEL_MAX = 100
WORDS_MAX = 6  # in a condition's name from the records
MAX_EACH = 3  # ingredients, and tests, in one query
TITLE_MAX = 300

SEARCHED, GIVEN, REMOVED = "literature_search", "owner_paper", "owner_paper_removed"
EVENT_KINDS = (SEARCHED, GIVEN, REMOVED)
PMID = re.compile(r"[1-9]\d{0,8}", re.ASCII)
_SEARCH_ID = re.compile(r"ls-[0-9a-f]{16}")
_HASH = re.compile(r"[0-9a-f]{64}")
_ISSUE_ID = re.compile(r"is-[0-9a-f]{8,32}")
_DATE_SHAPE = re.compile(r"\d{4}|\d{1,2}\s*[-/.]\s*\d{1,2}(?:\s*[-/.]\s*\d{2,4})?", re.ASCII)


# ---- the query ----------------------------------------------------------------------------


def _plain(text: str) -> str:
    """A part as the query holds it: letters, digits, spaces and the hyphen, apostrophe and comma, lower case.

    Lower case so a word in it can't be one of PubMed's operators (AND, OR, NOT); no quotes, brackets, colons or
    asterisks, so it can't add a field tag, a group or a wildcard."""
    text = unicodedata.normalize("NFKC", text)
    kept = "".join(c if c.isalnum() or c in " -'," else " " for c in text)
    return " ".join(kept.split()).casefold()


def _free_text(label: str | None) -> str:
    if _DATE_SHAPE.search(unicodedata.normalize("NFKC", label or "")):
        raise UserError("the label holds a year or a date; a search never carries one")
    plain = _plain(label or "")
    if not re.search(r"[^\W\d_]", plain):
        raise UserError("give the hypothesis's label (`--label`), the condition the search is about")
    if len(plain) > LABEL_MAX:
        raise UserError(f"the label is longer than {LABEL_MAX} characters; a search needs the condition's name only")
    return plain


def _condition_name(name: str) -> str:
    """The records' name for an ICD-10 code, when it is a bare name a query may carry; refused otherwise.

    The label's checks (a letter, `LABEL_MAX`, no year or date shape), then at most `WORDS_MAX` words of letters,
    digits, hyphens and apostrophes: no comma, bracket or other mark that a clinician, a clinic or a town could follow.
    The refusal never repeats the name."""
    text = unicodedata.normalize("NFKC", name)
    if _DATE_SHAPE.search(text):
        why = "holds a year or a date"
    elif re.search(r"[^\w\s'-]|_", text):
        why = "has a comma, a bracket or another mark in it"
    elif len(text.split()) > WORDS_MAX:
        why = f"is longer than {WORDS_MAX} words"
    elif len(_plain(text)) > LABEL_MAX:
        why = f"is too long (over {LABEL_MAX} characters)"
    elif not re.search(r"[^\W\d_]", text):
        why = "has no letters"
    else:
        return name
    raise UserError(f"the records' name for that ICD-10 code {why}, so a search can't carry it; search by the label")


def search_name(loinc: str) -> str | None:
    """The standard name a query gives a LOINC code: `range_drafts.NAMES`'s without a closing "%" or a bracketed
    qualifier holding a number, so "eGFR (CKD-EPI 2021)" is "eGFR" and "Neutrophils, %" is "Neutrophils"; another
    qualifier stays, up to its first comma and without the brackets, so tests told apart only by it search apart
    ("LDL cholesterol direct"). None for a code it lacks."""
    name = range_drafts.NAMES.get(loinc)
    if name is None:
        return None
    def qualifier(m: re.Match) -> str:
        return "" if re.search(r"\d", m[1]) else f" {m[1].split(',')[0]}"

    return re.sub(r",\s*%$", "", re.sub(r"\s*\(([^)]*)\)", qualifier, name)).strip() or None


def _in_context(given: list[str], known: dict[str, str | None], what: str, where: str) -> tuple[list[str], list[str]]:
    """(the name the query uses for each given name or code, the folded ones that have none), refusing one the context
    lacks."""
    if len(given) > MAX_EACH:
        raise UserError(f"give at most {MAX_EACH} {what}s; a search with more finds little")
    out: list[str] = []
    nameless: list[str] = []
    for n, g in enumerate(given, 1):
        if fold(g) not in known:
            raise UserError(f"{what} {n} isn't one of the context's {where}; a search takes only those")
        name = known[fold(g)]
        if name is None:
            nameless.append(fold(g))
        elif name not in out:
            out.append(name)
    return out, nameless


def _rxnorm_name(root: Path | None, name: str, rxcui) -> str | None:
    """The RxNorm name the cache gives this ingredient's RxCUI, or None when it isn't resolved or cached."""
    from diagnoser import rxnorm

    if root is None or not isinstance(rxcui, str) or not rxcui:
        return None
    named = [i["name"] for i in rxnorm.cached(root, name) or [] if i["rxcui"] == rxcui and isinstance(i.get("name"), str)]
    return (" ".join(named[0].split()) or None) if named else None


def vocabulary(bundle: dict, root: Path | None = None) -> dict[str, dict[str, str | None]]:
    """What the context offers, folded to the name the query uses: ICD-10 codes (to the conditions' names), ingredients
    (by the context's name or the RxNorm name, to the RxNorm name in `root`'s cache; None for one with none), and LOINC
    tests (by code, printed name or standard name, to the standard name; None for a code with none). `test_codes` gives
    each of the tests' keys its code."""
    icd: dict[str, str | None] = {}
    for c in bundle.get("conditions", []):
        code, label = c.get("icd10"), c.get("label")
        if isinstance(code, str) and isinstance(label, str) and label.strip():
            icd.setdefault(fold(code.replace(".", "")), label)
    ingredients: dict[str, str | None] = {}
    for m in bundle.get("medications", []):
        for i in m.get("ingredients", []):
            if isinstance(i, dict) and isinstance(i.get("name"), str) and i["name"].strip():
                std = _rxnorm_name(root, i["name"], i.get("rxcui"))
                for k in (fold(i["name"]), *([fold(std)] if std else [])):
                    if ingredients.get(k) is None:
                        ingredients[k] = std
    tests: dict[str, str | None] = {}
    test_codes: dict[str, str | None] = {}
    for t in bundle.get("labs", []):
        rows = t.get("newest", [])
        codes = [r["loinc"] for r in rows if isinstance(r.get("loinc"), str) and r["loinc"].strip()]
        if not codes:
            continue
        name = search_name(codes[0])
        keys = [str(t["test"]), codes[0], *(r["analyte_raw"] for r in rows if isinstance(r.get("analyte_raw"), str) and r["analyte_raw"].strip())]
        if name is not None:
            keys += [range_drafts.NAMES[codes[0]], name]
        for k in keys:
            if tests.get(fold(k)) is None:
                tests[fold(k)], test_codes[fold(k)] = name, codes[0]
    return {"icd10": icd, "ingredients": ingredients, "tests": tests, "test_codes": test_codes}


def terms(bundle: dict, label: str | None, icd10: str | None = None, ingredients: list[str] | None = None,
          tests: list[str] | None = None, root: Path | None = None) -> dict:
    """The parts of one query, each checked against the rules above; `root` holds the RxNav cache the ingredients'
    names come from (with none, every ingredient is left out)."""
    known, label = vocabulary(bundle, root), _free_text(label)
    ingredient_names, unnamed = _in_context(ingredients or [], known["ingredients"], "ingredient", "medication ingredients")
    test_names, nameless = _in_context(tests or [], known["tests"], "test", "LOINC-coded lab tests")
    out = {"label": label, "icd10": None, "icd10_name": None, "ingredients": ingredient_names, "tests": test_names,
           "tests_left_out": len({known["test_codes"][k] for k in nameless}), "ingredients_left_out": len(set(unnamed))}
    if icd10:
        code = icd10.strip().upper()
        name = known["icd10"].get(fold(code.replace(".", "")))
        if name is None:
            raise UserError("no condition in the context carries that ICD-10 code, so the search has no name for it; search by the label")
        out |= {"icd10": code, "icd10_name": _condition_name(name)}
    return out


def query(parts: dict) -> str:
    """The query string: the condition (label, or the code's name), AND each ingredient, AND each test."""
    condition = [p for p in dict.fromkeys(_plain(x) for x in (parts["label"], parts.get("icd10_name")) if x) if p]
    groups = [" OR ".join(f"({p})" for p in condition)] + [f"({_plain(x)})" for x in (*parts["ingredients"], *parts["tests"]) if _plain(x)]
    return " AND ".join(f"({g})" if " OR " in g else g for g in groups)


def check_scrubbed(root: Path, text: str) -> None:
    """Refuse a query the agents' scrubber would mask anything in, or that has the shape of an identifier."""
    from diagnoser.agent_scrub import for_agents

    scrub = for_agents(root)
    if scrub(text) != unicodedata.normalize("NFC", text) or scrub.survivors(text, free_text=True):
        raise UserError("the search holds a name or an identifier, so it wasn't sent; leave it out")


# ---- E-utilities ----------------------------------------------------------------------------


class PubMed(Protocol):
    def search(self, term: str) -> dict | None: ...

    def summaries(self, pmids: list[str]) -> dict[str, dict] | None: ...


class EUtilsClient:
    """The real client. Pass `transport` (an httpx transport) to replay recorded responses; tests never call NCBI."""

    def __init__(self, transport=None, timeout: float = 15.0):
        import httpx

        self._http = httpx.Client(base_url=BASE_URL, transport=transport, timeout=timeout, headers={"User-Agent": TOOL})

    def _get(self, path: str, params: dict) -> dict | None:
        import httpx

        try:
            r = self._http.get(path, params=params | {"tool": TOOL})
            r.raise_for_status()
            data = r.json()
        except (httpx.HTTPError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def search(self, term: str) -> dict | None:
        """{"count", "pmids"} from `esearch`, or None when it didn't answer as documented."""
        data = self._get("/esearch.fcgi", {"db": "pubmed", "term": term, "retmax": str(RETMAX), "retmode": "json", "sort": "relevance"})
        found = (data or {}).get("esearchresult")
        if not isinstance(found, dict) or "ERROR" in found:
            return None
        ids = [str(i) for i in found.get("idlist") or [] if PMID.fullmatch(str(i))]
        try:
            count = int(found.get("count", len(ids)))
        except (TypeError, ValueError):
            count = len(ids)
        return {"count": count, "pmids": ids[:RETMAX]}

    def summaries(self, pmids: list[str]) -> dict[str, dict] | None:
        """{pmid: {"title", "journal", "year"}} from `esummary`, or None when it didn't answer."""
        if not pmids:
            return {}
        data = self._get("/esummary.fcgi", {"db": "pubmed", "id": ",".join(pmids), "retmode": "json"})
        result = (data or {}).get("result")
        if not isinstance(result, dict):
            return None
        out = {}
        for pmid in pmids:
            doc = result.get(pmid)
            if isinstance(doc, dict):
                year = re.match(r"\d{4}", str(doc.get("pubdate") or ""))
                out[pmid] = {"title": str(doc.get("title") or "")[:TITLE_MAX], "journal": str(doc.get("source") or "")[:TITLE_MAX],
                             "year": year.group(0) if year else None}
        return out

    def close(self) -> None:
        self._http.close()


def cache_path(root: Path, term: str) -> Path:
    return root / "refcache" / CACHE / f"{hashlib.sha256(term.encode('utf-8')).hexdigest()[:32]}.json"


def cached(root: Path, term: str, today: str) -> dict | None:
    """The cached reply for this exact query, when it is at most `CACHE_DAYS` old."""
    try:
        data = json.loads(cache_path(root, term).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or data.get("query") != term or not isinstance(data.get("pmids"), list) or not isinstance(data.get("papers"), dict):
        return None
    try:
        fresh = date.fromisoformat(str(data.get("fetched"))) >= date.fromisoformat(today) - timedelta(days=CACHE_DAYS)
    except ValueError:
        return None
    pmids = [p for p in data["pmids"] if isinstance(p, str) and PMID.fullmatch(p)]
    return {"count": data.get("count", len(pmids)), "pmids": pmids, "papers": data["papers"]} if fresh else None


def store(root: Path, term: str, reply: dict, today: str) -> None:
    path = cache_path(root, term)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"version": VERSION, "query": term, "count": reply["count"], "pmids": reply["pmids"], "papers": reply["papers"], "fetched": today}
    atomic_write_text(path, json.dumps(body, indent=2, sort_keys=True, ensure_ascii=False) + "\n")


# ---- a search ---------------------------------------------------------------------------------


def search(root: Path, profile: str, issue_id: str, bundle: dict, parts: dict, machine: str, client: PubMed | None = None,
           today: str | None = None) -> dict:
    """Send one checked query (or answer it from the cache), record it, and return the event with the papers' titles."""
    today = today or date.today().isoformat()
    term = query(parts)
    if _DATE_SHAPE.search(term):  # the records' own names too: a condition named with its year
        raise UserError("the search holds a year or a date, so it wasn't sent; search without that part")
    check_scrubbed(root, term)
    reply, sent, failed = cached(root, term, today), False, False
    if reply is None:
        own = client is None
        client = client or EUtilsClient()
        try:
            sent = True
            found = client.search(term)
            papers = client.summaries(found["pmids"]) if found is not None else None
        finally:
            if own:
                client.close()
        if found is None:
            failed, reply = True, {"count": 0, "pmids": [], "papers": {}}
        else:
            reply = found | {"papers": papers or {}}
            if papers is not None:
                store(root, term, reply, today)
    ev = events.new(SEARCHED, search_id=f"ls-{secrets.token_hex(8)}", issue_id=issue_id, context_hash=bundle["context_hash"], query=term,
                    terms=parts, pmids=reply["pmids"], count=reply["count"], sent=sent, failed=failed)
    events.append(root, profile, machine, ev)
    return ev | {"papers": [{"pmid": p} | (reply["papers"].get(p) or {}) for p in reply["pmids"]]}


# ---- the records ------------------------------------------------------------------------------


def _search_ok(ev: dict) -> bool:
    return (bool(_SEARCH_ID.fullmatch(str(ev.get("search_id")))) and bool(_ISSUE_ID.fullmatch(str(ev.get("issue_id"))))
            and bool(_HASH.fullmatch(str(ev.get("context_hash")))) and isinstance(ev.get("query"), str)
            and isinstance(ev.get("pmids"), list) and all(isinstance(p, str) and PMID.fullmatch(p) for p in ev["pmids"]))


def searches(root: Path, profile: str, issue_id: str | None = None, context_hash: str | None = None) -> list[dict]:
    """The profile's recorded searches, oldest first; with an issue and a hash, only those a run on that bundle may use."""
    out = []
    for _who, ev in events.read(root, (SEARCHED,), profile):
        if not _search_ok(ev):
            continue
        if issue_id is not None and ev["issue_id"] != issue_id or context_hash is not None and ev["context_hash"] != context_hash:
            continue
        out.append({k: ev.get(k) for k in ("search_id", "ts", "issue_id", "context_hash", "query", "pmids", "count", "sent", "failed")})
    return out


def owner_papers(root: Path, profile: str) -> dict[str, list[str]]:
    """{issue_id: the PMIDs the owner gave for it, in the order given}, after removals."""
    out: dict[str, list[str]] = {}
    for _who, ev in events.read(root, (GIVEN, REMOVED), profile):
        issue_id, pmid = str(ev.get("issue_id")), str(ev.get("pmid"))
        if not _ISSUE_ID.fullmatch(issue_id) or not PMID.fullmatch(pmid):
            continue
        mine = out.setdefault(issue_id, [])
        if ev["kind"] == GIVEN and pmid not in mine:
            mine.append(pmid)
        elif ev["kind"] == REMOVED and pmid in mine:
            mine.remove(pmid)
    return {k: v for k, v in out.items() if v}


def parse_pmids(text: str | None) -> list[str]:
    """PMIDs as the owner types or pastes them: separated by spaces, commas or semicolons, with or without "PMID:"."""
    raw = re.sub(r"(?i)pmid\s*:?", " ", str(text or ""))
    parts = [p for p in re.split(r"[\s,;]+", raw) if p]
    if not parts:
        raise UserError("give a PubMed ID (the number on the paper's PubMed page)")
    if not all(PMID.fullmatch(p) for p in parts):
        raise UserError("a PubMed ID is a number of up to nine digits, as 12345678")
    return list(dict.fromkeys(parts))


def add_papers(root: Path, profile: str, issue_id: str, text: str | None, machine: str) -> int:
    """Record the owner's papers for an issue; returns how many were new."""
    from diagnoser.medications import _stamps

    have = set(owner_papers(root, profile).get(issue_id, []))
    new = [p for p in parse_pmids(text) if p not in have]
    for ts, pmid in zip(_stamps(root, profile, len(new), EVENT_KINDS), new, strict=False):
        events.append(root, profile, machine, events.new(GIVEN, ts, issue_id=issue_id, pmid=pmid))
    return len(new)


def remove_paper(root: Path, profile: str, issue_id: str, pmid: str, machine: str) -> None:
    from diagnoser.medications import _stamps

    if pmid not in owner_papers(root, profile).get(issue_id, []):
        raise UserError("that paper isn't on this issue's list; reload the page")
    events.append(root, profile, machine, events.new(REMOVED, _stamps(root, profile, 1, EVENT_KINDS)[0], issue_id=issue_id, pmid=pmid))


# ---- the command ------------------------------------------------------------------------------


def context_for(cache_db: Path, root: Path, issue_id: str, context_hash: str, profile: str | None = None,
                today: str | None = None) -> tuple[str, dict]:
    """(profile, the bundle) that `context` gave with this hash, built again as of today or up to
    `differential_record.MAX_AGE_DAYS` before; the gates run as for `context`. Refuses when the records moved on."""
    from diagnoser import differential_record, evidence, trends

    if not _HASH.fullmatch(str(context_hash or "")):
        raise UserError("give the bundle's `context_hash` (`--context`), copied from `uv run diagnoser context`")
    conn = trends.open_cache(cache_db)
    if conn is None:
        raise UserError("there is no cache yet; run `uv run diagnoser rebuild` first")
    conn.row_factory = None
    day = date.fromisoformat(today or date.today().isoformat())
    try:
        pid, token = evidence.find_issue(conn, issue_id, profile)
        evidence.check_current(conn, root, pid, token)
        evidence.check_verdicts(conn, root, token)
        evidence.check_gates(root, token, issue_id, day.isoformat())
        for back in range(differential_record.MAX_AGE_DAYS + 1):
            bundle = evidence.build(conn, root, pid, token, issue_id, (day - timedelta(days=back)).isoformat())
            if bundle["context_hash"] == context_hash:
                return token, bundle
    finally:
        conn.close()
    raise UserError("that `context_hash` isn't the records' as they are now; run `context` again and search from that")
