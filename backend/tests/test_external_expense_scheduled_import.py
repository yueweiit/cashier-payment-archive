from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient

from backend.app import main
from backend.app.db import connect
from backend.tests.test_api_workflows import external_expense_test_row, login


def test_common_preview_is_reusable_and_import_uses_original_source():
    approval = uuid.uuid4().hex
    source = external_expense_test_row(approval, "76101")
    other = external_expense_test_row(approval, "76102")
    with TestClient(main.app) as client:
        login(client)
        batch = client.post("/api/batches", json={"name": approval}).json()["batch"]
        with connect() as conn:
            preview = main.load_external_expense_preview_rows(conn, [source, other])
            assert not source["errors"] and not other["errors"]
            assert all(row["source_conflict"] and not row["importable"] for row in preview)
            assert "request_data" not in preview[0]
            conn.execute("BEGIN IMMEDIATE")
            result = main.persist_external_expense_rows(conn, batch, [source], {},
                actor_id=None, actor_role=main.ROLE_GENERAL_MANAGER, scheduled_day="2026-12-01")
            assert result["imported_rows"] == 1
            job = conn.execute("SELECT created_by, mapping_json FROM import_jobs WHERE id = ?", (result["job_id"],)).fetchone()
            details = json.loads(job["mapping_json"])
            assert job["created_by"] is None and details["scheduled_day"] == "2026-12-01"
            root_id = details["request_ids"][0]
            marker = conn.execute("SELECT * FROM dingtalk_import_reviews WHERE logical_request_id = ?", (root_id,)).fetchone()
            assert marker["run_day"] == "2026-12-01" and marker["reviewed_at"] is None
            assert conn.execute("SELECT COUNT(*) FROM payment_records WHERE request_id = ?", (root_id,)).fetchone()[0] == 0
            assert main.load_external_expense_preview_rows(conn, [source])[0]["duplicate"]["request_id"] == root_id


def test_preview_mode_keeps_scheduled_workflow_comments_as_candidates_across_rollover_and_review(monkeypatch):
    approval = uuid.uuid4().hex
    source = external_expense_test_row(approval, "76103", amount=100)
    event = {"event_key": "paid", "stage_name": "评论", "event_type": "ADD_REMARK",
             "comment": "付款完成", "trusted_finance": True, "operator_name": "出纳",
             "event_time": "2026-12-01T10:00:00+08:00"}
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "preview")
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda keys: [{
        **source["request_data"]["raw_extra"]["external_source"], "source_id": source["source_id"],
        "source_type": "operation", "approval_result": "agree",
    }])
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda keys, **kwargs: [{
        "approval_no": approval, "process_instance_id": "instance-fixture", "status": "RUNNING",
        "result": "agree", "events": [event],
    }])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda keys: [])
    with TestClient(main.app) as client:
        login(client)
        batch = client.post("/api/batches", json={"name": approval}).json()["batch"]
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            result = main.persist_external_expense_rows(conn, batch, [source], {},
                actor_id=None, actor_role=main.ROLE_GENERAL_MANAGER, scheduled_day="2026-12-01")
            assert result["imported_rows"] == 1
        for step in ("before_review", "rolled_and_reviewed"):
            if step == "rolled_and_reviewed":
                response = client.post(f"/api/batches/{batch['id']}/rollover", json={"name": approval+"-copy", "copy_mode": "all"})
                assert response.status_code == 200, response.text
                batch = response.json()["batch"]
                with connect() as conn:
                    conn.execute("UPDATE dingtalk_import_reviews SET reviewed_at = ?, reviewed_by = ? WHERE logical_request_id = ?",
                                 ("2026-12-01T12:00:00", 1, root_id))
            with connect() as conn:
                row = conn.execute("SELECT id,logical_request_id FROM payment_requests WHERE batch_id=?", (batch["id"],)).fetchone()
                root_id = row["logical_request_id"]
                request_id = row["id"]
            response = client.post(f"/api/batches/{batch['id']}/external-expenses/sync-metadata")
            assert response.status_code == 200, response.text
            summary = response.json()
            assert summary["auto_payments"] == 0 and summary["payment_candidates"] == 1
            workflow = client.get(f"/api/batches/{batch['id']}/requests/{request_id}/dingtalk-workflow").json()
            assert workflow["events"][0]["classification"] == "preview_candidate"
            assert workflow["events"][0]["payment_record_id"] is None
            payments = client.get(f"/api/batches/{batch['id']}/requests/{request_id}/payments").json()
            assert not payments["payments"] and payments["summary"]["pending_amount"] == 100


def test_manual_import_resolves_issues_and_requires_finance_confirmation(monkeypatch):
    from backend.app.dingtalk_import_state import record_import_issue

    unique = uuid.uuid4().hex
    flagged = external_expense_test_row(unique + "-flagged", "76105")
    regular = external_expense_test_row(unique + "-regular", "76106")
    sources = [flagged, regular]
    monkeypatch.setattr(main, "fetch_external_expenses", lambda keys: sources)
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [
        {"approval_no": no, "process_instance_id": f"instance-{no}", "status": "RUNNING", "events": []}
        for no in numbers
    ])
    with TestClient(main.app) as client:
        login(client)
        batch = client.post("/api/batches", json={"name": unique}).json()["batch"]
        url = f"/api/batches/{batch['id']}/imports/external-expenses"
        keys = [{"source_type": row["source_type"], "source_id": row["source_id"]} for row in sources]
        with connect() as conn:
            record_import_issue(conn, flagged, day="2026-12-01", reason="归属待核对")
        response = client.post(url, json={"items": keys})
        assert response.status_code == 200 and response.json()["imported_rows"] == 2
        with connect() as conn:
            markers = conn.execute(
                """SELECT r.run_day, r.reviewed_at, p.dingding_id FROM dingtalk_import_reviews r
                   JOIN payment_requests p ON p.id = r.logical_request_id WHERE p.batch_id = ?
                   ORDER BY p.id""", (batch["id"],)
            ).fetchall()
            assert [tuple(m) for m in markers] == [(None, None, row["approval_no"]) for row in sources]
            assert conn.execute("SELECT resolved_at FROM dingtalk_import_issues WHERE source_type=? AND source_id=?",
                                ("operation", flagged["source_id"])).fetchone()[0]
            record_import_issue(conn, regular, day="2026-12-01", reason="已被手工导入")
        duplicate = client.post(url, json={"items": keys}).json()
        assert duplicate["duplicate_rows"] == 2 and duplicate["imported_rows"] == 0
        with connect() as conn:
            assert conn.execute("SELECT resolved_at FROM dingtalk_import_issues WHERE source_type=? AND source_id=?",
                                ("operation", regular["source_id"])).fetchone()[0]
            row = conn.execute("SELECT id FROM payment_requests WHERE dingding_id=?", (regular["approval_no"],)).fetchone()
            assert conn.execute("SELECT COUNT(*) FROM dingtalk_import_reviews WHERE logical_request_id=?", (row["id"],)).fetchone()[0] == 1
