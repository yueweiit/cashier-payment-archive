from __future__ import annotations

from datetime import date, datetime, timedelta
import json
import os
import sqlite3
from zoneinfo import ZoneInfo

from .db import erp_ownership_predicate, now_iso, write_audit
from .dingtalk_payment_review import cashier_approval_passed, confirmed_workflow_payment, workflow_payment_evidence_key
from .external_expenses import (
    ALLOWED_APPROVAL_STATUSES, ALLOWED_SOURCE_TYPES, PROCESS_SOURCE_CODES, SOURCE_TABLES,
    approval_result_is_disallowed, dingtalk_auto_payment_mode, resolve_effective_dingtalk_approval,
)


SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
TARGET_SETTING = "dingtalk_daily_import_batch_id"
CATCH_UP_SETTING = "dingtalk_daily_import_catch_up"
WAITING_FOR_BATCH = "等待指定本周草稿，已读取可用的钉钉请款"
PAID_REVIEW_PREFIX = "钉钉流程已有全额付款证据，请财务核对补录。"
INACTIVE_WORKFLOW = "钉钉审批已拒绝、撤回、终止或删除，不可导入"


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
        and (batch["start_date"] > start or
             (batch["start_date"] == start and batch["end_date"] > (target["end_date"] or "")))
        and batch["created_at"] > target["designated_at"]
    ]
    if successors:
        return successors[0] if len(successors) == 1 else None
    for batch in drafts:
        if batch["id"] == target["id"]:
            return batch
    newer = [batch for batch in drafts if batch["start_date"] > start]
    return newer[0] if len(newer) == 1 else None


def import_period(start_date: str, end_date: str, parent_end_date: str | None, day: date) -> tuple[date, date]:
    """Return the inclusive application dates that the predecessor did not already cover."""
    start = date.fromisoformat(start_date)
    if parent_end_date:
        start = max(start, date.fromisoformat(parent_end_date) + timedelta(days=1))
    return start, min(day, date.fromisoformat(end_date))


def daily_import_period(conn: sqlite3.Connection, batch: sqlite3.Row, day: date) -> tuple[date, date]:
    parent = conn.execute(
        """SELECT end_date FROM request_batches WHERE id = ? AND start_date <= ?
           AND date(start_date, '+0 days') = start_date AND date(end_date, '+0 days') = end_date
           AND start_date <= end_date""",
        (batch["parent_batch_id"], batch["start_date"]),
    ).fetchone()
    return import_period(batch["start_date"], batch["end_date"], parent["end_date"] if parent else None, day)


def unassigned_import_period(conn: sqlite3.Connection, day: date) -> tuple[date, date]:
    drafts = conn.execute(
        """SELECT * FROM request_batches WHERE status='draft' AND start_date <= ? AND end_date >= ?
           AND date(start_date, '+0 days')=start_date AND date(end_date, '+0 days')=end_date""",
        (day.isoformat(), day.isoformat()),
    ).fetchall()
    if drafts:
        return min(daily_import_period(conn, batch, day)[0] for batch in drafts), day
    end = conn.execute(
        "SELECT MAX(end_date) FROM request_batches WHERE end_date < ? AND date(end_date, '+0 days')=end_date",
        (day.isoformat(),),
    ).fetchone()[0]
    return (date.fromisoformat(end) + timedelta(days=1) if end else day - timedelta(days=6)), day


def import_catch_up(conn: sqlite3.Connection) -> dict | None:
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (CATCH_UP_SETTING,)).fetchone()
    return json.loads(row["value"]) if row else None


def save_import_catch_up(conn: sqlite3.Connection, catch_up: dict) -> None:
    conn.execute(
        """INSERT INTO app_settings(key, value, updated_at) VALUES (?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at""",
        (CATCH_UP_SETTING, json.dumps(catch_up, ensure_ascii=False), now_iso()),
    )


def application_date_sql(table: str) -> str:
    return (f"CASE WHEN json_valid({table}.raw_extra_json) "
            f"THEN json_extract({table}.raw_extra_json, '$.external_source.application_date') END")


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


def source_process_codes(source: str) -> set[str]:
    if source in PROCESS_SOURCE_CODES:
        return {PROCESS_SOURCE_CODES[source]}
    configured = os.getenv(f"PAYMENT_DINGTALK_{source.upper()}_PROCESS_CODES", "")
    return {code.strip() for code in configured.split(",") if code.strip()}


def linked_dingtalk_workflow_instance(source: dict) -> str:
    if source.get("lookup_status") == "conflict":
        return ""
    return str(source.get("process_instance_id") or source.get("workflow_process_instance_id") or "").strip()


def review_workflow(row: dict, matches: list[dict]) -> tuple[dict, str | None]:
    if not matches:
        return row, "未查到钉钉审批流程，等待核对"
    if len(matches) != 1 or matches[0].get("ambiguous_instance_identity"):
        return row, "钉钉单号对应多个审批流程，请核对"
    workflow = matches[0]
    data = row["request_data"]
    raw = data.get("raw_extra") or {}
    source = raw.get("external_source") or {}
    instance = str(workflow.get("process_instance_id") or "").strip()
    kind = row["source_type"]
    expected_codes = source_process_codes(kind)
    expected_corp = os.getenv("PAYMENT_DINGTALK_OA_CORP_ID", "").strip() if kind in PROCESS_SOURCE_CODES else ""
    identities = (
        (row["approval_no"], workflow.get("approval_no")),
        (data.get("dingding_id"), workflow.get("approval_no")),
        (source.get("approval_no"), workflow.get("approval_no")),
        (linked_dingtalk_workflow_instance(source), instance),
        (source.get("workflow_process_instance_id"), instance),
        (source.get("corp_id"), workflow.get("corp_id")),
        (expected_corp, workflow.get("corp_id")),
        (source.get("process_code"), workflow.get("process_code")),
    )
    if (not instance or source.get("lookup_status") == "conflict"
            or any(expected and expected != actual for expected, actual in identities)
            or (expected_codes and workflow.get("process_code") not in expected_codes)):
        return row, "钉钉审批流程身份与请款来源不一致，请核对"
    effective = resolve_effective_dingtalk_approval(source, workflow)
    row = {**row, "approval_status": "DELETED" if workflow.get("deleted_at") else workflow.get("status"),
           "approval_result": workflow.get("result")}
    if (effective["approval_result"] == "refuse" or workflow.get("deleted_at")
            or workflow.get("status") in {"DELETED", "TERMINATED", "CANCELED", "CANCELLED"}
            or approval_result_is_disallowed(workflow.get("result"))):
        return row, INACTIVE_WORKFLOW
    if workflow.get("status") not in ALLOWED_APPROVAL_STATUSES:
        return row, "钉钉审批流程状态不允许导入，请核对"
    events = workflow.get("events")
    if not isinstance(events, list) or any(
        not isinstance(event, dict) or (event.get("process_instance_id") and event["process_instance_id"] != instance)
        for event in events
    ):
        return row, "钉钉流程记录不完整或审批实例不一致，请核对"
    # Keep the verified OA identity for subsequent ERP ownership checks, sync and weekly rollover.
    linked = {**source, "workflow_process_instance_id": instance}
    for field in ("corp_id", "process_code"):
        if workflow.get(field):
            linked[field] = workflow[field]
    return {**row, "request_data": {**data, "raw_extra": {**raw, "external_source": linked}}}, None


def erp_owns_import(conn, original: dict, checked: dict) -> bool:
    # Linking a previously unknown corporation must preserve an existing ownership claim on the original source.
    params = []
    for row in (original, checked):
        data = row["request_data"]
        params.extend((json.dumps(data.get("raw_extra") or {}, default=str), data.get("dingding_id")))
    return bool(conn.execute(
        f"""SELECT MAX({erp_ownership_predicate("incoming")})
            FROM (SELECT NULL AS id, NULL AS logical_request_id, NULL AS copied_from_request_id,
                         ? AS raw_extra_json, ? AS dingding_id UNION ALL SELECT NULL, NULL, NULL, ?, ?) incoming""", params,
    ).fetchone()[0])


def import_payment_evidence(conn, row: dict, workflow: dict, *, apply_payments: bool):
    if not cashier_approval_passed(workflow):
        return None, None
    events = workflow["events"]
    data = row["request_data"]
    paid = confirmed_workflow_payment(events, approval_no=row["approval_no"], amount=data.get("amount"),
                                      currency=data.get("currency"), workflow=workflow,
                                      source=(data.get("raw_extra") or {}).get("external_source"))
    if not paid:
        return None, None
    key = paid.event.get("event_key")
    if (not key or not paid.payment_date or sum(e.get("event_key") == key for e in events) != 1
            or (data.get("raw_extra") or {}).get("external_source", {}).get("lookup_status") == "unmatched"):
        return paid, "钉钉已确认付款，付款日期或来源标识待核对"
    if payment_event_recorded(conn, row["approval_no"], key, process_instance_id=workflow["process_instance_id"],
                              corp_id=workflow.get("corp_id"), evidence_key=workflow_payment_evidence_key(paid.event)):
        return paid, "该审批已有自动付款登记记录，请核对此前流水"
    return paid, None if apply_payments else "钉钉已确认付款，当前未启用付款登记"


def tracked_import_issues(conn, rows: list) -> dict:
    if not rows:
        return {}
    issues = conn.execute(
        """SELECT source_type, source_id, approval_no, reason FROM dingtalk_import_issues
           WHERE source_id IN (SELECT value FROM json_each(?))
              OR (reason LIKE ? AND approval_no IN (SELECT value FROM json_each(?)))""",
        (json.dumps([str(row["source_id"]) for row in rows]), PAID_REVIEW_PREFIX + "%",
         json.dumps([row.get("approval_no") for row in rows if row.get("approval_no")])),
    ).fetchall()
    by_key = {(r["source_type"], r["source_id"]): r for r in issues}
    paid_by_number = {r["approval_no"]: r for r in issues if r["reason"].startswith(PAID_REVIEW_PREFIX)}
    result = {}
    for row in rows:
        key = (row["source_type"], str(row["source_id"]))
        issue = by_key.get(key) or paid_by_number.get(row.get("approval_no"))
        if issue is not None:
            result[key] = issue
    return result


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


def payment_event_recorded(conn: sqlite3.Connection, approval_no: str, event_key: str, *,
                           process_instance_id: str | None = None, corp_id: str | None = None,
                           evidence_key: str | None = None, exact: bool = False) -> bool:
    """Keep previously used payment evidence tied to its original DingTalk instance."""
    receipts = conn.execute(
        """WITH receipts AS (
           SELECT a.action, json_extract(a.new_value_json, '$.event_key') AS event_key,
                  json_extract(a.new_value_json, '$.approval_no') AS approval_no,
                  json_extract(a.new_value_json, '$.payment_evidence_key') AS evidence_key,
                  e.process_instance_id, e.activity_id, e.event_type, e.operator_id, e.event_time, e.comment,
                  COALESCE(json_extract(a.new_value_json, '$.process_instance_id'), e.process_instance_id,
                      CASE WHEN json_valid(p.raw_extra_json) THEN COALESCE(
                          json_extract(p.raw_extra_json, '$.external_source.process_instance_id'),
                          json_extract(p.raw_extra_json, '$.external_source.workflow_process_instance_id')) END) AS instance,
                  COALESCE(json_extract(a.new_value_json, '$.corp_id'), CASE WHEN json_valid(p.raw_extra_json)
                      THEN json_extract(p.raw_extra_json, '$.external_source.corp_id') END) AS corp
           FROM audit_logs a LEFT JOIN payment_requests p ON p.id = json_extract(a.new_value_json, '$.request_id')
           LEFT JOIN dingtalk_workflow_events e ON e.request_id = p.id
               AND e.event_key = json_extract(a.new_value_json, '$.event_key')
           WHERE a.action IN ('payment.auto_create_from_dingtalk', 'payment.create')
           )
           SELECT * FROM receipts WHERE approval_no=? OR (instance=? AND corp=?)""",
        (approval_no, process_instance_id, corp_id),
    ).fetchall()
    for receipt in receipts:
        if ((process_instance_id and receipt["instance"] and receipt["instance"] != process_instance_id)
                or (corp_id and receipt["corp"] and receipt["corp"] != corp_id)):
            continue
        if receipt["event_key"] == event_key or (not exact and receipt["action"] == "payment.auto_create_from_dingtalk" and process_instance_id):
            return True
        recorded_key = receipt["evidence_key"]
        if evidence_key and not recorded_key and receipt["process_instance_id"]:
            recorded_key = workflow_payment_evidence_key(dict(receipt))
        if evidence_key and recorded_key == evidence_key:
            return True
    return False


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


def imported_source_map(conn: sqlite3.Connection, rows: list) -> dict[tuple[str, str], dict]:
    """A corrected business number still identifies the original source table record."""
    if not rows:
        return {}
    corps = {}
    for row in rows:
        data = (row.get("request_data") or {}) if isinstance(row, dict) else {}
        source = (data.get("raw_extra") or {}).get("external_source") or {}
        corps[(row["source_type"], str(row["source_id"]))] = source.get("corp_id")
    matches = conn.execute(
        """
        WITH records AS (
            SELECT p.id AS request_id, p.batch_id, b.name AS batch_name, p.source_sheet,
                   CASE WHEN json_valid(p.raw_extra_json) THEN p.raw_extra_json END AS raw
            FROM payment_requests p JOIN request_batches b ON b.id=p.batch_id
        )
        SELECT request_id, batch_id, batch_name, source_sheet, workbench_sheet(source_sheet, raw) AS workbench_sheet,
            CAST(COALESCE(json_extract(raw, '$.external_source.record_id'),
                          json_extract(raw, '$.external_source.source_id')) AS TEXT) AS source_id,
            json_extract(raw, '$.external_source.source_type') AS source_type,
            json_extract(raw, '$.external_source.table') AS source_table,
            json_extract(raw, '$.external_source.process_code') AS process_code,
            json_extract(raw, '$.external_source.corp_id') AS corp_id
        FROM records WHERE source_id IN (SELECT value FROM json_each(?))
        ORDER BY request_id DESC
        """,
        (json.dumps(sorted({str(row["source_id"]) for row in rows})),),
    ).fetchall()
    duplicates = {}
    for match in matches:
        kind = match["source_type"] or next((
            kind for kind, table in SOURCE_TABLES.items() if table == match["source_table"]
            and (kind not in PROCESS_SOURCE_CODES or PROCESS_SOURCE_CODES[kind] == match["process_code"])
        ), None)
        key = (kind, match["source_id"])
        if key in corps and not (corps[key] and match["corp_id"] and corps[key] != match["corp_id"]):
            duplicates.setdefault(key, {field: match[field] for field in
                                         ("request_id", "batch_id", "batch_name", "source_sheet", "workbench_sheet")})
    return duplicates


def clear_unassigned_imports(conn: sqlite3.Connection, start: date, end: date, sources: list[str]) -> None:
    conn.execute(
        f"""DELETE FROM dingtalk_unassigned_requests
            WHERE application_date BETWEEN ? AND ? AND source_type IN ({','.join('?' for _ in sources)})""",
        (start.isoformat(), end.isoformat(), *sources),
    )


def list_unassigned_imports(conn: sqlite3.Connection, approval_no: str = "") -> list[sqlite3.Row]:
    rows = conn.execute(
        """SELECT u.* FROM dingtalk_unassigned_requests u
           WHERE INSTR(u.approval_no, ?) > 0 AND NOT EXISTS (
               SELECT 1 FROM payment_requests p WHERE TRIM(p.dingding_id)=u.approval_no
           ) ORDER BY u.application_date DESC, u.approval_no, u.source_type, u.source_id""",
        (approval_no.strip(),),
    ).fetchall()
    imported = imported_source_map(conn, rows)
    return [row for row in rows if (row["source_type"], row["source_id"]) not in imported]


def current_import_issues(conn: sqlite3.Connection, start: date, end: date) -> list[sqlite3.Row]:
    rows = conn.execute(
        f"""
        SELECT i.source_type, i.source_id, i.approval_no, i.application_date, i.reason,
               i.first_seen_day, i.last_seen_day
        FROM dingtalk_import_issues i
        WHERE i.resolved_at IS NULL AND i.reason NOT LIKE ?
          AND i.source_type IN ({','.join('?' for _ in ALLOWED_SOURCE_TYPES)})
          AND i.application_date BETWEEN ? AND ?
          AND date(i.application_date, '+0 days') = i.application_date
          AND NOT EXISTS (
              SELECT 1 FROM payment_requests p
              WHERE NULLIF(TRIM(i.approval_no), '') = TRIM(p.dingding_id)
          )
        ORDER BY i.first_seen_day, i.source_type, i.source_id
        """,
        (PAID_REVIEW_PREFIX + "%", *ALLOWED_SOURCE_TYPES, start.isoformat(), end.isoformat()),
    ).fetchall()
    imported = imported_source_map(conn, rows)
    return [row for row in rows if (row["source_type"], row["source_id"]) not in imported]


def daily_import_summary(conn: sqlite3.Connection, batch_id: int | None, day: date) -> dict:
    target = daily_import_batch(conn, day)
    designated = conn.execute("SELECT value FROM app_settings WHERE key=?", (TARGET_SETTING,)).fetchone()
    catch_up = import_catch_up(conn)
    latest_run = None
    latest_import_day = None
    period_start = period_end = None
    issues = []
    if target is not None and target["id"] == batch_id:
        start, end = daily_import_period(conn, target, day)
        period_start, period_end = start.isoformat(), end.isoformat()
        issues = current_import_issues(conn, start, end)
        import_days = dict(conn.execute(
            f"""
            SELECT r.run_day, COUNT(*)
            FROM payment_requests p
            JOIN dingtalk_import_reviews r ON r.logical_request_id = COALESCE(NULLIF(p.logical_request_id, 0), p.id)
            WHERE p.batch_id = ? AND p.copied_from_request_id IS NULL AND r.run_day BETWEEN ? AND ?
              AND {application_date_sql('p')} BETWEEN ? AND MIN(?, r.run_day)
            GROUP BY r.run_day
            """,
            (batch_id, period_start, period_end, period_start, period_end),
        ).fetchall())
        latest_import_day = max(import_days, default=None)
        latest = conn.execute(
            """SELECT * FROM dingtalk_import_runs WHERE batch_id = ? AND run_day BETWEEN ? AND ?
               ORDER BY run_day DESC LIMIT 1""",
            (batch_id, target["start_date"], day.isoformat()),
        ).fetchone()
        if latest:
            # Project the still-actionable items from this run; its original count stays in the audit table.
            latest_run = {**dict(latest), "imported_count": import_days.get(latest["run_day"], 0),
                          "issue_count": sum(row["last_seen_day"] == latest["run_day"] for row in issues)}
    if target is None:
        latest = conn.execute(
            "SELECT * FROM dingtalk_import_runs WHERE batch_id IS NULL AND run_day <= ? ORDER BY run_day DESC LIMIT 1",
            (day.isoformat(),),
        ).fetchone()
        latest_run = dict(latest) if latest else None
    return {
        "target_batch_id": target["id"] if target else None,
        "target_batch_name": target["name"] if target else None,
        "designated_batch_id": int(designated["value"]) if designated and designated["value"].isdigit() else None,
        "unassigned_count": len(list_unassigned_imports(conn)),
        "catch_up": catch_up if target and catch_up and catch_up["batch_id"] == batch_id == target["id"] else None,
        "latest_run": latest_run,
        "latest_import_day": latest_import_day,
        "period_start": period_start,
        "period_end": period_end,
        "open_issue_count": len(issues),
    }
