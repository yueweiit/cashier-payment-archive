from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException

from .batch_operations import BatchOperationLease
from .db import connect, erp_ownership_predicate
from .dingtalk_import_state import (
    SHANGHAI_TZ, daily_import_batch, designate_daily_import_batch,
    record_import_issue, resolve_import_issue,
)
from .external_expenses import (
    ALLOWED_APPROVAL_STATUSES, ALLOWED_SOURCE_TYPES, PROCESS_SOURCE_CODES, SOURCE_LABELS,
    ExternalExpenseError, approval_result_is_disallowed, china_workbench_external_expense_allowed,
    fetch_external_expenses, preview_external_expenses, source_connection, source_database_config,
)
from .main import ROLE_GENERAL_MANAGER, load_external_expense_preview_rows, persist_external_expense_rows


FIRST_ATTEMPT = time(8, 15)
LAST_ATTEMPT = time(11, 55)
INFO_ONLY_WARNING = re.compile(r"(?:月结|物流费用支出)包含 [0-9]+ 行付款明细，已按合计金额生成一条请款")
LOGGER = logging.getLogger(__name__)


def readiness_by_source(day: date) -> dict[str, bool]:
    """Read source completion cursors, including days without any new requests."""
    states = dict.fromkeys(ALLOWED_SOURCE_TYPES, False)
    keys = {
        source: {f"oa-updated:process:{code.strip()}" for code in os.getenv(setting, "").split(",") if code.strip()}
        for source, setting in (
            ("operation", "PAYMENT_DINGTALK_OPERATION_PROCESS_CODES"),
            ("purchase", "PAYMENT_DINGTALK_PURCHASE_PROCESS_CODES"),
        )
    }
    all_keys = keys["operation"] | keys["purchase"]
    morning = datetime.combine(day, time(8), SHANGHAI_TZ)
    if all_keys:
        try:
            with source_connection() as conn:
                completed_keys = {
                    row["task_name"]
                    for row in conn.execute(
                        "SELECT task_name, last_success_ts FROM public.sync_state WHERE task_name = ANY(%s)",
                        (sorted(all_keys),),
                    )
                    if row["last_success_ts"] >= int(morning.timestamp() * 1000)
                }
            for source, required_keys in keys.items():
                states[source] = bool(required_keys and required_keys <= completed_keys)
        except ExternalExpenseError:
            LOGGER.warning("钉钉支出中间表更新记录暂不可读")

    corp_id = os.getenv("PAYMENT_DINGTALK_OA_CORP_ID", "").strip()
    if corp_id:
        midnight = datetime.combine(day, time.min, SHANGHAI_TZ)
        try:
            with source_connection(source_database_config().user_dbname) as conn:
                completed_processes = {
                    row["process_code"]
                    for row in conn.execute(
                        """
                        SELECT DISTINCT ON (process_code) process_code, status, finished_at
                        FROM public.backfill_cursor
                        WHERE corp_id = %s AND process_code = ANY(%s)
                          AND window_end >= %s AND window_end < %s
                          AND window_end - window_start >= interval '1 day'
                        ORDER BY process_code, window_end DESC, id DESC
                        """,
                        (corp_id, list(PROCESS_SOURCE_CODES.values()), midnight, midnight + timedelta(days=1)),
                    )
                    if row["status"] == "completed" and row["finished_at"]
                }
            for source, process_code in PROCESS_SOURCE_CODES.items():
                states[source] = process_code in completed_processes
        except ExternalExpenseError:
            LOGGER.warning("钉钉审批补数记录暂不可读")
    return states


def row_key(row: dict) -> tuple[str, str]:
    return row["source_type"], str(row["source_id"])


def find_candidates(
    batch: dict, day: date, sources: list[str], history: list, pending_issues: list
) -> tuple[list[dict], set[tuple[str, str]]]:
    checkpoints: dict[str, datetime] = {}
    for run in history:
        for source in json.loads(run["processed_sources_json"]):
            checkpoints.setdefault(source, datetime.fromisoformat(run["started_at"]))
    updated_since = None
    if history:
        first_run = datetime.fromisoformat(history[-1]["started_at"])
        updated_since = min(checkpoints.get(source, first_run) for source in sources) - timedelta(hours=2)
    start = max(day - timedelta(days=30), min(day - timedelta(days=6), date.fromisoformat(batch["start_date"])))
    preview = preview_external_expenses(
        date_from=start, date_to=day, source_types=sources,
        updated_since=updated_since, include_applicant_options=False,
    )
    open_keys = {row_key(dict(row)) for row in pending_issues if row["source_type"] in sources}
    keys = sorted({row_key(row) for row in preview["rows"]} | open_keys)
    active_rows = []
    for offset in range(0, len(keys), 200):
        refetched = fetch_external_expenses([
            {"source_type": kind, "source_id": identity}
            for kind, identity in keys[offset : offset + 200]
        ])
        active_rows.extend(
            row for row in refetched
            if row.get("approval_status") in ALLOWED_APPROVAL_STATUSES
            and not approval_result_is_disallowed(row.get("approval_result"))
            and china_workbench_external_expense_allowed(row)
        )
    return active_rows, open_keys


def classify_candidates(conn, rows: list[dict]) -> tuple[list[dict], list[tuple[dict, str]], list[dict]]:
    source_rows = {row_key(row): row for row in rows}
    approval_nos = {row.get("approval_no") for row in rows if row.get("approval_no")}
    accepted = []
    issues = []
    duplicates = []
    for row in load_external_expense_preview_rows(conn, rows, include_request_data=True):
        if row["duplicate"]:
            duplicates.append(row)
            continue
        problems = list(row["errors"])
        problems.extend(w for w in row["warnings"] if not INFO_ONLY_WARNING.fullmatch(w))
        related_in_run = [
            no for no in (row.get("related_approval_nos") or [])
            if no != row.get("approval_no") and no in approval_nos
        ]
        if related_in_run:
            problems.append("本次还发现了关联审批，请核对")
        if row["needs_workbench_sheet"]:
            problems.append("无法确认公司归组")
        if not problems and row["importable"]:
            data = row["request_data"]
            erp_owned = conn.execute(
                f"""
                SELECT {erp_ownership_predicate("incoming")}
                FROM (SELECT NULL AS id, NULL AS logical_request_id, NULL AS copied_from_request_id,
                             ? AS raw_extra_json, ? AS dingding_id) incoming
                """,
                (json.dumps(data.get("raw_extra") or {}, default=str), data["dingding_id"]),
            ).fetchone()[0]
            if erp_owned:
                problems.append("付款由 ERP 管理，请在 ERP 核对")
        if problems:
            issues.append((row, "、".join(dict.fromkeys(problems))))
        elif row["importable"]:
            accepted.append(source_rows[row_key(row)])
    return accepted, issues, duplicates


def save_run(conn, result: dict) -> dict:
    conn.execute(
        """
        INSERT INTO dingtalk_import_runs(
            run_day, status, batch_id, started_at, finished_at, imported_count, duplicate_count,
            issue_count, processed_sources_json, message
        ) VALUES (
            :run_day, :status, (SELECT id FROM request_batches WHERE id=:batch_id),
            :started_at, :finished_at, :imported_count, :duplicate_count,
            :issue_count, :processed_sources_json, :message
        )
        ON CONFLICT(run_day) DO UPDATE SET
            status=excluded.status, batch_id=excluded.batch_id, started_at=excluded.started_at,
            finished_at=excluded.finished_at, imported_count=excluded.imported_count,
            duplicate_count=excluded.duplicate_count, issue_count=excluded.issue_count,
            processed_sources_json=excluded.processed_sources_json, message=excluded.message
        WHERE dingtalk_import_runs.status != 'succeeded'
        """,
        result,
    )
    return dict(conn.execute("SELECT * FROM dingtalk_import_runs WHERE run_day = ?", (result["run_day"],)).fetchone())


def run_daily_import(at: datetime, *, dry_run: bool = False) -> dict[str, Any]:
    local = at.astimezone(SHANGHAI_TZ)
    day = local.date()
    day_text = day.isoformat()
    with connect() as conn:
        existing = conn.execute("SELECT * FROM dingtalk_import_runs WHERE run_day = ?", (day_text,)).fetchone()
        if existing and existing["status"] == "succeeded" and not dry_run:
            return dict(existing)
        batch = daily_import_batch(conn, day)
        history = conn.execute(
            "SELECT * FROM dingtalk_import_runs WHERE status = 'succeeded' AND run_day < ? ORDER BY run_day DESC",
            (day_text,),
        ).fetchall()
        pending = conn.execute("SELECT * FROM dingtalk_import_issues WHERE resolved_at IS NULL").fetchall()

    result = {
        "run_day": day_text, "batch_id": batch["id"] if batch else None, "started_at": local.isoformat(),
        "finished_at": "", "status": "failed", "imported_count": 0, "duplicate_count": 0, "issue_count": 0,
        "processed_sources_json": "[]", "message": None,
    }

    def finish(conn=None):
        result["finished_at"] = datetime.now(SHANGHAI_TZ).isoformat()
        if dry_run:
            return {**result, "dry_run": True}
        if conn is not None:
            return save_run(conn, result)
        with connect() as status_conn:
            return save_run(status_conn, result)

    if batch is None:
        result["message"] = "请在工作台指定一个当前周草稿作为自动导入批次"
        return finish()
    ready = readiness_by_source(day)
    sources = [source for source in ALLOWED_SOURCE_TYPES if ready.get(source)]
    waiting = "、".join(SOURCE_LABELS[source] for source in ALLOWED_SOURCE_TYPES if source not in sources)
    if waiting and local.time() < LAST_ATTEMPT:
        result.update(status="waiting", message=f"等待钉钉中间表完成更新（{waiting}）")
        return finish()
    if not sources:
        result["message"] = f"钉钉中间表尚无可用的更新结果（{waiting}）"
        return finish()
    if waiting:
        result["message"] = f"待下次同步补查的来源（{waiting}）"
    try:
        rows, open_keys = find_candidates(dict(batch), day, sources, history, pending)
        if dry_run:
            with connect() as conn:
                accepted, issues, duplicates = classify_candidates(conn, rows)
            result.update(status="succeeded", imported_count=len(accepted), duplicate_count=len(duplicates),
                          issue_count=len(issues), processed_sources_json=json.dumps(sources))
            return finish()
        with BatchOperationLease(batch["id"], "external-expense-import", None) as operation, connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current_run = conn.execute("SELECT * FROM dingtalk_import_runs WHERE run_day = ?", (day_text,)).fetchone()
            if current_run and current_run["status"] == "succeeded":
                saved = dict(current_run)
                operation.set_result(saved)
                return saved
            target = daily_import_batch(conn, day)
            if not target or target["id"] != batch["id"] or target["version"] != batch["version"]:
                raise HTTPException(status_code=409, detail="导入期间当前周批次有更新，将重新检查")
            accepted, issues, duplicates = classify_candidates(conn, rows)
            for missing in open_keys - {row_key(row) for row in rows}:
                resolve_import_issue(conn, *missing)
            for row in duplicates:
                resolve_import_issue(conn, *row_key(row))
            for row, reason in issues:
                record_import_issue(conn, row, day=day_text, reason=reason)
            imported = persist_external_expense_rows(
                conn, target, accepted, {}, actor_id=None, actor_role=ROLE_GENERAL_MANAGER, scheduled_day=day_text,
            )
            for skipped in imported["errors"]:
                row = next((item for item in accepted if row_key(item) == row_key(skipped)), None)
                if row:
                    record_import_issue(conn, row, day=day_text, reason="、".join(skipped["messages"]))
            designate_daily_import_batch(conn, target["id"], None)
            result.update(
                status="succeeded", imported_count=imported["imported_rows"],
                duplicate_count=len(duplicates) + imported["duplicate_rows"],
                issue_count=len(issues) + imported["invalid_rows"], processed_sources_json=json.dumps(sources),
            )
            saved = finish(conn)
            operation.set_result(saved)
        return saved
    except (ExternalExpenseError, HTTPException) as exc:
        result.update(status="failed", message=str(exc.detail) if isinstance(exc, HTTPException) else str(exc))
        return finish()
    except sqlite3.Error:
        LOGGER.exception("自动导入无法完成")
        result.update(status="failed", message="保存自动导入结果时数据库出错")
        return finish()


def main() -> int:
    parser = argparse.ArgumentParser(description="每日钉钉请款导入")
    parser.add_argument("--dry-run", action="store_true", help="预览本次结果")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI_TZ)
    if not args.dry_run and not FIRST_ATTEMPT <= now.time() < time(12, 15):
        print(json.dumps({"status": "outside_morning_window"}))
        return 0
    result = run_daily_import(now, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
