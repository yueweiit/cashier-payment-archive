from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend.app import db, main
from backend.app.external_expenses import SHANGHAI_TZ


@pytest.fixture
def workbench(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "local")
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


def expense(source_id, *, warnings=None):
    approval_no = f"DAILY-{source_id}"
    return {
        "source_type": "operation", "source_id": str(source_id), "approval_no": approval_no,
        "approval_status": "RUNNING", "approval_result": "", "execution_region": "中国",
        "warnings": warnings or [], "errors": [], "related_approval_nos": [],
        "request_data": {
            "dingding_id": approval_no, "applicant": "测试员工", "summary": "定时请款",
            "amount": 100.0, "currency": "CNY", "source_sheet": "悦为智能", "payee_name": "测试收款方",
            "raw_extra": {"external_source": {
                "system": "dingtalk_expense_database", "source_type": "operation",
                "source_id": str(source_id), "approval_no": approval_no,
                "approval_status": "RUNNING", "execution_region": "中国", "service_subject": "悦为智能",
            }},
        },
    }


def test_daily_import_is_idempotent_and_preserves_finance_review(workbench, monkeypatch):
    from backend.app import scheduled_dingtalk_import as daily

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
    from backend.app import scheduled_dingtalk_import as daily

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
    from backend.app import scheduled_dingtalk_import as daily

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
