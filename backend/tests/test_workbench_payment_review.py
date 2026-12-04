from io import BytesIO
from datetime import date

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from backend.app import db, main


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "review.db")
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "local")
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda nos, **kwargs: [])
    with TestClient(main.app) as app:
        assert app.post("/api/auth/login", json={"username": "admin", "password": "admin123"}).is_success
        yield app


def make_request(client, batch, no, application="2026-11-30"):
    res = client.post(f"/api/batches/{batch}/requests", json={
        "dingding_id": no, "amount": 100, "currency": "CNY", "source_sheet": "悦为智能",
        "raw_extra": {"external_source": {"system": "dingtalk_expense_database",
            "approval_no": no, "process_instance_id": no, "lookup_status": "matched",
            "application_date": application, "approval_status": "COMPLETED", "approval_result": "agree"}},
    })
    assert res.is_success, res.text
    return res.json()["request"]["id"]


def add_event(conn, request_id, no, key="proof", comment="已支付100元"):
    conn.execute("""INSERT INTO dingtalk_workflow_events(request_id, event_key, process_instance_id,
        event_type, result, stage_name, trusted_finance, comment, images_json, event_time,
        synced_at, created_at, updated_at) VALUES (?,?,?, 'EXECUTE_TASK_NORMAL','AGREE','CN 出纳Cajero',
        1,?, '["receipt"]','2026-11-29','2026-12-01','2026-12-01','2026-12-01')""",
        (request_id, key, no, comment))


def test_review_projection_unfinished_rollover_and_finance_release(client):
    batch = client.post("/api/batches", json={"name": "本期", "start_date": "2026-11-28", "end_date": "2026-12-05"}).json()["batch"]["id"]
    paid_flow = make_request(client, batch, "paid-flow")
    old = make_request(client, batch, "old", "2026-04-07")
    ordinary = make_request(client, batch, "ordinary")
    partial = make_request(client, batch, "part")
    with db.connect() as conn:
        add_event(conn, paid_flow, "paid-flow")
        add_event(conn, partial, "part", comment="已支付30元定金，余款70元待付")
        conn.execute("INSERT INTO dingtalk_import_reviews(logical_request_id,run_day,imported_at) VALUES (?,?,?)",
                     (old, "2026-12-04", "2026-12-04T08:15"))
    base = f"/api/batches/{batch}"
    url = base + "/requests"
    items = client.get(url).json()
    assert items["totals"]["pending_amount"] == 200
    held = client.get(url, params={"finance_review": "付款待核对"}).json()["requests"]
    assert {r["id"] for r in held} == {old, paid_flow}
    assert all(r["finance_review"] == "未付款" and r["pending_amount"] == 100 and r["paid_amount"] == 0 for r in held)
    assert all(r["dingtalk_review_pending"] and r["dingtalk_payment_review_reason"] for r in held)
    assert {r["id"] for r in client.get(url, params={"finance_review": "未付款"}).json()["requests"]} == {ordinary, partial}
    assert client.get(base).json()["batch"]["total_pending_amount"] == 200
    exported = client.get(base + "/export.xlsx", params={"filtered": "true", "finance_review": "付款待核对"})
    assert exported.is_success, exported.text
    wb = load_workbook(BytesIO(exported.content), read_only=True, data_only=True)
    cells = {value for row in wb["悦为智能"].values for value in row}
    assert {"付款待核对", "paid-flow", "old"} <= cells
    assert "ordinary" not in cells
    values = list(wb["悦为智能"].values)
    headers = next(row for row in values if "待付款金额" in row)
    for line in values:
        if "paid-flow" in line or "old" in line:
            assert [line[headers.index(col)] for col in ("应付金额", "已支付金额", "待付款金额")] == [100, 0, 0]
    wb.close()
    from backend.app.excel_io import normalize_finance_review_value
    assert normalize_finance_review_value("付款待核对") == ("未付款", None, "未付款", None)
    result = client.post(base + "/rollover", json={"name": "下期", "copy_mode": "unfinished"}).json()
    assert result["copied_count"] == 2 and result["skipped_payment_review_rows"] == 2
    token = next(r["dingtalk_payment_review_key"] for r in held if r["id"] == paid_flow)
    review_url = f"{url}/{paid_flow}/dingtalk-review"
    assert client.post(review_url).status_code == 409
    assert client.post(review_url, params={"payment_review_key": "outdated"}).status_code == 409
    assert client.post(review_url, params={"payment_review_key": token}).is_success
    assert client.post(review_url, params={"payment_review_key": token}).is_success
    assert client.get(base).json()["batch"]["total_pending_amount"] == 300
    with db.connect() as conn:
        add_event(conn, paid_flow, "paid-flow", "invoice", "补充发票抬头")
    assert client.get(base).json()["batch"]["total_pending_amount"] == 300
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM payment_records WHERE request_id=?", (paid_flow,)).fetchone()[0] == 0
        add_event(conn, paid_flow, "paid-flow", "additional-proof", "已支付100元，补充凭证")
    assert paid_flow in [r["id"] for r in client.get(url, params={"finance_review": "付款待核对"}).json()["requests"]]


def test_full_payment_registration_clears_hold_and_fresh_evidence_excludes_only_unfinished_rollover(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "登记"}).json()["batch"]["id"]
    rid = make_request(client, batch, "current")
    workflow = {"approval_no": "current", "process_instance_id": "current", "status": "COMPLETED", "result": "agree",
        "events": [{"event_key": "upstream", "event_type": "EXECUTE_TASK_NORMAL","result":"AGREE", "stage_name": "CN 出纳Cajero",
                    "trusted_finance": True, "comment": "已支付100元", "images": ["receipt"]}]}
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda nos, **kwargs: [workflow])
    base = f"/api/batches/{batch}"
    for mode, expected in [("unfinished", 0), ("all", 1)]:
        result = client.post(base + "/rollover", json={"name": mode, "copy_mode": mode})
        assert result.is_success and result.json()["copied_count"] == expected
    with db.connect() as conn:
        add_event(conn, rid, "current")
    registered = client.post(f"{base}/requests/{rid}/payments", json={"amount": 100,"payment_date": date.today().isoformat()})
    assert registered.is_success, registered.text
    assert not client.get(base + "/requests", params={"finance_review": "付款待核对"}).json()["requests"]
    assert client.get(base + "/requests", params={"finance_review": "已付款"}).json()["requests"][0]["id"] == rid


def test_only_matching_unsplit_workflows_are_used(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "多期及身份核对"}).json()["batch"]["id"]
    a = make_request(client, batch, "split")
    b = make_request(client, batch, "split")
    single = make_request(client, batch, "single")
    with db.connect() as conn:
        add_event(conn, a, "split")
        add_event(conn, b, "split")
        add_event(conn, single, "another-instance")
    url = f"/api/batches/{batch}/requests"
    assert not client.get(url, params={"finance_review": "付款待核对"}).json()["requests"]
    flow = {"approval_no": "single", "process_instance_id": "single", "status": "COMPLETED",
            "ambiguous_instance_identity": True, "events": [{"trusted_finance": True, "comment": "已支付100元"}]}
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda nos, **kwargs: [flow])
    result = client.post(f"/api/batches/{batch}/rollover", json={"copy_mode": "unfinished", "name": "冲突不作付清依据"})
    assert result.is_success
    assert single in {r["copied_from_request_id"] for r in client.get(f"/api/batches/{result.json()['batch']['id']}/requests").json()["requests"]}
