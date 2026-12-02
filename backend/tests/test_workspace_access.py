import pytest
from fastapi.testclient import TestClient

from backend.app import db
from backend.app import main


@pytest.fixture
def admin(monkeypatch, tmp_path):
    monkeypatch.setenv("PAYMENT_AUTH_MODE", "local")
    monkeypatch.setenv("PAYMENT_APP_ADMIN_PASSWORD", "admin123")
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(main, "DATA_DIR", tmp_path)
    with TestClient(main.app) as client:
        sign_in(client, "admin", "admin123")
        yield client


def sign_in(client, username, password="employee123"):
    response = client.post("/api/auth/login", json={"username": username, "password": password})
    assert response.status_code == 200, response.text
    return response.json()["user"]


def create_account(admin, username, **grants):
    payload = {"username": username, "display_name": username, "password": "employee123", "role": "business"}
    response = admin.post("/api/admin/users", json={**payload, **grants})
    assert response.status_code == 200, response.text
    return response.json()["user"]


def test_region_flags_authorize_both_workspaces_independently(admin):
    mexico = create_account(admin, "regional-finance", role="finance", china_access=False, mexico_access_scope="all")
    create_account(admin, "china-business")
    dual = create_account(
        admin, "dual-business", china_access=True, mexico_access_scope="participant", mexico_identity_name="Ana",
    )
    assert admin.get("/api/me").json()["user"]["china_access"] is True
    assert admin.get("/api/me").json()["user"]["mexico_access_scope"] == "all"
    with TestClient(main.app) as employee:
        signed_in = sign_in(employee, "regional-finance")
        assert signed_in["china_access"] is False
        for method, path in (
            ("GET", "/api/batches"), ("GET", "/api/batches/123/requests"), ("POST", "/api/batches"),
            ("GET", "/api/cost-centers"), ("GET", "/api/daily-payables/summary?date=2026-12-02"),
            ("GET", "/api/daily-payables/export.xlsx"), ("GET", "/api/attachments/123/file"),
            ("GET", "/api/payment-vouchers/123/file"), ("GET", "/api/admin/dictionaries"),
            ("POST", "/api/external-expenses/preview"), ("GET", "/api/admin/users"),
        ):
            assert employee.request(method, path, json={} if method == "POST" else None).status_code == 403, path
        assert employee.get("/api/mexico-tracking/summary").status_code == 200
        assert employee.get("/api/me").json()["user"]["id"] == mexico["id"]
        sign_in(employee, "china-business")
        assert employee.get("/api/batches").status_code == 200
        assert employee.get("/api/mexico-tracking/summary").status_code == 403
        assert employee.get("/api/mexico-tracking/sheets").status_code == 403
        sign_in(employee, "dual-business")
        assert employee.get("/api/batches").status_code == 200
        assert employee.get("/api/mexico-tracking/summary").status_code == 200
        assert employee.get("/api/admin/users").status_code == 403
        assert admin.patch(f"/api/admin/users/{dual['id']}", json={"china_access": False}).status_code == 200
        assert employee.get("/api/batches").status_code == 403
        assert employee.get("/api/mexico-tracking/summary").status_code == 200
        assert admin.patch(f"/api/admin/users/{dual['id']}", json={"mexico_access_scope": "none"}).status_code == 400


def test_admin_preview_uses_target_access_and_is_read_only(admin):
    employee = create_account(admin, "mexico-preview", china_access=False, mexico_access_scope="all")
    target = f"?preview_user_id={employee['id']}"
    preview = admin.get("/api/me" + target)
    assert preview.status_code == 200, preview.text
    assert preview.json()["user"]["permission_preview"] is True
    assert preview.json()["user"]["id"] == employee["id"]
    assert preview.headers["cache-control"] == "no-store"
    assert admin.get("/api/batches" + target).status_code == 403
    assert admin.get("/api/admin/users" + target).status_code == 403
    assert admin.get("/api/mexico-tracking/summary" + target).status_code == 200
    assert admin.post("/api/mexico-tracking/sync" + target).status_code == 403
    assert admin.get("/api/me").json()["user"]["role"] == "admin"
    with TestClient(main.app) as ordinary:
        sign_in(ordinary, "mexico-preview")
        assert ordinary.get("/api/me" + target).status_code == 403
        assert ordinary.get("/api/me?preview_user_id=1").status_code == 403


def test_china_permission_preview_does_not_refresh_stored_payment_summary(admin):
    employee = create_account(admin, "china-preview", role="finance")
    batch = admin.post("/api/batches", json={"name": "中国草稿"}).json()["batch"]
    requests = f"/api/batches/{batch['id']}/requests"
    request = admin.post(requests, json={"source_sheet": "广州凌翔", "amount": 100.0}).json()["request"]
    details = f"{requests}/{request['id']}/payments"
    with db.connect() as conn:
        conn.execute("UPDATE payment_requests SET pending_amount = 0 WHERE id = ?", (request["id"],))

    response = admin.get(f"{details}?preview_user_id={employee['id']}")
    assert response.status_code == 200, response.text
    with db.connect() as conn:
        assert conn.execute("SELECT pending_amount FROM payment_requests WHERE id = ?", (request["id"],)).fetchone()[0] == 0

    response = admin.get(details)
    assert response.status_code == 200, response.text
    assert response.json()["summary"]["pending_amount"] == 100


def test_legacy_mexico_provisioning_migrates_without_updating_existing_china_grants(admin):
    isolated = create_account(admin, "original-mx-finance", role="finance", mexico_access_scope="all")
    shared = create_account(admin, "original-dual", role="finance", mexico_access_scope="all")
    business = create_account(
        admin, "original-mx-with-china-sheet", mexico_access_scope="all", sheet_permissions=["广州凌翔"],
    )
    with db.connect() as conn:
        conn.execute("DELETE FROM schema_migrations WHERE key = 'workspace_access_v1'")
        for account in (isolated, business):
            db.write_audit(conn, 1, "user.create", "user", account["id"], reason="mexico approval access provisioning")
    db.init_db()
    accounts = {row["id"]: row for row in admin.get("/api/admin/users").json()["users"]}
    assert accounts[isolated["id"]]["china_access"] is False
    assert accounts[shared["id"]]["china_access"] is True
    assert accounts[business["id"]]["china_access"] is True
    assert admin.patch(f"/api/admin/users/{isolated['id']}", json={"china_access": True}).status_code == 200
    db.init_db()
    assert next(row for row in admin.get("/api/admin/users").json()["users"] if row["id"] == isolated["id"])["china_access"]


def test_mexico_sheet_assignment_filters_every_approval_surface(admin):
    prefix = "/api/mexico-tracking"
    for name in ("待归组", "Sin asignar", "全部公司", "Todas las empresas"):
        assert admin.post(prefix + "/sheets", json={"name": name}).status_code == 400
    destination = admin.post(prefix + "/sheets", json={"name": "Norte MX"}).json()["sheet"]
    source = admin.post(prefix + "/sheets", json={"name": "Centro MX"}).json()["sheet"]
    employee = create_account(
        admin, "mexico-participant", china_access=False, mexico_access_scope="participant",
        mexico_identity_name="Ana", mexico_sheet_ids=[source["id"]],
    )
    maintainer = create_account(
        admin, "mexico-maintainer", china_access=False, mexico_access_scope="all", mexico_sheet_manage=True,
    )
    assert maintainer["mexico_sheet_manage"] is True
    assert admin.patch(f"/api/admin/users/{employee['id']}", json={"mexico_sheet_manage": True}).status_code == 400
    assert admin.patch(f"/api/admin/users/{employee['id']}", json={"mexico_sheet_ids": [-1]}).status_code == 400
    with db.connect() as conn:
        timestamp = db.now_iso()
        for index, company, applicant in (
            (1, source["name"], "Ana"), (2, source["name"], "Otro"), (3, destination["name"], "Ana"),
        ):
            conn.execute(
                """
                INSERT INTO mexico_approval_tracking (
                    approval_no, source_type, resolved_region, region_review_status, workflow_status,
                    company_name, applicant_name, current_approver_name, amount, currency, created_at, updated_at
                ) VALUES (?, 'purchase', 'mexico', 'resolved', 'RUNNING', ?, ?, ?, 11.25, 'MXN', ?, ?)
                """,
                (f"MX-TEST-{index}", company, applicant, "Approver " + str(index), timestamp, timestamp),
            )
    with TestClient(main.app) as session:
        sign_in(session, "mexico-participant")
        result = session.get(prefix).json()
        item, = result["items"]
        assert item["approval_no"] == "MX-TEST-1"
        assert result["amount_totals"] == [{"currency": "MXN", "amount": 11.25}]
        assert session.get(prefix + "/summary").json()["summary"]["pending"] == 1
        assert session.get(prefix + "/filter-options").json()["options"]["approvers"] == ["Approver 1"]
        assert [row["approver_name"] for row in session.get(prefix + "/approver-stats").json()["items"]] == ["Approver 1"]
        assert {row["id"] for row in session.get(prefix + "/sheets").json()["sheets"]} == {source["id"]}
        hidden = next(row for row in admin.get(prefix).json()["items"] if row["approval_no"] == "MX-TEST-3")
        assert session.get(f"{prefix}/{hidden['id']}").status_code == 404
        assert session.post(f"{prefix}/{hidden['id']}/attachments/sync").status_code == 404
        assert session.post(prefix + "/sheets", json={"name": "Unauthorized MX"}).status_code == 403
        with TestClient(main.app) as manager:
            sign_in(manager, "mexico-maintainer")
            assert manager.get("/api/batches").status_code == 403
            assert manager.post(prefix + "/sheets/move", json={
                "rows": [{"id": item["id"], "version": item["version"]}], "target_sheet_id": destination["id"],
            }).json()["moved"] == 1
        assert session.get(f"{prefix}/{item['id']}").status_code == 404
        assert session.get(prefix).json()["total"] == 0
        current_source = next(row for row in admin.get(prefix + "/sheets").json()["sheets"] if row["id"] == source["id"])
        deleted = admin.request("DELETE", f"{prefix}/sheets/{source['id']}", json={
            "expected_version": current_source["version"], "target_sheet_id": destination["id"],
        })
        assert deleted.status_code == 200, deleted.text
        assert session.get("/api/me").json()["user"]["mexico_sheet_ids"] == []
        assert session.get(prefix).json()["total"] == 0
