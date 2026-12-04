from __future__ import annotations

from datetime import date, datetime
import sqlite3
from zoneinfo import ZoneInfo

from .db import now_iso, write_audit


SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
TARGET_SETTING = "dingtalk_daily_import_batch_id"
PAID_REVIEW_PREFIX = "钉钉流程已有全额付款证据，请财务核对补录。"


def shanghai_today() -> date:
    return datetime.now(SHANGHAI_TZ).date()


def daily_import_batch(conn: sqlite3.Connection, day: date) -> sqlite3.Row | None:
    """Prefer the designated batch and follow its unambiguous weekly successor."""
    day_text = day.isoformat()
    drafts = conn.execute(
        """
        SELECT * FROM request_batches
        WHERE status = 'draft' AND start_date <= ? AND end_date >= ?
        ORDER BY start_date DESC, id DESC
        """,
        (day_text, day_text),
    ).fetchall()
    target = conn.execute(
        """
        SELECT b.*, s.updated_at AS designated_at FROM app_settings s
        JOIN request_batches b ON CAST(b.id AS TEXT) = s.value
        WHERE s.key = ?
        """,
        (TARGET_SETTING,),
    ).fetchone()
    if target is None:
        return drafts[0] if len(drafts) == 1 else None
    start = target["start_date"] or ""
    successors = [
        batch for batch in drafts
        if batch["parent_batch_id"] == target["id"]
        and batch["start_date"] > start
        and batch["created_at"] > target["designated_at"]
    ]
    if successors:
        return successors[0] if len(successors) == 1 else None
    for batch in drafts:
        if batch["id"] == target["id"]:
            return batch
    newer = [batch for batch in drafts if batch["start_date"] > start]
    return newer[0] if len(newer) == 1 else None


def designate_daily_import_batch(
    conn: sqlite3.Connection, batch_id: int, actor_id: int | None
) -> None:
    previous = conn.execute("SELECT value FROM app_settings WHERE key = ?", (TARGET_SETTING,)).fetchone()
    next_value = str(batch_id)
    if previous and previous["value"] == next_value and actor_id is None:
        return
    conn.execute(
        """
        INSERT INTO app_settings(key, value, updated_at) VALUES (?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
        """,
        (TARGET_SETTING, next_value, now_iso()),
    )
    write_audit(
        conn, actor_id, "dingtalk.daily_import_target", "batch", batch_id, batch_id,
        old_value={"batch_id": int(previous["value"])} if previous and previous["value"].isdigit() else None,
        new_value={"batch_id": batch_id},
    )


def record_import_review(
    conn: sqlite3.Connection, request_id: int, run_day: str | None, imported_at: str
) -> None:
    # Keep the review with the logical request across week rolls and restoration.
    conn.execute(
        """
        INSERT INTO dingtalk_import_reviews(logical_request_id, run_day, imported_at)
        SELECT COALESCE(NULLIF(logical_request_id, 0), id), ?, ?
        FROM payment_requests WHERE id = ?
        ON CONFLICT(logical_request_id) DO NOTHING
        """,
        (run_day, imported_at, request_id),
    )


def resolve_import_issue(conn: sqlite3.Connection, source_type: str, source_id: str) -> None:
    conn.execute(
        """
        UPDATE dingtalk_import_issues SET resolved_at = ?
        WHERE source_type = ? AND source_id = ? AND resolved_at IS NULL
        """,
        (now_iso(), source_type, source_id),
    )


def record_import_issue(
    conn: sqlite3.Connection, row: dict, *, day: str, reason: str
) -> None:
    conn.execute(
        """
        INSERT INTO dingtalk_import_issues(
            source_type, source_id, approval_no, application_date, reason, first_seen_day, last_seen_day
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(source_type, source_id) DO UPDATE SET
            approval_no = excluded.approval_no, application_date = excluded.application_date,
            reason = excluded.reason, last_seen_day = excluded.last_seen_day, resolved_at = NULL
        """,
        (
            row["source_type"], str(row["source_id"]), row.get("approval_no") or "",
            row.get("application_date"), reason, day, day,
        ),
    )


def daily_import_summary(conn: sqlite3.Connection, batch_id: int, day: date) -> dict:
    target = daily_import_batch(conn, day)
    latest = conn.execute("SELECT * FROM dingtalk_import_runs ORDER BY run_day DESC LIMIT 1").fetchone()
    latest_import_day = conn.execute(
        """
        SELECT MAX(r.run_day)
        FROM payment_requests p
        JOIN dingtalk_import_reviews r ON r.logical_request_id = COALESCE(NULLIF(p.logical_request_id, 0), p.id)
        WHERE p.batch_id = ? AND p.copied_from_request_id IS NULL AND r.run_day IS NOT NULL
        """,
        (batch_id,),
    ).fetchone()[0]
    return {
        "target_batch_id": target["id"] if target else None,
        "target_batch_name": target["name"] if target else None,
        "latest_run": dict(latest) if latest else None,
        "latest_import_day": latest_import_day,
        "open_issue_count": conn.execute(
            "SELECT COUNT(*) FROM dingtalk_import_issues WHERE resolved_at IS NULL"
        ).fetchone()[0],
    }
