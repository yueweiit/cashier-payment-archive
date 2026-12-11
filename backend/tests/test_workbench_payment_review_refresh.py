from backend.app import db, main
from backend.tests.test_scheduled_dingtalk_import import workflow
from backend.tests.test_workbench_payment_review import add_event, client, make_request


def test_preexisting_comment_posts_once_and_keeps_the_source_event(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "先付款后补入工作台"}).json()["batch"]["id"]
    number = "prior-payment"
    request_id = make_request(client, batch, number)
    with db.connect() as conn:
        conn.execute("UPDATE payment_requests SET created_at='2026-12-05T09:00:00' WHERE id=?", (request_id,))
        conn.execute("INSERT INTO dingtalk_import_reviews(logical_request_id,run_day,imported_at) VALUES (?,?,?)",
                     (request_id, "2026-12-05", "2026-12-05T09:00:00"))
    upstream = workflow(number, payment_comment="已支付100元", process_instance_id=number)
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [upstream])
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda numbers: [{
        "approval_no": number, "process_instance_id": number, "source_type": "operation",
        "source_id": "101", "approval_status": "COMPLETED", "approval_result": "agree",
    }])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda numbers: [])
    base = f"/api/batches/{batch}"
    for count in (1, 0):
        response = client.post(base + "/external-expenses/sync-metadata")
        assert response.is_success, response.text
        assert response.json()["auto_payments"] == count
        paid, = client.get(base + "/requests", params={"finance_review": "已付款"}).json()["requests"]
        assert paid["id"] == request_id and paid["paid_amount"] == 100 and paid["pending_amount"] == 0
        assert not paid["dingtalk_review_pending"]
    with db.connect() as conn:
        record, = conn.execute("SELECT * FROM payment_records WHERE request_id=?", (request_id,))
        event, = conn.execute("SELECT * FROM dingtalk_workflow_events WHERE payment_record_id=?", (record["id"],))
        assert (record["amount"], record["payment_date"], record["source_type"]) == (100, "2026-12-04", "dingtalk_workflow")
        assert event["comment"] == "已支付100元" and event["classification"] == "applied"


def test_cashier_confirmed_amount_uses_the_linked_approval_currency(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "出纳已支付"}).json()["batch"]["id"]
    cases = {
        "paid": ("CNY", "已支付100.00", True),
        "different-amount": ("CNY", "已支付99.00", True),
        "different-currency": ("USD", "已支付100.00", True),
        "pending-cashier": ("CNY", "已支付100.00", False),
    }
    ids = {no: make_request(client, batch, no) for no in cases}
    flows = {}
    with db.connect() as conn:
        for number, (currency, comment, approved) in cases.items():
            conn.execute("""
                UPDATE payment_requests SET raw_extra_json=json_set(raw_extra_json,
                    '$.external_source.source_currency', ?, '$.external_source.currency_source', 'approval_currency')
                WHERE id=?
            """, (currency, ids[number]))
            flow = workflow(number, process_instance_id=number, cashier_approved=approved)
            flow["events"][0]["comment"] = comment
            flows[number] = flow
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [flows[no] for no in numbers])
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda numbers: [
        {"approval_no": no, "process_instance_id": no, "source_type": "operation", "source_id": str(ids[no]),
         "approval_status": "RUNNING", "approval_result": "agree"} for no in numbers
    ])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda numbers: [])
    base = f"/api/batches/{batch}"
    for count in (1, 0):
        result = client.post(base + "/external-expenses/sync-metadata")
        assert result.is_success, result.text
        assert result.json()["auto_payments"] == count
    for number, request_id in ids.items():
        details = client.get(f"{base}/requests/{request_id}/payments").json()
        assert [p["amount"] for p in details["payments"]] == ([100.0] if number == "paid" else [])
    with db.connect() as conn:
        event, = conn.execute("SELECT comment FROM dingtalk_workflow_events WHERE payment_record_id IS NOT NULL")
        assert event["comment"] == "已支付100.00"


def test_payment_details_suggests_a_stated_partial_payment_without_recording_it(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "付款明细默认值"}).json()["batch"]["id"]
    number = "reported-partial-payment"
    request_id = make_request(client, batch, number)
    upstream = workflow(number, process_instance_id=number, payment_comment="已支付60元")
    fetched = []

    def fetch(numbers, **kwargs):
        fetched.extend(numbers)
        return [upstream]

    monkeypatch.setattr(main, "fetch_dingtalk_workflows", fetch)
    url = f"/api/batches/{batch}/requests/{request_id}/payments"
    original = client.get(url).json()
    assert not fetched
    response = client.get(url, params={"suggest_dingtalk": "true"})
    assert response.is_success, response.text
    payload = response.json()
    assert fetched == [number]
    draft = payload["dingtalk_payment_draft"]
    assert (draft["amount"], draft["payment_date"]) == (60, "2026-12-04")
    assert "已支付60元" in draft["remark"]
    assert payload["payments"] == original["payments"] == []
    assert payload["summary"] == original["summary"]

    upstream["process_instance_id"] = "another-instance"
    assert client.get(url, params={"suggest_dingtalk": "true"}).json().get("dingtalk_payment_draft") is None
    upstream["process_instance_id"] = number
    payload = {"amount": 40, "payment_date": "2026-12-03", "dingtalk_payment_evidence_key": draft["evidence_key"]}
    recorded = client.post(url, json=payload)
    assert recorded.is_success, recorded.text
    upstream["events"][-1].update(event_key="refreshed-stage-key", stage_name="发票复核前评论")
    response = client.get(url, params={"suggest_dingtalk": "true"}).json()
    assert response["summary"]["payment_count"] == 1
    assert response.get("dingtalk_payment_draft") is None
    retry = client.post(url, json={**payload, "amount": 30, "expected_request_version": recorded.json()["request"]["version"]})
    assert retry.status_code == 409
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda numbers: [{
        "approval_no": number, "process_instance_id": number, "source_type": "operation", "source_id": "61",
        "approval_status": "RUNNING", "approval_result": "agree",
    }])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda numbers: [])
    sync = client.post(f"/api/batches/{batch}/external-expenses/sync-metadata")
    assert sync.is_success, sync.text
    assert sync.json()["auto_payments"] == 0
    assert [p["amount"] for p in client.get(url).json()["payments"]] == [40]
    corrected_no = "corrected-partial-payment"
    with db.connect() as conn:
        conn.execute("""UPDATE payment_requests SET dingding_id=?, raw_extra_json=json_set(raw_extra_json,
            '$.external_source.approval_no', ?, '$.external_source.corp_id', 'test-corp') WHERE id=?""",
            (corrected_no, corrected_no, request_id))
    upstream["approval_no"] = corrected_no
    assert client.get(url, params={"suggest_dingtalk": "true"}).json()["dingtalk_payment_draft"] is None


def test_sync_does_not_restore_a_removed_payment_when_its_stage_label_changes(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "已撤销的自动付款"}).json()["batch"]["id"]
    number = "removed-automatic-payment"
    request_id = make_request(client, batch, number)
    base = f"/api/batches/{batch}"
    url = f"{base}/requests/{request_id}/payments"
    assert client.post(url, json={"amount": 40, "payment_date": "2026-12-03"}).is_success
    flow = workflow(number, process_instance_id=number, payment_comment="已支付60元")
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [flow])
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda numbers: [{
        "approval_no": number, "process_instance_id": number, "source_type": "operation", "source_id": "61",
        "approval_status": "RUNNING", "approval_result": "agree",
    }])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda numbers: [])
    sync_url = base + "/external-expenses/sync-metadata"
    assert client.post(sync_url).json()["auto_payments"] == 1
    records = client.get(url).json()["payments"]
    automatic, = [p for p in records if p["source_type"] == "dingtalk_workflow"]
    assert client.delete(f"{url}/{automatic['id']}", params={"reason": "财务撤销付款登记"}).is_success
    with db.connect() as conn:
        conn.execute("""UPDATE audit_logs SET new_value_json=json_remove(new_value_json, '$.payment_evidence_key')
                        WHERE action='payment.auto_create_from_dingtalk'""")
    flow["events"][-1].update(event_key="changed-stage-key", stage_name="发票复核前评论")
    assert client.post(sync_url).json()["auto_payments"] == 0
    assert [p["amount"] for p in client.get(url).json()["payments"]] == [40]


def test_payment_details_reads_the_ledger_again_when_payment_arrives_during_lookup(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "正在登记的付款"}).json()["batch"]["id"]
    number = "concurrent-payment"
    request_id = make_request(client, batch, number)
    flow = workflow(number, process_instance_id=number, payment_comment="已支付60元")

    def fetch(numbers, **kwargs):
        with db.connect() as conn:
            main.insert_payment_record_internal(conn, request_id, amount=60, payment_date="2026-12-04", source_type="manual",
                                                payer=None, payment_account=None, bank_reference=None, remark=None, user_id=None)
        return [flow]

    monkeypatch.setattr(main, "fetch_dingtalk_workflows", fetch)
    url = f"/api/batches/{batch}/requests/{request_id}/payments"
    response = client.get(url, params={"suggest_dingtalk": "true"}).json()
    assert response["summary"]["payment_count"] == 1
    assert response.get("dingtalk_payment_draft") is None


def test_recent_payment_date_uses_registration_time_and_keeps_the_original_on_rollover(client):
    batch = client.post("/api/batches", json={"name": "本期原付款"}).json()["batch"]["id"]
    request_id = make_request(client, batch, "carried-backdated-payment")
    base = f"/api/batches/{batch}"
    recorded = client.post(f"{base}/requests/{request_id}/payments", json={"amount": 60, "payment_date": "2026-11-10"})
    assert recorded.is_success, recorded.text
    with db.connect() as conn:
        conn.execute("UPDATE payment_records SET created_at='2026-12-10T09:10:00' WHERE request_id=?", (request_id,))
    request, = client.get(base + "/requests").json()["requests"]
    assert request["last_payment_registered_at"] == "2026-12-10T09:10:00"
    assert request["actual_payment_date"] == "2026-11-10"
    rollover = client.post(base + "/rollover", json={"name": "新一期", "copy_mode": "unfinished"})
    assert rollover.is_success, rollover.text
    new_batch = rollover.json()["batch"]["id"]
    copied, = client.get(f"/api/batches/{new_batch}/requests").json()["requests"]
    assert copied["last_payment_registered_at"] == request["last_payment_registered_at"]


def test_recent_payment_confirmation_follows_existing_payments_but_not_new_ones(client):
    batch = client.post("/api/batches", json={"name": "近期付款待核对"}).json()["batch"]["id"]
    request_id = make_request(client, batch, "reviewed-payment")
    base = f"/api/batches/{batch}"
    url = f"{base}/requests/{request_id}/payments"
    assert client.post(url, json={"amount": 30, "payment_date": "2026-12-03"}).is_success
    active = client.get(base + "/requests", params={"finance_review": "近期付款"}).json()["requests"]
    assert [r["id"] for r in active] == [request_id]
    token = client.get(url).json()["recent_payment_review_token"]
    assert client.post(url, json={"amount": 20, "payment_date": "2026-12-04"}).is_success
    assert client.post(url + "/review", json={"review_token": token}).status_code == 409
    details = client.get(url).json()
    payload = {"review_token": details["recent_payment_review_token"]}
    assert client.post(url + "/review", json=payload).is_success
    assert client.post(url + "/review", json=payload).is_success
    assert client.get(base + "/requests", params={"finance_review": "近期付款"}).json()["requests"] == []
    confirmed = client.get(url).json()
    assert confirmed["payments"] == details["payments"] and not confirmed["recent_payment_review_token"]
    rollover = client.post(base + "/rollover", json={"name": "下一期付款待核对", "copy_mode": "unfinished"})
    assert rollover.is_success, rollover.text
    current = rollover.json()["batch"]["id"]
    new_request, = client.get(f"/api/batches/{current}/requests").json()["requests"]
    assert not new_request["recent_payment_review_pending"]
    new_url = f"/api/batches/{current}/requests/{new_request['id']}/payments"
    assert client.post(new_url, json={"amount": 50, "payment_date": "2026-12-05"}).is_success
    refreshed, = client.get(f"/api/batches/{current}/requests", params={"finance_review": "近期付款"}).json()["requests"]
    assert refreshed["id"] == new_request["id"] and refreshed["finance_review"] == "已付款"


def test_recent_review_token_only_covers_the_payments_returned_in_the_same_view(client, monkeypatch):
    batch = client.post("/api/batches", json={"name": "并发核对付款"}).json()["batch"]["id"]
    request_id = make_request(client, batch, "concurrent-payment-review")
    url = f"/api/batches/{batch}/requests/{request_id}/payments"
    assert client.post(url, json={"amount": 30, "payment_date": "2026-12-03"}).is_success
    original = main.payment_records_public

    def record_another_payment(conn, request_id):
        records = original(conn, request_id)
        with db.connect() as other:
            main.insert_payment_record_internal(other, request_id, amount=20, payment_date="2026-12-04", source_type="manual",
                                                payer=None, payment_account=None, bank_reference=None, remark=None, user_id=None)
        return records

    with monkeypatch.context() as concurrent:
        concurrent.setattr(main, "payment_records_public", record_another_payment)
        response = client.get(url).json()
    assert len(response["payments"]) == 1
    current = client.get(url).json()
    assert len(current["payments"]) == 2
    assert client.post(url + "/review", json={"review_token": response["recent_payment_review_token"]}).status_code == 409


def test_original_approval_link_uses_the_exact_visible_request(client, monkeypatch):
    from urllib.parse import parse_qs, urlsplit

    batch = client.post("/api/batches", json={"name": "原单核对"}).json()["batch"]["id"]
    number = "original-approval"
    request_id = make_request(client, batch, number)
    result = workflow(number, process_instance_id=number)
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [result])
    url = f"/api/batches/{batch}/requests/{request_id}/dingtalk-original"
    payload = client.get(url).json()
    target, = parse_qs(urlsplit(payload["workflow_url"]).query)["url"]
    assert parse_qs(urlsplit(target).query)["procInstId"] == [number]
    assert payload["workflow_desktop_url"].startswith("dingtalk://dingtalkclient/")
    result["process_instance_id"] = "unrelated-instance"
    assert client.get(url).json()["status"] == "conflict"
    result.update(process_instance_id=number, status="DELETED")
    assert client.get(url).json()["status"] == "deleted"
    with db.connect() as conn:
        conn.execute("""UPDATE payment_requests SET raw_extra_json=json_remove(raw_extra_json,
                        '$.external_source.process_instance_id') WHERE id=?""", (request_id,))
    monkeypatch.setenv("PAYMENT_DINGTALK_OA_CORP_ID", "test-corp")
    monkeypatch.setenv("PAYMENT_DINGTALK_OPERATION_PROCESS_CODES", "operation-template")
    result.update(corp_id="outside-corp", status="RUNNING")
    assert client.get(url).json()["status"] == "conflict"
    result.update(corp_id="test-corp", process_code="unrelated-template")
    assert client.get(url).json()["status"] == "unmatched"
    result["process_code"] = "operation-template"
    assert client.get(url).json()["status"] == "matched"


def test_only_current_unique_evidence_can_create_a_payment(client, monkeypatch):
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    batch = client.post("/api/batches", json={"name": "核实付款"}).json()["batch"]["id"]
    other = client.post("/api/batches", json={"name": "独立历史"}).json()["batch"]["id"]
    numbers = ["obsolete", "empty", "ambiguous", "another-root", "partly-paid", "confirmed", "released"]
    ids = {no: make_request(client, batch, no) for no in numbers}
    make_request(client, other, "another-root")
    with db.connect() as conn:
        for no, rid in ids.items():
            add_event(conn, rid, no)
    assert client.post(f"/api/batches/{batch}/requests/{ids['partly-paid']}/payments",
        json={"amount": 30, "payment_date": "2026-12-03"}).is_success
    fresh = {n: [workflow(n, payment_comment="已支付100元", process_instance_id=n)] for n in numbers}
    del fresh["obsolete"]
    fresh["empty"][0]["events"] = []
    fresh["ambiguous"] *= 2
    with db.connect() as conn:
        proof = main.payment_reviews(conn, batch, workflows=fresh)[ids["released"]]
        from backend.app.db import write_audit
        write_audit(conn, None, main.REVIEW_ACTION, "request", ids["released"], batch,
                    new_value={"payment_review_key": proof.key})
        assert set(main.reconcile_confirmed_workflow_payments(conn, batch, fresh)) == {ids["confirmed"]}
        assert not main.reconcile_confirmed_workflow_payments(conn, batch, fresh)
        assert conn.execute("SELECT COUNT(*) FROM payment_records WHERE source_type='dingtalk_workflow'").fetchone()[0] == 1
        assert conn.execute("SELECT pending_amount FROM payment_requests WHERE id=?", (ids["partly-paid"],)).fetchone()[0] == 70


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


def test_parent_cutoff_excludes_only_old_automatic_additions_from_the_working_batch(client, monkeypatch):
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    parent = client.post("/api/batches", json={"name": "上一期", "start_date": "2026-11-25", "end_date": "2026-12-02"}).json()["batch"]["id"]
    carried = make_request(client, parent, "carried", "2026-11-25")
    result = client.post(f"/api/batches/{parent}/rollover", json={"name": "本期", "start_date": "2026-11-28", "end_date": "2026-12-05"})
    batch = result.json()["batch"]["id"]
    manual = make_request(client, batch, "manual", "2026-12-01")
    earlier = make_request(client, batch, "older-auto", "2026-12-02")
    fresh = make_request(client, batch, "new-auto", "2026-12-03")
    with db.connect() as conn:
        for rid in (earlier, fresh):
            conn.execute("INSERT INTO dingtalk_import_reviews(logical_request_id,run_day,imported_at) VALUES (?,?,?)",
                         (rid, "2026-12-04", "2026-12-04T08:15"))
    with db.connect() as conn:
        flow = {"older-auto": [workflow("older-auto", payment_comment="已支付100元", process_instance_id="older-auto")]}
        assert "older-auto" not in main.dingtalk_payable_numbers(conn, batch)
        assert not main.reconcile_confirmed_workflow_payments(conn, batch, flow)
    base = f"/api/batches/{batch}"
    rows = client.get(base + "/requests").json()["requests"]
    assert {r["dingding_id"] for r in rows} == {"carried", "manual", "new-auto"}
    assert client.get(base).json()["batch"]["request_count"] == 3
    assert client.get(base).json()["batch"]["total_pending_amount"] == 300
    assert client.get(base + "/requests", params={"dingtalk_lifecycle": "all"}).json()["totals"]["count"] == 4
    rolled = client.post(base + "/rollover", json={"name": "下期", "copy_mode": "unfinished"})
    assert rolled.is_success, rolled.text
    next_rows = client.get(f"/api/batches/{rolled.json()['batch']['id']}/requests").json()["requests"]
    assert {r["copied_from_request_id"] for r in next_rows} == {manual, fresh, next(r["id"] for r in rows if r["copied_from_request_id"] == carried)}


def test_explicit_remaining_payment_is_blocked_by_later_reversal(client, monkeypatch):
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE", "apply")
    batch = client.post("/api/batches", json={"name": "尾款冲正"}).json()["batch"]["id"]
    no = "final-transfer"
    rid = make_request(client, batch, no)
    base = f"/api/batches/{batch}"
    assert client.post(f"{base}/requests/{rid}/payments", json={"amount": 30, "payment_date": "2026-12-01"}).is_success
    flow = workflow(no, payment_comment="已支付70元", process_instance_id=no)
    flow["events"].append({**flow["events"][-1], "event_key": "returned", "event_time": "2026-12-04T12:00:00+08:00",
                           "comment": "上一笔70元转账已经全额退回，待重新付款"})
    monkeypatch.setattr(main, "fetch_dingtalk_workflows", lambda numbers, **kwargs: [flow])
    monkeypatch.setattr(main, "fetch_external_expense_metadata", lambda numbers: [{
        "approval_no": no, "process_instance_id": no, "source_type": "operation",
        "source_id": "911", "approval_status": "COMPLETED", "approval_result": "agree"}])
    monkeypatch.setattr(main, "fetch_external_expense_attachments", lambda numbers: [])
    result=client.post(base+"/external-expenses/sync-metadata")
    assert result.is_success, result.text
    assert result.json()["auto_payments"]==0
    assert client.get(f"{base}/requests/{rid}/payments").json()["summary"]["pending_amount"]==70


def test_old_auto_import_with_a_manual_installment_stays_payable(client):
    parent = client.post("/api/batches", json={"name":"上期","start_date":"2026-11-25","end_date":"2026-12-02"}).json()["batch"]["id"]
    batch = client.post(f"/api/batches/{parent}/rollover", json={"name":"本期","start_date":"2026-11-28","end_date":"2026-12-05"}).json()["batch"]["id"]
    rid = make_request(client,batch,"actual-deposit","2026-12-01")
    with db.connect() as c:
        c.execute("INSERT INTO dingtalk_import_reviews(logical_request_id,run_day,imported_at) VALUES(?,?,?)",(rid,"2026-12-04","2026-12-04T08:15"))
    base=f"/api/batches/{batch}"
    assert client.post(f"{base}/requests/{rid}/payments",json={"amount":30,"payment_date":"2026-12-03"}).is_success
    row, = client.get(base+"/requests").json()["requests"]
    assert (row["paid_amount"],row["pending_amount"])==(30,70)
    next_batch=client.post(base+"/rollover",json={"name":"下期","copy_mode":"unfinished"}).json()["batch"]["id"]
    assert client.get(f"/api/batches/{next_batch}/requests").json()["requests"][0]["pending_amount"]==70


def test_backdated_settlement_closes_todays_balance_and_respects_finance_deletion(client, monkeypatch):
    from datetime import date, timedelta
    today=date.today()
    yesterday=(today-timedelta(days=1)).isoformat()
    monkeypatch.setenv("DINGTALK_AUTO_PAYMENT_MODE","apply")
    batch=client.post("/api/batches",json={"name":"历史付款登记"}).json()["batch"]["id"]
    no="historical-payment"
    rid=make_request(client,batch,no)
    with db.connect() as c:
        c.execute("UPDATE payment_requests SET needed_payment_date=? WHERE id=?",(yesterday,rid))
        main.record_request_state(c,rid,event_type="request.update",event_key="date-of-request")
    base=f"/api/batches/{batch}/requests/{rid}"
    def balance():
        r=client.get("/api/daily-payables/summary",params={"date":today.isoformat()})
        assert r.is_success,r.text
        return r.json()["totals_cny"]
    assert balance()["end_pending"]==100
    fresh=workflow(no,payment_comment="已支付100元",process_instance_id=no)
    event=fresh["events"][-1]
    event["event_time"]=yesterday+"T11:01:00+08:00"
    with db.connect() as c:
        assert main.reconcile_confirmed_workflow_payments(c,batch,{no:[fresh]})
    totals=balance()
    assert totals["end_pending"]==totals["overdue_pending"]==totals["paid_today"]==0
    payment,=client.get(base+"/payments").json()["payments"]
    assert client.delete(base+f"/payments/{payment['id']}",params={"reason":"财务撤销这次登记"}).is_success
    event.update(event_key="changed-node-key",stage_name="重命名节点")
    with db.connect() as c:
        assert not main.reconcile_confirmed_workflow_payments(c,batch,{no:[fresh]})


def test_workflow_uses_verified_local_time_for_payments_without_changing_event_identity():
    from backend.app.external_expenses import parse_dingtalk_workflow_instance
    from backend.app.dingtalk_payment_review import confirmed_workflow_payment
    instance={"approval_no":"source-clock","process_instance_id":"clock","status":"RUNNING",
              "create_time":"2026-10-30T01:45:00+00:00","raw_create_time":"2026-10-30T09:45Z",
              "operation_records":[{"type":"ADD_REMARK","date":"2026-10-30T17:36Z","remark":"已支付1000美金"}]}
    original=parse_dingtalk_workflow_instance(instance,{})["events"][0]
    def evidence(tasks):
        flow=parse_dingtalk_workflow_instance({**instance,"payment_clock_tasks":tasks},{})
        event,=flow["events"]
        assert event["event_key"]==original["event_key"]
        return confirmed_workflow_payment([event],approval_no="source-clock",amount=1000,currency="USD")
    task={"start_time":"2026-10-30T02:00:00Z","raw_payload":{"createTime":"2026-10-30T10:00Z"}}
    assert evidence([task]).payment_date=="2026-10-30"
    assert evidence([]).payment_date is None
