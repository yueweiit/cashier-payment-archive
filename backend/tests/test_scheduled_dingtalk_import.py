from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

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


def workflow(number, *, payment_comment="", **fields):
    operations = [{
        "type": "EXECUTE_TASK_NORMAL", "activityId": "finance", "showName": "财务审核",
        "userId": "cashier", "result": "AGREE", "date": "2026-12-04T08:00:00+08:00",
    }]
    if payment_comment:
        operations.append({
            "type": "ADD_REMARK", "userId": "cashier", "showName": "评论", "remark": payment_comment,
            "date": "2026-12-04T08:02:00+08:00",
        })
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
    assert {issue["source_id"] for issue in unresolved} == {"open-history", "open-corrected"}


@pytest.mark.parametrize("kind", daily.ALLOWED_SOURCE_TYPES)
def test_full_payment_evidence_stays_in_manual_review_and_missing_workflows_can_retry(workbench, monkeypatch, kind):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
    batch = draft(workbench, "核对全额付款", now.date())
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
    assert (dry["imported_count"], dry["issue_count"]) == (1, 2)
    assert workbench.get("/api/dingtalk-auto-import/issues").json()["issues"] == []
    result = daily.run_daily_import(now)
    assert (result["status"], result["imported_count"], result["issue_count"]) == ("succeeded", 1, 2)
    issues = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    reasons = {issue["source_id"]: issue["reason"] for issue in issues}
    assert "付款" in reasons["paid"] and "流程" in reasons["delayed"]
    stored, = workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"]
    assert stored["dingding_id"] == unpaid["approval_no"] and stored["payment_count"] == 0
    source = stored["raw_extra"]["external_source"]
    assert source["workflow_process_instance_id"] == f"instance-{unpaid['approval_no']}"
    assert source["corp_id"] == "test-corp"

    # A refreshed source snapshot can lose an old comment. Finance must still handle the held payment.
    upstream[paid["approval_no"]] = matching_workflow(paid)
    upstream[delayed["approval_no"]] = matching_workflow(delayed)
    second = daily.run_daily_import(now + timedelta(days=1))
    assert (second["imported_count"], second["duplicate_count"], second["issue_count"]) == (1, 1, 1)
    pending, = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    assert pending["approval_no"] == paid["approval_no"] and pending["reason"] == reasons["paid"]


def test_workflow_identity_conflicts_and_inactive_instances_require_review(workbench, monkeypatch):
    now = datetime(2026, 12, 4, 8, 15, tzinfo=SHANGHAI_TZ)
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
    assert (report["status"], report["imported_count"], report["issue_count"]) == ("succeeded", 0, len(rows))
    assert workbench.get(f"/api/batches/{batch['id']}/requests").json()["requests"] == []
    issues = workbench.get("/api/dingtalk-auto-import/issues").json()["issues"]
    assert {issue["source_id"] for issue in issues} == set(variations)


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
    original = expense("original", day=now.date())
    rows = [original]
    ready_expenses(monkeypatch, rows)
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        workflow(number, payment_comment="已支付100元") for number in numbers
    ])
    assert daily.run_daily_import(now)["issue_count"] == 1

    # One corrected mirror keeps its source key. A replacement record then reuses the original business number.
    changed = {**expense("revised", day=now.date()), "source_id": original["source_id"]}
    rows[:] = [changed]
    monkeypatch.setattr(daily, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [workflow(n) for n in numbers])
    corrected = daily.run_daily_import(now + timedelta(days=1))
    assert (corrected["imported_count"], corrected["issue_count"]) == (0, 1)
    rows[:] = [{**original, "source_id": "replacement"}]
    replaced = daily.run_daily_import(now + timedelta(days=2))
    assert (replaced["imported_count"], replaced["issue_count"]) == (0, 1)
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
