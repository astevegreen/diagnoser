"""Action-oriented Home Dashboard view model (Phase 2 PR 2)."""

from __future__ import annotations

import sqlite3
from collections import Counter
from datetime import date
from typing import Any

from diagnoser import backup, followups, inventory, issues, medications, review, spotcheck, trends
from diagnoser.config import MachineConfig
from diagnoser.errors import UserError


def _backup_summary(ctx, cfg: MachineConfig | None) -> dict[str, Any]:
    raw = backup.last_status(ctx)
    last_b: dict[str, Any] | None = None
    days_ago: int | None = None
    if raw is not None:
        raw_date = str(raw.get("last_backup_date") or str(raw.get("last_backup_at") or "")[:10])
        try:
            days_ago = max(0, (date.today() - date.fromisoformat(raw_date)).days)
        except ValueError:
            days_ago = None
            raw_date = ""
        last_b = {
            "last_backup_at": str(raw.get("last_backup_at") or ""),
            "last_backup_date": raw_date,
            "machine": str(raw.get("machine") or ""),
            "files": int(raw.get("files") or 0),
            "size_bytes": int(raw.get("size_bytes") or 0),
        }
    return {
        "backup_key_set": bool(cfg.backup_recipients) if cfg is not None else False,
        "last_backup": last_b,
        "days_ago": days_ago,
    }


def build_model(state: Any, cfg: MachineConfig | None, active_profile: str, *, inv: dict | None = None) -> dict[str, Any]:
    """Build a privacy-safe, profile-scoped view model for `/`."""
    model: dict[str, Any] = {
        "active_profile": active_profile,
        "active_issues": [],
        "open_flags_count": 0,
        "meds_current_count": 0,
        "meds_stale": True,
        "meds_confirmed_date": None,
        "meds_confirmed_age": None,
        "meds_reconcile_count": 0,
        "follow_ups_open_count": 0,
        "follow_ups_overdue_count": 0,
        "follow_ups_due_soon_count": 0,
        "follow_ups_preview": [],
        "cache_ready": False,
        "review_waiting": 0,
        "review_waiting_profile": 0,
        "review_by_profile": {},
        "spot_check_waiting": 0,
        "spot_check_waiting_profile": 0,
        "inv_pending": 0,
        **_backup_summary(state.ctx, cfg),
    }
    if cfg is None or cfg.data_root is None:
        return model

    root = cfg.data_root
    cache_db = state.ctx.cache_db
    cache_damaged = False

    if active_profile:
        try:
            iss = issues.page_model(root, active_profile)
        except (UserError, OSError):
            iss = {"active": [], "flags": []}
        active_list = []
        for entry in iss.get("active", []):
            i = entry["issue"]
            last = entry.get("last")
            active_list.append({
                "issue_id": i["issue_id"],
                "title": i["title"],
                "body_site": i.get("body_site"),
                "onset": i.get("onset"),
                "checkins": entry.get("checkins", 0),
                "last_date": last["ts"][:10] if last and last.get("ts") else None,
                "last_severity": last.get("severity_0_10") if last else None,
                "checkin_href": f"/issues?profile={active_profile}#checkin-{i['issue_id']}",
            })
        model["active_issues"] = active_list
        model["open_flags_count"] = len(iss.get("flags", []))

        try:
            med = medications.page_model(root, active_profile, cache_db=cache_db)
        except sqlite3.DatabaseError:
            cache_damaged = True
            try:
                med = medications.page_model(root, active_profile, cache_db=None)
            except (UserError, OSError):
                med = None
        except (UserError, OSError):
            med = None
        if med is not None:
            confirmed = med.get("confirmed")
            model["meds_current_count"] = len(med.get("current", []))
            model["meds_stale"] = bool(med.get("stale", True))
            model["meds_confirmed_date"] = confirmed.get("date") if isinstance(confirmed, dict) else None
            model["meds_confirmed_age"] = med.get("confirmed_age")
            model["meds_reconcile_count"] = len(med.get("reconcile", []))

    if not cache_damaged:
        conn: sqlite3.Connection | None = None
        try:
            conn = trends.open_cache(cache_db)
            if conn is not None:
                conn.execute("SELECT 1 FROM profiles LIMIT 1").fetchone()
                model["cache_ready"] = True
                if active_profile:
                    closed = followups.closed_in_files(root, active_profile, conn)
                    fus = trends.open_follow_ups(conn, active_profile, closed)
                    model["follow_ups_open_count"] = len(fus)
                    model["follow_ups_overdue_count"] = sum(1 for f in fus if f.get("due") == "overdue")
                    model["follow_ups_due_soon_count"] = sum(1 for f in fus if f.get("due") == "due_soon")
                    model["follow_ups_preview"] = [
                        {
                            "text": f.get("text") or "",
                            "due_by": f.get("due_by"),
                            "due": f.get("due") or "no_date",
                            "days": f.get("days"),
                            "doc_id": f.get("doc_id") or "",
                            "doc_date": f.get("doc_date") or "",
                        }
                        for f in fus[:3]
                    ]
        except sqlite3.DatabaseError:
            model["cache_ready"] = False
            model["follow_ups_open_count"] = 0
            model["follow_ups_overdue_count"] = 0
            model["follow_ups_due_soon_count"] = 0
            model["follow_ups_preview"] = []
        finally:
            if conn is not None:
                conn.close()

    try:
        queue = review.queue(root)
    except (UserError, OSError):
        queue = []
    by_profile = dict(Counter(p for p, _ in queue))
    model["review_waiting"] = len(queue)
    model["review_by_profile"] = by_profile
    model["review_waiting_profile"] = by_profile.get(active_profile, 0) if active_profile else 0

    try:
        sc = spotcheck.page_model(root)
        waiting = sc.get("waiting", [])
    except (UserError, OSError):
        waiting = []
    model["spot_check_waiting"] = len(waiting)
    model["spot_check_waiting_profile"] = (
        sum(1 for w in waiting if w.get("profile") == active_profile) if active_profile else 0
    )

    if inv is not None and isinstance(inv, dict) and not inv.get("error"):
        model["inv_pending"] = int(inv.get("pending") or 0)
    else:
        try:
            inv_obj = inventory.Inventory.load_or_empty(root / "private" / "inventory.json")
            owners = inventory.root_owners(root)
            model["inv_pending"] = len(inventory.needs_profile(inv_obj, owners))
        except (UserError, OSError):
            model["inv_pending"] = 0

    return model
