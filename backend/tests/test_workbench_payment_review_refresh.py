from backend.app import db, main
from backend.tests.test_scheduled_dingtalk_import import workflow
from backend.tests.test_workbench_payment_review import add_event, client, make_request


def test_first_sync_and_refresh_of_a_preexisting_payment_leave_posting_to_finance(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "先付款后补入工作台"}).json()["batch"]["id"]
    number = "prior-payment"
    request_id = make_request(client, batch, number)
    # The archived approval contains a Dec 4 transfer. This local request first existed on Dec 5.
    with db.connect() as conn:
        conn.execute("UPDATE payment_requests SET created_at='2026-12-05T09:00:00' WHERE id=?", (request_id,))
    upstream = workflow(number, payment_comment="已支付100元", process_instance_id=number)
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers: [upstream])
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda numbers: [{
        "approval_no": number, "process_instance_id": number, "source_type": "operation",
        "source_id": "101", "approval_status": "COMPLETED", "approval_result": "agree",
    }])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda numbers: [])
    base = f"/api/batches/{batch}"
    requests_url = base + "/requests"
    for attempt in range(2):
        sync = client.post(base + "/external-expenses/sync-metadata")
        assert sync.is_success, sync.text
        assert sync.json()["auto_payments"] == 0
        held, = client.get(requests_url, params={"finance_review": "付款待核对"}).json()["requests"]
        assert held["id"] == request_id and held["payment_count"] == 0
    token = held["dingtalk_payment_review_key"]
    confirm = client.post(f"{requests_url}/{request_id}/dingtalk-review", params={"payment_review_key": token})
    assert confirm.is_success, confirm.text
    assert client.post(base + "/external-expenses/sync-metadata").json()["auto_payments"] == 0
    outstanding, = client.get(requests_url, params={"finance_review": "未付款"}).json()["requests"]
    assert outstanding["id"] == request_id and outstanding["payment_count"] == 0

    registered = client.post(f"{requests_url}/{request_id}/payments", json={"amount": 100, "payment_date": "2026-12-04"})
    assert registered.is_success, registered.text
    assert client.post(base + "/external-expenses/sync-metadata").json()["auto_payments"] == 0
    paid, = client.get(requests_url, params={"finance_review": "已付款"}).json()["requests"]
    assert paid["id"] == request_id and paid["payment_count"] == 1


def test_repeated_all_rollovers_keep_ancestor_payment_evidence_out_of_unfinished_batches(client):
    batch = client.post("/api/batches", json={"name": "原请款"}).json()["batch"]["id"]
    no = "historical-proof"
    request_id = make_request(client, batch, no)
    with db.connect() as conn:
        add_event(conn, request_id, no)
    for name in ("第一次全部复制", "第二次全部复制"):
        copied = client.post(f"/api/batches/{batch}/rollover", json={"name": name, "copy_mode": "all"})
        assert copied.is_success and copied.json()["copied_count"] == 1
        batch = copied.json()["batch"]["id"]
        held = client.get(f"/api/batches/{batch}/requests", params={"finance_review": "付款待核对"}).json()["requests"]
        assert [(row["dingding_id"], row["payment_count"]) for row in held] == [(no, 0)]
    for name in ("按未付结转", "再次按未付结转"):
        next_batch = client.post(f"/api/batches/{batch}/rollover", json={"name": name, "copy_mode": "unfinished"})
        assert next_batch.is_success, next_batch.text
        assert (next_batch.json()["copied_count"], next_batch.json()["skipped_payment_review_rows"]) == (0, 1)
        target = next_batch.json()["batch"]["id"]
        assert client.get(f"/api/batches/{target}/requests").json()["requests"] == []
