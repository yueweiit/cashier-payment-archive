from datetime import datetime, timedelta
from io import BytesIO

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.app import db, main, scheduled_dingtalk_import as daily
from backend.app.dingtalk_import_state import record_import_issue
from backend.app.external_expenses import SHANGHAI_TZ, ExternalExpenseError, parse_dingtalk_workflow_instance


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "local")
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows",
                        lambda numbers, **kwargs: [workflow(number) for number in numbers])
    monkeypatch.setattr(main, "fetch_dingtalk_workflows",
                        lambda numbers, **kwargs: [workflow(number) for number in numbers])
    with TestClient(main.app) as client:
        assert client.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).status_code == 200
        yield client


def draft(client, name, today, *, start_offset=0, end_offset=7):
    result = client.post("/api/batches", json={
        "name": name,
        "start_date": (today + timedelta(days=start_offset)).isoformat(),
        "end_date": (today + timedelta(days=end_offset)).isoformat(),
    })
    assert result.status_code == 200, result.text
    return result.json()["batch"]


def test_finance_can_designate_the_current_draft_when_dates_overlap(workbench):
    today = datetime.now(SHANGHAI_TZ).date()
    older = draft(workbench, "旧草稿", today, start_offset=-2)
    current = draft(workbench, "本周草稿", today)
    summary = f"/api/batches/{current['id']}/dingtalk-auto-import"
    before = workbench.get(summary)
    assert before.status_code == 200
    assert before.json()["target_batch_id"] is None
    selected = workbench.put(f"{summary}/target")
    assert selected.status_code == 200, selected.text
    assert selected.json()["target_batch_id"] == current["id"]
    assert workbench.get(f"/api/batches/{older['id']}/dingtalk-auto-import").json()["target_batch_id"] == current["id"]


def test_daily_target_follows_a_new_weekly_rollover_and_accepts_manual_selection(workbench):
    today = datetime.now(SHANGHAI_TZ).date()
    older = draft(workbench, "旧草稿", today, start_offset=-2)
    old_summary = f"/api/batches/{older['id']}/dingtalk-auto-import"
    assert workbench.put(f"{old_summary}/target").status_code == 200
    next_week = workbench.post(f"/api/batches/{older['id']}/rollover", json={
        "name": "新草稿", "start_date": today.isoformat(),
        "end_date": (today + timedelta(days=7)).isoformat(), "copy_mode": "unfinished",
    })
    assert next_week.status_code == 200, next_week.text
    assert workbench.get(old_summary).json()["target_batch_id"] == next_week.json()["batch"]["id"]
    assert workbench.put(f"{old_summary}/target").json()["target_batch_id"] == older["id"]


def test_only_open_current_sources_follow_the_selected_target_and_preserve_the_run_audit(workbench, monkeypatch):
    today = datetime(2026, 12, 4, tzinfo=SHANGHAI_TZ).date()
    monkeypatch.setattr(main, "shanghai_today", lambda: today)
    earlier = draft(workbench, "前一批次", today, start_offset=-9, end_offset=-1)
    target = draft(workbench, "本周", today, start_offset=-4)
    overlapping = draft(workbench, "本日开始的新草稿", today)
    url = "/api/dingtalk-auto-import/issues"
    summary = f"/api/batches/{target['id']}/dingtalk-auto-import"
    last_day = today - timedelta(days=1)
    with db.connect() as conn:
        for key, application_day in (
            ("historic", today - timedelta(days=200)), ("valid", last_day), ("also-valid", today),
            ("future", today + timedelta(days=1)), ("imported", today), ("already-paid", last_day),
        ):
            reason = daily.PAID_REVIEW_PREFIX + "已支付" if key == "already-paid" else "归组待核对"
            record_import_issue(conn, expense(key, day=application_day), day=today.isoformat(), reason=reason)
        record_import_issue(conn, {**expense("no-date"), "application_date": None}, day=today.isoformat(), reason="历史")
        conn.execute("""INSERT INTO dingtalk_import_runs(run_day, batch_id, status, started_at, finished_at, issue_count)
                        VALUES (?, ?, 'succeeded', ?, ?, 44)""",
                     (today.isoformat(), target["id"], today.isoformat(), today.isoformat()))
    assert workbench.post(f"/api/batches/{earlier['id']}/requests", json={
        "dingding_id": "DAILY-imported", "amount": 100, "source_sheet": "悦为智能",
    }).status_code == 200
    assert workbench.get(url).json()["issues"] == []
    selected = workbench.put(f"{summary}/target").json()
    assert selected["open_issue_count"] == 2
    assert selected["latest_run"]["issue_count"] == 2
    for suffix in ("", f"?batch_id={target['id']}"):
        assert {row["source_id"] for row in workbench.get(url + suffix).json()["issues"]} == {"valid", "also-valid"}
    assert workbench.get(f"{url}?batch_id={overlapping['id']}").json()["issues"] == []
    other_summary = f"/api/batches/{overlapping['id']}/dingtalk-auto-import"
    assert workbench.get(other_summary).json()["latest_run"] is None
    assert workbench.put(f"{other_summary}/target").json()["open_issue_count"] == 1
    switched = workbench.get(summary).json()
    assert switched["latest_run"] is None and switched["open_issue_count"] == 0
    assert [row["source_id"] for row in workbench.get(url).json()["issues"]] == ["also-valid"]
    assert workbench.get(url + "?batch_id=999999").status_code == 404
    with db.connect() as conn:
        assert conn.execute("SELECT issue_count FROM dingtalk_import_runs").fetchone()[0] == 44
        assert conn.execute("SELECT COUNT(*) FROM dingtalk_import_issues WHERE resolved_at IS NULL").fetchone()[0] == 7


def expense(source_id, *, warnings=None, day=None):
    approval_no = f"DAILY-{source_id}"
    application_date = (day or datetime.now(SHANGHAI_TZ).date()).isoformat()
    return {
        "source_type": "operation", "source_id": str(source_id), "approval_no": approval_no,
        "approval_status": "RUNNING", "approval_result": "", "execution_region": "中国",
        "application_date": application_date, "amount": 100.0, "currency": "CNY",
        "warnings": warnings or [], "errors": [], "related_approval_nos": [],
        "request_data": {
            "dingding_id": approval_no, "applicant": "测试员工", "summary": "定时请款",
            "amount": 100.0, "currency": "CNY", "source_sheet": "悦为智能", "payee_name": "测试收款方",
            "raw_extra": {"external_source": {
                "system": "dingtalk_expense_database", "source_type": "operation",
                "source_id": str(source_id), "approval_no": approval_no,
                "application_date": application_date,
                "approval_status": "RUNNING", "execution_region": "中国", "service_subject": "悦为智能",
            }},
        },
    }


def workflow(number, *, payment_comment="", cashier_approved=True, **fields):
    operations = [{
        "type": "EXECUTE_TASK_NORMAL",
        "activityId": "cashier" if cashier_approved else "finance",
        "showName": "CN 出纳Cajero" if cashier_approved else "财务审核",
        "userId": "cashier", "result": "AGREE", "date": "2026-12-04T08:00:00+08:00",
    }]
    if payment_comment:
        operations.append({
            "type": "ADD_REMARK", "userId": "cashier", "showName": "评论", "remark": payment_comment,
            "date": "2026-12-04T08:02:00+08:00",
        })
    if cashier_approved:
        fields.setdefault("tasks", [{
            "taskId": "cashier-task", "activityId": "cashier", "status": "COMPLETED", "result": "AGREE", "userId": "cashier",
        }])
    return parse_dingtalk_workflow_instance({
        "approval_no": number, "corp_id": "test-corp", "process_instance_id": f"instance-{number}",
        "process_code": "operation-template", "status": "RUNNING", "operation_records": operations, **fields,
    }, {"cashier": "出纳"})


def ready_expenses(monkeypatch, rows):
    monkeypatch.setattr(daily, "readiness_by_source", lambda day: dict.fromkeys(daily.ALLOWED_SOURCE_TYPES, True))
    monkeypatch.setattr(daily, "preview_external_expenses", lambda **kwargs: {"rows": rows})
    def refetch(keys):
        wanted = {daily.row_key(key) for key in keys}
        return [row for row in rows if daily.row_key(row) in wanted]

    monkeypatch.setattr(daily, "fetch_external_expenses", refetch)


def test_no_weekly_draft_keeps_orders_searchable_and_designation_backfills_once(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=11, minute=55)
    today = now.date()
    first = today - timedelta(days=5)
    previous = draft(workbench, "上期草稿", today, start_offset=-12, end_offset=-6)
    orders = [expense("missing-a", day=first), expense("missing-b", day=today)]
    older = expense("older", day=first - timedelta(days=1))
    ready_expenses(monkeypatch, [older, *orders])
    waiting = daily.run_daily_import(now)
    assert waiting["status"] == "waiting"
    assert waiting["batch_id"] is None
    summary = workbench.get("/api/dingtalk-auto-import")
    assert summary.status_code == 200, summary.text
    assert summary.json()["unassigned_count"] == 2
    assert summary.json()["latest_run"]["status"] == "waiting"
    listing = "/api/dingtalk-auto-import/unassigned"
    assert {entry["approval_no"] for entry in workbench.get(listing).json()["requests"]} == {
        item["approval_no"] for item in orders
    }
    assert [entry["approval_no"] for entry in workbench.get(listing, params={"approval_no": "DAILY-missing-a"}).json()["requests"]] == [
        orders[0]["approval_no"]
    ]
    assert workbench.get(f"/api/batches/{previous['id']}/requests").json()["requests"] == []

    target = draft(workbench, "下午指定的新一期", today, start_offset=-5)
    url = f"/api/batches/{target['id']}/dingtalk-auto-import/target"
    for added in (2, 0):
        response = workbench.put(url)
        assert response.status_code == 200, response.text
        assert response.json()["catch_up"]["imported_count"] == added
        assert workbench.get(listing).json()["requests"] == []
    assert daily.run_daily_import(now)["imported_count"] == 0
    requests = workbench.get(f"/api/batches/{target['id']}/requests").json()["requests"]
    assert {row["dingding_id"] for row in requests} == {item["approval_no"] for item in orders}
    assert len(requests) == 2


def test_catch_up_retries_after_hours_and_preserves_the_daily_receipt(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=16, minute=15)
    batch = draft(workbench, "下午才指定的草稿", now.date())
    item = expense("retry", day=now.date())
    ready_expenses(monkeypatch, [item])
    def unreachable(**query):
        raise ExternalExpenseError("中间表暂不可读")
    monkeypatch.setattr(daily, "preview_external_expenses", unreachable)
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO dingtalk_import_runs(run_day, batch_id, status, started_at, finished_at)
               VALUES (?, ?, 'succeeded', ?, ?)""",
            (now.date().isoformat(), batch["id"], now.isoformat(), now.isoformat()),
        )
    url = f"/api/batches/{batch['id']}/dingtalk-auto-import"
    response = workbench.put(url + "/target")
    assert response.json()["catch_up"]["status"] == "failed"
    ready_expenses(monkeypatch, [item])
    result = daily.run_daily_import(now, catch_up_only=True)
    assert result["status"] == "succeeded" and result["imported_count"] == 1
    assert daily.run_daily_import(now, catch_up_only=True)["status"] == "outside_morning_window"
    with db.connect() as conn:
        assert conn.execute("SELECT imported_count FROM dingtalk_import_runs").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM payment_requests").fetchone()[0] == 1


def test_catch_up_keeps_waiting_for_sources_that_are_not_ready(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ)
    batch = draft(workbench, "分批更新的来源", now.date())
    operation, purchase = [expense(key, day=now.date()) for key in ("ready", "later")]
    purchase["source_type"] = "purchase"
    purchase["request_data"]["raw_extra"]["external_source"]["source_type"] = "purchase"
    ready_expenses(monkeypatch, [operation, purchase])
    ready = dict.fromkeys(daily.ALLOWED_SOURCE_TYPES, True)
    ready["purchase"] = False
    monkeypatch.setattr(daily, "readiness_by_source", lambda day: ready)
    result = workbench.put(f"/api/batches/{batch['id']}/dingtalk-auto-import/target").json()["catch_up"]
    assert (result["status"], result["imported_count"]) == ("waiting", 1)
    assert "采购支出" in result["message"]
    ready["purchase"] = True
    result = daily.run_daily_import(now, catch_up_only=True)
    assert (result["status"], result["imported_count"]) == ("succeeded", 2)
    assert result["duplicate_count"] == 0
    rows = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert {row["dingding_id"] for row in rows} == {"DAILY-ready", "DAILY-later"}


def test_last_morning_run_finishes_catch_up_and_still_checks_existing_payments(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=11, minute=55)
    class ImportClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(daily, "datetime", ImportClock)
    monkeypatch.setattr("sys.argv", ["scheduled_dingtalk_import"])
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    batch = draft(workbench, "上午最后补导", now.date())
    existing = expense("current", day=now.date())
    number = existing["approval_no"]
    existing["request_data"]["raw_extra"]["external_source"]["workflow_process_instance_id"] = f"instance-{number}"
    assert workbench.post(f"/api/batches/{batch['id']}/requests", json=existing["request_data"]).is_success
    ready_expenses(monkeypatch, [])
    with db.connect() as conn:
        daily.save_import_catch_up(conn, {"batch_id": batch["id"], "status": "waiting", "requested_at": now.isoformat()})
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        workflow(no, payment_comment="已支付100元") for no in numbers
    ])
    assert daily.main() == 0
    with db.connect() as conn:
        assert conn.execute("SELECT status FROM dingtalk_import_runs").fetchone()[0] == "succeeded"
        assert conn.execute("SELECT amount FROM payment_records").fetchone()[0] == 100


def test_approved_cashier_is_required_to_automatically_book_a_new_request(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=8, minute=15)
    batch = draft(workbench, "待出纳审批", now.date())
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    payable = expense("pending-cashier", day=now.date())
    ready_expenses(monkeypatch, [payable])
    number = payable["approval_no"]
    flow = workflow(number, payment_comment="已支付100元", cashier_approved=False, tasks=[{
        "activityId": "cashier", "status": "RUNNING", "activityName": "CN 出纳Cajero",
    }])
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [flow])
    result = daily.run_daily_import(now)
    assert result["imported_count"] == 1
    with db.connect() as conn:
        row = conn.execute("SELECT id,paid_amount FROM payment_requests WHERE dingding_id=?", (number,)).fetchone()
        assert row["paid_amount"] == 0
        request_id = row["id"]
        assert not main.reconcile_confirmed_workflow_payments(conn, batch["id"], {number: [flow]})

    flow["current_tasks"] = []
    flow["events"].append({**flow["events"][0], "event_key": "cashier-approved",
        "activity_id": "cashier", "stage_name": "CN 出纳Cajero"})
    with db.connect() as conn:
        assert not main.reconcile_confirmed_workflow_payments(conn, batch["id"], {number: [flow]})
        flow["task_results"].append({
            "activity_id": "cashier", "status": "COMPLETED", "result": "AGREE", "assignee_ids": ["cashier"],
        })
        assert set(main.reconcile_confirmed_workflow_payments(conn, batch["id"], {number: [flow]})) == {request_id}
        assert not main.reconcile_confirmed_workflow_payments(conn, batch["id"], {number: [flow]})
        payment, = conn.execute("SELECT amount FROM payment_records WHERE request_id=?", (request_id,))
        assert payment["amount"] == 100


def test_daily_import_is_idempotent_and_preserves_finance_review(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=8, minute=15)
    batch = draft(workbench, "本周草稿", now.date())
    related = expense(3)
    related["related_approval_nos"] = ["DAILY-1"]
    rows = [expense(1), expense(2, warnings=["缺少收款信息"]), related]
    source_calls = []

    def preview(**kwargs):
        source_calls.append(kwargs)
        return {"rows": rows}

    ready = {kind: True for kind in daily.ALLOWED_SOURCE_TYPES}
    ready["monthly"] = False
    monkeypatch.setattr(daily, "readiness_by_source", lambda day: ready)
    monkeypatch.setattr(daily, "preview_external_expenses", preview)
    monkeypatch.setattr(daily, "fetch_external_expenses", lambda keys: [r for r in rows if any(k["source_id"] == r["source_id"] for k in keys)])

    assert daily.run_daily_import(now)["status"] == "waiting"
    assert not source_calls
    ready["monthly"] = True
    dry = daily.run_daily_import(now, dry_run=True)
    assert dry["imported_count"] == 1
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []
    saved = daily.run_daily_import(now)
    assert (saved["status"], saved["imported_count"], saved["issue_count"]) == ("succeeded", 1, 2)
    assert daily.run_daily_import(now) == saved
    assert len(source_calls) == 2

    base = f"/api/batches/{batch['id']}"
    recorded, = workbench.get(f"{base}/requests").json()["requests"]
    assert recorded["dingtalk_auto_import_day"] == now.date().isoformat()
    assert recorded["dingtalk_review_pending"] is True
    assert recorded["payment_count"] == 0
    assert [issue["approval_no"] for issue in workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]] == ["DAILY-2", "DAILY-3"]
    review_endpoint = f"{base}/requests/{recorded['id']}/dingtalk-review"
    review = workbench.post(review_endpoint)
    assert review.status_code == 200
    assert workbench.post(review_endpoint).json() == review.json()
    updated, = workbench.get(f"{base}/requests").json()["requests"]
    assert updated["dingtalk_review_pending"] is False
    assert updated["payment_count"] == 0


def test_last_morning_attempt_imports_ready_sources_and_reports_the_unavailable_one(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=11, minute=55)
    batch = draft(workbench, "本周草稿", now.date())

    def preview(*, source_types, **kwargs):
        assert source_types == ["operation", "purchase", "logistics"]
        return {"rows": []}

    monkeypatch.setattr(daily, "readiness_by_source", lambda day: {kind: kind != "monthly" for kind in daily.ALLOWED_SOURCE_TYPES})
    monkeypatch.setattr(daily, "preview_external_expenses", preview)
    outcome = daily.run_daily_import(now)
    assert outcome["status"] == "succeeded"
    assert outcome["imported_count"] == 0 and outcome["batch_id"] == batch["id"]
    assert "月结付款" in outcome["message"]


def test_expense_already_claimed_by_erp_does_not_block_other_rows(workbench, monkeypatch):
    now = datetime.now(SHANGHAI_TZ).replace(hour=8, minute=15)
    batch = draft(workbench, "本周草稿", now.date())
    rows = [expense(1), expense(2)]
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO erp_operating_expense_ownership(
                external_source_id, corp_id, process_instance_id, approval_no, source_sheet, owner,
                actor_fingerprint, takeover_request_id, claim_token, claimed_at, history_fingerprint, snapshot_json
            ) VALUES ('claimed-source', 'company', 'process-instance', 'DAILY-1', '悦为智能',
                'deeplinkerp', 'erp', 'takeover', 'token', ?, 'history', '{}')
            """,
            (now.isoformat(),),
        )
    monkeypatch.setattr(daily, "readiness_by_source", lambda day: {kind: True for kind in daily.ALLOWED_SOURCE_TYPES})
    monkeypatch.setattr(daily, "preview_external_expenses", lambda **kwargs: {"rows": rows})
    monkeypatch.setattr(daily, "fetch_external_expenses", lambda keys: rows)
    outcome = daily.run_daily_import(now)
    assert outcome["status"] == "succeeded" and outcome["imported_count"] == 1
    only, = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert only["dingding_id"] == "DAILY-2"
    issue, = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    assert issue["approval_no"] == "DAILY-1" and "ERP" in issue["reason"]


def test_daily_import_uses_application_date_on_discovery_and_refetch_and_preserves_old_issues(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    day = now.date()
    monkeypatch.setattr(main, "shanghai_today", lambda: day)
    start = day - timedelta(days=3)
    past = start - timedelta(days=1)
    future = day + timedelta(days=1)
    batch = draft(workbench, "十二月第一周", day, start_offset=-3)
    current = [expense("start", day=start), expense("today", day=day)]
    recently_updated = expense("historic", day=past)
    later = expense("future", day=future)
    missing_date = {**expense("undated", day=day), "application_date": None}
    current_preview = expense("changed-since-preview", day=day)
    corrected = expense("changed-since-preview", day=past)
    old_issue = expense("open-history", day=past)
    current_issue = expense("open-corrected", day=day)
    corrected_issue = expense("open-corrected", day=future)
    with db.connect() as conn:
        yesterday = (now - timedelta(days=1)).isoformat()
        conn.execute("""INSERT INTO dingtalk_import_runs(run_day, status, started_at, finished_at, processed_sources_json)
                        VALUES (?, 'succeeded', ?, ?, '["operation"]')""", (yesterday[:10], yesterday, yesterday))
        for item in (old_issue, current_issue):
            record_import_issue(conn, item, day=start.isoformat(), reason="收款信息待核对")
    ready_expenses(monkeypatch, [*current, recently_updated, later, missing_date, corrected, old_issue, corrected_issue])
    queries = []

    def preview(**query):
        queries.append(query)
        return {"rows": [*current, recently_updated, later, missing_date, current_preview]}

    monkeypatch.setattr(daily, "preview_external_expenses", preview)
    report = daily.run_daily_import(now)
    assert (report["status"], report["imported_count"], report["issue_count"]) == ("succeeded", 2, 0)
    assert [(q["date_from"], q["date_to"], q.get("updated_since")) for q in queries] == [(start, day, None)]
    recorded = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert {row["dingding_id"] for row in recorded} == {row["approval_no"] for row in current}
    unresolved = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    assert unresolved == []
    with db.connect() as conn:
        preserved = conn.execute("SELECT source_id, application_date FROM dingtalk_import_issues").fetchall()
        assert dict(preserved) == {"open-history": past.isoformat(), "open-corrected": future.isoformat()}
    monkeypatch.setattr(main, "shanghai_today", lambda: future)
    assert [row["source_id"] for row in workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]] == ["open-corrected"]


@pytest.mark.parametrize("kind", daily.ALLOWED_SOURCE_TYPES)
def test_new_eligible_paid_source_imports_as_paid_and_missing_workflows_can_retry(workbench, monkeypatch, kind):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    batch = draft(workbench, "核对全额付款", now.date())
    monkeypatch.setattr(main, "shanghai_today", now.date)
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    paid, unpaid, delayed = [expense(key, day=now.date()) for key in ("paid", "approved", "delayed")]
    rows = [paid, unpaid, delayed]
    process_code = daily.PROCESS_SOURCE_CODES.get(kind, f"{kind}-template")
    monkeypatch.setenv(f"PAYMENT_DINGTALK_{kind.upper()}_PROCESS_CODES", process_code)
    monkeypatch.setenv("PAYMENT_DINGTALK_OA_CORP_ID", "test-corp")
    for row in rows:
        row["source_type"] = kind
        row["request_data"]["raw_extra"]["external_source"]["source_type"] = kind

    def matching_workflow(row, **fields):
        return workflow(row["approval_no"], process_code=process_code, **fields)

    ready_expenses(monkeypatch, rows)
    upstream = {
        paid["approval_no"]: matching_workflow(paid, payment_comment="已支付100元"),
        unpaid["approval_no"]: matching_workflow(unpaid),
    }
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows",
                        lambda numbers, **kwargs: [upstream[n] for n in numbers if n in upstream])
    dry = daily.run_daily_import(now, dry_run=True)
    assert (dry["imported_count"], dry["issue_count"]) == (2, 1)
    assert workbench.get("/api/dingtalk-auto-import/issues").json()["issues"] == []
    result = daily.run_daily_import(now)
    assert (result["status"], result["imported_count"], result["issue_count"]) == ("succeeded", 2, 1)
    issues = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    reasons = {issue["source_id"]: issue["reason"] for issue in issues}
    assert set(reasons) == {"delayed"} and "流程" in reasons["delayed"]
    requests = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    by_number = {row["dingding_id"]: row for row in requests}
    assert by_number[paid["approval_no"]]["payment_count"] == 1
    stored = by_number[unpaid["approval_no"]]
    assert stored["payment_count"] == 0
    source = stored["raw_extra"]["external_source"]
    assert source["workflow_process_instance_id"] == f"instance-{unpaid['approval_no']}"
    assert source["corp_id"] == "test-corp"

    # A refreshed mirror can lose an old comment. The booked payment remains in its original request.
    upstream[paid["approval_no"]] = matching_workflow(paid)
    upstream[delayed["approval_no"]] = matching_workflow(delayed)
    second = daily.run_daily_import(now + timedelta(days=1))
    assert (second["imported_count"], second["duplicate_count"], second["issue_count"]) == (1, 2, 0)
    assert workbench.get("/api/dingtalk-auto-import/issues").json()["issues"] == []


def test_workflow_identity_conflicts_and_inactive_instances_require_review(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(main, "shanghai_today", now.date)
    batch = draft(workbench, "身份与状态核对", now.date())
    variations = {
        "changed-instance": {"process_instance_id": "other-instance"},
        "changed-corp": {"corp_id": "other-corp"},
        "ambiguous": {"ambiguous_instance_identity": True},
        "template": {"process_code": "different-process"},
        "operation-template-mismatch": {"process_code": "purchase-template"},
        "rejected": {"status": "COMPLETED", "result": "refuse"},
        "deleted": {"status": "DELETED"},
    }
    rows = [expense(key, day=now.date()) for key in variations]
    for row in rows:
        row["request_data"]["raw_extra"]["external_source"].update(
            corp_id="test-corp", process_instance_id=f"instance-{row['approval_no']}", process_code="operation-template",
        )
        if row["source_id"] == "operation-template-mismatch":
            del row["request_data"]["raw_extra"]["external_source"]["process_code"]
    monkeypatch.setenv("PAYMENT_DINGTALK_OPERATION_PROCESS_CODES", "operation-template")
    ready_expenses(monkeypatch, rows)

    def fetch_workflows(numbers, *, include_deleted=False):
        assert include_deleted
        return [{**workflow(row["approval_no"]), **variations[row["source_id"]]} for row in rows]

    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", fetch_workflows)
    report = daily.run_daily_import(now)
    actionable = set(variations) - {"rejected", "deleted"}
    assert (report["status"], report["imported_count"], report["issue_count"]) == ("succeeded", 0, len(actionable))
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []
    issues = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    assert {issue["source_id"] for issue in issues} == actionable


def test_upstream_outage_keeps_run_retryable_without_creating_requests(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    batch = draft(workbench, "重试", now.date())
    row = expense("retry", day=now.date())
    ready_expenses(monkeypatch, [row])

    def offline(numbers, **kwargs):
        raise ExternalExpenseError("上游审批流程连接中断")

    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", offline)
    unavailable = daily.run_daily_import(now)
    assert unavailable["status"] == "failed" and "上游审批流程连接中断" in unavailable["message"]
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [workflow(row["approval_no"])])
    retried = daily.run_daily_import(now + timedelta(minutes=10))
    assert (retried["status"], retried["imported_count"], retried["issue_count"]) == ("succeeded", 1, 0)


def test_global_duplicates_are_rechecked_after_upstream_query_outside_write_transaction(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    earlier_batch = draft(workbench, "历史草稿", now.date(), start_offset=-15, end_offset=-9)
    target = draft(workbench, "本周草稿", now.date())
    earlier, concurrent = [expense(key, day=now.date()) for key in ("already-present", "concurrent")]
    with db.connect() as conn:
        main.persist_external_expense_rows(conn, earlier_batch, [earlier], {},
                                           actor_id=1, actor_role=main.ROLE_GENERAL_MANAGER)
    ready_expenses(monkeypatch, [earlier, concurrent])
    queried = []

    def fetch_workflows(numbers, **kwargs):
        queried.extend(numbers)
        with db.connect() as conn:
            conn.execute("PRAGMA busy_timeout = 0")
            conn.execute("BEGIN IMMEDIATE")
            main.persist_external_expense_rows(conn, earlier_batch, [concurrent], {},
                                               actor_id=1, actor_role=main.ROLE_GENERAL_MANAGER)
        return [workflow(number) for number in numbers]

    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", fetch_workflows)
    report = daily.run_daily_import(now)
    assert (report["status"], report["imported_count"], report["duplicate_count"]) == ("succeeded", 0, 2)
    assert queried == [concurrent["approval_no"]]
    assert workbench.get(f"/api/batches/{target['id']}/requests").json()["requests"] == []


def test_verified_workflow_identity_also_checks_erp_ownership_when_business_number_changed(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(main, "shanghai_today", now.date)
    batch = draft(workbench, "ERP 已接管", now.date())
    row = expense("new-number", day=now.date())
    ready_expenses(monkeypatch, [row])
    with db.connect() as conn:
        conn.execute("""
            INSERT INTO erp_operating_expense_ownership(external_source_id, corp_id, process_instance_id, approval_no,
                source_sheet, owner, actor_fingerprint, takeover_request_id, claim_token, claimed_at,
                history_fingerprint, snapshot_json)
            VALUES ('old-source', 'test-corp', ?, 'old-number', '悦为智能', 'deeplinkerp', 'erp', 'claim', 'token',
                    ?, 'history', '{}')""", (f"instance-{row['approval_no']}", now.isoformat()))
    report = daily.run_daily_import(now)
    assert (report["status"], report["imported_count"], report["issue_count"]) == ("succeeded", 0, 1)
    issue, = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    assert "ERP" in issue["reason"]
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []


def test_paid_issue_cannot_reenter_the_schedule_by_a_changed_business_number_or_source_id(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    batch = draft(workbench, "原单号与来源核对", now.date())
    original = expense("original", day=now.date(), warnings=["缺少收款信息"])
    rows = [original]
    ready_expenses(monkeypatch, rows)
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        workflow(number, payment_comment="已支付100元") for number in numbers
    ])
    skipped = daily.run_daily_import(now)
    assert (skipped["imported_count"], skipped["issue_count"]) == (0, 0)

    # One corrected mirror keeps its source key. A replacement record then reuses the original business number.
    changed = {**expense("revised", day=now.date()), "source_id": original["source_id"]}
    rows[:] = [changed]
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [workflow(n) for n in numbers])
    corrected = daily.run_daily_import(now + timedelta(days=1))
    assert (corrected["imported_count"], corrected["issue_count"]) == (0, 0)
    rows[:] = [{**original, "source_id": "replacement"}]
    replaced = daily.run_daily_import(now + timedelta(days=2))
    assert (replaced["imported_count"], replaced["issue_count"]) == (0, 0)
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []


def test_imported_source_with_corrected_number_cannot_create_a_second_unpaid_request(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(main, "shanghai_today", now.date)
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    batch = draft(workbench, "原始来源去重", now.date())
    original = expense("722", day=now.date())
    # Production sources carry their table and record id; legacy snapshots may carry source_type/source_id.
    source = original["request_data"]["raw_extra"]["external_source"]
    source["record_id"] = source.pop("source_id")
    source["table"] = "approval_expense_operation"
    del source["source_type"]
    rows = [original]
    ready_expenses(monkeypatch, rows)
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        workflow(number, payment_comment="已支付100元") for number in numbers
    ])
    assert daily.run_daily_import(now)["imported_count"] == 1
    corrected = expense("new-number", day=now.date())
    corrected["source_id"] = original["source_id"]
    corrected["request_data"]["raw_extra"]["external_source"]["source_id"] = original["source_id"]
    rows[:] = [corrected]
    with db.connect() as conn:
        record_import_issue(conn, corrected, day=now.date().isoformat(), reason="旧系统遗留异常")
    assert workbench.get("/api/dingtalk-auto-import/issues").json()["issues"] == []
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [workflow(n) for n in numbers])
    result = daily.run_daily_import(now + timedelta(days=1))
    assert (result["imported_count"], result["duplicate_count"], result["issue_count"]) == (0, 1, 0)
    saved, = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert saved["dingding_id"] == original["approval_no"] and saved["payment_count"] == 1


def test_prior_paid_receipt_cannot_create_a_new_unpaid_request_or_block_other_candidates(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    batch = draft(workbench, "已登记的付款", now.date())
    recorded = expense("recorded", day=now.date())
    ordinary = expense("ordinary", day=now.date())
    paid = workflow(recorded["approval_no"], payment_comment="已支付100元")
    receipt = next(e for e in paid["events"] if e.get("comment") == "已支付100元")
    with db.connect() as conn:
        db.write_audit(conn, None, "payment.auto_create_from_dingtalk", "payment_record",
                       new_value={"approval_no": recorded["approval_no"], "event_key": receipt["event_key"]})
    ready_expenses(monkeypatch, [recorded, ordinary])
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [paid, workflow(ordinary["approval_no"])])
    for trial in (True, False):
        result = daily.run_daily_import(now, dry_run=trial)
        assert (result["status"], result["imported_count"], result["issue_count"]) == ("succeeded", 1, 0)
    saved, = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert saved["dingding_id"] == ordinary["approval_no"]


def test_new_paid_request_is_rolled_back_if_its_settlement_was_not_booked(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    batch = draft(workbench, "已付原子入账", now.date())
    paid = expense("not-booked", day=now.date())
    ready_expenses(monkeypatch, [paid])
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        workflow(paid["approval_no"], payment_comment="已支付100元")
    ])
    monkeypatch.setattr(main, "reconcile_confirmed_workflow_payments", lambda *args: {})
    failed = daily.run_daily_import(now)
    assert failed["status"] == "failed" and failed["imported_count"] == 0
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []


def test_finance_can_still_find_and_manually_import_a_historical_issue(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    batch = draft(workbench, "手工历史查询", now.date())
    historical = expense(189, day=now.date() - timedelta(days=45))
    ready_expenses(monkeypatch, [historical])
    with db.connect() as conn:
        record_import_issue(conn, historical, day=now.date().isoformat(), reason="请财务核对收款人")
    assert daily.run_daily_import(now)["imported_count"] == 0

    def preview(**query):
        assert query["approval_no"] == historical["approval_no"]
        assert query["date_from"] is None and query["date_to"] is None
        return {"rows": [historical], "applicant_options": []}

    monkeypatch.setattr(main, "preview_external_expenses", preview)
    found = workbench.post("/api/external-expenses/preview", json={
        "approval_no": historical["approval_no"], "batch_id": batch["id"],
    })
    assert found.status_code == 200
    assert found.json()["rows"][0]["importable"]
    monkeypatch.setattr(main, "fetch_external_expenses", lambda items: [historical])
    imported = workbench.post(f"/api/batches/{batch['id']}/imports/external-expenses", json={
        "items": [{"source_type": historical["source_type"], "source_id": historical["source_id"]}],
    })
    assert imported.status_code == 200, imported.text
    assert imported.json()["imported_rows"] == 1
    request, = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert request["dingtalk_auto_import_day"] is None and request["payment_count"] == 0
    assert workbench.get("/api/dingtalk-auto-import/issues").json()["issues"] == []


def test_exact_source_preview_can_locate_a_corrected_issue_without_exposing_mexico(workbench, monkeypatch):
    today = datetime.now(SHANGHAI_TZ).date()
    batch = draft(workbench, "原始来源定位", today)
    updated = expense(19, day=today)
    updated["approval_no"] = "corrected-number"
    keys = []

    def refetch(items):
        keys.extend(items)
        return [updated]

    monkeypatch.setattr(main, "fetch_external_expenses", refetch)
    monkeypatch.setattr(main, "preview_external_expenses", lambda **kwargs: pytest.fail("精确查单不应扫描其他来源"))
    url = "/api/external-expenses/preview"
    query = {"batch_id": batch["id"], "source_id": "19", "source_types": ["operation"]}
    response = workbench.post(url, json=query)
    assert response.status_code == 200, response.text
    found, = response.json()["rows"]
    assert found["approval_no"] == "corrected-number" and keys == [{"source_type": "operation", "source_id": "19"}]
    updated["request_data"]["raw_extra"]["external_source"]["execution_region"] = "墨西哥"
    assert workbench.post(url, json=query).json()["all_rows"] == []
    for invalid in ({"source_id": "abc"}, {"source_types": ["operation", "purchase"]}):
        assert workbench.post(url, json={**query, **invalid}).status_code == 400
    with db.connect() as conn:
        conn.execute("UPDATE users SET role='business' WHERE id=1")
    assert workbench.post(url, json=query).status_code == 403
    assert workbench.get("/api/dingtalk-auto-import/issues", params={"batch_id": batch["id"]}).status_code == 403


def test_manual_source_preview_and_commit_dedupe_by_type_id_and_known_corp(workbench, monkeypatch):
    today = datetime.now(SHANGHAI_TZ).date()
    old = draft(workbench, "原始记录", today, start_offset=-9, end_offset=-2)
    target = draft(workbench, "当前", today)
    source = expense(4)
    original = source["request_data"]["raw_extra"]["external_source"]
    original.update(corp_id="corp-A", table="approval_expense_operation", record_id="4")
    del original["source_type"], original["source_id"]
    with db.connect() as conn:
        main.persist_external_expense_rows(conn, old, [source], {}, actor_id=1, actor_role=main.ROLE_GENERAL_MANAGER)
    corrected = expense(4)
    corrected["approval_no"] = corrected["request_data"]["dingding_id"] = "RENUMBERED"
    corrected_source = corrected["request_data"]["raw_extra"]["external_source"]
    corrected_source.update(corp_id="corp-A", approval_no="RENUMBERED")
    monkeypatch.setattr(main, "fetch_external_expenses", lambda items: [corrected])
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        workflow(no, corp_id=corrected_source["corp_id"]) for no in numbers
    ])
    key = {"source_type": "operation", "source_id": "4"}
    query = {"batch_id": target["id"], "source_types": ["operation"], "source_id": "4"}
    found, = workbench.post("/api/external-expenses/preview", json=query).json()["rows"]
    assert not found["importable"] and found["duplicate"]["batch_id"] == old["id"]
    imported = workbench.post(f"/api/batches/{target['id']}/imports/external-expenses", json={"items": [key]}).json()
    assert (imported["duplicate_rows"], imported["imported_rows"]) == (1, 0)
    corrected_source["corp_id"] = "corp-B"
    assert workbench.post("/api/external-expenses/preview", json=query).json()["rows"][0]["importable"]
    corrected["source_type"] = corrected_source["source_type"] = "purchase"
    corrected_source["corp_id"] = "corp-A"
    assert workbench.post("/api/external-expenses/preview", json={**query, "source_types": ["purchase"]}).json()["rows"][0]["importable"]


def test_manual_historical_issue_requires_its_own_workflow_and_books_confirmed_payment(workbench, monkeypatch):
    today = datetime.now(SHANGHAI_TZ).date()
    target = draft(workbench, "手工补原审批", today)
    historical = expense(79, day=today - timedelta(days=90))
    data = historical["request_data"]
    data["source_sheet"] = "未知公司"
    data["raw_extra"]["external_source"].update(service_subject="", process_instance_id="instance-DAILY-79")
    with db.connect() as conn:
        record_import_issue(conn, historical, day=today.isoformat(), reason="无法确认公司归组")
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_external_expenses", lambda keys: [historical])
    paid = workflow(historical["approval_no"], payment_comment="已支付100元")
    matches = [{**paid, "process_instance_id": "wrong-instance"}]
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: matches)
    url = f"/api/batches/{target['id']}/imports/external-expenses"
    payload = {"items": [{"source_type": "operation", "source_id": "79", "workbench_sheet": "广州凌翔"}]}
    invalid = workbench.post(url, json=payload).json()
    assert (invalid["invalid_rows"], invalid["imported_rows"]) == (1, 0)
    assert "身份" in invalid["errors"][0]["messages"][0]
    matches[:] = [{**paid, "status": "COMPLETED", "result": "refuse"}]
    exact = workbench.post("/api/external-expenses/preview", json={
        "batch_id": target["id"], "source_types": ["operation"], "source_id": "79",
    }).json()["rows"][0]
    assert not exact["importable"] and any("拒绝" in e for e in exact["errors"])
    monkeypatch.setattr(main, "preview_external_expenses", lambda **query: {"rows": [historical], "applicant_options": []})
    by_number = workbench.post("/api/external-expenses/preview", json={
        "batch_id": target["id"], "approval_no": historical["approval_no"],
    }).json()["rows"][0]
    assert not by_number["importable"] and by_number["errors"] == exact["errors"]
    assert workbench.post(url, json=payload).json()["invalid_rows"] == 1
    matches[:] = [paid]
    applied = workbench.post(url, json=payload).json()
    assert applied["imported_rows"] == 1 and applied["invalid_rows"] == 0
    saved, = workbench.get(f"/api/batches/{target['id']}/requests").json()["requests"]
    assert saved["payment_count"] == 1 and saved["finance_review"] == "已付款" and saved["workbench_sheet"] == "广州凌翔"
    assert saved["dingtalk_auto_import_day"] is None
    assert workbench.post(url, json=payload).json()["duplicate_rows"] == 1


def test_first_manual_lookup_and_import_verify_selected_workflows_and_book_existing_payment(workbench, monkeypatch):
    today = datetime.now(SHANGHAI_TZ).date()
    batch = draft(workbench, "按号查单和普通手工选择", today)
    denied, paid, pending = [expense(key, day=today - timedelta(days=40)) for key in (871, 872, 873)]
    rows = [denied, paid, pending]
    matches = {
        denied["approval_no"]: {**workflow(denied["approval_no"]), "status": "COMPLETED", "result": "refuse"},
        paid["approval_no"]: workflow(paid["approval_no"], payment_comment="已支付100元"),
        pending["approval_no"]: workflow(pending["approval_no"]),
    }
    queried = []
    def workflows(numbers, *, include_deleted):
        assert include_deleted
        queried.append(list(numbers))
        return [matches[n] if n in matches else workflow(n) for n in numbers]
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", workflows)
    monkeypatch.setattr(main, "preview_external_expenses", lambda **query: {
        "rows": [r for r in rows if not query["approval_no"] or r["approval_no"] == query["approval_no"]],
        "applicant_options": [],
    })
    monkeypatch.setattr(main, "fetch_external_expenses", lambda keys: [
        r for r in rows if r["source_id"] in {item["source_id"] for item in keys}
    ] + [expense(874)])
    url = "/api/external-expenses/preview"
    batch_query = {"batch_id": batch["id"]}
    assert workbench.post(url, json={**batch_query, "date_from": "2026-10-01", "date_to": "2026-10-31"}).status_code == 200
    assert not queried
    refused, = workbench.post(url, json={**batch_query, "approval_no": denied["approval_no"]}).json()["rows"]
    assert not refused["importable"] and (refused["approval_status"], refused["approval_result"]) == ("COMPLETED", "refuse")
    paid_preview, = workbench.post(url, json={**batch_query, "approval_no": paid["approval_no"]}).json()["rows"]
    assert paid_preview["importable"] and any("已付款" in note for note in paid_preview["warnings"])
    keys = [{"source_type": "operation", "source_id": r["source_id"]} for r in rows]
    result = workbench.post(f"/api/batches/{batch['id']}/imports/external-expenses", json={
        "items": keys, "verify_workflow": False,
    }).json()
    assert (result["imported_rows"], result["invalid_rows"]) == (2, 1)
    assert result["errors"][0]["source_id"] == denied["source_id"]
    assert queried == [[denied["approval_no"]], [paid["approval_no"]], sorted(matches)]
    saved = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert {r["dingding_id"]: (r["finance_review"], r["payment_count"]) for r in saved} == {
        paid["approval_no"]: ("已付款", 1), pending["approval_no"]: ("未付款", 0),
    }


def test_same_day_issue_retry_only_imports_previously_blocked_current_rows_and_preserves_daily_run(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 15, 15, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(main, "shanghai_today", now.date)
    batch = draft(workbench, "重试原异常", now.date(), start_offset=-6)
    warning = "服务主体无法匹配预计支付账户，请人工填写"
    later_edit = expense(22, warnings=[warning], day=now.date())
    unmapped = expense(23, warnings=[warning], day=now.date())
    unmapped["request_data"]["source_sheet"] = "Dongguan Xingming东莞星铭"
    unmapped["request_data"]["raw_extra"]["external_source"]["service_subject"] = "Dongguan Xingming东莞星铭"
    historical = expense(24, day=now.date() - timedelta(days=20))
    new = expense(25, day=now.date())
    rows = [later_edit, unmapped, historical, new]
    ready_expenses(monkeypatch, rows)
    monkeypatch.setattr(daily, "preview_external_expenses", lambda **kwargs: pytest.fail("补查异常不应发现新单"))
    with db.connect() as conn:
        for row in (later_edit, unmapped, historical):
            record_import_issue(conn, row, day=now.date().isoformat(), reason=warning)
        conn.execute("""INSERT INTO dingtalk_import_runs(run_day, status, batch_id, started_at, finished_at, issue_count)
                        VALUES (?, 'succeeded', ?, ?, ?, 44)""",
                     (now.date().isoformat(), batch["id"], now.isoformat(), now.isoformat()))
    preview = daily.run_daily_import(now, dry_run=True, retry_issues_only=True)
    assert (preview["imported_count"], preview["issue_count"]) == (1, 1)
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []
    result = daily.run_daily_import(now, retry_issues_only=True)
    assert (result["imported_count"], result["issue_count"]) == (1, 1)
    only, = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert only["dingding_id"] == later_edit["approval_no"] and only["expected_payment_account"] is None
    pending, = workbench.get("/api/dingtalk-auto-import/issues", params={"batch_id": batch["id"]}).json()["issues"]
    assert pending["source_id"] == unmapped["source_id"] and pending["reason"] == "无法确认公司归组"
    assert daily.run_daily_import(now, retry_issues_only=True)["imported_count"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT issue_count FROM dingtalk_import_runs").fetchone()[0] == 44
        assert conn.execute("SELECT resolved_at FROM dingtalk_import_issues WHERE source_id='24'").fetchone()[0] is None


def test_overlapping_parent_end_excludes_previously_covered_applications_from_discovery_and_latest(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    today = now.date()
    monkeypatch.setattr(main, "shanghai_today", now.date)
    previous = draft(workbench, "11/25–12/02", today, start_offset=-9, end_offset=-2)
    target = workbench.post(f"/api/batches/{previous['id']}/rollover", json={
        "name": "11/28–12/05", "start_date": "2026-11-28", "end_date": "2026-12-05", "copy_mode": "unfinished",
    }).json()["batch"]
    draft(workbench, "没有沿用的平行草稿", today, start_offset=-8, end_offset=-1)
    older = expense("old-imported", day=today - timedelta(days=2))
    covered = expense("prior-issue", day=today - timedelta(days=2))
    current = expense("current", day=today - timedelta(days=1))
    current_issue = expense("current-issue", day=today, warnings=["缺少收款信息"])
    with db.connect() as conn:
        main.persist_external_expense_rows(conn, target, [older], {}, actor_id=None,
                                           actor_role=main.ROLE_GENERAL_MANAGER, scheduled_day=today.isoformat())
        record_import_issue(conn, covered, day=today.isoformat(), reason="归属待核对")
    rows = [older, covered, current, current_issue]
    ready_expenses(monkeypatch, rows)
    dates = []
    def preview(**kwargs):
        dates.append((kwargs["date_from"].isoformat(), kwargs["date_to"].isoformat()))
        return {"rows": rows}
    monkeypatch.setattr(daily, "preview_external_expenses", preview)
    url = f"/api/batches/{target['id']}/dingtalk-auto-import"
    assert workbench.get(url).json()["latest_import_day"] is None
    run = daily.run_daily_import(now)
    assert dates == [("2026-12-03", "2026-12-04")]
    assert (run["imported_count"], run["issue_count"], run["duplicate_count"]) == (1, 1, 0)
    current_summary = workbench.get(url).json()
    assert (current_summary["period_start"], current_summary["period_end"]) == ("2026-12-03", "2026-12-04")
    assert current_summary["latest_import_day"] == today.isoformat()
    assert current_summary["latest_run"]["imported_count"] == 1
    assert [issue["source_id"] for issue in workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]] == ["current-issue"]
    exported = workbench.get(f"/api/batches/{target['id']}/export.xlsx", params={
        "filtered": True, "dingtalk_auto_import_day": today.isoformat(),
    })
    assert exported.status_code == 200, exported.text
    book = load_workbook(BytesIO(exported.content), read_only=True)
    saved_numbers = {value for sheet in book for row in sheet.values for value in row if isinstance(value, str)}
    book.close()
    assert current["approval_no"] in saved_numbers and older["approval_no"] not in saved_numbers
    with db.connect() as conn:
        assert conn.execute("SELECT resolved_at FROM dingtalk_import_issues WHERE source_id='prior-issue'").fetchone()[0] is None


def test_parent_with_same_start_is_already_covered_when_child_extends_its_end(workbench, monkeypatch):
    now = datetime(2026, 12, 4, tzinfo=SHANGHAI_TZ)
    monkeypatch.setattr(main, "shanghai_today", now.date)
    previous = draft(workbench, "前期", now.date(), start_offset=-6, end_offset=-2)
    target = workbench.post(f"/api/batches/{previous['id']}/rollover", json={
        "name": "同起日延长批次", "start_date": previous["start_date"], "end_date": "2026-12-05", "copy_mode": "unfinished",
    }).json()["batch"]
    summary = workbench.get(f"/api/batches/{target['id']}/dingtalk-auto-import").json()
    assert (summary["period_start"], summary["period_end"]) == ("2026-12-03", "2026-12-04")


def test_confirmed_import_keeps_its_refetched_source_key_when_old_metadata_lacks_identity(workbench, monkeypatch):
    target = draft(workbench, "兼容旧来源", datetime.now(SHANGHAI_TZ).date())
    source = expense(717)
    raw = source["request_data"]["raw_extra"]["external_source"]
    del raw["source_type"], raw["source_id"]
    monkeypatch.setattr(main, "fetch_external_expenses", lambda keys: [source])
    url = f"/api/batches/{target['id']}/imports/external-expenses"
    request = {"items": [{"source_type": "operation", "source_id": "717"}]}
    assert workbench.post(url, json=request).json()["imported_rows"] == 1
    saved, = workbench.get(f"/api/batches/{target['id']}/requests").json()["requests"]
    identity = saved["raw_extra"]["external_source"]
    assert identity.get("source_type") == "operation" and identity.get("record_id") == "717"
    source["approval_no"] = source["request_data"]["dingding_id"] = raw["approval_no"] = "CORRECTED"
    assert workbench.post(url, json=request).json()["duplicate_rows"] == 1
