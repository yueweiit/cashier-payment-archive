from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from typing import Any

from fastapi import HTTPException

from .batch_operations import BatchOperationLease
from .db import connect
from .dingtalk_import_state import (
    INACTIVE_WORKFLOW, PAID_REVIEW_PREFIX, SHANGHAI_TZ, WAITING_FOR_BATCH, clear_unassigned_imports,
    current_import_issues, daily_import_batch, daily_import_period,
    designate_daily_import_batch, erp_owns_import, import_payment_evidence, payment_event_recorded, record_import_issue,
    import_catch_up, resolve_import_issue, review_workflow, save_import_catch_up, source_process_codes, tracked_import_issues,
    unassigned_import_period,
)
from .external_expenses import (
    ALLOWED_APPROVAL_STATUSES, ALLOWED_SOURCE_TYPES, PROCESS_SOURCE_CODES, SOURCE_LABELS,
    ExternalExpenseError, approval_result_is_disallowed, china_workbench_external_expense_allowed, dingtalk_auto_payment_mode,
    fetch_dingtalk_workflows, fetch_external_expenses, preview_external_expenses,
    source_connection, source_database_config,
)
from .main import (
    ROLE_GENERAL_MANAGER, load_external_expense_preview_rows,
    persist_external_expense_rows,
)
from . import main as workbench


FIRST_ATTEMPT = time(8, 15)
LAST_ATTEMPT = time(11, 55)
INFO_ONLY_WARNING = re.compile(
    r"(?:月结|物流费用支出)包含 [0-9]+ 行付款明细，已按合计金额生成一条请款|服务主体无法匹配预计支付账户，请人工填写"
)
LOGGER = logging.getLogger(__name__)


def readiness_by_source(day: date) -> dict[str, bool]:
    """Read source completion cursors, including days without any new requests."""
    states = dict.fromkeys(ALLOWED_SOURCE_TYPES, False)
    keys = {
        source: {f"oa-updated:process:{code}" for code in source_process_codes(source)}
        for source in ("operation", "purchase")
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
    start: date, end: date, sources: list[str], pending_issues: list, *, retry_issues_only: bool,
) -> tuple[list[dict], set[tuple[str, str]], list[dict]]:

    def in_period(value) -> bool:
        try:
            return start <= date.fromisoformat(str(value or "")) <= end
        except ValueError:
            return False

    open_keys = {row_key(row) for row in pending_issues if row["source_type"] in sources}
    wanted = set(open_keys)
    if not retry_issues_only and start <= end:
        preview = preview_external_expenses(
            date_from=start, date_to=end, source_types=sources, include_applicant_options=False,
        )
        wanted.update(row_key(row) for row in preview["rows"]
                      if row["source_type"] in sources and in_period(row.get("application_date")))
    keys = sorted(wanted)
    active_rows = []
    moved_issues = []
    for offset in range(0, len(keys), 200):
        refetched = fetch_external_expenses([
            {"source_type": kind, "source_id": identity}
            for kind, identity in keys[offset : offset + 200]
        ])
        for row in refetched:
            key = row_key(row)
            if key not in wanted:
                continue
            if not in_period(row.get("application_date")):
                if key in open_keys:
                    moved_issues.append(row)
                    open_keys.remove(key)
                continue
            if (row.get("approval_status") in ALLOWED_APPROVAL_STATUSES
                    and not approval_result_is_disallowed(row.get("approval_result"))
                    and china_workbench_external_expense_allowed(row)):
                active_rows.append(row)
    return active_rows, open_keys - {row_key(row) for row in active_rows}, moved_issues


@dataclass
class ClassifiedExpenses:
    accepted: list[dict] = field(default_factory=list)
    issues: list[tuple[dict, str]] = field(default_factory=list)
    duplicates: list[dict] = field(default_factory=list)
    inactive: list[dict] = field(default_factory=list)
    paid_skips: list[tuple[dict, str]] = field(default_factory=list)
    payments_to_book: set[tuple[str, str]] = field(default_factory=set)


def classify_candidates(
    conn, rows: list[dict], *, workflows: dict[str, list[dict]],
) -> ClassifiedExpenses:
    source_rows = {row_key(row): row for row in rows}
    approval_nos = {row.get("approval_no") for row in rows if row.get("approval_no")}
    # A later mirror refresh may omit an already observed payment comment.
    prior_issues = tracked_import_issues(conn, rows)
    result = ClassifiedExpenses()
    can_book_payments = dingtalk_auto_payment_mode() == "apply"
    for row in load_external_expense_preview_rows(conn, rows):
        if row["duplicate"]:
            result.duplicates.append(row)
            continue
        prior = prior_issues.get(row_key(row))
        prior_paid = prior is not None and prior["reason"].startswith(PAID_REVIEW_PREFIX)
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
        matches = workflows.get(row["approval_no"], [])
        original = source_rows[row_key(row)]
        candidate, workflow_problem = review_workflow(original, matches)
        if workflow_problem == INACTIVE_WORKFLOW and not row.get("source_conflict"):
            result.inactive.append(row)
            continue
        paid, payment_problem = (None, None) if workflow_problem else import_payment_evidence(
            conn, candidate, matches[0], apply_payments=can_book_payments,
        )
        if prior_paid and (not paid or prior["approval_no"] != row["approval_no"]):
            continue
        if payment_problem and not row["errors"]:
            if not prior_paid:
                result.paid_skips.append((row, PAID_REVIEW_PREFIX + paid.reason))
            continue
        if workflow_problem and not problems:
            problems.append(workflow_problem)
        if not problems and row["importable"] and erp_owns_import(conn, original, candidate):
            problems.append("付款由 ERP 管理，请在 ERP 核对")
        if paid and problems and row["importable"] and not related_in_run and not any("关联审批" in p for p in problems):
            if not prior_paid:
                result.paid_skips.append((row, PAID_REVIEW_PREFIX + paid.reason))
        elif problems:
            result.issues.append((row, "、".join(dict.fromkeys(problems))))
        elif row["importable"]:
            result.accepted.append(candidate)
            if paid:
                result.payments_to_book.add((row["approval_no"], paid.event["event_key"]))
    return result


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


def run_daily_import(
    at: datetime, *, dry_run: bool = False, retry_issues_only: bool = False, catch_up_batch_id: int | None = None,
    catch_up_only: bool = False, allow_catch_up: bool = True,
) -> dict[str, Any]:
    local = at.astimezone(SHANGHAI_TZ)
    day = local.date()
    day_text = day.isoformat()
    with connect() as conn:
        existing = conn.execute("SELECT * FROM dingtalk_import_runs WHERE run_day = ?", (day_text,)).fetchone()
        batch = daily_import_batch(conn, day)
        queued = import_catch_up(conn) if batch and allow_catch_up and not (dry_run or retry_issues_only) else None
        catch_up = queued if queued and queued["batch_id"] == batch["id"] and queued["status"] != "succeeded" else None
        if catch_up_only and not catch_up:
            return {"status": "outside_morning_window"}
        if (batch and existing and existing["status"] == "succeeded"
                and not (dry_run or retry_issues_only or catch_up or catch_up_batch_id)):
            return dict(existing)
        if batch is not None:
            period = daily_import_period(conn, batch, day)
            pending = current_import_issues(conn, *period)
        else:
            period = unassigned_import_period(conn, day)
            pending = []

    result = {
        "run_day": day_text, "batch_id": batch["id"] if batch else None, "started_at": local.isoformat(),
        "finished_at": "", "status": "failed", "imported_count": 0, "duplicate_count": 0, "issue_count": 0,
        "processed_sources_json": "[]", "message": None,
    }
    scanned = set()
    if catch_up:
        for field in ("imported_count", "duplicate_count", "issue_count"):
            result[field] = int(catch_up.get(field) or 0)
        if catch_up.get("run_day") == day_text:
            scanned = set(json.loads(catch_up["processed_sources_json"]))
            result["processed_sources_json"] = catch_up["processed_sources_json"]

    def finish(conn=None):
        result["finished_at"] = datetime.now(SHANGHAI_TZ).isoformat()
        if dry_run:
            return {**result, "dry_run": True}
        if retry_issues_only:
            # The original daily receipt is immutable; the batch operation records this targeted retry.
            return {**result, "retry_issues_only": True}
        if conn is None:
            with connect() as status_conn:
                status_conn.execute("BEGIN IMMEDIATE")
                return finish(status_conn)
        if catch_up:
            receipt = {**result, "requested_at": catch_up["requested_at"]}
            latest = import_catch_up(conn)
            if latest == catch_up:
                save_import_catch_up(conn, receipt)
            return receipt
        return save_run(conn, result)

    if catch_up_batch_id is not None and (not batch or batch["id"] != catch_up_batch_id or not catch_up):
        return {**result, "message": "自动导入目标批次已变更，请刷新后查看"}
    if batch is None and retry_issues_only:
        return {**result, "message": "请在工作台指定一个当前周草稿作为自动导入批次"}
    wanted_sources = [s for s in ALLOWED_SOURCE_TYPES if not retry_issues_only or any(r["source_type"] == s for r in pending)]
    if not wanted_sources:
        result.update(status="succeeded")
        return finish()
    ready = readiness_by_source(day)
    sources = [source for source in wanted_sources if source not in scanned and ready.get(source)]
    waiting = "、".join(SOURCE_LABELS[source] for source in wanted_sources if source not in scanned and not ready.get(source))
    if batch is None:
        if existing and existing["batch_id"] is None and existing["status"] != "succeeded":
            scanned = set(json.loads(existing["processed_sources_json"]))
        to_scan = [source for source in sources if source not in scanned or dry_run]
        result.update(status="waiting", message=WAITING_FOR_BATCH if sources or scanned else "等待钉钉中间表完成更新",
                      processed_sources_json=json.dumps(sorted(scanned)))
        if not to_scan:
            return finish()
        try:
            rows, _, _ = find_candidates(*period, to_scan, [], retry_issues_only=False)
            if dry_run:
                return finish()
            with connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if daily_import_batch(conn, day) is None:
                    requests = load_external_expense_preview_rows(conn, rows)
                    clear_unassigned_imports(conn, *period, to_scan)
                    conn.executemany(
                        """INSERT INTO dingtalk_unassigned_requests(source_type, source_id, approval_no, application_date)
                           VALUES (?, ?, ?, ?) ON CONFLICT(source_type, source_id) DO UPDATE SET
                           approval_no=excluded.approval_no, application_date=excluded.application_date""",
                        [(row["source_type"], str(row["source_id"]), row["approval_no"], row["application_date"])
                         for row in requests if row["importable"]],
                    )
                    result["processed_sources_json"] = json.dumps(sorted(scanned | set(to_scan)))
                return finish(conn)
        except (ExternalExpenseError, sqlite3.Error):
            LOGGER.exception("暂时无法读取待归批请款")
            result.update(status="failed", message="暂时无法读取待归批请款")
            return finish()
    if waiting and (not sources if catch_up else local.time() < LAST_ATTEMPT):
        result.update(status="waiting", message=f"等待钉钉中间表完成更新（{waiting}）")
        return finish()
    if not sources:
        result["message"] = f"钉钉中间表尚无可用的更新结果（{waiting}）"
        return finish()
    if waiting:
        result["message"] = f"待下次同步补查的来源（{waiting}）"
    before_import = result.copy()
    try:
        rows, missing_issues, moved_issues = find_candidates(*period, sources, pending, retry_issues_only=retry_issues_only)
        with connect() as conn:
            preview = load_external_expense_preview_rows(conn, rows)
            numbers = {r["approval_no"] for r in preview if r["approval_no"] and not r["duplicate"]}
            if not retry_issues_only and not catch_up:
                numbers.update(workbench.dingtalk_payable_numbers(conn, batch["id"]))
        workflows = defaultdict(list)
        if numbers:
            for workflow in fetch_dingtalk_workflows(sorted(numbers), include_deleted=True):
                workflows[workflow["approval_no"]].append(workflow)
        if dry_run:
            with connect() as conn:
                candidates = classify_candidates(conn, rows, workflows=workflows)
            result.update(status="succeeded", imported_count=len(candidates.accepted), duplicate_count=len(candidates.duplicates),
                          issue_count=len(candidates.issues), processed_sources_json=json.dumps(sources))
            return finish()
        with BatchOperationLease(batch["id"], "external-expense-import", None) as operation, connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            current_run = conn.execute("SELECT * FROM dingtalk_import_runs WHERE run_day = ?", (day_text,)).fetchone()
            if current_run and current_run["status"] == "succeeded" and not (retry_issues_only or catch_up):
                saved = dict(current_run)
                operation.set_result(saved)
                return saved
            target = daily_import_batch(conn, day)
            if (not target or target["id"] != batch["id"] or target["version"] != batch["version"]
                    or daily_import_period(conn, target, day) != period):
                raise HTTPException(status_code=409, detail="导入期间当前周批次有更新，将重新检查")
            if catch_up:
                queued = import_catch_up(conn)
                if not queued or queued["requested_at"] != catch_up["requested_at"]:
                    raise HTTPException(status_code=409, detail="自动导入目标批次已变更，请刷新后查看")
                if queued["status"] == "succeeded":
                    operation.set_result(queued)
                    return queued
                if queued != catch_up:
                    raise HTTPException(status_code=409, detail="本批次补导进度已更新，系统将继续补导")
            if retry_issues_only:
                pending_keys = {row_key(r) for r in current_import_issues(conn, *period)}
                rows = [row for row in rows if row_key(row) in pending_keys]
                missing_issues &= pending_keys
                moved_issues = [row for row in moved_issues if row_key(row) in pending_keys]
            candidates = classify_candidates(conn, rows, workflows=workflows)
            for missing in missing_issues:
                resolve_import_issue(conn, *missing)
            for row in moved_issues:
                conn.execute(
                    """UPDATE dingtalk_import_issues SET application_date = ?
                       WHERE source_type = ? AND source_id = ? AND resolved_at IS NULL""",
                    (row.get("application_date"), *row_key(row)),
                )
            for row in [*candidates.duplicates, *candidates.inactive]:
                resolve_import_issue(conn, *row_key(row))
            for row, reason in candidates.issues:
                record_import_issue(conn, row, day=day_text, reason=reason)
            for row, reason in candidates.paid_skips:
                # Keep the observed payment if the mirror later drops its comment, without opening a finance issue.
                record_import_issue(conn, row, day=day_text, reason=reason)
                resolve_import_issue(conn, *row_key(row))
            imported = persist_external_expense_rows(
                conn, target, candidates.accepted, {}, actor_id=None, actor_role=ROLE_GENERAL_MANAGER, scheduled_day=day_text,
            )
            for skipped in imported["errors"]:
                row = next((item for item in candidates.accepted if row_key(item) == row_key(skipped)), None)
                if row:
                    record_import_issue(conn, row, day=day_text, reason="、".join(skipped["messages"]))
            workbench.reconcile_confirmed_workflow_payments(conn, target["id"], workflows)
            if any(not payment_event_recorded(conn, number, key) for number, key in candidates.payments_to_book):
                raise HTTPException(status_code=409, detail="新增请款未能同时登记已确认的钉钉付款，本次导入已回退")
            if not retry_issues_only:
                designate_daily_import_batch(conn, target["id"], None)
                clear_unassigned_imports(conn, *period, sources)
            result.update(
                status="waiting" if catch_up and waiting else "succeeded",
                imported_count=result["imported_count"] + imported["imported_rows"],
                duplicate_count=result["duplicate_count"] + len(candidates.duplicates) + imported["duplicate_rows"],
                issue_count=result["issue_count"] + len(candidates.issues) + imported["invalid_rows"],
                processed_sources_json=json.dumps([source for source in ALLOWED_SOURCE_TYPES if source in scanned or source in sources]),
            )
            saved = finish(conn)
            operation.set_result(saved)
        return saved
    except (ExternalExpenseError, HTTPException) as exc:
        message = exc.detail if isinstance(exc, HTTPException) else str(exc)
        result = {**before_import, "status": "failed", "message": message.get("message") if isinstance(message, dict) else str(message)}
        return finish()
    except sqlite3.Error:
        LOGGER.exception("自动导入无法完成")
        result = {**before_import, "status": "failed", "message": "保存自动导入结果时数据库出错"}
        return finish()


def main() -> int:
    parser = argparse.ArgumentParser(description="每日钉钉请款导入")
    parser.add_argument("--dry-run", action="store_true", help="预览本次结果")
    parser.add_argument("--retry-issues", action="store_true", help="仅重新检查本期尚未导入的异常来源")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI_TZ)
    outside_morning = not FIRST_ATTEMPT <= now.time() < time(12, 15)
    result = run_daily_import(
        now, dry_run=args.dry_run, retry_issues_only=args.retry_issues,
        catch_up_only=outside_morning and not (args.dry_run or args.retry_issues),
    )
    if (not outside_morning and result.get("requested_at")
            and (result["status"] == "succeeded" or now.time() >= LAST_ATTEMPT)):
        # Keep the regular approval and payment review for existing requests, even
        # if the last morning run had to finish a catch-up first.
        catch_up = result
        result = {**run_daily_import(now, allow_catch_up=False), "catch_up": catch_up}
    print(json.dumps(result, ensure_ascii=False))
    return int(result["status"] == "failed")


if __name__ == "__main__":
    raise SystemExit(main())
