"""`diagnoser rebuild`: recreate the cache, health.sqlite, from the files (PLAN §4.4).

Deterministic and offline: the same files give the same database, byte for
byte in its SQL dump, with no network calls. It loads the profiles, the
documents (inventory and verified) and the events first; each module's `apply`
then fills its own tables from them, in the order `build` gives.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from diagnoser import (allergy_log, biometrics, date_order, differentials, events, followups, garmin, genome, genome_reports, home_readings, issues, measurements, normalize, older_imports, reconcile,
                       regimen, regimen_propose, rowdrop, rowkey, rxnorm, set_ranges, skipped, trust, untraced, wearables)
from diagnoser.config import Context, MachineConfig
from diagnoser.errors import UserError
from diagnoser.inventory import Inventory, is_marker, profile_of, root_owners
from diagnoser.layout import check_layout, cleanup_our_tmp, iter_files, phone_copies
from diagnoser.paths import tmp_name
from diagnoser.records import RECORD_COLUMNS, check_document, load_records, load_withheld
from diagnoser.records import SCHEMA as RECORDS_SCHEMA

SCHEMA_VERSION = "m1.19-papers-compared"  # `evidence.SCHEMA_VERSION` must equal it: a context refuses an older cache

SCHEMA = """
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE profiles (
    profile_id INTEGER PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    birth_year INTEGER,
    sex TEXT
);
CREATE TABLE documents (
    doc_id TEXT PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    sha256 TEXT,
    root_token TEXT,
    source_kind TEXT,
    doc_type TEXT,
    doc_date TEXT,
    facility TEXT,
    clinician TEXT,
    pages INTEGER,
    page_kinds TEXT,
    lines INTEGER,
    mapping TEXT,
    authored_by TEXT CHECK (authored_by IN ('provider', 'self', 'ai')),
    quality TEXT CHECK (quality IN ('good', 'poor')),
    status TEXT NOT NULL CHECK (status IN ('inventoried', 'missing', 'staged', 'verified', 'skipped')),
    verified_at TEXT,
    revision INTEGER,
    machine TEXT,
    extractor_version TEXT,
    held_rows INTEGER NOT NULL DEFAULT 0,
    auto_read_rows INTEGER NOT NULL DEFAULT 0,
    date_order TEXT CHECK (date_order IN ('month_first', 'day_first'))
);
-- The held rows `documents.held_rows` leaves out: a pregnancy's, which no agent may learn of, not even as a count.
-- For the owner's pages only (`trends.held_rows`); never add it to `query.READABLE`, a context or the printed counts.
CREATE TABLE held_withheld (
    doc_id TEXT PRIMARY KEY REFERENCES documents(doc_id),
    held_rows INTEGER NOT NULL
);
CREATE TABLE events (
    id INTEGER PRIMARY KEY,
    profile_id INTEGER REFERENCES profiles(profile_id),
    machine TEXT NOT NULL,
    day TEXT NOT NULL,
    seq INTEGER NOT NULL,
    event_id TEXT,
    ts TEXT,
    kind TEXT,
    payload TEXT NOT NULL
);
"""


# documents columns after doc_id and profile_id, in table order.
DOC_COLUMNS = (
    "sha256", "root_token", "source_kind", "doc_type", "doc_date", "facility", "clinician", "pages", "page_kinds",
    "lines", "mapping", "authored_by", "quality", "status", "verified_at", "revision", "machine", "extractor_version",
    "held_rows", "auto_read_rows", "date_order",
)
# The fields a verified JSON sets on its document; the inventory's hash, root and page kinds stay.
DOC_FIELDS = (
    "source_kind", "doc_type", "doc_date", "facility", "clinician", "pages", "lines", "mapping", "authored_by", "quality", "verified_at", "revision", "machine", "extractor_version", "date_order")


def _canon_json(obj) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


NOBODYS = "nobodys"  # a paper taken out of the records of whoever had it (not_mine.py): its row names nobody


UNFINISHED = "unfinished"  # the copy that a move to another person began with, while the paper is still with the first


def _read_staging(item: tuple[str, Path]) -> tuple[str, str | None]:
    rel, path = item
    raw = path.read_bytes()
    if b'"record"' not in raw:
        return rel, None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return rel, None
    if not isinstance(data, dict) or "record" not in data:
        return rel, None
    if data.get("status") == "skipped":
        return rel, NOBODYS if data.get("not_mine") or is_marker(data) else "skipped"
    if data.get("moved_from"):
        from diagnoser import not_mine

        profile, name = rel.split("/")
        if not_mine.unfinished(path.parents[2], profile, name[:-5], data):
            return rel, UNFINISHED
    return rel, "staged"


def _read_verified(item: tuple[str, Path]) -> tuple[str, dict]:
    rel, path = item
    doc_id = rel.split("/")[1][:-5]
    try:
        v = json.loads(path.read_bytes())
    except (ValueError, UnicodeDecodeError):
        raise UserError(f"verified document {doc_id} isn't valid JSON") from None
    return rel, v


def _bad_shape(ev: dict) -> bool:
    eid, ets, kind = ev.get("id"), ev.get("ts"), ev.get("kind")
    if eid is not None and not isinstance(eid, str):
        return True
    if ets is not None and (isinstance(ets, bool) or not isinstance(ets, (str, int, float))):
        return True
    if kind is not None and not isinstance(kind, str):
        return True
    return False


def _read_events_file(item: tuple[str, Path]) -> tuple[str, list[tuple[int, dict]], list[tuple[int, bool]]]:
    """(rel, [(line number, event)], [(line number, glued event kept)] for the lines an interrupted write left).
    The errors name the file by its
    data-root-relative path (profile token, month, machine and day), never the line's content."""
    rel, path = item
    where = f"the events file events/{rel}"
    out: list[tuple[int, dict]] = []
    cut: list[tuple[int, bool]] = []
    for seq, status, ev in events.scan(path.read_bytes()):
        if status == events.INTERRUPTED:
            cut.append((seq, ev is not None))  # skipped, not refused: the event an older append glued onto it is kept
            if ev is None:
                continue
        elif status != events.OK:
            raise UserError(f"{where} has a line that isn't {'UTF-8 text' if status == events.NOT_UTF8 else 'JSON'} (line {seq})")
        if not isinstance(ev, dict):
            raise UserError(f"{where} has a line that isn't a JSON object (line {seq})")
        if _bad_shape(ev):
            raise UserError(f"{where} has a malformed event time or id (line {seq})")
        out.append((seq, ev))
    return rel, out, cut


def _event_files(root: Path) -> list[tuple[str, Path]]:
    return [(rel, p) for rel, p in iter_files(root / "events") if rel.endswith(".jsonl") and rel.count("/") == 2]


def build(conn: sqlite3.Connection, root: Path, *, auto_read: bool = False) -> dict[str, int]:
    conn.executescript(SCHEMA + RECORDS_SCHEMA + genome.SCHEMA + genome_reports.SCHEMA + garmin.SCHEMA + biometrics.SCHEMA + regimen.SCHEMA + issues.SCHEMA + differentials.SCHEMA + rowkey.SCHEMA
                       + set_ranges.SCHEMA + skipped.SCHEMA + home_readings.SCHEMA)
    conn.execute("INSERT INTO meta VALUES ('schema_version', ?)", (SCHEMA_VERSION,))

    profiles_path = root / "private" / "profiles.toml"
    profiles = tomllib.loads(profiles_path.read_text(encoding="utf-8")).get("profiles", {}) if profiles_path.exists() else {}
    ids: dict[str, int] = {}
    births: dict[int, tuple[int, int | None] | None] = {}  # (year, month): only the year is stored, never the month
    for i, token in enumerate(sorted(profiles), 1):
        p = profiles[token]
        ids[token], births[i] = i, set_ranges.birth_of(p)
        year = births[i][0] if births[i] else None  # `birth_date`'s, which Setup writes, else `birth_year`
        conn.execute("INSERT INTO profiles VALUES (?, ?, ?, ?)", (i, token, year, p.get("sex")))
    owners = root_owners(root)

    docs: dict[str, dict] = {}
    inv = Inventory.load_or_empty(root / "private" / "inventory.json")
    for doc_id, e in sorted(inv.entries.items()):
        docs[doc_id] = {
            "profile": profile_of(e, owners),
            "sha256": e.sha256,
            "root_token": e.root,
            "source_kind": e.source_kind,
            "pages": e.pages,
            "lines": e.lines,
            "page_kinds": json.dumps(e.page_kinds) if e.page_kinds else None,
            "status": "missing" if e.missing else "inventoried",
        }
    staging_files = [(rel, p) for rel, p in iter_files(root / "staging") if rel.endswith(".json") and rel.count("/") == 1]
    verified_files = [(rel, p) for rel, p in iter_files(root / "verified") if rel.endswith(".json") and rel.count("/") == 1]
    with ThreadPoolExecutor(max_workers=8) as pool:
        # Of a paper with files in two folders, the one that waits on Review says whose it is.
        for rel, status in sorted(pool.map(_read_staging, staging_files), key=lambda o: (o[1] == "staged", o[0])):
            if status and status != UNFINISHED:
                profile, name = rel.split("/")
                said = {"profile": None, "status": "skipped"} if status == NOBODYS else {"profile": profile, "status": status}
                docs.setdefault(name[:-5], {}).update(said)
        records: dict[str, dict] = {}
        for rel, v in pool.map(_read_verified, verified_files):
            profile, name = rel.split("/")
            doc_id = name[:-5]
            check_document(doc_id, v, docs.get(doc_id))
            if doc_id in records:
                raise UserError(f"verified document {doc_id} is in more than one profile folder: it was checked for two people. On Inventory, "
                                "under Every file, tick it, pick whose it is, and press Move them")
            records[doc_id] = v
            d = docs.setdefault(doc_id, {})
            d.update({k: v[k] for k in DOC_FIELDS if k in v})
            d.update(profile=profile, status="verified")
    doc_rows = [
        (doc_id, ids.get(docs[doc_id].get("profile")), *(docs[doc_id].get(c, "inventoried" if c == "status" else (0 if c in ("held_rows", "auto_read_rows") else None)) for c in DOC_COLUMNS))
        for doc_id in sorted(docs)
    ]
    conn.executemany(
        f"INSERT INTO documents (doc_id, profile_id, {', '.join(DOC_COLUMNS)}) VALUES ({', '.join('?' * (len(DOC_COLUMNS) + 2))})",
        doc_rows,
    )
    n_events, cut, n_twice = _load_events(conn, root, ids)  # first: the rows dropped on the page are events
    drops = rowdrop.from_cache(conn, records)
    trust_evs = [
        (pid, json.loads(payload))
        for pid, payload in conn.execute(
            f"SELECT profile_id, payload FROM events WHERE kind IN ({', '.join('?' * len(trust.EVENT_KINDS))}, 'document_revised') ORDER BY ts, day, machine, seq, id",
            trust.EVENT_KINDS,
        ).fetchall()
    ]
    confirmed_pos, suspended_pairs, wrong_docs = trust.from_events(trust_evs, records)
    qualifications = trust.load_qualifications(root)
    reviewed_labs = trust.first_doc_reviewed_labs(records)
    date_doubts = date_order.doubted(root, {doc_id: (docs[doc_id]["profile"], rec) for doc_id, rec in records.items()})
    doc_tiers: dict[str, dict[str, list[str]]] = {}
    gone_rows: dict[str, dict[str, set[int]]] = {}
    total_held = 0
    total_auto = 0
    n_records = dict.fromkeys(RECORD_COLUMNS, 0)
    # Read from the whole record: dropping the one obstetric row on the page doesn't show agents the rows beside it.
    withheld = {doc_id: tables for doc_id, rec in records.items() if (tables := measurements.withheld_tables(rec))}
    for doc_id in sorted(records):
        pid = ids.get(docs[doc_id]["profile"])
        rec = records[doc_id]
        doc_drops = drops.get((pid, doc_id), {})
        doc_confirmed = {t: confirmed_pos.get((pid, doc_id, t), set()) for t in RECORD_COLUMNS}
        tiers = trust.derive_document_tiers(
            doc_id,
            rec,
            enabled=auto_read,
            confirmed_rows=doc_confirmed,
            qualifications=qualifications,
            reviewed_labs=reviewed_labs,
            suspended=suspended_pairs,
            wrong_docs=wrong_docs,
            date_doubts=date_doubts,
        )
        doc_tiers[doc_id] = tiers
        held_doc = 0
        held_private = 0  # rows no agent may learn of: kept out of every count but the owner's
        auto_doc = 0
        doc_gone: dict[str, set[int]] = {}
        for t in RECORD_COLUMNS:
            t_drops = doc_drops.get(t, set())
            t_held = {i for i, tier in enumerate(tiers.get(t) or []) if tier == trust.NEEDS_REVIEW}
            t_auto = sum(1 for i, tier in enumerate(tiers.get(t) or []) if i not in t_drops and tier == trust.AUTO_READ)
            if t not in withheld.get(doc_id, frozenset()):
                held_doc += len(t_held - t_drops)
                auto_doc += t_auto
            else:
                held_private += len(t_held - t_drops)
            combined = t_drops | t_held
            if combined:
                doc_gone[t] = combined
        gone_rows[doc_id] = doc_gone
        total_held += held_doc
        total_auto += auto_doc
        if held_doc or auto_doc:
            conn.execute("UPDATE documents SET held_rows = ?, auto_read_rows = ? WHERE doc_id = ?", (held_doc, auto_doc, doc_id))
        if held_private:
            conn.execute("INSERT INTO held_withheld VALUES (?, ?)", (doc_id, held_private))
        got = load_records(conn, doc_id, pid, rec, withheld.get(doc_id, frozenset()), tiers=tiers, drop_indices=doc_drops)
        for table, n in got.items():
            n_records[table] += n
    for doc_id in sorted(withheld):
        pid = ids.get(docs[doc_id]["profile"])
        load_withheld(conn, doc_id, records[doc_id], withheld[doc_id], tiers=doc_tiers[doc_id], drop_indices=drops.get((pid, doc_id), {}))
    rowkey.store(conn, records, gone_rows)
    older_imports.apply(conn, root)  # what stands now for the allergies an older version imported, each line under its own key
    n_records |= genome.load(conn, root, ids)
    n_records |= genome_reports.load(conn, root, ids)
    folders: list[str] = []  # the import folders left out, and why
    n_records |= garmin.load(conn, root, ids, folders)
    n_records |= wearables.load(conn, root, ids, folders)
    copies = phone_copies(root)[1]
    unread = skipped.review_files(root)
    skipped.store(conn, [(skipped.EVENT_LINE, p) for p in cut] + [(skipped.IMPORT_FOLDER, p) for p in folders] + [(skipped.PHONE_COPY, p) for p in copies]
                  + [(skipped.REVIEW_FILE, p) for p in unread])
    picks = biometrics.apply(conn)  # after the log, which holds the owner's picks
    labs = normalize.apply(conn, root)
    ranges = set_ranges.apply(conn, births)  # after the standard values and the de-dup, which it judges
    closed = followups.apply(conn)
    meds = regimen.apply(conn)
    meds |= regimen_propose.apply(conn)  # proposals become reconciliation rows; the log itself is untouched
    refs = rxnorm.apply(conn, root)  # after the tables it fills
    queue = reconcile.apply(conn)  # after the log, the mentions and their RxCUIs, which it reads
    tracked = issues.apply(conn)  # issues, check-ins and red-flag hits; it replays the log itself
    allergy_log.apply(conn)  # the allergies added on Briefs, after the documents', so those keep their ids
    typed = home_readings.apply(conn)  # the readings typed on Trends, for agents; the page replays the files
    runs = differentials.apply(conn, root, ids)  # the run files, then the page's rulings on them
    lost = {"decisions_untraced": untraced.count(conn, records, drops)}
    conn.commit()
    return {"profiles": len(ids), "documents": len(docs), "events": n_events, "events_interrupted": len(cut), "import_folders_skipped": len(folders), "phone_copies_differ": len(copies), "review_files_unread": len(unread),
            "phone_answers_twice": n_twice, "held_rows": total_held, "auto_read_rows": total_auto, **lost, **n_records, **labs, **closed, **meds, **refs, **queue,
            **tracked, **typed, **runs, **picks, **ranges}


def _load_events(conn: sqlite3.Connection, root: Path, ids: dict[str, int]) -> tuple[int, list[str], int]:
    """(events loaded, where a line was skipped as cut short: `events/<profile>/<month>/<file> line N`, second copies of a phone answer left out).

    A phone answer that both machines imported is loaded once, the copy the page keeps too (`events.once_per_answer`)."""
    keyed = []
    places: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for rel, parsed, cut in pool.map(_read_events_file, _event_files(root)):
            places += [f"events/{rel} line {seq}" + (f" ({skipped.GLUED_NOTE})" if kept else "") for seq, kept in cut]
            profile, _month, name = rel.split("/")
            if ids.get(profile) is None:
                continue
            machine, day = name[:-6].rsplit("-", 3)[0], name[:-6][-10:]
            keyed += [((str(ev.get("ts") or ""), day, machine, seq, profile), profile, ev) for seq, ev in parsed]
    keyed.sort(key=lambda o: o[0])
    kept, n_twice = events.once_per_answer(keyed)
    rows = [(ids[profile], key[2], key[1], key[3], ev.get("id"), ev.get("ts"), ev.get("kind"), _canon_json(ev)) for key, profile, ev in kept]
    if rows:
        conn.executemany(
            "INSERT INTO events (profile_id, machine, day, seq, event_id, ts, kind, payload) VALUES (?,?,?,?,?,?,?,?)",
            rows,
        )
    return len(rows), sorted(places), n_twice


def run_rebuild(ctx: Context, cfg: MachineConfig) -> tuple[dict[str, int], int]:
    root = cfg.data_root
    rep = check_layout(root)
    if not rep.ok:
        raise UserError(f"rebuild refused: the data root fails the allowed-names check ({rep.summary()}). Run `uv run diagnoser doctor`.")
    removed = cleanup_our_tmp(root, rep)
    ctx.app_data.mkdir(parents=True, exist_ok=True)
    final = ctx.cache_db
    tmp = tmp_name(final)
    try:
        conn = sqlite3.connect(tmp)
        try:
            conn.execute("PRAGMA synchronous = OFF")
            conn.execute("PRAGMA journal_mode = MEMORY")
            counts = build(conn, root, auto_read=cfg.auto_read_digital_labs)
        finally:
            conn.close()
        os.replace(tmp, final)
    finally:
        if tmp.exists():
            tmp.unlink()
    return counts, removed


def dump_hash(db: Path) -> str:
    conn = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    try:
        return hashlib.sha256("\n".join(conn.iterdump()).encode("utf-8")).hexdigest()
    finally:
        conn.close()
