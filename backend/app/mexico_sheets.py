"""Mexico approval company catalog and durable assignments, independent of request Sheets."""

from __future__ import annotations

import sqlite3
import unicodedata

from .db import now_iso, write_audit
from .sheet_names import DINGTALK_WORKBENCH_SHEETS, workbench_sheet_name


UNGROUPED_NAME = "待归组"
_SEED_KEY = "mexico_company_sheets_seeded_v1"
_RESERVED_LABELS = {"未归属公司", "未分 sheet", UNGROUPED_NAME, "全部", "全部公司", "全部分公司", "sin asignar", "todas las empresas"}
_INITIAL_COMPANY_SHEETS = {
    "amigomart": "AmigoMart",
    "lemos mx": "LEMOS MX",
    "uv impresion mx彩印": "UV IMPRESION MX",
    "uv impresion mx": "UV IMPRESION MX",
    "yuewei mx": "YUEWEI MX",
    "yw models": "YW MOLDES MX",
}


class MexicoSheetConflict(ValueError):
    """The catalog name or version conflicts with a concurrent or earlier edit."""


def company_display_name(company_name, source_sheet):
    company = str(company_name or "").strip()
    source = str(source_sheet or "").strip()
    group = workbench_sheet_name(source)
    if group in DINGTALK_WORKBENCH_SHEETS and company in ("", source):
        return group
    return company or source or None


def _valid_company_label(label: str) -> bool:
    normalized = " ".join(unicodedata.normalize("NFKC", label).casefold().split())
    return bool(normalized) and len(label) <= 200 and normalized not in _RESERVED_LABELS


def _sheet_source_label(company_name, source_sheet):
    label = company_display_name(company_name, source_sheet)
    return _INITIAL_COMPANY_SHEETS.get(label.casefold(), label) if label else None


def _company_aliases(label: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys((label, _sheet_source_label(label, label) or label)))


def register_mexico_sheet_functions(conn: sqlite3.Connection) -> None:
    conn.create_function("mx_company_label", 2, _sheet_source_label, deterministic=True)


def ensure_mexico_company_sheets_schema(conn: sqlite3.Connection) -> None:
    register_mexico_sheet_functions(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mexico_company_sheets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE COLLATE NOCASE,
            version INTEGER NOT NULL DEFAULT 1
        )
    """)
    conn.execute("INSERT OR IGNORE INTO mexico_company_sheets(id,name) VALUES(0,?)", (UNGROUPED_NAME,))
    # Source labels survive display renames. A deleted label retains a null owner
    # so the first populated sync cannot recreate a group already removed by an admin.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mexico_company_sheet_labels (
            label TEXT PRIMARY KEY COLLATE NOCASE,
            sheet_id INTEGER REFERENCES mexico_company_sheets(id) ON DELETE SET NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS mexico_approval_sheet_assignments (
            tracking_id INTEGER PRIMARY KEY REFERENCES mexico_approval_tracking(id) ON DELETE CASCADE,
            sheet_id INTEGER NOT NULL REFERENCES mexico_company_sheets(id),
            source_label TEXT COLLATE NOCASE,
            manual INTEGER NOT NULL DEFAULT 0 CHECK(manual IN (0,1))
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mx_sheet_assignment_sheet ON mexico_approval_sheet_assignments(sheet_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_mx_sheet_assignment_label ON mexico_approval_sheet_assignments(source_label) WHERE manual=0")
    conn.execute("""
        CREATE VIEW IF NOT EXISTS mexico_company_tracking AS
        SELECT t.*, COALESCE(a.sheet_id, 0) AS company_sheet_id,
               COALESCE(s.name, '待归组') AS company_sheet_name,
               COALESCE(a.manual, 0) AS company_sheet_manual
        FROM mexico_approval_tracking t
        LEFT JOIN mexico_approval_sheet_assignments a ON a.tracking_id=t.id
        LEFT JOIN mexico_company_sheets s ON s.id=a.sheet_id
    """)
    # Keep a previous Mexican assignment if the upstream region is temporarily
    # unknown. Records that have only ever belonged to another region stay outside.
    for suffix, event in (
        ("insert", "INSERT"),
        ("update", "UPDATE OF company_name,source_sheet,resolved_region,region_review_status"),
    ):
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS mx_company_assignment_{suffix}
            AFTER {event} ON mexico_approval_tracking
            WHEN NEW.resolved_region='mexico' AND NEW.region_review_status='resolved'
            BEGIN
                INSERT INTO mexico_approval_sheet_assignments(tracking_id,source_label,sheet_id)
                SELECT NEW.id, label, COALESCE((SELECT sheet_id FROM mexico_company_sheet_labels
                                                WHERE mexico_company_sheet_labels.label=source.label),0)
                FROM (SELECT mx_company_label(NEW.company_name,NEW.source_sheet) AS label) source
                WHERE true
                ON CONFLICT(tracking_id) DO UPDATE SET
                    source_label=excluded.source_label,
                    sheet_id=CASE WHEN manual=1 THEN sheet_id ELSE excluded.sheet_id END
                WHERE source_label IS NOT excluded.source_label;
            END
        """)
    # A delete confirmation covers the members shown to the manager, including
    # approvals retained outside Mexico. A replacement can leave the count unchanged.
    for name, event, owners in (
        ("added", "INSERT", "NEW.sheet_id"),
        ("removed", "DELETE", "OLD.sheet_id"),
        ("moved", "UPDATE OF sheet_id", "OLD.sheet_id, NEW.sheet_id"),
    ):
        changed_sheet = "WHEN OLD.sheet_id != NEW.sheet_id" if name == "moved" else ""
        conn.execute(f"""
            CREATE TRIGGER IF NOT EXISTS mx_company_member_{name}
            AFTER {event} ON mexico_approval_sheet_assignments
            {changed_sheet}
            BEGIN
                UPDATE mexico_company_sheets SET version = version + 1 WHERE id IN ({owners});
            END
        """)
    conn.execute("""
        CREATE TRIGGER IF NOT EXISTS mx_company_member_state
        AFTER UPDATE OF resolved_region, region_review_status, workflow_status, workflow_result
        ON mexico_approval_tracking
        WHEN OLD.resolved_region IS NOT NEW.resolved_region
          OR OLD.region_review_status IS NOT NEW.region_review_status
          OR OLD.workflow_status IS NOT NEW.workflow_status
          OR OLD.workflow_result IS NOT NEW.workflow_result
        BEGIN
            UPDATE mexico_company_sheets SET version = version + 1
            WHERE id = (SELECT sheet_id FROM mexico_approval_sheet_assignments WHERE tracking_id = NEW.id);
        END
    """)
    seed_mexico_company_sheets(conn)


def seed_mexico_company_sheets(conn: sqlite3.Connection) -> None:
    """Run once against existing resolved rows, or after the first populated sync."""
    if conn.execute("SELECT 1 FROM app_settings WHERE key=?", (_SEED_KEY,)).fetchone():
        return
    rows = conn.execute("""
        SELECT id, mx_company_label(company_name,source_sheet) AS label,
               NULLIF(TRIM(company_name), '') IS NOT NULL
               AND TRIM(company_name) <> COALESCE(TRIM(applicant_department), '') COLLATE NOCASE AS has_company
        FROM mexico_approval_tracking
        WHERE resolved_region='mexico' AND region_review_status='resolved'
        ORDER BY id
    """).fetchall()
    if not rows:
        return
    # Older discovery copied the originator department into the company field.
    # Seed the approved subsidiaries and any separately supplied company names.
    initial_names = set(_INITIAL_COMPANY_SHEETS.values())
    labels = {
        row["label"] for row in rows
        if row["label"] and (row["has_company"] or row["label"] in initial_names) and _valid_company_label(row["label"])
    }
    for label in sorted(labels):
        existing = conn.execute("SELECT sheet_id FROM mexico_company_sheet_labels WHERE label=?", (label,)).fetchone()
        if existing is None:
            conn.execute("INSERT OR IGNORE INTO mexico_company_sheets(name) VALUES(?)", (label,))
            conn.execute("""INSERT INTO mexico_company_sheet_labels(label,sheet_id)
                            SELECT ?,id FROM mexico_company_sheets WHERE name=?""", (label, label))
    conn.executemany("""
        INSERT INTO mexico_approval_sheet_assignments(tracking_id,source_label,sheet_id)
        VALUES(?,?, COALESCE((SELECT sheet_id FROM mexico_company_sheet_labels WHERE label=?),0))
        ON CONFLICT(tracking_id) DO UPDATE SET sheet_id=excluded.sheet_id,source_label=excluded.source_label
        WHERE manual=0
    """, ((r["id"],r["label"],r["label"]) for r in rows))
    conn.execute("INSERT INTO app_settings(key,value,updated_at) VALUES(?,'1',?)", (_SEED_KEY, now_iso()))


def _sheet(conn, sheet_id):
    row = conn.execute(
        "SELECT id, name, version FROM mexico_company_sheets WHERE id = ?", (sheet_id,)
    ).fetchone()
    if row is None:
        raise KeyError("墨西哥公司 Sheet 不存在")
    return dict(row)


def _versioned_sheet(conn, sheet_id, expected_version):
    if sheet_id == 0:
        raise ValueError("待归组是保留分组")
    sheet = _sheet(conn, sheet_id)
    if sheet["version"] != expected_version:
        raise MexicoSheetConflict("公司 Sheet 已发生变化，请刷新后重试")
    return sheet


def _available_label(conn, name, sheet_id=None):
    label = str(name or "").strip()
    if not _valid_company_label(label):
        raise ValueError("请输入 1 至 200 字的有效公司 Sheet 名称")
    aliases = _company_aliases(label)
    placeholders = ", ".join("?" for _ in aliases)
    owners = conn.execute(
        f"SELECT sheet_id FROM mexico_company_sheet_labels WHERE label IN ({placeholders}) AND sheet_id IS NOT NULL", aliases,
    )
    if any(owner[0] != sheet_id for owner in owners):
        raise MexicoSheetConflict("公司 Sheet 名称已使用")
    return label


def _set_sheet_label(conn, label, sheet_id):
    aliases = _company_aliases(label)
    conn.executemany(
        """INSERT INTO mexico_company_sheet_labels(label, sheet_id) VALUES (?, ?)
           ON CONFLICT(label) DO UPDATE SET sheet_id = excluded.sheet_id WHERE sheet_id IS NULL""",
        [(alias, sheet_id) for alias in aliases],
    )
    # Explicit assignments to the reserved group must survive catalog changes.
    placeholders = ", ".join("?" for _ in aliases)
    pending = f"manual = 0 AND sheet_id = 0 AND source_label IN ({placeholders})"
    conn.execute(
        f"""UPDATE mexico_approval_tracking SET version = version + 1, updated_at = ?
            WHERE id IN (SELECT tracking_id FROM mexico_approval_sheet_assignments WHERE {pending})""",
        (now_iso(), *aliases),
    )
    conn.execute(
        f"UPDATE mexico_approval_sheet_assignments SET sheet_id = ? WHERE {pending}",
        (sheet_id, *aliases),
    )


def create_mexico_company_sheet(conn, *, name, actor_id):
    label = _available_label(conn, name)
    cursor = conn.execute("INSERT INTO mexico_company_sheets(name) VALUES (?)", (label,))
    sheet_id = int(cursor.lastrowid)
    _set_sheet_label(conn, label, sheet_id)
    write_audit(
        conn, actor_id, "mexico.company_sheet_create", "mexico_company_sheet",
        entity_id=sheet_id, new_value=_sheet(conn, sheet_id),
    )
    return _catalog_item(conn, sheet_id)


def rename_mexico_company_sheet(conn, sheet_id, *, name, expected_version, actor_id):
    before = _versioned_sheet(conn, sheet_id, expected_version)
    label = _available_label(conn, name, sheet_id)
    if label != before["name"]:
        conn.execute(
            "UPDATE mexico_company_sheets SET name = ?, version = version + 1 WHERE id = ?",
            (label, sheet_id),
        )
        _set_sheet_label(conn, label, sheet_id)
        write_audit(
            conn, actor_id, "mexico.company_sheet_rename", "mexico_company_sheet",
            entity_id=sheet_id, old_value=before, new_value=_sheet(conn, sheet_id),
        )
    return _catalog_item(conn, sheet_id)


def _move_assignments(conn, assignments, target_sheet_id, actor_id):
    changed = 0
    timestamp = now_iso()
    for assignment in assignments:
        if assignment["sheet_id"] == target_sheet_id:
            continue
        tracking_id = assignment["tracking_id"]
        conn.execute(
            "UPDATE mexico_approval_sheet_assignments SET sheet_id = ?, manual = 1 WHERE tracking_id = ?",
            (target_sheet_id, tracking_id),
        )
        conn.execute(
            "UPDATE mexico_approval_tracking SET version = version + 1, updated_at = ? WHERE id = ?",
            (timestamp, tracking_id),
        )
        write_audit(
            conn, actor_id, "mexico.company_sheet_move", "mexico_approval_tracking", entity_id=tracking_id,
            old_value={"company_sheet_id": assignment["sheet_id"], "company_sheet_manual": bool(assignment["manual"])},
            new_value={"company_sheet_id": target_sheet_id, "company_sheet_manual": True},
        )
        changed += 1
    return changed


def move_mexico_company_approvals(conn, *, rows: dict[int, int], target_sheet_id, actor_id) -> int:
    _sheet(conn, target_sheet_id)
    if not rows:
        raise ValueError("请选择要移动的审批")
    placeholders = ", ".join("?" for _ in rows)
    matches = conn.execute(
        f"""
        SELECT a.tracking_id, a.sheet_id, a.manual, t.version
        FROM mexico_approval_sheet_assignments a JOIN mexico_approval_tracking t ON t.id = a.tracking_id
        WHERE t.resolved_region = 'mexico' AND t.region_review_status = 'resolved'
          AND t.id IN ({placeholders})
        """,
        tuple(rows),
    ).fetchall()
    if len(matches) != len(rows):
        raise KeyError("墨西哥审批记录不存在")
    if any(row["version"] != rows[row["tracking_id"]] for row in matches):
        raise MexicoSheetConflict("审批记录已发生变化，请刷新后重试")
    return _move_assignments(conn, matches, target_sheet_id, actor_id)


def delete_mexico_company_sheet(conn, sheet_id, *, target_sheet_id, expected_version, actor_id) -> int:
    before = _versioned_sheet(conn, sheet_id, expected_version)
    matches = conn.execute(
        "SELECT tracking_id, sheet_id, manual FROM mexico_approval_sheet_assignments WHERE sheet_id = ?",
        (sheet_id,),
    ).fetchall()
    if target_sheet_id is not None:
        if target_sheet_id in (0, sheet_id):
            raise ValueError("请选择另一家公司 Sheet 作为迁移目标")
        _sheet(conn, target_sheet_id)
    elif matches:
        raise ValueError("该公司 Sheet 有审批，请先选择迁移目标")
    moved = _move_assignments(conn, matches, target_sheet_id, actor_id)
    conn.execute("DELETE FROM mexico_company_sheets WHERE id = ?", (sheet_id,))
    write_audit(
        conn, actor_id, "mexico.company_sheet_delete", "mexico_company_sheet",
        entity_id=sheet_id, old_value=before, new_value={"target_sheet_id": target_sheet_id, "moved": moved},
    )
    return moved


def _catalog_item(conn, sheet_id):
    sheets = list_mexico_company_sheets(conn, allowed_company_sheet_ids={sheet_id}, can_manage=True)
    return next(sheet for sheet in sheets if sheet["id"] == sheet_id)


def list_mexico_company_sheets(conn, *, allowed_company_sheet_ids=None, participant_name=None, can_manage=False):
    from .mexico_tracking import _mexico_tracking_where

    filters = {"participant_name": participant_name, "allowed_company_sheet_ids": allowed_company_sheet_ids}
    pending, pending_params = _mexico_tracking_where(view="pending", **filters)
    history, history_params = _mexico_tracking_where(view="history", **filters)
    migration_count = ""
    if can_manage:
        migration_count = """, (SELECT COUNT(*) FROM mexico_approval_sheet_assignments assignment
                                WHERE assignment.sheet_id = sheet.id) AS migration_count"""
    # A single snapshot keeps counts aligned with the catalog during a concurrent
    # rename, creation or deletion.
    rows = conn.execute(
        f"""
        WITH pending AS (
            SELECT company_sheet_id, COUNT(*) AS n FROM mexico_company_tracking AS mexico_approval_tracking
            WHERE {pending} GROUP BY company_sheet_id
        ), history AS (
            SELECT company_sheet_id, COUNT(*) AS n FROM mexico_company_tracking AS mexico_approval_tracking
            WHERE {history} GROUP BY company_sheet_id
        )
        SELECT sheet.id, sheet.name, sheet.version,
               COALESCE(pending.n, 0) AS pending, COALESCE(history.n, 0) AS history {migration_count}
        FROM mexico_company_sheets sheet
        LEFT JOIN pending ON pending.company_sheet_id = sheet.id
        LEFT JOIN history ON history.company_sheet_id = sheet.id
        ORDER BY sheet.id = 0, sheet.name COLLATE NOCASE, sheet.id
        """, [*pending_params, *history_params],
    )
    items = []
    for row in rows:
        if allowed_company_sheet_ids is not None and row["id"] not in allowed_company_sheet_ids:
            if not (can_manage and row["id"] == 0):
                continue
        if participant_name is not None and not (can_manage or row["id"] == 0 or row["pending"] or row["history"]):
            continue
        items.append(dict(row))
    return items
