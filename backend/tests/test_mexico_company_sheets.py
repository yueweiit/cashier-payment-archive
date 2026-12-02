import json
from datetime import datetime

import pytest

from backend.app import db, mexico_tracking as tracking
from backend.app.dingtalk_approval_links import approval_applink


@pytest.fixture
def conn(monkeypatch, tmp_path):
    monkeypatch.setattr(db, "DATA_DIR", tmp_path)
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "cashier.sqlite")
    monkeypatch.setattr(db, "ATTACHMENT_STORAGE_DIR", tmp_path / "attachments")
    db.init_db()
    connection = db.connect()
    try:
        yield connection
    finally:
        connection.close()


def approval(number, company, **fields):
    return {
        "approval_no": number,
        "process_instance_id": f"process-{number}",
        "source_id": number,
        "source_type": "purchase",
        "resolved_region": "mexico",
        "region_resolution_source": "execution_region",
        "company_name": company,
        "source_sheet": company,
        "workflow_status": "RUNNING",
        "applicant_name": "Ana",
        "summary": "Materiales",
        "amount": 10,
        "currency": "MXN",
        **fields,
    }


def catalog(conn, **scope):
    return {
        item["name"]: item
        for item in tracking.list_mexico_company_sheets(conn, **scope)
    }


def detail(conn, number, **scope):
    tracking_id = conn.execute(
        "SELECT id FROM mexico_approval_tracking WHERE approval_no = ?", (number,)
    ).fetchone()[0]
    return tracking.get_mexico_tracking_detail(conn, tracking_id, **scope)


@pytest.fixture
def actor(conn):
    return conn.execute("SELECT id FROM users WHERE role = 'admin'").fetchone()[0]


def test_new_company_sheet_uses_the_same_source_aliases_as_discovery(conn, actor):
    created = tracking.create_mexico_company_sheet(conn, name="YW MOLDES MX", actor_id=actor)
    conn.commit()
    tracking.cache_mexico_discovery_candidates(conn, [approval("mx-moldes", "YW MOLDES MX")])
    assert detail(conn, "mx-moldes")["company_sheet_id"] == created["id"]
    assert "YW MODELS" not in catalog(conn, can_manage=True)
    with pytest.raises(tracking.MexicoSheetConflict):
        tracking.create_mexico_company_sheet(conn, name="YW MODELS", actor_id=actor)


def test_first_data_seeds_resolved_company_labels_once_and_later_names_wait(conn, actor):
    raw_name = "YUEWEI MX核心制造"
    tracking.cache_mexico_discovery_candidates(conn, [
        approval("mx-1", raw_name),
        approval("mx-2", raw_name, workflow_status="COMPLETED"),
        approval("mx-3", "Fiscal MX", source_sheet=raw_name),
        approval("cn-1", "China only", resolved_region="china"),
        approval("review-1", "Review only", resolved_region="review"),
    ])
    sheets = catalog(conn, can_manage=True)
    assert set(sheets) == {"待归组", "YUEWEI MX", "Fiscal MX"}
    assert sheets["待归组"]["id"] == 0
    projected = sheets["YUEWEI MX"]
    assert projected["pending"] == projected["history"] == 1
    row = detail(conn, "mx-1")
    assert (row["company_name"], row["source_sheet"], row["company_display_name"]) == (
        raw_name, raw_name, "YUEWEI MX",
    )
    assert (row["company_sheet_id"], row["company_sheet_manual"]) == (projected["id"], False)

    tracking.cache_mexico_discovery_candidates(conn, [approval("mx-4", "Nueva MX")])
    db.init_db()
    assert detail(conn, "mx-4")["company_sheet_id"] == 0
    assert "Nueva MX" not in catalog(conn, can_manage=True)
    new_sheet = tracking.create_mexico_company_sheet(conn, name="Nueva MX", actor_id=actor)
    assert detail(conn, "mx-4")["company_sheet_id"] == new_sheet["id"]


def test_seed_separates_recognized_subsidiaries_from_applicant_departments(conn):
    department = "DC 分拣中心Centro de Distribución"
    moldes = "YW MOLDES MX模具"
    print_shop = "UV IMPRESION MX彩印"
    tracking.cache_mexico_discovery_candidates(conn, [
        approval("department-only", department, applicant_department=department),
        approval("moldes", moldes, applicant_department=moldes),
        approval("printing", print_shop, applicant_department=print_shop),
    ])

    sheets = catalog(conn, can_manage=True)
    assert set(sheets) == {"待归组", "YW MOLDES MX", "UV IMPRESION MX"}
    assert detail(conn, "department-only")["company_sheet_id"] == 0
    assert detail(conn, "moldes")["company_sheet_id"] == sheets["YW MOLDES MX"]["id"]
    assert detail(conn, "printing")["company_sheet_id"] == sheets["UV IMPRESION MX"]["id"]


def test_startup_seeds_preexisting_pending_and_history_without_waiting_for_another_sync(conn):
    conn.executemany(
        """
        INSERT INTO mexico_approval_tracking (
            approval_no, source_type, resolved_region, region_review_status, company_name,
            source_sheet, workflow_status, created_at, updated_at
        ) VALUES (?, 'purchase', 'mexico', 'resolved', ?, ?, ?, '2025-01-01', '2025-01-01')
        """,
        [
            ("old-pending", "YUEWEI MX核心制造", "YUEWEI MX核心制造", "RUNNING"),
            ("old-finished", "Solo historia", "Departamento", "COMPLETED"),
        ],
    )
    conn.commit()
    db.init_db()
    after = catalog(conn, can_manage=True)
    assert after["YUEWEI MX"]["pending"] == 1
    assert after["Solo historia"]["history"] == 1
    db.init_db()
    assert catalog(conn, can_manage=True) == after


def test_batch_move_leaves_rows_already_in_target_in_their_original_assignment(conn, actor):
    tracking.cache_mexico_discovery_candidates(conn, [
        approval("mx-a", "Company A"), approval("mx-b", "Company B"),
    ])
    original = detail(conn, "mx-a")
    moving = detail(conn, "mx-b")
    moved = tracking.move_mexico_company_approvals(
        conn, rows={original["id"]: original["version"], moving["id"]: moving["version"]},
        target_sheet_id=original["company_sheet_id"], actor_id=actor,
    )
    unchanged = detail(conn, "mx-a")
    assert moved == 1
    assert unchanged["version"] == original["version"]
    assert not unchanged["company_sheet_manual"]
    assert detail(conn, "mx-b")["company_sheet_manual"]


def test_rename_move_and_manual_ungroup_survive_repeated_discovery(conn, actor):
    original = approval("mx-record", "Origen", amount=22.33)
    tracking.cache_mexico_discovery_candidates(conn, [original])
    group = catalog(conn, can_manage=True)["Origen"]
    renamed = tracking.rename_mexico_company_sheet(
        conn, group["id"], name="Ventas", expected_version=group["version"], actor_id=actor,
    )
    assert renamed["id"] == group["id"]
    assert renamed["version"] > group["version"]
    with pytest.raises(tracking.MexicoSheetConflict):
        tracking.rename_mexico_company_sheet(
            conn, group["id"], name="Stale", expected_version=group["version"], actor_id=actor,
        )
    row = detail(conn, "mx-record")
    assert row["company_sheet_name"] == "Ventas"
    assert row["company_display_name"] == "Origen"

    pinned = tracking.create_mexico_company_sheet(conn, name="Operaciones", actor_id=actor)
    assert tracking.move_mexico_company_approvals(
        conn, rows={row["id"]: row["version"]}, target_sheet_id=pinned["id"], actor_id=actor,
    ) == 1
    conn.commit()
    tracked_fields = ("company_sheet_id", "company_sheet_manual", "company_display_name", "amount")
    revised = {**original, "amount": 43.21, "company_name": "Proveedor"}
    tracking.cache_mexico_discovery_candidates(conn, [revised])
    row = detail(conn, "mx-record")
    assert tuple(row[key] for key in tracked_fields) == (pinned["id"], True, "Proveedor", 43.21)
    assert row["source_sheet"] == "Origen"
    tracking.move_mexico_company_approvals(
        conn, rows={row["id"]: row["version"]}, target_sheet_id=0, actor_id=actor,
    )
    conn.commit()
    tracking.cache_mexico_discovery_candidates(conn, [original, approval("mx-new", "Origen")])
    held = detail(conn, "mx-record")
    assert (held["company_sheet_id"], held["company_sheet_manual"]) == (0, True)
    assert conn.execute("SELECT COUNT(*) FROM audit_logs WHERE actor_id = ?", (actor,)).fetchone()[0] >= 4


def test_delete_transfers_pending_history_and_previously_mexican_records(conn, actor):
    data = [
        approval("mx-pending", "Origen"),
        approval("mx-history", "Origen", workflow_status="COMPLETED"),
        approval("mx-temp", "Origen"),
        approval("mx-later", "Destino"),
        approval("cn-never", "Origen", resolved_region="china"),
    ]
    tracking.cache_mexico_discovery_candidates(conn, data)
    tracking.cache_mexico_discovery_candidates(conn, [{**data[2], "resolved_region": "review"}])
    sheets = catalog(conn, can_manage=True)
    old, dest = sheets["Origen"], sheets["Destino"]
    history_link = approval_applink("fixture-corp", "process-mx-history")
    conn.execute(
        "UPDATE mexico_approval_tracking SET workflow_url=? WHERE approval_no='mx-history'",
        (history_link,),
    )
    conn.execute(
        """INSERT INTO mexico_approval_events (approval_no, event_key, event_type, created_at, updated_at)
           VALUES ('mx-history', 'history-event', 'TASK', '2025-01-01', '2025-01-01')"""
    )

    def remove(target):
        return tracking.delete_mexico_company_sheet(
            conn, old["id"], target_sheet_id=target, expected_version=old["version"], actor_id=actor,
        )

    for target in (None, 0, old["id"]):
        with pytest.raises(ValueError):
            remove(target)
    snapshot_sql = """
        SELECT id, approval_no, source_sheet, company_name, amount, currency,
               workflow_url, workflow_status, process_instance_id
        FROM mexico_approval_tracking ORDER BY id
    """
    before = list(conn.execute(snapshot_sql))
    assert remove(dest["id"]) == 3
    assert list(conn.execute(snapshot_sql)) == before
    conn.commit()
    db.init_db()
    tracking.cache_mexico_discovery_candidates(conn, [data[2], approval("mx-new", "Origen")])
    assert "Origen" not in catalog(conn, can_manage=True)
    for row in data[:3]:
        item = detail(conn, row["approval_no"])
        assert (item["company_sheet_id"], item["company_sheet_manual"]) == (dest["id"], True)
    assert detail(conn, "mx-new")["company_sheet_id"] == 0
    historical = detail(conn, "mx-history")
    assert historical["workflow_url"] == history_link
    assert [event["event_key"] for event in historical["events"]] == ["history-event"]
    assert tracking.list_mexico_tracking(conn, allowed_company_sheet_ids={old["id"]})["total"] == 0


def test_stale_bulk_move_rolls_back_and_sheet_zero_is_permanent(conn, actor):
    tracking.cache_mexico_discovery_candidates(conn, [approval("mx-1", "Origen"), approval("mx-2", "Origen")])
    first, second = detail(conn, "mx-1"), detail(conn, "mx-2")
    group = tracking.create_mexico_company_sheet(conn, name="Destino", actor_id=actor)
    conn.commit()
    with pytest.raises(tracking.MexicoSheetConflict), conn:
        conn.execute("BEGIN IMMEDIATE")
        tracking.move_mexico_company_approvals(
            conn, rows={first["id"]: first["version"], second["id"]: second["version"] + 1},
            target_sheet_id=group["id"], actor_id=actor,
        )
    assert tracking.list_mexico_tracking(conn, company_sheet_id=group["id"])["total"] == 0
    reserved = catalog(conn, can_manage=True)["待归组"]
    with pytest.raises(ValueError):
        tracking.rename_mexico_company_sheet(
            conn, 0, name="Nuevo", expected_version=reserved["version"], actor_id=actor,
        )
    with pytest.raises(ValueError):
        tracking.delete_mexico_company_sheet(
            conn, 0, target_sheet_id=group["id"], expected_version=reserved["version"], actor_id=actor,
        )
    with pytest.raises(ValueError):
        tracking.create_mexico_company_sheet(conn, name="待归组", actor_id=actor)
    with pytest.raises(ValueError):
        tracking.create_mexico_company_sheet(conn, name="Destino", actor_id=actor)
    assert tracking.delete_mexico_company_sheet(
        conn, group["id"], target_sheet_id=None, expected_version=group["version"], actor_id=actor,
    ) == 0
    replacement = tracking.create_mexico_company_sheet(conn, name="Destino", actor_id=actor)
    assert replacement["id"] != group["id"]


def test_sheet_scope_is_applied_to_all_read_surfaces_and_immediate_after_a_move(conn, actor):
    tracking.cache_mexico_discovery_candidates(conn, [
        approval("mx-a-pending", "Grupo A", applicant_name="Ana"),
        approval("mx-a-history", "Grupo A", workflow_status="COMPLETED", applicant_name="Bea"),
        approval("mx-b-pending", "Grupo B", applicant_name="Clara"),
        approval("mx-b-history", "Grupo B", workflow_result="refused", applicant_name="Dora"),
    ])
    conn.execute("UPDATE mexico_approval_tracking SET current_approver_name = applicant_name")
    sheets = catalog(conn, can_manage=True)
    group_a, group_b = sheets["Grupo A"]["id"], sheets["Grupo B"]["id"]
    scope = {"allowed_company_sheet_ids": {group_a}}
    scoped = catalog(conn, **scope)
    assert set(scoped) == {"Grupo A"}
    assert (scoped["Grupo A"]["pending"], scoped["Grupo A"]["history"]) == (1, 1)
    assert set(catalog(conn, participant_name="Ana")) - {"待归组"} == {"Grupo A"}
    assert tracking.summarize_mexico_tracking(conn, **scope)["history"] == 1
    assert tracking.summarize_mexico_approvers(conn, **scope)[0]["approver_name"] == "Ana"
    assert tracking.mexico_tracking_filter_options(conn, view="history", **scope)["applicants"] == ["Bea"]
    assert tracking.mexico_tracking_filter_options(
        conn, company_sheet_id=group_b, **scope,
    )["applicants"] == []
    assert tracking.summarize_mexico_tracking(conn, company_sheet_id=group_b, **scope)["pending"] == 0
    assert tracking.summarize_mexico_approvers(conn, company_sheet_id=group_b, **scope) == []
    assert tracking.list_mexico_tracking(conn, **scope, allowed_sheets={"Grupo B"})["total"] == 0
    assert tracking.list_mexico_tracking(conn, allowed_company_sheet_ids=set())["total"] == 0
    with pytest.raises(PermissionError):
        detail(conn, "mx-b-pending", **scope)

    visible = detail(conn, "mx-a-pending", **scope)
    tracking.move_mexico_company_approvals(
        conn, rows={visible["id"]: visible["version"]}, target_sheet_id=group_b, actor_id=actor,
    )
    assert tracking.list_mexico_tracking(conn, **scope)["total"] == 0
    assert tracking.summarize_mexico_tracking(conn, **scope)["pending"] == 0
    assert tracking.summarize_mexico_approvers(conn, **scope) == []
    assert tracking.mexico_tracking_filter_options(conn, **scope)["applicants"] == []
    with pytest.raises(PermissionError):
        detail(conn, "mx-a-pending", **scope)
    assert detail(conn, "mx-a-pending", allowed_company_sheet_ids={group_b})["source_sheet"] == "Grupo A"


def test_amount_totals_cover_all_matching_rows_before_pagination_by_currency(conn):
    matching = {"summary": "Visible row"}
    examples = [
        ("mxn-1", 1.11, " mxn "),
        ("mxn-2", 2.22, "MXN"),
        ("usd-zero", 0, "USD"),
        ("eur", 2.236, "eur"),
        ("unknown-currency", 500, "M?N"),
        ("missing-amount", None, "MXN"),
        ("infinite-amount", float("inf"), "USD"),
    ]
    tracking.cache_mexico_discovery_candidates(conn, [
        *(approval(number, "Grupo A", amount=amount, currency=currency, **matching)
          for number, amount, currency in examples),
        approval("finished", "Grupo A", amount=7000, workflow_status="COMPLETED", **matching),
        approval("other-sheet", "Grupo B", amount=8000, **matching),
        approval("other-search", "Grupo A", amount=9000, summary="Otra"),
    ])
    group_a = catalog(conn, can_manage=True)["Grupo A"]["id"]
    for page in (1, 4):
        result = tracking.list_mexico_tracking(
            conn, view="pending", company_sheet_id=group_a, keyword="Visible", page=page, page_size=1,
        )
        assert len(result["items"]) == 1
        assert result["total"] == 7
        assert result["unverified_amount_count"] == 3
        assert {item["currency"]: item["amount"] for item in result["amount_totals"]} == {
            "MXN": 3.33, "USD": 0.0, "EUR": 2.24,
        }
    empty = tracking.list_mexico_tracking(conn, company_sheet_id=0)
    assert empty["amount_totals"] == []
    assert empty["unverified_amount_count"] == 0
    json.dumps(detail(conn, "infinite-amount"), allow_nan=False)


def test_summary_over_page_limit_and_warning_amounts_honor_selected_sheet(conn):
    tracking.cache_mexico_discovery_candidates(conn, [
        *(approval(f"a-{index}", "Grupo A", amount=1) for index in range(105)),
        approval("b-old", "Grupo B", amount=4000),
    ])
    conn.execute(
        """UPDATE mexico_approval_tracking SET current_node_entered_at = '2025-01-01'
           WHERE approval_no IN ('a-0', 'b-old')"""
    )
    now = datetime.fromisoformat("2025-01-15T12:00:00+08:00")
    group_a = catalog(conn, can_manage=True)["Grupo A"]["id"]
    summary = tracking.summarize_mexico_tracking(conn, company_sheet_id=group_a, now=now)
    assert (summary["pending"], summary["red"], summary["normal"]) == (105, 1, 104)
    page = tracking.list_mexico_tracking(conn, company_sheet_id=group_a, warning="red", now=now)
    assert page["total"] == 1
    assert page["amount_totals"] == [{"currency": "MXN", "amount": 1}]


def test_catalog_counts_stay_consistent_when_a_concurrent_admin_creates_a_matching_sheet(conn, actor):
    tracking.cache_mexico_discovery_candidates(conn, [approval("mx-1", "Anterior")])
    tracking.cache_mexico_discovery_candidates(conn, [approval("mx-2", "Nueva")])
    # Simulate an admin commit between catalog reads, without relying on thread timing.
    selects = 0
    errors = []

    def commit_on_second_read(query):
        nonlocal selects
        if not query.lstrip().upper().startswith("SELECT"):
            return
        selects += 1
        if selects == 2:
            writer = db.connect()
            try:
                with writer:
                    tracking.create_mexico_company_sheet(writer, name="Nueva", actor_id=actor)
            except Exception as exc:
                errors.append(exc)
            finally:
                writer.close()

    conn.set_trace_callback(commit_on_second_read)
    try:
        counts = catalog(conn, can_manage=True)
    finally:
        conn.set_trace_callback(None)
    assert errors == []
    assert sum(group["pending"] for group in counts.values()) == 2
    assert counts.get("Nueva", counts["待归组"])["pending"] == 1


def test_deletion_before_first_sync_suppresses_seeded_alias_until_explicit_recreation(conn, actor):
    initial = tracking.create_mexico_company_sheet(conn, name="Previous label", actor_id=actor)
    renamed = tracking.rename_mexico_company_sheet(
        conn, initial["id"], name="Archived name", expected_version=initial["version"], actor_id=actor,
    )
    assert tracking.delete_mexico_company_sheet(
        conn, initial["id"], target_sheet_id=None, expected_version=renamed["version"], actor_id=actor,
    ) == 0
    conn.commit()
    tracking.cache_mexico_discovery_candidates(conn, [
        approval("mx-old", "Previous label"), approval("mx-renamed", "Archived name"),
        approval("mx-active", "Active name"),
    ])
    assert set(catalog(conn, can_manage=True)) == {"待归组", "Active name"}
    rebuilt = tracking.create_mexico_company_sheet(conn, name="Previous label", actor_id=actor)
    assert rebuilt["id"] != initial["id"]
    assert detail(conn, "mx-old")["company_sheet_id"] == rebuilt["id"]
    assert detail(conn, "mx-renamed")["company_sheet_id"] == 0


def test_manager_delete_count_includes_hidden_assignments_and_stale_confirmation_is_rejected(conn, actor):
    original = approval("mx-moved", "Old company")
    other = approval("mx-other", "Destino")
    tracking.cache_mexico_discovery_candidates(conn, [original, other])
    initial = catalog(conn, can_manage=True)["Old company"]
    tracking.cache_mexico_discovery_candidates(conn, [{**original, "resolved_region": "review"}])
    manager = catalog(conn, can_manage=True)
    group = manager["Old company"]
    assert (group["pending"], group["history"], group["migration_count"]) == (0, 0, 1)
    assert "migration_count" not in catalog(conn)["Old company"]
    assert group["version"] > initial["version"]
    dest = manager["Destino"]["id"]
    with pytest.raises(tracking.MexicoSheetConflict):
        tracking.delete_mexico_company_sheet(
            conn, group["id"], target_sheet_id=dest, expected_version=initial["version"], actor_id=actor,
        )
    assert tracking.delete_mexico_company_sheet(
        conn, group["id"], target_sheet_id=dest, expected_version=group["version"], actor_id=actor,
    ) == 1


def test_sheet_revision_tracks_member_replacement_and_workflow_changes_but_ignores_identical_sync(conn, actor):
    retained = approval("mx-1", "Origen")
    incoming = approval("mx-2", "Destino")
    tracking.cache_mexico_discovery_candidates(conn, [retained, incoming])
    before = catalog(conn, can_manage=True)
    old = before["Origen"]
    dest = before["Destino"]
    conn.commit()
    tracking.cache_mexico_discovery_candidates(conn, [retained, incoming])
    assert catalog(conn, can_manage=True) == before

    # Replace one member with another so the total alone cannot prove consent.
    leaving = detail(conn, "mx-1")
    arriving = detail(conn, "mx-2")
    tracking.move_mexico_company_approvals(
        conn, rows={leaving["id"]: leaving["version"]}, target_sheet_id=dest["id"], actor_id=actor,
    )
    tracking.move_mexico_company_approvals(
        conn, rows={arriving["id"]: arriving["version"]}, target_sheet_id=old["id"], actor_id=actor,
    )
    conn.commit()
    switched = catalog(conn, can_manage=True)
    assert switched["Origen"]["migration_count"] == old["migration_count"] == 1
    assert switched["Origen"]["version"] > old["version"]
    assert switched["Destino"]["version"] > dest["version"]
    with pytest.raises(tracking.MexicoSheetConflict):
        tracking.delete_mexico_company_sheet(
            conn, old["id"], target_sheet_id=dest["id"], expected_version=old["version"], actor_id=actor,
        )
    tracking.cache_mexico_discovery_candidates(conn, [{**incoming, "workflow_status": "COMPLETED"}])
    final = catalog(conn, can_manage=True)["Origen"]
    assert (final["history"], final["pending"]) == (1, 0)
    assert final["version"] > switched["Origen"]["version"]
