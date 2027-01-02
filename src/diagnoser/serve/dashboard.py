"""Action-oriented Home Dashboard view model (Phase 2 PR 2)."""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
from datetime import date, datetime
from typing import Any

from diagnoser import backup, followups, inventory, issues, medications, review_queue, spotcheck, trends
from diagnoser.config import MachineConfig
from diagnoser.errors import UserError


def _safe_non_neg_int(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    return 0


def backup_due(last_backup: dict | None, days_ago: int | None) -> bool:
    """Whether a backup is missing or overdue: the rule of the Backup status card and of Home's loose ends."""
    return not last_backup or (days_ago is not None and days_ago > backup.STALE_DAYS)


def _backup_summary(ctx, cfg: MachineConfig | None) -> dict[str, Any]:
    raw = backup.last_status(ctx)
    last_b: dict[str, Any] | None = None
    days_ago: int | None = None
    if isinstance(raw, dict):
        raw_date_val = raw.get("last_backup_date")
        raw_at_val = raw.get("last_backup_at")
        raw_date = raw_date_val.strip() if isinstance(raw_date_val, str) else ""
        parsed_at: datetime | None = None
        if isinstance(raw_at_val, str) and raw_at_val.strip():
            try:
                parsed_at = datetime.fromisoformat(raw_at_val.strip().replace("Z", "+00:00"))
            except ValueError:
                parsed_at = None
        if not raw_date and parsed_at is not None:
            local_at = parsed_at.astimezone() if parsed_at.tzinfo is not None else parsed_at
            raw_date = local_at.date().isoformat()
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_date):
            try:
                fallback_date = date.fromisoformat(raw_date)
                backup_local_date = (
                    parsed_at.astimezone().date()
                    if parsed_at is not None and parsed_at.tzinfo is not None
                    else fallback_date
                )
                days_ago = max(0, (date.today() - backup_local_date).days)
            except ValueError:
                days_ago = None
                raw_date = ""
        else:
            raw_date = ""
        if raw_date:
            machine_val = raw.get("machine")
            last_b = {
                "last_backup_at": raw_at_val.strip() if isinstance(raw_at_val, str) else "",
                "last_backup_date": raw_date,
                "machine": machine_val if isinstance(machine_val, str) else "",
                "files": _safe_non_neg_int(raw.get("files")),
                "size_bytes": _safe_non_neg_int(raw.get("size_bytes")),
                "not_imported": _safe_non_neg_int(raw.get("not_imported")),
            }
    return {
        "backup_key_set": bool(backup.effective_recipients(cfg)),
        "backup_unconfirmed": [backup.fingerprint(k) for k in backup.unconfirmed_recipients(cfg)],
        "last_backup": last_b,
        "days_ago": days_ago,
        # Only whether a folder is remembered: the path itself never reaches the page.
        "backup_dest_saved": bool(cfg is not None and backup.effective_recipients(cfg) and cfg.backup_destination),
    }


def build_model(state: Any, cfg: MachineConfig | None, active_profile: str, *, inv: dict | None = None) -> dict[str, Any]:
    """Build a privacy-safe, profile-scoped view model for `/`."""
    model: dict[str, Any] = {
        "active_profile": active_profile,
        "active_issues": [],
        "open_flags_count": 0,
        "issues_files_said": "",  # why the issues may lack something: files that couldn't be opened, as a count in words
        "meds_files_said": "",  # the same for the medication list, which then isn't offered for confirming
        "issues_unread": False,  # an empty list that couldn't be read must not pass for "no issues, no red flags"
        "meds_current_count": 0,
        "meds_current": [],
        "meds_stale": True,
        "meds_confirmed_date": None,
        "meds_confirmed_age": None,
        "meds_reconcile_count": 0,
        "meds_unread": False,  # an empty list that couldn't be read must not be offered for confirming
        "follow_ups_open_count": 0,
        "follow_ups_overdue_count": 0,
        "follow_ups_due_soon_count": 0,
        "follow_ups_preview": [],
        "cache_ready": False,
        "follow_ups_unread": False,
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
            model["issues_unread"] = True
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
                "last_date": issues.day_of(last) if last and last.get("ts") else None,
                "last_severity": last.get("severity_0_10") if last else None,
                "checkin_href": f"/issues?profile={active_profile}#checkin-{i['issue_id']}",
            })
        model["active_issues"] = active_list
        model["open_flags_count"] = len(iss.get("flags", []))
        model["issues_files_said"] = iss["files_said"] if iss.get("files_skipped") else ""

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
        model["meds_unread"] = med is None
        if med is not None:
            confirmed = med.get("confirmed")
            current = med.get("current", [])
            model["meds_current_count"] = len(current)
            model["meds_current"] = [
                {
                    "item_id": c["item"]["item_id"],
                    "name": c["item"]["name_entered"],
                    "dose": c.get("dose") or "",
                    "since": c.get("since") or "",
                    "taking_since": c.get("taking_since") or "",
                    "shown": c["shown"],
                }
                for c in current
            ]
            model["meds_files_said"] = med["files_said"] if med.get("files_skipped") else ""
            model["meds_unlisted"] = med.get("unlisted") or "" if med.get("from_papers") and not current else ""
            model["meds_unsure"] = "" if current else med.get("unsure") or ""
            model["meds_listed"] = bool(med.get("planned") or med.get("not_started"))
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
        except (sqlite3.DatabaseError, UserError, OSError) as exc:
            model["cache_ready"] = False
            model["follow_ups_unread"] = not isinstance(exc, sqlite3.DatabaseError)  # an update wouldn't help
            model["follow_ups_open_count"] = 0
            model["follow_ups_overdue_count"] = 0
            model["follow_ups_due_soon_count"] = 0
            model["follow_ups_preview"] = []
        finally:
            if conn is not None:
                conn.close()

    try:
        queue = review_queue.queue(root, auto_read=bool(cfg.auto_read_digital_labs))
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
