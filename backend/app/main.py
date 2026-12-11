from __future__ import annotations

import json
import hashlib
import io
import mimetypes
import math
import os
import re
import secrets
import shutil
import sqlite3
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from threading import BoundedSemaphore, Lock
from time import perf_counter, sleep
from typing import Any, Dict, Optional
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StrictInt
from starlette.concurrency import run_in_threadpool

from .attachment_io import save_embedded_image_attachments, save_embedded_payment_vouchers
from .cost_centers import COST_CENTERS, business_unit_for_applicant, effective_request_applicant
from .batch_operations import (
    BatchOperationLease,
    acquire_or_reuse_batch_operation,
    complete_batch_operation,
    ensure_batch_operation_available,
    fail_batch_operation,
    get_batch_operation,
    leased_batch_operation,
    update_batch_operation_progress,
)
from .db import (
    DATA_DIR,
    ERP_OWNERSHIP_ERROR,
    ROOT_DIR,
    connect,
    erp_owned_request_ids,
    init_db,
    now_iso,
    payment_record_hash,
    refresh_payment_summaries,
    row_to_dict,
    rows_to_dicts,
    write_audit,
)
from .daily_payables import (
    DailyPayablesError,
    daily_snapshot,
    daily_trend,
    iter_daily_snapshots,
    validate_daily_export_range,
)
from .daily_payables_export import MAX_CONCURRENT_EXPORTS, export_daily_payables_workbook
from .workbench_payment_review import (
    REVIEW_ACTION, PaymentReview, confirmed_payment_candidates, dingtalk_payable_numbers, dingtalk_payment_draft,
    matching_payment_events, payment_reviews, prepare_payment_reviews, prior_period_auto_imports,
)
from .dingtalk_payment_review import cashier_approval_passed, confirmed_remaining_payment, workflow_payment_evidence_key
from .dingtalk_approval_links import approval_applink, cached_approval_links
from .recent_payment_reviews import pending_recent_payments, prepare_recent_payment_filter, recent_payment_review_token
from .dingtalk_import_state import (
    PAID_REVIEW_PREFIX, SHANGHAI_TZ, application_date_sql, current_import_issues, daily_import_batch, daily_import_period,
    daily_import_summary, designate_daily_import_batch, erp_owns_import, import_payment_evidence, imported_source_map,
    linked_dingtalk_workflow_instance, list_unassigned_imports, payment_event_recorded, record_import_review,
    resolve_import_issue, review_workflow, save_import_catch_up, shanghai_today, source_process_codes, tracked_import_issues,
)
from .excel_io import (
    CORE_FIELDS,
    EXPORT_FORMAT_VERSION,
    TARGET_FIELDS,
    content_hash,
    detect_table_headers,
    export_workbook,
    normalize_header,
    normalize_request_business_fields,
    parse_batch_dates,
    parse_dingtalk_file,
    parse_weekly_excel,
    suggest_mapping,
)
from .external_expenses import (
    ALLOWED_SOURCE_TYPES,
    DINGTALK_EXPLICIT_REFUSAL_RESULTS,
    DingtalkAttachmentClient,
    ExternalExpenseError,
    PostgresDiscoveryGateway,
    china_workbench_external_expense_allowed,
    classify_dingtalk_payment_event,
    currency_amount_from_summary_text,
    currency_from_execution_region,
    currency_from_summary_text,
    dingtalk_auto_payment_mode,
    discover_expense_workflows,
    fetch_dingtalk_workflows,
    fetch_external_expense_attachments,
    fetch_external_expense_metadata,
    fetch_external_expenses,
    general_manager_approval_from_workflow_events,
    mark_china_workbench_external_expense,
    preview_external_expenses,
    resolve_effective_dingtalk_approval,
    valid_dingtalk_payee_account,
)
from .expected_payment_account import (
    AUTO_EXPECTED_PAYMENT_ACCOUNT_SOURCES,
    SERVICE_SUBJECT_DEFAULT_ACCOUNTS,
    SOURCE_MANUAL,
    SOURCE_SERVICE_SUBJECT_DEFAULT,
    VALID_EXPECTED_PAYMENT_ACCOUNT_SOURCES,
    ExpectedPaymentAccountCandidate,
    transition_synced_expected_payment_account,
)
from .fx_rates import (
    FxRateError,
    SUPPORTED_CURRENCIES,
    divide_money,
    fetch_rates,
    money,
    multiply_money,
    normalize_currency,
)
from .file_storage import register_file_object, resolve_attachment_path, write_stream
from .mexico_sheets import (
    MexicoSheetConflict,
    create_mexico_company_sheet,
    delete_mexico_company_sheet,
    move_mexico_company_approvals,
    rename_mexico_company_sheet,
)
from .mexico_tracking import (
    acquire_or_reuse_mexico_sync_run,
    cache_mexico_discovery_candidates,
    cache_mexico_workflow_snapshots,
    claim_next_mexico_attachment,
    collect_mexico_attachment_candidates,
    complete_mexico_attachment_run_if_empty,
    complete_mexico_sync_run,
    fail_mexico_sync_run,
    get_mexico_tracking_detail,
    get_mexico_tracking_settings,
    get_mexico_sync_run,
    list_mexico_company_sheets,
    list_mexico_tracking,
    list_mexico_attachment_download_candidates,
    mark_mexico_attachment_failed,
    mark_mexico_attachment_ready,
    mark_mexico_attachments_downloading,
    mexico_tracking_filter_options,
    persist_request_region,
    prioritize_mexico_attachments,
    resolve_mexico_tracking_region,
    sheet_region,
    summarize_mexico_approvers,
    summarize_mexico_tracking,
    summarize_mexico_attachment_queue,
    update_mexico_tracking_settings,
    upsert_mexico_attachment_candidates,
    update_mexico_sync_run,
)
from .payable_history import payment_effective_at, record_request_state
from .employee_departments import (
    EmployeeDepartmentError,
    apply_employee_department_mapping,
    parse_employee_department_workbook,
    replace_employee_department_mappings,
    request_applicant_identity,
    resolve_employee_department,
)
from . import dingtalk_sso
from .eims_sso import (
    FLOW_COOKIE_PATH,
    FLOW_TTL_SECONDS,
    LOGOUT_COOKIE,
    SsoError,
    auth_mode,
    authorize_url,
    consume_flow,
    create_flow,
    discover,
    logout_url,
    settings as eims_settings,
    userinfo_for_code,
)
from .security import new_session_token, verify_password, hash_password
from .sheet_names import (
    DINGTALK_WORKBENCH_SHEETS,
    canonical_sheet_name,
    canonical_sheet_order,
    pinned_dingtalk_workbench_sheet,
    resolve_dingtalk_workbench_sheet,
    workbench_registered_sheet,
    workbench_sheet_name,
)
from .snapshots import (
    cleanup_batch_snapshot_files,
    create_batch_snapshot,
    ensure_draft_baselines,
    latest_baseline_snapshot,
    restore_batch_from_baseline,
)


app = FastAPI(title="出纳请款明细系统")
from .erp_export import dingtalk_identity, router as erp_export_router
app.include_router(erp_export_router)

_DINGTALK_SYNC_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="dingtalk-sync")
_DINGTALK_SYNC_FUTURES: Dict[str, Any] = {}
_DINGTALK_SYNC_FUTURES_LOCK = Lock()
_MEXICO_SYNC_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mexico-sync")
_MEXICO_SYNC_FUTURES: Dict[str, Any] = {}
_MEXICO_SYNC_FUTURES_LOCK = Lock()
_MEXICO_ATTACHMENT_EXECUTOR = ThreadPoolExecutor(
    max_workers=1,
    thread_name_prefix="mexico-attachments",
)
_MEXICO_ATTACHMENT_FUTURES: Dict[str, Any] = {}
_MEXICO_ATTACHMENT_FUTURES_LOCK = Lock()
_DAILY_PAYABLES_EXPORT_SLOTS = BoundedSemaphore(MAX_CONCURRENT_EXPORTS)


class GuaranteedCleanupFileResponse(FileResponse):
    def __init__(self, *args: Any, cleanup, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cleanup = cleanup

    async def __call__(self, scope: Dict[str, Any], receive: Any, send: Any) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.cleanup()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(sqlite3.OperationalError)
async def handle_sqlite_operational_error(_: Request, exc: sqlite3.OperationalError) -> JSONResponse:
    message = str(exc).lower()
    if "locked" in message or "busy" in message:
        return JSONResponse(
            status_code=503,
            content={
                "detail": {
                    "code": "DATABASE_BUSY",
                    "message": "数据库正在处理其他写入，请稍后重试",
                }
            },
            headers={"Retry-After": "1"},
        )
    return JSONResponse(
        status_code=500,
        content={"detail": {"code": "DATABASE_ERROR", "message": "数据库操作失败"}},
    )


@app.exception_handler(sqlite3.IntegrityError)
async def handle_sqlite_integrity_error(_: Request, exc: sqlite3.IntegrityError) -> JSONResponse:
    if str(exc) == ERP_OWNERSHIP_ERROR:
        return JSONResponse(status_code=409, content={"detail": {
            "code": ERP_OWNERSHIP_ERROR, "message": "付款由ERP管理，请在ERP维护付款及凭证"}})
    return JSONResponse(status_code=500, content={"detail": {
        "code": "DATABASE_INTEGRITY_ERROR", "message": "数据库约束校验失败"}})


class LoginIn(BaseModel):
    username: str
    password: str


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str
    confirm_password: str


class BatchIn(BaseModel):
    name: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class RolloverIn(BaseModel):
    name: str
    start_date: Optional[str] = None
    end_date: Optional[str] = None
    copy_mode: str = "unfinished"
    expected_batch_version: Optional[int] = None


class SheetOrderIn(BaseModel):
    sheet_order: list[str] = Field(default_factory=list)
    expected_batch_version: Optional[int] = None
    workbench_groups: bool = False


class RequestIn(BaseModel):
    dingding_id: Optional[str] = None
    applicant: Optional[str] = None
    payment_account: Optional[str] = None
    expected_payment_account: Optional[str] = None
    expense_type: Optional[str] = None
    summary: Optional[str] = None
    style_name: Optional[str] = None
    amount: Optional[float] = None
    paid_amount: Optional[float] = None
    pending_amount: Optional[float] = None
    currency: str = "CNY"
    base_amount_cny: Optional[float] = None
    fx_rate_cny_per_unit: Optional[float] = None
    fx_rate_date: Optional[str] = None
    fx_rate_actual_date: Optional[str] = None
    project: Optional[str] = None
    bu: Optional[str] = None
    payee_account: Optional[str] = None
    payee_name: Optional[str] = None
    bank_name: Optional[str] = None
    invoice_status: Optional[str] = None
    needed_payment_date: Optional[str] = None
    owner_confirmation: Optional[str] = None
    finance_review: Optional[str] = None
    finance_manager_approval: Optional[str] = None
    general_manager_approval: Optional[str] = None
    general_manager_approval_date: Optional[str] = None
    general_manager_opinion: Optional[str] = None
    actual_payment_date: Optional[str] = None
    remark: Optional[str] = None
    payment_status: Optional[str] = None
    overdue_status: Optional[str] = None
    payer: Optional[str] = None
    source_sheet: Optional[str] = None
    source_row: Optional[int] = None
    raw_extra: Dict[str, Any] = Field(default_factory=dict)


class RequestPatch(RequestIn):
    reason: Optional[str] = None
    expected_version: Optional[int] = None
    workbench_sheet_target: Optional[str] = None


class CurrencyConversionIn(BaseModel):
    target_currency: str
    rate_date: str
    mode: str = "convert"
    reason: Optional[str] = None
    expected_version: Optional[int] = None
    expected_updated_at: Optional[str] = None


class ForeignAmountCorrectionIn(BaseModel):
    amount: float = Field(gt=0)
    rate_date: str
    reason: Optional[str] = None
    expected_version: Optional[int] = None
    expected_updated_at: Optional[str] = None


class RequestGridPreferenceIn(BaseModel):
    order: list[str] = Field(default_factory=list)
    hidden: list[str] = Field(default_factory=list)


class MexicoTrackingSettingsIn(BaseModel):
    yellow_days: int = Field(ge=0, le=365)
    red_days: int = Field(ge=1, le=365)
    cache_stale_seconds: int = Field(ge=0, le=86400)
    china_region_isolation_enabled: bool = True


class MexicoRegionResolutionIn(BaseModel):
    region: str
    expected_version: int = Field(ge=1)


class HistoricalCurrencyRestoreIn(BaseModel):
    request_ids: list[int] = Field(default_factory=list)
    reason: Optional[str] = None
    expected_batch_version: Optional[int] = None


class CorrectionIn(BaseModel):
    request_id: int
    changes: Dict[str, Any]
    reason: str
    expected_version: Optional[int] = None


class BulkRequestsIn(BaseModel):
    creates: list[Dict[str, Any]] = Field(default_factory=list)
    updates: list[Dict[str, Any]] = Field(default_factory=list)
    deletes: list[Any] = Field(default_factory=list)
    reason: Optional[str] = None


class ExternalExpensePreviewIn(BaseModel):
    batch_id: int
    date_from: str = ""
    date_to: str = ""
    source_types: list[str] = Field(default_factory=lambda: list(ALLOWED_SOURCE_TYPES))
    source_id: str = ""
    approval_no: str = ""
    applicant_ids: list[str] = Field(default_factory=list)
    result_filter: str = "matched"
    page: int = 1
    page_size: int = 50


class ExternalExpenseKey(BaseModel):
    source_type: str
    source_id: str
    workbench_sheet: Optional[str] = None


class ExternalExpenseImportIn(BaseModel):
    items: list[ExternalExpenseKey] = Field(default_factory=list)


class WeeklyMergeResolution(BaseModel):
    row_id: str
    action: str
    request_id: Optional[int] = None


class WeeklyMergeApplyIn(BaseModel):
    resolutions: list[WeeklyMergeResolution] = Field(default_factory=list)
    payment_dates: Dict[str, str] = Field(default_factory=dict)
    reason: Optional[str] = None


class UserIn(BaseModel):
    username: str
    password: Optional[str] = None
    role: str
    display_name: str
    active: bool = True
    sheet_permissions: list[str] = Field(default_factory=list)
    sheet_group_changes: Dict[str, bool] = Field(default_factory=dict)
    china_access: bool = True
    mexico_access_scope: str = "none"
    mexico_identity_name: Optional[str] = None
    mexico_sheet_ids: Optional[list[StrictInt]] = None
    mexico_sheet_manage: bool = False
    dingtalk_user_id: Optional[str] = None


class UserPatch(BaseModel):
    password: Optional[str] = None
    role: Optional[str] = None
    display_name: Optional[str] = None
    active: Optional[bool] = None
    sheet_permissions: Optional[list[str]] = None
    sheet_group_changes: Optional[Dict[str, bool]] = None
    china_access: Optional[bool] = None
    mexico_access_scope: Optional[str] = None
    mexico_identity_name: Optional[str] = None
    mexico_sheet_ids: Optional[list[StrictInt]] = None
    mexico_sheet_manage: Optional[bool] = None
    dingtalk_user_id: Optional[str] = None


class MexicoSheetIn(BaseModel):
    name: str = Field(max_length=200)


class MexicoSheetRenameIn(MexicoSheetIn):
    expected_version: int = Field(ge=1)


class MexicoSheetDeleteIn(BaseModel):
    expected_version: int = Field(ge=1)
    target_sheet_id: Optional[int] = Field(default=None, ge=1)


class MexicoSheetMoveRow(BaseModel):
    id: int = Field(ge=1)
    version: int = Field(ge=1)


class MexicoSheetMoveIn(BaseModel):
    rows: list[MexicoSheetMoveRow] = Field(min_length=1, max_length=200)
    target_sheet_id: int = Field(ge=0)


class DictionaryIn(BaseModel):
    kind: str
    value: str
    active: bool = True


class AttachmentIn(BaseModel):
    label: Optional[str] = None
    url_path: str


class PaymentRecordIn(BaseModel):
    amount: float = Field(gt=0)
    payment_date: str
    payer: Optional[str] = None
    payment_account: Optional[str] = None
    bank_reference: Optional[str] = None
    remark: Optional[str] = None
    dingtalk_payment_evidence_key: Optional[str] = Field(default=None, max_length=64)
    reason: Optional[str] = None
    expected_request_version: Optional[int] = None


class PaymentRecordPatch(BaseModel):
    amount: Optional[float] = Field(default=None, gt=0)
    payment_date: Optional[str] = None
    payer: Optional[str] = None
    payment_account: Optional[str] = None
    bank_reference: Optional[str] = None
    remark: Optional[str] = None
    reason: Optional[str] = None
    expected_request_version: Optional[int] = None
    expected_payment_version: Optional[int] = None


class RecentPaymentReviewIn(BaseModel):
    review_token: str = Field(min_length=64, max_length=64)


IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"}
PAYMENT_VOUCHER_EXTENSIONS = IMAGE_EXTENSIONS | {".pdf"}
MAX_IMAGE_BYTES = 12 * 1024 * 1024
DINGTALK_ATTACHMENT_SOURCE = "dingtalk_expense_database"
DEFAULT_RESET_PASSWORD = "123456"
ROLE_BUSINESS = "business"
ROLE_FINANCE = "finance"
ROLE_GENERAL_MANAGER = "general_manager"
ROLE_ADMIN = "admin"
PRIVILEGED_ROLES = (ROLE_GENERAL_MANAGER, ROLE_ADMIN)
ALL_ROLES = (ROLE_BUSINESS, ROLE_FINANCE, ROLE_GENERAL_MANAGER, ROLE_ADMIN)
FINANCE_FIELD_ROLES = (ROLE_FINANCE, *PRIVILEGED_ROLES)
GENERAL_MANAGER_ROLES = PRIVILEGED_ROLES
MEXICO_ACCESS_SCOPES = {"all", "participant", "none"}
REQUEST_GRID_PREFERENCE_KEY = "request_grid_v1"
REQUEST_GRID_COLUMN_KEYS = [
    "dingding_id",
    "business_unit",
    "source_sheet",
    "applicant",
    "payment_account",
    "expected_payment_account",
    "expense_type",
    "style_name",
    "summary",
    "amount",
    "paid_amount",
    "pending_amount",
    "currency",
    "project",
    "bu",
    "payee_name",
    "payee_account",
    "bank_name",
    "invoice_status",
    "needed_payment_date",
    "owner_confirmation",
    "finance_review",
    "finance_manager_approval",
    "general_manager_approval",
    "general_manager_approval_date",
    "general_manager_opinion",
    "actual_payment_date",
    "payer",
    "remark",
    "overdue_status",
]
REQUEST_GRID_DEFAULT_VISIBLE = [
    "dingding_id",
    "business_unit",
    "source_sheet",
    "payment_account",
    "expected_payment_account",
    "summary",
    "amount",
    "paid_amount",
    "pending_amount",
    "currency",
    "project",
    "payee_name",
    "needed_payment_date",
    "remark",
    "overdue_status",
]
DERIVED_PAYMENT_FIELDS = {
    "paid_amount",
    "pending_amount",
    "finance_review",
    "actual_payment_date",
    "payer",
    "payment_status",
}
FINANCE_CONTROLLED_FIELDS = {
    "paid_amount",
    "finance_review",
    "finance_manager_approval",
    "actual_payment_date",
    "payment_status",
    "overdue_status",
    "payer",
    "currency",
}
GENERAL_MANAGER_CONTROLLED_FIELDS = {
    "general_manager_approval",
    "general_manager_approval_date",
    "general_manager_opinion",
}
REQUEST_FIELD_LABELS = {
    "applicant": "申请人",
    "expected_payment_account": "预计支付账户",
    "paid_amount": "已支付金额",
    "pending_amount": "待付款金额",
    "finance_review": "财务审批",
    "finance_manager_approval": "财务主管审批",
    "actual_payment_date": "财务付款时间",
    "payment_status": "付款情况",
    "overdue_status": "逾期情况",
    "payer": "付款人",
    "currency": "货币类型",
    "general_manager_approval": "总经理审批",
    "general_manager_approval_date": "总经理审批时间",
    "general_manager_opinion": "总经理意见",
}
REQUEST_WRITE_FIELDS = {
    "dingding_id",
    "applicant",
    "payment_account",
    "expected_payment_account",
    "expected_payment_account_source",
    "expense_type",
    "summary",
    "style_name",
    "amount",
    "paid_amount",
    "pending_amount",
    "currency",
    "base_amount_cny",
    "fx_rate_cny_per_unit",
    "fx_rate_date",
    "fx_rate_actual_date",
    "project",
    "bu",
    "payee_account",
    "payee_name",
    "bank_name",
    "invoice_status",
    "needed_payment_date",
    "owner_confirmation",
    "finance_review",
    "finance_manager_approval",
    "general_manager_approval",
    "general_manager_approval_date",
    "general_manager_opinion",
    "actual_payment_date",
    "remark",
    "payment_status",
    "overdue_status",
    "payer",
    "source_sheet",
    "source_row",
    "content_hash",
    "raw_extra_json",
    "copied_from_request_id",
}


def normalize_sheet_permission(value: Any) -> str:
    return canonical_sheet_name(value)


def normalize_sheet_permissions(values: list[Any]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        name = normalize_sheet_permission(value)
        if name == "全部" or len(name) > 200 or name in seen:
            continue
        result.append(name)
        seen.add(name)
    if len(result) > 200:
        raise HTTPException(status_code=400, detail="Sheet 权限数量不能超过 200 个")
    return result


def load_user_sheet_permissions(conn, user_id: int) -> list[str]:
    return [
        str(row["sheet_name"])
        for row in conn.execute(
            "SELECT sheet_name FROM user_sheet_permissions WHERE user_id = ? ORDER BY sheet_name",
            (user_id,),
        ).fetchall()
    ]


def load_user_sheet_group_overrides(conn, user_id: int) -> Dict[str, bool]:
    return {
        str(row["sheet_name"]): bool(row["allowed"])
        for row in conn.execute(
            "SELECT sheet_name, allowed FROM user_workbench_sheet_permissions WHERE user_id = ?",
            (user_id,),
        )
    }


def save_sheet_group_changes(conn, user_id: int, changes: Dict[str, bool]) -> None:
    if any(group not in DINGTALK_WORKBENCH_SHEETS for group in changes):
        raise HTTPException(status_code=400, detail="请选择已有的公司分组")
    conn.executemany(
        """
        INSERT INTO user_workbench_sheet_permissions (user_id, sheet_name, allowed)
        VALUES (?, ?, ?)
        ON CONFLICT (user_id, sheet_name) DO UPDATE SET allowed = excluded.allowed
        """,
        [(user_id, group, int(allowed)) for group, allowed in changes.items()],
    )


def replace_user_sheet_permissions(
    conn,
    user_id: int,
    sheet_permissions: list[Any],
    actor_id: int,
) -> list[str]:
    normalized = normalize_sheet_permissions(sheet_permissions)
    conn.execute("DELETE FROM user_sheet_permissions WHERE user_id = ?", (user_id,))
    timestamp = now_iso()
    conn.executemany(
        """
        INSERT INTO user_sheet_permissions (user_id, sheet_name, created_by, created_at)
        VALUES (?, ?, ?, ?)
        """,
        [(user_id, sheet_name, actor_id, timestamp) for sheet_name in normalized],
    )
    return normalized


def has_china_access(user: Dict[str, Any]) -> bool:
    return user["role"] == ROLE_ADMIN or bool(user["china_access"])


def can_manage_mexico_sheets(user: Dict[str, Any]) -> bool:
    return user["role"] == ROLE_ADMIN or (
        user["mexico_access_scope"] == "all"
        and not user["mexico_sheets_restricted"]
        and bool(user["mexico_sheet_manage"])
    )


def allowed_mexico_sheet_ids(conn, user: Dict[str, Any]) -> Optional[set[int]]:
    if user["role"] == ROLE_ADMIN or not user["mexico_sheets_restricted"]:
        return None
    return {
        int(row["sheet_id"])
        for row in conn.execute("SELECT sheet_id FROM user_mexico_sheet_permissions WHERE user_id = ?", (user["id"],))
    }


def user_public(
    row: Dict[str, Any],
    sheet_permissions: Optional[list[str]] = None,
    mexico_sheet_ids: Optional[set[int]] = None,
) -> Dict[str, Any]:
    public = {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "display_name": row["display_name"],
        "active": bool(row["active"]),
        "china_access": has_china_access(row),
        "mexico_access_scope": "all" if row["role"] == ROLE_ADMIN else row["mexico_access_scope"],
        "mexico_identity_name": str(row.get("mexico_identity_name") or "").strip() or None,
        "mexico_sheet_ids": None if mexico_sheet_ids is None else sorted(mexico_sheet_ids),
        "mexico_sheet_manage": can_manage_mexico_sheets(row),
    }
    if row.get("permission_preview"):
        public["permission_preview"] = True
    if sheet_permissions is not None:
        public["sheet_permissions"] = list(sheet_permissions)
    return public


def user_public_with_permissions(conn, row: Dict[str, Any]) -> Dict[str, Any]:
    data = row_to_dict(row) if not isinstance(row, dict) else dict(row)
    user_id = int(data["id"])
    profile = user_public(data, load_user_sheet_permissions(conn, user_id), allowed_mexico_sheet_ids(conn, data))
    if has_china_access(data) and user_has_restricted_sheet_access(data):
        profile["china_sheet_group_permissions"] = load_user_sheet_group_overrides(conn, user_id)
    return profile


def available_sheet_names(conn) -> list[str]:
    names = {
        canonical_sheet_name(row["sheet_name"])
        for row in conn.execute(
            """
            SELECT DISTINCT COALESCE(NULLIF(TRIM(source_sheet), ''), '未分 Sheet') AS sheet_name
            FROM payment_requests
            """
        ).fetchall()
    }
    for batch in conn.execute("SELECT sheet_order_json FROM request_batches").fetchall():
        try:
            stored_order = json.loads(batch["sheet_order_json"] or "[]")
        except (TypeError, json.JSONDecodeError):
            stored_order = []
        if isinstance(stored_order, list):
            names.update(canonical_sheet_order(stored_order))
    return sorted(names, key=lambda value: value)


def sheet_permission_display_groups(conn) -> Dict[str, set[str]]:
    groups: Dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT DISTINCT source_sheet, workbench_sheet(source_sheet, raw_extra_json) AS group_name FROM payment_requests"
    ):
        groups.setdefault(canonical_sheet_name(row["source_sheet"]), set()).add(row["group_name"])
    return groups


def admin_user_public(conn, row, groups_by_source: Dict[str, set[str]]) -> Dict[str, Any]:
    user = user_public_with_permissions(conn, row)
    user["dingtalk_user_id"] = row["dingtalk_user_id"]
    overrides = user.get("china_sheet_group_permissions")
    if overrides is None:
        overrides = load_user_sheet_group_overrides(conn, int(user["id"]))
    legacy_groups: set[str] = set()
    unmapped = []
    for sheet in user["sheet_permissions"]:
        groups = groups_by_source.get(sheet, {workbench_sheet_name(sheet)})
        legacy_groups.update(groups)
        if not groups.issubset(DINGTALK_WORKBENCH_SHEETS):
            unmapped.append(sheet)
    user["sheet_group_states"] = {
        group: ("all" if overrides[group] else "none") if group in overrides else ("partial" if group in legacy_groups else "none")
        for group in DINGTALK_WORKBENCH_SHEETS
    }
    user["unmapped_sheet_permissions"] = unmapped
    return user


def attachment_public(row: Dict[str, Any]) -> Dict[str, Any]:
    data = row_to_dict(row) if not isinstance(row, dict) else dict(row)
    if data.get("file_path"):
        data["file_url"] = f"/api/attachments/{data['id']}/file"
    return data


def attachments_public(rows) -> list[Dict[str, Any]]:
    return [attachment_public(row) for row in rows]


def payment_voucher_public(row: Dict[str, Any]) -> Dict[str, Any]:
    data = row_to_dict(row) if not isinstance(row, dict) else dict(row)
    data["file_url"] = f"/api/payment-vouchers/{data['id']}/file"
    data["voucher_type"] = "pdf" if data.get("mime_type") == "application/pdf" else "image"
    return data


def payment_record_public(conn, row: Dict[str, Any]) -> Dict[str, Any]:
    data = row_to_dict(row) if not isinstance(row, dict) else dict(row)
    vouchers = conn.execute("SELECT * FROM payment_vouchers WHERE payment_id = ? ORDER BY id", (data["id"],)).fetchall()
    data["vouchers"] = [payment_voucher_public(item) for item in vouchers]
    data["inherited"] = payment_record_is_inherited(data)
    return data


def payment_record_is_inherited(payment: Dict[str, Any]) -> bool:
    return bool(payment.get("copied_from_payment_id") or payment.get("source_type") == "rollover")


def payment_records_public(conn, request_id: int) -> list[Dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT payment_records.*, users.display_name AS creator_name
        FROM payment_records
        LEFT JOIN users ON users.id = payment_records.created_by
        WHERE payment_records.request_id = ?
        ORDER BY CASE WHEN payment_date IS NULL OR TRIM(payment_date) = '' THEN 1 ELSE 0 END,
                 payment_date, payment_records.id
        """,
        (request_id,),
    ).fetchall()
    return [payment_record_public(conn, row) for row in rows]


def current_user(request: Request) -> Dict[str, Any]:
    token = request.cookies.get("session")
    if not token:
        raise HTTPException(status_code=401, detail="未登录")
    with connect() as conn:
        row = conn.execute(
            """
            SELECT users.*, sessions.auth_source AS session_auth_source FROM sessions
            JOIN users ON users.id = sessions.user_id
            WHERE sessions.token = ? AND sessions.expires_at > ?
              AND users.active = 1 AND users.deleted_at IS NULL
            """,
            (token, now_iso()),
        ).fetchone()
        sources = {"eims": {"eims"}, "hybrid": {"dingtalk", "local"}, "local": {"local"}}
        if not row or row["session_auth_source"] not in sources[auth_mode()]:
            raise HTTPException(status_code=401, detail="登录已失效")

        preview_id = request.query_params.get("preview_user_id")
        if preview_id is not None:
            if row["role"] != ROLE_ADMIN:
                raise HTTPException(status_code=403, detail="仅管理员可预览员工权限")
            if request.method not in {"GET", "HEAD"}:
                raise HTTPException(status_code=403, detail="权限预览只能查看")
            if not re.fullmatch(r"[1-9][0-9]{0,17}", preview_id):
                raise HTTPException(status_code=400, detail="预览账号无效")
            target = conn.execute(
                "SELECT * FROM users WHERE id = ? AND active = 1 AND deleted_at IS NULL AND role <> 'admin'",
                (int(preview_id),),
            ).fetchone()
            if target is None:
                raise HTTPException(status_code=404, detail="预览账号不存在或已停用")
            return {**row_to_dict(target), "permission_preview": True}
    return row_to_dict(row)


def current_china_user(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    if not has_china_access(user):
        raise HTTPException(status_code=403, detail="无权访问中国工作台")
    return user


def user_has_restricted_sheet_access(user: Dict[str, Any]) -> bool:
    return user["role"] == ROLE_BUSINESS


def sheet_access_filter(
    conn,
    user: Dict[str, Any],
    column: str = "source_sheet",
) -> tuple[str, list[Any]]:
    if not user_has_restricted_sheet_access(user):
        return "1 = 1", []
    user_id = int(user["id"])
    raw_sheets = load_user_sheet_permissions(conn, user_id)
    overrides = load_user_sheet_group_overrides(conn, user_id)
    allowed_groups = [group for group, allowed in overrides.items() if allowed]
    denied_groups = [group for group, allowed in overrides.items() if not allowed]
    raw_column = f"COALESCE(NULLIF(TRIM({column}), ''), '未分 Sheet')"
    raw_extra_column = column.removesuffix("source_sheet") + "raw_extra_json"
    group_column = f"workbench_sheet({column}, {raw_extra_column})"
    allow = [
        f"{field} IN ({', '.join('?' for _ in values)})"
        for field, values in ((raw_column, raw_sheets), (group_column, allowed_groups)) if values
    ]
    if not allow:
        return "0 = 1", []
    condition = "(" + " OR ".join(allow) + ")"
    if denied_groups:
        condition += f" AND {group_column} NOT IN ({', '.join('?' for _ in denied_groups)})"
    return "(" + condition + ")", [*raw_sheets, *allowed_groups, *denied_groups]


def daily_payables_sheet_access(conn, user: Dict[str, Any]) -> Dict[str, set[str]]:
    if not user_has_restricted_sheet_access(user):
        return {}
    user_id = int(user["id"])
    overrides = load_user_sheet_group_overrides(conn, user_id)
    return {
        "allowed_sheets": set(load_user_sheet_permissions(conn, user_id)),
        "allowed_groups": {group for group, allowed in overrides.items() if allowed},
        "denied_groups": {group for group, allowed in overrides.items() if not allowed},
    }


def china_region_isolation_enabled(conn) -> bool:
    del conn
    return True


def workbench_scope(conn, column_prefix: str = "") -> str:
    # Region exclusion belongs to the intermediate-source import boundary.
    # A finance user may manually enter any company's payable in the workbench.
    del conn, column_prefix
    return "1 = 1"


def mexico_tracking_participant_name(user: Dict[str, Any]) -> Optional[str]:
    """Return the bound identity for participant scope, failing closed otherwise."""

    if user.get("role") == ROLE_ADMIN:
        return None
    scope = str(user.get("mexico_access_scope") or "none").strip().lower()
    if scope == "all":
        return None
    if scope == "participant":
        identity = str(user.get("mexico_identity_name") or "").strip()
        if identity:
            return identity
    raise HTTPException(status_code=403, detail="无权访问墨西哥审批")


def current_mexico_user(user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    mexico_tracking_participant_name(user)
    return user


def mexico_tracking_access(conn, user: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "participant_name": mexico_tracking_participant_name(user),
        "allowed_company_sheet_ids": allowed_mexico_sheet_ids(conn, user),
    }


def mexico_sync_run_for_user(run: Dict[str, Any], user: Dict[str, Any]) -> Dict[str, Any]:
    if user["role"] == ROLE_ADMIN or (user["mexico_access_scope"] == "all" and not user["mexico_sheets_restricted"]):
        return run
    # The shared job covers all companies. Scoped viewers need only its completion state.
    return {
        **{key: run.get(key) for key in ("id", "kind", "trigger_type", "status", "phase", "state_committed_at", "fresh")},
        "processed_count": 0, "total_count": 0, "attachment_processed_count": 0, "attachment_total_count": 0,
        "error_message": "墨西哥审批同步失败" if run.get("error_message") else None,
    }


def ensure_sheet_access(
    conn,
    user: Dict[str, Any],
    source_sheet: Any,
    raw_extra: Any = None,
) -> None:
    if not user_has_restricted_sheet_access(user):
        return
    user_id = int(user["id"])
    override = load_user_sheet_group_overrides(conn, user_id).get(workbench_sheet_name(source_sheet, raw_extra))
    if override is True:
        return
    if override is False or normalize_sheet_permission(source_sheet) not in load_user_sheet_permissions(conn, user_id):
        raise HTTPException(status_code=403, detail="无权访问该 Sheet")


def batch_registered_sheet_names(conn, batch_id: int) -> list[str]:
    batch = require_batch(conn, batch_id)
    names = batch_sheet_order(row_to_dict(batch))
    seen = set(names)
    rows = conn.execute(
        """
        SELECT DISTINCT COALESCE(NULLIF(TRIM(source_sheet), ''), '未分 Sheet') AS sheet_name
        FROM payment_requests
        WHERE batch_id = ?
        ORDER BY id
        """,
        (batch_id,),
    ).fetchall()
    for row in rows:
        sheet_name = canonical_sheet_name(row["sheet_name"])
        if sheet_name not in seen:
            names.append(sheet_name)
            seen.add(sheet_name)
    return names


def register_batch_sheet(conn, batch_id: int, source_sheet: Any) -> None:
    sheet_name = canonical_sheet_name(source_sheet)
    batch = require_batch(conn, batch_id)
    order = batch_sheet_order(row_to_dict(batch))
    if sheet_name in order:
        return
    order.append(sheet_name)
    conn.execute(
        "UPDATE request_batches SET sheet_order_json = ? WHERE id = ?",
        (json.dumps(order, ensure_ascii=False), batch_id),
    )


def ensure_business_can_create_in_sheet(
    conn,
    user: Dict[str, Any],
    batch_id: int,
    source_sheet: Any,
) -> None:
    ensure_sheet_access(conn, user, source_sheet)
    if not user_has_restricted_sheet_access(user):
        return
    sheet_name = canonical_sheet_name(source_sheet)
    registered = batch_registered_sheet_names(conn, batch_id)
    group_granted = load_user_sheet_group_overrides(conn, int(user["id"])).get(sheet_name)
    if sheet_name not in registered and not (
        group_granted and sheet_name in workbench_sheet_layout(conn, batch_id, registered, user)
    ):
        raise HTTPException(status_code=403, detail="业务人员只能在当前批次已存在的授权 Sheet 中新增请款")


def ensure_business_sheet_unchanged(
    user: Dict[str, Any],
    existing: Dict[str, Any],
    changes: Dict[str, Any],
) -> None:
    if not user_has_restricted_sheet_access(user) or "source_sheet" not in changes:
        return
    if canonical_sheet_name(changes.get("source_sheet")) != canonical_sheet_name(existing.get("source_sheet")):
        raise HTTPException(status_code=403, detail="业务人员不能修改请款所属 Sheet")


def ensure_request_access(
    conn,
    user: Dict[str, Any],
    request_row,
) -> None:
    ensure_sheet_access(conn, user, request_row["source_sheet"], request_row["raw_extra_json"])


def require_accessible_request(
    conn,
    batch_id: int,
    request_id: int,
    user: Dict[str, Any],
):
    row = require_request(conn, batch_id, request_id)
    ensure_request_access(conn, user, row)
    return row


def workbench_sheet_layout(conn, batch_id: int, registered: list[str], user: Dict[str, Any]) -> dict[str, list[str]]:
    """Order the workspace groups after applying the original Sheet permissions."""
    access_sql, params = sheet_access_filter(conn, user, "p.source_sheet")
    rows = conn.execute(
        f"""
        SELECT p.source_sheet, workbench_sheet(p.source_sheet, p.raw_extra_json) AS group_name,
               MAX(NOT {dingtalk_terminated_sql('p.raw_extra_json')}) AS visible
        FROM payment_requests p
        WHERE p.batch_id = ? AND {access_sql} AND {workbench_scope(conn, 'p')}
        GROUP BY p.source_sheet, group_name
        ORDER BY MIN(p.id)
        """,
        [batch_id, *params],
    )
    groups_by_source: dict[str, list[str]] = {}
    for row in rows:
        groups = groups_by_source.setdefault(canonical_sheet_name(row["source_sheet"]), [])
        if row["visible"]:
            groups.append(row["group_name"])

    layout: dict[str, list[str]] = {}
    registered_names = set(registered)
    for source_sheet in dict.fromkeys([*registered, *groups_by_source]):
        groups = groups_by_source.get(source_sheet, [])
        if not groups and source_sheet in registered_names:
            group = workbench_sheet_name(source_sheet)
            groups = [] if group == "待归组" else [group]
        for group in groups:
            layout.setdefault(group, []).append(source_sheet)
    return layout


def batch_public_for_user(
    conn,
    row,
    user: Dict[str, Any],
) -> Dict[str, Any]:
    data = row_to_dict(row) if not isinstance(row, dict) else dict(row)
    data["sheet_order"] = batch_sheet_order(data)
    access_sql, access_params = sheet_access_filter(conn, user, "p.source_sheet")
    active_sql = f"NOT {dingtalk_terminated_sql('p.raw_extra_json')} AND NOT prior_period_auto_import(p.id)"
    region_sql = workbench_scope(conn, "p")
    restricted = user_has_restricted_sheet_access(user)
    registered_sheet = ("p.source_sheet" if restricted else "workbench_registered_sheet(p.source_sheet, p.raw_extra_json)")
    visible_sheet_rows = conn.execute(
        f"""
        SELECT DISTINCT COALESCE(NULLIF(TRIM({registered_sheet}), ''), '未分 Sheet') AS sheet_name
        FROM payment_requests p
        WHERE p.batch_id = ? AND {access_sql} AND {active_sql} AND {region_sql}
        ORDER BY p.id
        """,
        [data["id"], *access_params],
    ).fetchall()
    visible_row_sheets = [canonical_sheet_name(item["sheet_name"]) for item in visible_sheet_rows]
    filtered_order = list(data["sheet_order"])
    filtered_order.extend(
        sheet_name for sheet_name in visible_row_sheets if sheet_name not in filtered_order
    )
    data["sheet_order"] = filtered_order
    currency_rows = conn.execute(
        f"""
        SELECT UPPER(COALESCE(NULLIF(TRIM(p.currency), ''), 'CNY')) AS currency,
               COUNT(*) AS request_count,
               COALESCE(SUM(p.amount), 0) AS amount,
               COALESCE(SUM(p.paid_amount), 0) AS paid_amount,
               COALESCE(SUM({workbench_pending_sql('p.')}), 0) AS pending_amount,
               COALESCE(SUM(COALESCE(p.base_amount_cny, p.amount)), 0) AS amount_cny,
               COALESCE(SUM(COALESCE(p.paid_amount, 0) * COALESCE(p.fx_rate_cny_per_unit, 1)), 0) AS paid_amount_cny,
               COALESCE(SUM(({workbench_pending_sql('p.')}) * COALESCE(p.fx_rate_cny_per_unit, 1)), 0) AS pending_amount_cny
        FROM payment_requests p
        WHERE p.batch_id = ? AND {access_sql} AND {active_sql} AND {region_sql}
        GROUP BY UPPER(COALESCE(NULLIF(TRIM(p.currency), ''), 'CNY'))
        ORDER BY currency
        """,
        [data["id"], *access_params],
    ).fetchall()
    data["currency_totals"] = rows_to_dicts(currency_rows)
    overrides = {}
    if restricted:
        user_id = int(user["id"])
        allowed = set(load_user_sheet_permissions(conn, user_id))
        overrides = load_user_sheet_group_overrides(conn, user_id)
        data["sheet_order"] = [
            sheet for sheet in data["sheet_order"]
            if overrides.get(workbench_sheet_name(sheet), normalize_sheet_permission(sheet) in allowed)
        ]
    layout = workbench_sheet_layout(conn, int(data["id"]), data["sheet_order"], user)
    data["workbench_sheet_options"] = list(DINGTALK_WORKBENCH_SHEETS)
    data["workbench_sheet_order"] = list(layout)
    data["workbench_sheet_targets"] = {
        group: group if overrides.get(group) else next(
            (sheet for sheet in sheets if workbench_sheet_name(sheet) == group), sheets[0] if restricted else group,
        )
        for group, sheets in layout.items()
    }
    return data


def require_roles(*roles: str, china: bool = True):
    def dependency(user: Dict[str, Any] = Depends(current_china_user if china else current_user)) -> Dict[str, Any]:
        if user["role"] not in roles:
            raise HTTPException(status_code=403, detail="权限不足")
        return user

    return dependency


def restricted_request_fields(role: str) -> set[str]:
    if role in PRIVILEGED_ROLES:
        return set()
    if role == ROLE_FINANCE:
        return set(GENERAL_MANAGER_CONTROLLED_FIELDS)
    return set(FINANCE_CONTROLLED_FIELDS | GENERAL_MANAGER_CONTROLLED_FIELDS)


def comparable_value(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "1" if value else "0"
    return str(value).strip()


def request_values_equal(left: Any, right: Any) -> bool:
    if isinstance(left, (int, float)) and not isinstance(left, bool) and isinstance(right, (int, float)) and not isinstance(right, bool):
        return abs(float(left) - float(right)) < 0.000001
    return comparable_value(left) == comparable_value(right)


def reject_direct_payment_summary_changes(
    data: Dict[str, Any],
    existing: Optional[Dict[str, Any]] = None,
    *,
    creating: bool = False,
) -> None:
    changed = []
    for field in DERIVED_PAYMENT_FIELDS:
        if field not in data:
            continue
        if creating or existing is None or not request_values_equal(data.get(field), existing.get(field)):
            changed.append(REQUEST_FIELD_LABELS.get(field, field))
    if changed:
        raise HTTPException(status_code=400, detail=f"{'、'.join(sorted(changed))}由付款明细自动生成，不能直接修改")


def enforce_request_field_permissions(
    data: Dict[str, Any],
    role: str,
    existing: Optional[Dict[str, Any]] = None,
    *,
    creating: bool = False,
) -> Dict[str, Any]:
    restricted = restricted_request_fields(role)
    if not restricted:
        return dict(data)
    payload = dict(data)
    if role == ROLE_BUSINESS:
        # Imported workflow metadata determines the effective company Sheet.
        payload.pop("raw_extra", None)
        payload.pop("raw_extra_json", None)
    if creating:
        for field in restricted:
            payload.pop(field, None)
        return payload
    if existing is None:
        raise HTTPException(status_code=404, detail="请款记录不存在")
    changed = [
        REQUEST_FIELD_LABELS.get(field, field)
        for field in sorted(restricted)
        if field in payload and not request_values_equal(payload.get(field), existing.get(field))
    ]
    if changed:
        raise HTTPException(status_code=403, detail=f"当前角色不能修改：{'、'.join(changed)}")
    for field in restricted:
        payload.pop(field, None)
    return payload


def validate_user_role(role: str) -> None:
    if role not in ALL_ROLES:
        raise HTTPException(status_code=400, detail="角色无效")


def validate_mexico_user_access(scope: Any, identity: Any) -> tuple[str, Optional[str]]:
    normalized_scope = str(scope or "none").strip().lower()
    normalized_identity = str(identity or "").strip() or None
    if normalized_scope not in MEXICO_ACCESS_SCOPES:
        raise HTTPException(status_code=400, detail="墨西哥权限范围无效")
    if normalized_scope == "participant" and not normalized_identity:
        raise HTTPException(status_code=400, detail="仅本人参与权限必须绑定钉钉姓名")
    return normalized_scope, normalized_identity


def validate_workspaces(role: str, china_access: Optional[bool], mexico_scope: str) -> None:
    validate_user_role(role)
    if china_access is None:
        raise HTTPException(status_code=400, detail="中国工作台权限无效")
    if role != ROLE_ADMIN and not china_access and mexico_scope == "none":
        raise HTTPException(status_code=400, detail="请至少选择一个工作台")


def require_user_management(
    user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES)),
) -> Dict[str, Any]:
    if user.get("permission_preview"):
        raise HTTPException(status_code=403, detail="权限预览只能查看工作台")
    return user


def validate_mexico_sheet_grants(conn, ids: Optional[list[int]], scope: str) -> Optional[list[int]]:
    if ids is None:
        return None
    ids = sorted(set(ids))
    if scope != "none" and not ids:
        raise HTTPException(status_code=400, detail="请至少选择一个墨西哥分公司 Sheet")
    if len(ids) > 200:
        raise HTTPException(status_code=400, detail="Sheet 权限数量不能超过 200 个")
    if ids:
        placeholders = ", ".join("?" for _ in ids)
        count = conn.execute(f"SELECT COUNT(*) FROM mexico_company_sheets WHERE id IN ({placeholders})", ids).fetchone()[0]
        if count != len(ids):
            raise HTTPException(status_code=400, detail="墨西哥分公司 Sheet 已变更，请刷新后重新选择")
    return ids


def replace_mexico_sheet_grants(conn, user_id: int, ids: Optional[list[int]]) -> None:
    conn.execute("UPDATE users SET mexico_sheets_restricted = ? WHERE id = ?", (int(ids is not None), user_id))
    conn.execute("DELETE FROM user_mexico_sheet_permissions WHERE user_id = ?", (user_id,))
    conn.executemany(
        "INSERT INTO user_mexico_sheet_permissions (user_id, sheet_id) VALUES (?, ?)",
        [(user_id, sheet_id) for sheet_id in ids or []],
    )


def can_assign_mexico_sheet_management(scope: str, restricted: bool, requested: bool) -> bool:
    if requested and (scope != "all" or restricted):
        raise HTTPException(status_code=400, detail="维护墨西哥 Sheet 需要全部审批和全部分公司权限")
    return requested


def active_privileged_user_count(conn) -> int:
    row = conn.execute(
        f"""
        SELECT COUNT(*) AS count FROM users
        WHERE role IN ({', '.join('?' for _ in PRIVILEGED_ROLES)})
          AND active = 1
          AND deleted_at IS NULL
        """,
        PRIVILEGED_ROLES,
    ).fetchone()
    return int(row["count"])


def ensure_can_change_user(conn, target, actor: Dict[str, Any], updates: Dict[str, Any]) -> None:
    if "role" in updates:
        validate_user_role(updates["role"])
    if actor["role"] != ROLE_ADMIN and (
        target["role"] == ROLE_ADMIN or not target["china_access"] or target["mexico_access_scope"] != "none"
        or updates.get("role") == ROLE_ADMIN
    ):
        raise HTTPException(status_code=403, detail="仅管理员可维护管理员或墨西哥工作台账号")
    deleting_user = bool(updates.get("deleted_at"))
    if target["id"] == actor["id"] and (updates.get("active") == 0 or deleting_user):
        raise HTTPException(status_code=400, detail="不能停用或删除当前登录账号")
    removing_privileged_user = (
        target["role"] in PRIVILEGED_ROLES
        and target["active"]
        and not target["deleted_at"]
        and (
            updates.get("active") == 0
            or deleting_user
            or ("role" in updates and updates["role"] not in PRIVILEGED_ROLES)
        )
    )
    if removing_privileged_user and active_privileged_user_count(conn) <= 1:
        raise HTTPException(status_code=400, detail="至少保留一个启用的管理员或总经理账号")
    if (
        target["role"] == ROLE_ADMIN and target["active"]
        and (updates.get("active") == 0 or deleting_user or updates.get("role", ROLE_ADMIN) != ROLE_ADMIN)
        and conn.execute("SELECT COUNT(*) FROM users WHERE active = 1 AND deleted_at IS NULL AND role = 'admin'").fetchone()[0] <= 1
    ):
        raise HTTPException(status_code=400, detail="至少保留一个启用的管理员账号")


@app.on_event("startup")
def startup() -> None:
    if auth_mode() == "eims":
        eims_settings()
    init_db()
    (DATA_DIR / "uploads").mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "snapshots").mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        ensure_draft_baselines(conn)


def session_cookie_secure(request: Request) -> bool:
    public_base_url = os.environ.get("PAYMENT_PUBLIC_BASE_URL", "").strip()
    return public_base_url.lower().startswith("https://") if public_base_url else request.url.scheme == "https"


def session_expires_at() -> str:
    return (datetime.now() + timedelta(hours=12)).isoformat(timespec="microseconds")


def sso_redirect(url: str, status_code: int = 303) -> RedirectResponse:
    response = RedirectResponse(url=url, status_code=status_code)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


def finish_sso_redirect(provider: str, error: str | None = None) -> RedirectResponse:
    response = sso_redirect(f"/?sso_error={quote(error)}" if error else "/")
    response.delete_cookie(f"{provider}_login_flow", path=f"/api/auth/{provider}")
    return response


def require_login_provider(provider: str) -> None:
    if provider != {"eims": "eims", "hybrid": "dingtalk"}.get(auth_mode()):
        raise HTTPException(status_code=404, detail="SSO 未启用")


@app.get("/api/auth/config")
def auth_config(response: Response) -> Dict[str, str]:
    response.headers["Cache-Control"] = "no-store"
    return {"mode": auth_mode()}


@app.get("/api/auth/{provider}/start")
def sso_login_start(provider: str, request: Request) -> RedirectResponse:
    require_login_provider(provider)
    old_token = request.cookies.get("session")
    if old_token:
        with connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (old_token,))
    try:
        if provider == "dingtalk":
            config = dingtalk_sso.settings()
        else:
            config = eims_settings()
            endpoints = discover(config)
        with connect() as conn:
            flow = create_flow(conn, "login", provider)
        location = (dingtalk_sso.authorize_url(config, flow.state) if provider == "dingtalk"
                    else authorize_url(config, endpoints, flow))
        response = sso_redirect(location, 302)
        response.set_cookie(
            f"{provider}_login_flow", flow.flow_id, max_age=FLOW_TTL_SECONDS, httponly=True,
            secure=config.secure_cookies, samesite="lax", path=f"/api/auth/{provider}",
        )
    except SsoError as exc:
        response = finish_sso_redirect(provider, exc.code)
    response.delete_cookie("session")
    return response


def eims_account_binding(identity: dict[str, Any]) -> int:
    app_user_id = identity.get("app_user_id")
    if not isinstance(app_user_id, str) or not app_user_id:
        raise SsoError("binding_missing")
    if len(app_user_id) > 19 or not app_user_id.isascii() or not app_user_id.isdigit() or str(int(app_user_id)) != app_user_id:
        raise SsoError("invalid_binding")
    local_id = int(app_user_id)
    if local_id > 2**63 - 1:
        raise SsoError("invalid_binding")
    return local_id


@app.get("/api/auth/{provider}/callback")
def sso_login_callback(
    provider: str,
    request: Request,
    code: Optional[str] = None,
    auth_code: Optional[str] = Query(default=None, alias="authCode"),
    state: Optional[str] = None,
    error: Optional[str] = None,
) -> RedirectResponse:
    require_login_provider(provider)
    try:
        with connect() as conn:
            flow = consume_flow(conn, "login", request.cookies.get(f"{provider}_login_flow"), state, provider)
        if error:
            raise SsoError("access_denied" if error == "access_denied" else "authorization_failed")
        if provider == "dingtalk" and auth_code:
            if code and code != auth_code:
                raise SsoError("authorization_failed")
            code = auth_code
        if not code:
            raise SsoError("authorization_failed")

        if provider == "dingtalk":
            config = dingtalk_sso.settings()
            employee_id = dingtalk_sso.employee_id_for_code(config, code)
            lookup = "SELECT * FROM users WHERE dingtalk_user_id = ? AND deleted_at IS NULL"
            binding = employee_id
            audit_identity = {"dingtalk_user_id": employee_id}
        else:
            if not flow.code_verifier:
                raise SsoError("authorization_failed")
            config = eims_settings()
            identity = userinfo_for_code(config, discover(config), code, flow.code_verifier)
            lookup = "SELECT * FROM users WHERE id = ?"
            binding = eims_account_binding(identity)
            audit_identity = {"eims_sub": identity["sub"]}

        with connect() as conn:
            # Serialize issuing a session with an administrator changing its binding.
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(lookup, (binding,)).fetchone()
            if not row:
                raise SsoError("dingtalk_binding_missing" if provider == "dingtalk" else "account_missing")
            if not row["active"] or row["deleted_at"]:
                raise SsoError("account_disabled")
            local_id = row["id"]
            old_token = request.cookies.get("session")
            if old_token:
                conn.execute("DELETE FROM sessions WHERE token = ?", (old_token,))
            token = new_session_token()
            conn.execute(
                "INSERT INTO sessions (token, user_id, created_at, expires_at, auth_source, eims_sub) VALUES (?, ?, ?, ?, ?, ?)",
                (token, local_id, now_iso(), session_expires_at(), provider, audit_identity.get("eims_sub")),
            )
            write_audit(conn, local_id, f"auth.{provider}_login", "user", local_id, new_value=audit_identity)
    except SsoError as exc:
        return finish_sso_redirect(provider, exc.code)
    response = finish_sso_redirect(provider)
    response.set_cookie("session", token, httponly=True, secure=config.secure_cookies, samesite="lax", max_age=60 * 60 * 12)
    return response


@app.get("/api/auth/eims/logout/callback")
def eims_logout_callback(request: Request, state: Optional[str] = None) -> RedirectResponse:
    require_login_provider("eims")
    try:
        with connect() as conn:
            consume_flow(conn, "logout", request.cookies.get(LOGOUT_COOKIE), state)
    except SsoError:
        response = RedirectResponse(url="/?sso_error=invalid_logout_state", status_code=303)
    else:
        response = RedirectResponse(url="/?logged_out=1", status_code=303)
    response.delete_cookie(LOGOUT_COOKIE, path=FLOW_COOKIE_PATH)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.post("/api/auth/login")
def login(payload: LoginIn, request: Request, response: Response) -> Dict[str, Any]:
    if auth_mode() == "eims":
        raise HTTPException(status_code=403, detail="请使用 EIMS 登录")
    with connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE username = ? AND active = 1 AND deleted_at IS NULL", (payload.username,)).fetchone()
        if not row or not verify_password(payload.password, row["password_hash"]):
            raise HTTPException(status_code=401, detail="用户名或密码错误")
        token = new_session_token()
        conn.execute(
            "INSERT INTO sessions (token, user_id, created_at, expires_at, auth_source) VALUES (?, ?, ?, ?, 'local')",
            (token, row["id"], now_iso(), session_expires_at()),
        )
        write_audit(conn, row["id"], "auth.login", "user", row["id"], new_value={"username": row["username"]})
        public_user = user_public_with_permissions(conn, row)
    response.set_cookie("session", token, httponly=True, secure=session_cookie_secure(request), samesite="lax", max_age=60 * 60 * 12)
    return {"user": public_user}


@app.post("/api/auth/logout")
def logout(request: Request, response: Response) -> Dict[str, Any]:
    token = request.cookies.get("session")
    auth_source = None
    if token:
        with connect() as conn:
            row = conn.execute("SELECT user_id, auth_source FROM sessions WHERE token = ?", (token,)).fetchone()
            auth_source = row["auth_source"] if row else None
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))
    response.delete_cookie("session")
    result: Dict[str, Any] = {"status": "ok"}
    if auth_source == "eims" and auth_mode() == "eims":
        try:
            config = eims_settings()
            endpoints = discover(config)
            with connect() as conn:
                flow = create_flow(conn, "logout")
            result["redirect_url"] = logout_url(config, endpoints, flow.state)
            response.set_cookie(
                LOGOUT_COOKIE, flow.flow_id, max_age=FLOW_TTL_SECONDS, httponly=True,
                secure=config.secure_cookies, samesite="lax", path=FLOW_COOKIE_PATH,
            )
        except SsoError:
            result["eims_logout_unavailable"] = True
    return result


@app.get("/api/me")
def me(response: Response, user: Dict[str, Any] = Depends(current_user)) -> Dict[str, Any]:
    response.headers["Cache-Control"] = "no-store"
    with connect() as conn:
        return {"user": user_public_with_permissions(conn, user)}


@app.get("/api/cost-centers", dependencies=[Depends(current_china_user)])
def list_cost_centers() -> Dict[str, Any]:
    return {"entries": COST_CENTERS}


def normalized_request_grid_preference(value: Any = None) -> Dict[str, Any]:
    source = value if isinstance(value, dict) else {}
    requested_order = source.get("order") if isinstance(source.get("order"), list) else []
    requested_hidden = source.get("hidden") if isinstance(source.get("hidden"), list) else []
    allowed = set(REQUEST_GRID_COLUMN_KEYS)
    order: list[str] = []
    for key in requested_order:
        normalized = str(key or "").strip()
        if normalized in allowed and normalized not in order:
            order.append(normalized)
    if "dingding_id" in order and "business_unit" not in order:
        order.insert(order.index("dingding_id") + 1, "business_unit")
    order.extend(key for key in REQUEST_GRID_COLUMN_KEYS if key not in order)
    hidden = {
        str(key or "").strip()
        for key in requested_hidden
        if str(key or "").strip() in allowed
    }
    if not source:
        hidden = set(REQUEST_GRID_COLUMN_KEYS) - set(REQUEST_GRID_DEFAULT_VISIBLE)
    if len(hidden) >= len(REQUEST_GRID_COLUMN_KEYS):
        hidden.discard(REQUEST_GRID_DEFAULT_VISIBLE[0])
    return {"version": 1, "order": order, "hidden": [key for key in order if key in hidden]}


@app.get("/api/me/preferences/request-grid")
def get_request_grid_preference(user: Dict[str, Any] = Depends(current_china_user)) -> Dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            "SELECT value_json FROM user_ui_preferences WHERE user_id = ? AND preference_key = ?",
            (user["id"], REQUEST_GRID_PREFERENCE_KEY),
        ).fetchone()
    try:
        value = json.loads(row["value_json"]) if row else None
    except (TypeError, ValueError, json.JSONDecodeError):
        value = None
    return {"preference": normalized_request_grid_preference(value)}


@app.put("/api/me/preferences/request-grid")
def update_request_grid_preference(
    payload: RequestGridPreferenceIn,
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    allowed = set(REQUEST_GRID_COLUMN_KEYS)
    submitted = [str(key or "").strip() for key in [*payload.order, *payload.hidden]]
    invalid = sorted({key for key in submitted if key not in allowed})
    if invalid:
        raise HTTPException(status_code=400, detail=f"不支持的列：{', '.join(invalid)}")
    preference = normalized_request_grid_preference({"order": payload.order, "hidden": payload.hidden})
    timestamp = now_iso()
    with connect() as conn:
        conn.execute(
            """
            INSERT INTO user_ui_preferences (user_id, preference_key, value_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, preference_key) DO UPDATE SET
                value_json = excluded.value_json,
                updated_at = excluded.updated_at
            """,
            (
                user["id"],
                REQUEST_GRID_PREFERENCE_KEY,
                json.dumps(preference, ensure_ascii=False),
                timestamp,
            ),
        )
    return {"preference": preference}


@app.post("/api/auth/change-password")
def change_password(
    payload: ChangePasswordIn,
    request: Request,
    user: Dict[str, Any] = Depends(current_user),
) -> Dict[str, Any]:
    if auth_mode() == "eims":
        raise HTTPException(status_code=403, detail="SSO 模式下不能修改本地密码")
    if not payload.current_password or not payload.new_password or not payload.confirm_password:
        raise HTTPException(status_code=400, detail="当前密码、新密码和确认密码不能为空")
    if len(payload.new_password) < 6:
        raise HTTPException(status_code=400, detail="新密码至少需要 6 位")
    if payload.new_password != payload.confirm_password:
        raise HTTPException(status_code=400, detail="两次输入的新密码不一致")

    current_token = request.cookies.get("session")
    if not current_token:
        raise HTTPException(status_code=401, detail="登录已失效")

    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM users WHERE id = ? AND active = 1 AND deleted_at IS NULL",
            (user["id"],),
        ).fetchone()
        if not row or not verify_password(payload.current_password, row["password_hash"]):
            raise HTTPException(status_code=400, detail="当前密码错误")
        if verify_password(payload.new_password, row["password_hash"]):
            raise HTTPException(status_code=400, detail="新密码不能与当前密码相同")

        signed_out_sessions = int(
            conn.execute(
                "SELECT COUNT(*) AS count FROM sessions WHERE user_id = ? AND token <> ?",
                (user["id"], current_token),
            ).fetchone()["count"]
        )
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (hash_password(payload.new_password), user["id"]),
        )
        conn.execute(
            "DELETE FROM sessions WHERE user_id = ? AND token <> ?",
            (user["id"], current_token),
        )
        write_audit(
            conn,
            user["id"],
            "user.change_password",
            "user",
            user["id"],
            new_value={"signed_out_sessions": signed_out_sessions},
        )
    return {"status": "ok", "signed_out_sessions": signed_out_sessions}


def daily_payables_http_error(exc: DailyPayablesError) -> HTTPException:
    return HTTPException(
        status_code=422,
        detail={"code": exc.code, "message": exc.message},
    )


@app.get("/api/daily-payables/summary")
def get_daily_payables_summary(
    selected_date: date = Query(alias="date"),
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    try:
        with connect() as conn:
            return daily_snapshot(
                conn,
                selected_date,
                china_only=False,
                **daily_payables_sheet_access(conn, user),
            )
    except DailyPayablesError as exc:
        raise daily_payables_http_error(exc) from exc


@app.get("/api/daily-payables/details")
def get_daily_payables_details(
    selected_date: date = Query(alias="date"),
    currency: str = "",
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    normalized_currency = str(currency or "").strip().upper()
    if normalized_currency and normalized_currency not in SUPPORTED_CURRENCIES:
        raise HTTPException(status_code=400, detail="仅支持 CNY、USD 和 MXN")
    try:
        with connect() as conn:
            result = daily_snapshot(
                conn,
                selected_date,
                include_details=True,
                china_only=False,
                **daily_payables_sheet_access(conn, user),
            )
    except DailyPayablesError as exc:
        raise daily_payables_http_error(exc) from exc
    if normalized_currency:
        result["items"] = [
            item for item in result["items"] if item["currency"] == normalized_currency
        ]
    result["currency"] = normalized_currency or None
    return result


@app.get("/api/daily-payables/trend")
def get_daily_payables_trend(
    start: date,
    end: date,
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    try:
        with connect() as conn:
            return daily_trend(
                conn,
                start,
                end,
                china_only=False,
                **daily_payables_sheet_access(conn, user),
            )
    except DailyPayablesError as exc:
        raise daily_payables_http_error(exc) from exc


@app.get("/api/daily-payables/export.xlsx")
def export_daily_payables(
    start: date,
    end: date,
    user: Dict[str, Any] = Depends(current_china_user),
) -> FileResponse:
    if not _DAILY_PAYABLES_EXPORT_SLOTS.acquire(blocking=False):
        raise HTTPException(
            status_code=429,
            detail={"code": "EXPORT_BUSY", "message": "当前导出任务较多，请稍后重试"},
        )
    output_path: Optional[Path] = None
    try:
        with connect() as conn:
            validate_daily_export_range(conn, start, end)
            output_path = export_daily_payables_workbook(
                iter_daily_snapshots(
                    conn,
                    start,
                    end,
                    include_details=True,
                    china_only=False,
                    **daily_payables_sheet_access(conn, user),
                )
            )
    except DailyPayablesError as exc:
        if output_path:
            output_path.unlink(missing_ok=True)
        _DAILY_PAYABLES_EXPORT_SLOTS.release()
        raise daily_payables_http_error(exc) from exc
    except Exception:
        if output_path:
            output_path.unlink(missing_ok=True)
        _DAILY_PAYABLES_EXPORT_SLOTS.release()
        raise

    assert output_path is not None

    cleanup_lock = Lock()
    cleaned = False

    def cleanup_export() -> None:
        nonlocal cleaned
        with cleanup_lock:
            if cleaned:
                return
            cleaned = True
        try:
            output_path.unlink(missing_ok=True)
        finally:
            _DAILY_PAYABLES_EXPORT_SLOTS.release()

    filename = f"每日应付_{start.strftime('%Y%m%d')}-{end.strftime('%Y%m%d')}.xlsx"
    return GuaranteedCleanupFileResponse(
        output_path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Cache-Control": "private, no-store"},
        cleanup=cleanup_export,
    )


@app.get("/api/batches")
def list_batches(user: Dict[str, Any] = Depends(current_china_user)) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN")
        prepare_payment_reviews(conn)
        access_sql, access_params = sheet_access_filter(conn, user, "p.source_sheet")
        active_sql = f"NOT {dingtalk_terminated_sql('p.raw_extra_json')} AND NOT prior_period_auto_import(p.id)"
        region_sql = workbench_scope(conn, "p")
        rows = conn.execute(
            f"""
            SELECT b.*, COUNT(p.id) AS request_count,
                   COALESCE(SUM(COALESCE(p.base_amount_cny, p.amount)), 0) AS total_amount,
                   COALESCE(SUM(COALESCE(p.paid_amount, 0) * COALESCE(p.fx_rate_cny_per_unit, 1)), 0) AS total_paid_amount,
                   COALESCE(SUM(({workbench_pending_sql('p.')}) * COALESCE(p.fx_rate_cny_per_unit, 1)), 0) AS total_pending_amount
            FROM request_batches b
            LEFT JOIN payment_requests p ON p.batch_id = b.id AND {access_sql} AND {active_sql} AND {region_sql}
            GROUP BY b.id
            ORDER BY COALESCE(b.end_date, b.created_at) DESC, b.id DESC
            """,
            access_params,
        ).fetchall()
        batches = [batch_public_for_user(conn, row, user) for row in rows]
    return {"batches": batches}


@app.post("/api/batches")
def create_batch(
    payload: BatchIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    timestamp = now_iso()
    with connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO request_batches (name, start_date, end_date, status, created_by, created_at, updated_at)
            VALUES (?, ?, ?, 'draft', ?, ?, ?)
            """,
            (payload.name, payload.start_date, payload.end_date, user["id"], timestamp, timestamp),
        )
        batch_id = cursor.lastrowid
        row = conn.execute("SELECT * FROM request_batches WHERE id = ?", (batch_id,)).fetchone()
        create_batch_snapshot(conn, int(batch_id), "baseline", user["id"], replace_existing=True)
        write_audit(conn, user["id"], "batch.create", "batch", batch_id, batch_id=batch_id, new_value=row_to_dict(row))
    return {"batch": row_to_dict(row)}


@app.post("/api/batches/{source_batch_id}/rollover")
def rollover_batch(
    source_batch_id: int,
    payload: RolloverIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    if not payload.name.strip():
        raise HTTPException(status_code=400, detail="新批次名称不能为空")
    if payload.copy_mode not in {"unfinished", "all"}:
        raise HTTPException(status_code=400, detail="复制模式无效")
    unfinished_only = (
        "AND COALESCE(NULLIF(TRIM(finance_review), ''), '未付款') != '已付款'"
        if payload.copy_mode == "unfinished" else ""
    )
    source_rows_sql = f"""
        SELECT * FROM payment_requests
        WHERE batch_id = ? AND NOT {dingtalk_payment_refused_sql()} {unfinished_only}
        ORDER BY source_sheet, source_row, id
    """
    with connect() as conn:
        initial_source = require_batch(conn, source_batch_id)
        initial_version = checked_expected_version(initial_source, payload.expected_batch_version, "request_batch", source_batch_id)
        approval_nos = {
            str(row["dingding_id"]).strip()
            for row in conn.execute(source_rows_sql, (source_batch_id,))
            if row["dingding_id"] and linked_dingtalk_workflow_instance(request_external_source(row))
        }
    workflows_by_approval: Dict[str, list[Dict[str, Any]]] = {}
    workflow_check_unavailable = False
    if approval_nos:
        try:
            for workflow in fetch_dingtalk_workflows(sorted(approval_nos)):
                workflows_by_approval.setdefault(str(workflow.get("approval_no") or "").strip(), []).append(workflow)
        except ExternalExpenseError:
            workflow_check_unavailable = True

    operation_id = uuid.uuid4().hex
    timestamp = now_iso()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, source_batch_id)
        source = require_batch(conn, source_batch_id)
        checked_expected_version(
            source,
            initial_version,
            "request_batch",
            source_batch_id,
        )
        source_sheet_order = canonical_sheet_order(batch_sheet_order(row_to_dict(source)))
        cursor = conn.execute(
            """
            INSERT INTO request_batches (
                parent_batch_id, name, start_date, end_date, status,
                source_file, sheet_order_json, created_by, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'draft', ?, ?, ?, ?, ?)
            """,
            (
                source_batch_id,
                payload.name,
                payload.start_date,
                payload.end_date,
                f"rollover:{source['name']}",
                json.dumps(source_sheet_order, ensure_ascii=False),
                user["id"],
                timestamp,
                timestamp,
            ),
        )
        target_batch_id = cursor.lastrowid
        source_rows = conn.execute(source_rows_sql, (source_batch_id,)).fetchall()
        copied_count = 0
        skipped_duplicate_rows = 0
        erp_owned_ids = erp_owned_request_ids(conn, source_batch_id)
        skipped_erp_owned_rows = 0
        held = payment_reviews(conn, source_batch_id, for_rollover=True, workflows=workflows_by_approval) if payload.copy_mode == "unfinished" else {}
        prior_imports = prior_period_auto_imports(conn, source_batch_id) if payload.copy_mode == "unfinished" else set()
        skipped_payment_review_rows = 0
        seen_request_keys: set[tuple[str, str, str]] = set()
        for source_row in source_rows:
            if int(source_row["id"]) in erp_owned_ids:
                skipped_erp_owned_rows += 1
                continue
            if source_row["id"] in prior_imports:
                continue
            if source_row["id"] in held:
                skipped_payment_review_rows += 1
                continue
            source_data = row_to_dict(source_row)
            approval_no = str(source_data.get("dingding_id") or "").strip()
            workflows = workflows_by_approval.get(approval_no, [])
            external_source = request_external_source(source_row)
            instance = linked_dingtalk_workflow_instance(external_source)
            if len(workflows) == 1 and instance and instance == str(workflows[0].get("process_instance_id") or "").strip():
                if dingtalk_payment_refused(resolve_effective_dingtalk_approval(external_source, workflows[0])):
                    continue
            duplicate_key = (
                approval_no,
                normalize_currency(source_data.get("currency")),
                content_hash(source_data),
            ) if approval_no else None
            if duplicate_key and duplicate_key in seen_request_keys:
                skipped_duplicate_rows += 1
                continue
            if duplicate_key:
                seen_request_keys.add(duplicate_key)
            copied_from_request_id = source_data["id"]
            for key in [
                "id",
                "batch_id",
                "created_by",
                "updated_by",
                "created_at",
                "updated_at",
                "content_hash",
                "version",
            ]:
                source_data.pop(key, None)
            source_data["copied_from_request_id"] = copied_from_request_id
            ensure_rollover_currency_anchors(source_data)
            new_request_id = insert_request(
                conn,
                target_batch_id,
                source_data,
                user["id"],
                ROLE_GENERAL_MANAGER,
                create_summary_payment=False,
                preserve_expected_payment_account_source=True,
            )
            copy_attachment_links(conn, copied_from_request_id, new_request_id, user["id"])
            copy_payment_records(conn, copied_from_request_id, new_request_id, user["id"])
            copied_count += 1
        target = conn.execute("SELECT * FROM request_batches WHERE id = ?", (target_batch_id,)).fetchone()
        write_audit(
            conn,
            user["id"],
            "batch.rollover",
            "batch",
            target_batch_id,
            target_batch_id,
            old_value={"source_batch_id": source_batch_id, "source_name": source["name"]},
            new_value={
                "target_batch_id": target_batch_id,
                "copied_count": copied_count,
                "skipped_payment_review_rows": skipped_payment_review_rows,
                "skipped_duplicate_rows": skipped_duplicate_rows,
                "skipped_erp_owned_rows": skipped_erp_owned_rows,
                "workflow_check_unavailable": workflow_check_unavailable,
                "copy_mode": payload.copy_mode,
            },
            operation_id=operation_id,
        )
        create_batch_snapshot(conn, int(target_batch_id), "baseline", user["id"], replace_existing=True)
    return {
        "batch": row_to_dict(target),
        "copied_count": copied_count,
        "skipped_payment_review_rows": skipped_payment_review_rows,
        "skipped_duplicate_rows": skipped_duplicate_rows,
        "skipped_erp_owned_rows": skipped_erp_owned_rows,
        "workflow_check_unavailable": workflow_check_unavailable,
        "copy_mode": payload.copy_mode,
        "operation_id": operation_id,
    }


@app.get("/api/batches/{batch_id}/dingtalk-auto-import")
def get_daily_import_summary(
    batch_id: int, user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        require_batch(conn, batch_id)
        return daily_import_summary(conn, batch_id, shanghai_today())


@app.get("/api/dingtalk-auto-import")
def get_auto_import_overview(user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES))) -> Dict[str, Any]:
    with connect() as conn:
        return daily_import_summary(conn, None, shanghai_today())


@app.get("/api/dingtalk-auto-import/unassigned")
def get_unassigned_auto_imports(
    approval_no: str = Query(default="", max_length=100),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        return {"requests": rows_to_dicts(list_unassigned_imports(conn, approval_no))}


@app.put("/api/batches/{batch_id}/dingtalk-auto-import/target")
def set_daily_import_target(
    batch_id: int, user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    from .scheduled_dingtalk_import import run_daily_import

    today = shanghai_today()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        batch = require_batch(conn, batch_id)
        try:
            start = date.fromisoformat(batch["start_date"] or "")
            end = date.fromisoformat(batch["end_date"] or "")
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="请先设置该草稿的起止日期") from exc
        if batch["status"] != "draft" or not start <= today <= end:
            raise HTTPException(status_code=400, detail="请选择日期涵盖今天的草稿批次")
        designate_daily_import_batch(conn, batch_id, user["id"])
        save_import_catch_up(conn, {"batch_id": batch_id, "requested_at": now_iso(), "status": "waiting"})
    # The target and retry receipt must be durable before reading the source database.
    run_daily_import(datetime.now(SHANGHAI_TZ), catch_up_batch_id=batch_id)
    with connect() as conn:
        return daily_import_summary(conn, batch_id, today)


@app.get("/api/dingtalk-auto-import/issues")
def list_daily_import_issues(
    batch_id: Optional[int] = None,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    today = shanghai_today()
    with connect() as conn:
        if batch_id is not None:
            require_batch(conn, batch_id)
        target = daily_import_batch(conn, today)
        if target is None or (batch_id is not None and target["id"] != batch_id):
            return {"issues": []}
        rows = current_import_issues(conn, *daily_import_period(conn, target, today))
    return {"issues": rows_to_dicts(rows)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/dingtalk-review")
def review_daily_import_request(
    batch_id: int, request_id: int, user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
    payment_review_key: str = "",
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if require_batch(conn, batch_id)["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能在草稿批次确认钉钉请款")
        request = require_accessible_request(conn, batch_id, request_id, user)
        logical_id = request["logical_request_id"] or request["id"]
        review = conn.execute(
            "SELECT reviewed_at FROM dingtalk_import_reviews WHERE logical_request_id = ?", (logical_id,)
        ).fetchone()
        held = payment_reviews(conn, batch_id).get(request_id)
        if held or payment_review_key:
            if not held:
                receipt = conn.execute("""
                    SELECT created_at FROM audit_logs WHERE action=? AND entity_id=?
                    AND json_extract(new_value_json, '$.payment_review_key')=? ORDER BY id DESC LIMIT 1
                """, (REVIEW_ACTION, logical_id, payment_review_key)).fetchone()
                if receipt:
                    return {"reviewed_at": receipt["created_at"]}
            if not held or payment_review_key != held.key:
                raise HTTPException(status_code=409, detail="请刷新付款证据，核对后再确认仍需付款")
            reviewed_at = now_iso()
            write_audit(conn, user["id"], REVIEW_ACTION, "request", logical_id, batch_id,
                        new_value={"request_id": request_id, "payment_review_key": held.key, "reason": held.reason})
            conn.execute("""UPDATE dingtalk_import_reviews SET reviewed_at=?, reviewed_by=?
                            WHERE logical_request_id=? AND reviewed_at IS NULL""", (reviewed_at, user["id"], logical_id))
            return {"reviewed_at": reviewed_at}
        if review is None:
            raise HTTPException(status_code=404, detail="该请款没有钉钉导入核对任务")
        if review["reviewed_at"]:
            return {"reviewed_at": review["reviewed_at"]}
        reviewed_at = now_iso()
        conn.execute(
            """
            UPDATE dingtalk_import_reviews SET reviewed_at = ?, reviewed_by = ?
            WHERE logical_request_id = ?
            """,
            (reviewed_at, user["id"], logical_id),
        )
        write_audit(
            conn, user["id"], "dingtalk.import_review", "request", request_id, batch_id,
            new_value={"reviewed_at": reviewed_at},
        )
    return {"reviewed_at": reviewed_at}


@app.get("/api/batches/{batch_id}")
def get_batch(batch_id: int, user: Dict[str, Any] = Depends(current_china_user)) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN")
        prepare_payment_reviews(conn, batch_id)
        access_sql, access_params = sheet_access_filter(conn, user, "p.source_sheet")
        active_join_sql = f"NOT {dingtalk_terminated_sql('p.raw_extra_json')} AND NOT prior_period_auto_import(p.id)"
        region_join_sql = workbench_scope(conn, "p")
        row = conn.execute(
            f"""
            SELECT b.*, COUNT(p.id) AS request_count,
                   COALESCE(SUM(COALESCE(p.base_amount_cny, p.amount)), 0) AS total_amount,
                   COALESCE(SUM(COALESCE(p.paid_amount, 0) * COALESCE(p.fx_rate_cny_per_unit, 1)), 0) AS total_paid_amount,
                   COALESCE(SUM(({workbench_pending_sql('p.')}) * COALESCE(p.fx_rate_cny_per_unit, 1)), 0) AS total_pending_amount
            FROM request_batches b
            LEFT JOIN payment_requests p ON p.batch_id = b.id AND {access_sql} AND {active_join_sql} AND {region_join_sql}
            WHERE b.id = ?
            GROUP BY b.id
            """,
            [*access_params, batch_id],
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="批次不存在")
        stats_access_sql, stats_access_params = sheet_access_filter(conn, user, "source_sheet")
        active_stats_sql = f"NOT {dingtalk_terminated_sql()} AND NOT prior_period_auto_import(id)"
        region_stats_sql = workbench_scope(conn)
        stats = conn.execute(
            f"""
            SELECT payment_account, invoice_status, project, COUNT(*) AS count,
                   COALESCE(SUM(COALESCE(base_amount_cny, amount)), 0) AS amount,
                   COALESCE(SUM(COALESCE(paid_amount, 0) * COALESCE(fx_rate_cny_per_unit, 1)), 0) AS paid_amount,
                   COALESCE(SUM(({workbench_pending_sql()}) * COALESCE(fx_rate_cny_per_unit, 1)), 0) AS pending_amount
            FROM payment_requests
            WHERE batch_id = ? AND {stats_access_sql} AND {active_stats_sql} AND {region_stats_sql}
            GROUP BY payment_account, invoice_status, project
            """,
            [batch_id, *stats_access_params],
        ).fetchall()
        public_batch = batch_public_for_user(conn, row, user)
    return {"batch": public_batch, "stats": rows_to_dicts(stats)}


@app.put("/api/batches/{batch_id}/sheet-order")
def update_batch_sheet_order(
    batch_id: int,
    payload: SheetOrderIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    requested_order = canonical_sheet_order(payload.sheet_order)
    if any(len(name) > 200 for name in requested_order):
        raise HTTPException(status_code=400, detail="Sheet 名称不能超过 200 个字符")
    if len(requested_order) > 200:
        raise HTTPException(status_code=400, detail="Sheet 数量不能超过 200 个")

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        current_version = checked_expected_version(
            batch,
            payload.expected_batch_version,
            "request_batch",
            batch_id,
        )
        if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
            raise HTTPException(status_code=403, detail="归档批次只能由管理员或总经理调整 Sheet 顺序")
        row_backed_names = {
            canonical_sheet_name(row["sheet_name"])
            for row in conn.execute(
                f"""
                SELECT DISTINCT workbench_registered_sheet(source_sheet, raw_extra_json) AS sheet_name
                FROM payment_requests
                WHERE batch_id = ? AND NOT {dingtalk_terminated_sql()}
                """,
                (batch_id,),
            ).fetchall()
        }
        old_order = batch_sheet_order(row_to_dict(batch))
        if payload.workbench_groups:
            layout = workbench_sheet_layout(conn, batch_id, old_order, user)
            # Display groups can share one historical source name. Only
            # registered names can be reused without introducing a new tab.
            usage = Counter(sheet for sheets in layout.values() for sheet in sheets)
            registered_names = set(old_order) | row_backed_names
            requested_order = canonical_sheet_order(
                raw_sheet for group in requested_order
                for raw_sheet in ([sheet for sheet in layout.get(group, []) if usage[sheet] == 1 and sheet in registered_names] or [group])
            )
        final_order = list(requested_order)
        final_order.extend(sorted(row_backed_names - set(final_order)))
        timestamp = now_iso()
        cursor = conn.execute(
            """
            UPDATE request_batches
            SET sheet_order_json = ?, updated_at = ?, version = version + 1
            WHERE id = ? AND version = ?
            """,
            (json.dumps(final_order, ensure_ascii=False), timestamp, batch_id, current_version),
        )
        if cursor.rowcount != 1:
            current = require_batch(conn, batch_id)
            raise_version_conflict("request_batch", batch_id, int(current["version"] or 1))
        updated = conn.execute("SELECT * FROM request_batches WHERE id = ?", (batch_id,)).fetchone()
        write_audit(
            conn,
            user["id"],
            "batch.sheet_order.update",
            "batch",
            batch_id,
            batch_id=batch_id,
            old_value={"sheet_order": old_order},
            new_value={"sheet_order": final_order},
        )
        prepare_payment_reviews(conn, batch_id)
        public_batch = batch_public_for_user(conn, updated, user)
    return {"batch": public_batch}


@app.post("/api/batches/{batch_id}/archive")
def archive_batch(
    batch_id: int,
    expected_batch_version: Optional[int] = Query(default=None),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        row = require_batch(conn, batch_id)
        current_version = checked_expected_version(row, expected_batch_version, "request_batch", batch_id)
        if row["status"] == "archived":
            return {"batch": row_to_dict(row)}
        old_value = row_to_dict(row)
        cursor = conn.execute(
            """
            UPDATE request_batches
            SET status = 'archived', archived_by = ?, archived_at = ?, updated_at = ?, version = version + 1
            WHERE id = ? AND version = ?
            """,
            (user["id"], now_iso(), now_iso(), batch_id, current_version),
        )
        if cursor.rowcount != 1:
            current = require_batch(conn, batch_id)
            raise_version_conflict("request_batch", batch_id, int(current["version"] or 1))
        new_row = conn.execute("SELECT * FROM request_batches WHERE id = ?", (batch_id,)).fetchone()
        write_audit(conn, user["id"], "batch.archive", "batch", batch_id, batch_id, old_value, row_to_dict(new_row))
    return {"batch": row_to_dict(new_row)}


@app.post("/api/batches/{batch_id}/unarchive")
def unarchive_batch(
    batch_id: int,
    expected_batch_version: Optional[int] = Query(default=None),
    user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        row = require_batch(conn, batch_id)
        current_version = checked_expected_version(row, expected_batch_version, "request_batch", batch_id)
        if row["status"] == "draft":
            return {"batch": row_to_dict(row)}
        old_value = row_to_dict(row)
        cursor = conn.execute(
            """
            UPDATE request_batches
            SET status = 'draft', archived_by = NULL, archived_at = NULL,
                updated_at = ?, version = version + 1
            WHERE id = ? AND version = ?
            """,
            (now_iso(), batch_id, current_version),
        )
        if cursor.rowcount != 1:
            current = require_batch(conn, batch_id)
            raise_version_conflict("request_batch", batch_id, int(current["version"] or 1))
        new_row = conn.execute("SELECT * FROM request_batches WHERE id = ?", (batch_id,)).fetchone()
        write_audit(conn, user["id"], "batch.unarchive", "batch", batch_id, batch_id, old_value, row_to_dict(new_row))
    return {"batch": row_to_dict(new_row)}


@app.post("/api/batches/{batch_id}/snapshots/baseline")
def set_batch_baseline(
    batch_id: int,
    expected_batch_version: Optional[int] = Query(default=None),
    user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        current_version = checked_expected_version(
            batch,
            expected_batch_version,
            "request_batch",
            batch_id,
        )
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只有草稿批次可以设置还原点")
        snapshot = create_batch_snapshot(conn, batch_id, "baseline", user["id"], replace_existing=True)
        touch_batch(conn, batch_id, expected_version=current_version)
        write_audit(
            conn,
            user["id"],
            "batch.snapshot.baseline",
            "batch_snapshot",
            snapshot["id"],
            batch_id,
            new_value=snapshot,
            reason="设置草稿还原点",
        )
    return {"snapshot": snapshot}


@app.post("/api/batches/{batch_id}/restore-baseline")
def restore_batch_baseline(
    batch_id: int,
    expected_batch_version: Optional[int] = Query(default=None),
    user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        current_version = checked_expected_version(
            batch,
            expected_batch_version,
            "request_batch",
            batch_id,
        )
        try:
            result = restore_batch_from_baseline(conn, batch_id, user["id"])
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except FileNotFoundError as exc:
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        # A snapshot may contain an older batch version. The restore itself is a
        # new structural write, so its version must advance from the pre-restore
        # value instead of moving backwards with the snapshot.
        conn.execute(
            "UPDATE request_batches SET version = ?, updated_at = ? WHERE id = ?",
            (current_version + 1, now_iso(), batch_id),
        )
        write_audit(
            conn,
            user["id"],
            "batch.restore_baseline",
            "batch",
            batch_id,
            batch_id,
            old_value={"counts": result["before"], "pre_restore_snapshot": result["pre_restore_snapshot"]},
            new_value={"counts": result["after"], "baseline_snapshot": result["snapshot"]},
            reason="还原到初始状态",
        )
    return {
        "status": "restored",
        "snapshot_id": result["snapshot"]["id"],
        "pre_restore_snapshot_id": result["pre_restore_snapshot"]["id"],
        "before": result["before"],
        "after": result["after"],
        "preserved_erp_owned_rows": result["preserved_erp_owned_rows"],
    }


@app.delete("/api/batches/{batch_id}")
def delete_draft_batch(
    batch_id: int,
    expected_batch_version: Optional[int] = Query(default=None),
    user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES)),
) -> Dict[str, str]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        row = require_batch(conn, batch_id)
        current_version = checked_expected_version(
            row,
            expected_batch_version,
            "request_batch",
            batch_id,
        )
        if row["status"] != "draft":
            raise HTTPException(status_code=400, detail="已归档批次不能删除，请先恢复草稿后再删除")
        old_value = row_to_dict(row)
        request_ids = [
            int(item["id"])
            for item in conn.execute("SELECT id FROM payment_requests WHERE batch_id = ?", (batch_id,)).fetchall()
        ]
        file_paths = request_owned_file_paths(conn, request_ids)
        write_audit(conn, user["id"], "batch.delete_draft", "batch", batch_id, batch_id=batch_id, old_value=old_value)
        cursor = conn.execute(
            "DELETE FROM request_batches WHERE id = ? AND version = ?",
            (batch_id, current_version),
        )
        if cursor.rowcount != 1:
            current = require_batch(conn, batch_id)
            raise_version_conflict("request_batch", batch_id, int(current["version"] or 1))
        for file_path in set(file_paths):
            delete_file_if_unreferenced(conn, file_path)
        cleanup_batch_snapshot_files(batch_id)
    return {"status": "ok"}


@app.post("/api/batches/{batch_id}/corrections")
def correct_archived_request(
    batch_id: int,
    payload: CorrectionIn,
    user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES)),
) -> Dict[str, Any]:
    if not payload.reason.strip():
        raise HTTPException(status_code=400, detail="归档后更正必须填写原因")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        if batch["status"] != "archived":
            raise HTTPException(status_code=400, detail="只有归档批次需要走更正入口")
        old_row = conn.execute(
            "SELECT * FROM payment_requests WHERE id = ? AND batch_id = ?",
            (payload.request_id, batch_id),
        ).fetchone()
        if not old_row:
            raise HTTPException(status_code=404, detail="请款记录不存在")
        changed = update_request_row(
            conn,
            payload.request_id,
            payload.changes,
            user["id"],
            user["role"],
            expected_version=payload.expected_version,
        )
        new_row = require_request(conn, batch_id, payload.request_id)
        if changed:
            touch_batch(conn, batch_id)
            write_audit(
                conn,
                user["id"],
                "request.correction",
                "payment_request",
                payload.request_id,
                batch_id,
                row_to_dict(old_row),
                row_to_dict(new_row),
                payload.reason,
            )
    return {"request": workbench_request(new_row)}


def dingtalk_approval_field_sql(raw_extra_column: str, field: str) -> str:
    return (
        f"CASE WHEN json_valid(COALESCE({raw_extra_column}, '')) "
        f"THEN LOWER(TRIM(COALESCE(json_extract({raw_extra_column}, '$.external_source.{field}'), ''))) "
        "ELSE '' END"
    )


def dingtalk_terminated_sql(raw_extra_column: str = "raw_extra_json") -> str:
    status = dingtalk_approval_field_sql(raw_extra_column, "approval_status")
    return f"(({status}) = 'terminated')"


def dingtalk_payment_refused_sql(raw_extra_column: str = "raw_extra_json") -> str:
    result = dingtalk_approval_field_sql(raw_extra_column, "approval_result")
    refusals = ", ".join(f"'{value}'" for value in sorted(DINGTALK_EXPLICIT_REFUSAL_RESULTS))
    return f"(({result}) IN ({refusals}) AND NOT {dingtalk_terminated_sql(raw_extra_column)})"


def dingtalk_payment_refused(source: Dict[str, Any]) -> bool:
    return (
        str(source.get("approval_status") or "").strip().upper() != "TERMINATED"
        and str(source.get("approval_result") or "").strip().lower() in DINGTALK_EXPLICIT_REFUSAL_RESULTS
    )


def request_external_source(row: sqlite3.Row) -> Dict[str, Any]:
    raw_extra = row_to_dict(row).get("raw_extra")
    source = raw_extra.get("external_source") if isinstance(raw_extra, dict) else None
    return source if isinstance(source, dict) else {}


def workbench_pending_sql(prefix: str = "payment_requests.") -> str:
    return (f"CASE WHEN {dingtalk_payment_refused_sql(prefix + 'raw_extra_json')} OR workbench_payment_review({prefix}id) "
            f"THEN 0 ELSE COALESCE({prefix}pending_amount, 0) END")


def workbench_request(row: sqlite3.Row | Dict[str, Any], *, for_export: bool = False, payment_review: Optional[PaymentReview] = None) -> Dict[str, Any]:
    request = row_to_dict(row)
    if "dingtalk_review_pending" in request:
        request["dingtalk_review_pending"] = bool(request["dingtalk_review_pending"])
    if "recent_payment_review_pending" in request:
        request["recent_payment_review_pending"] = bool(request["recent_payment_review_pending"])
    if not for_export:
        request["business_unit"] = business_unit_for_applicant(effective_request_applicant(request))
        request["workbench_sheet"] = workbench_sheet_name(request.get("source_sheet"), request.get("raw_extra"))
    refused = request.pop("payment_refused", None)
    if refused is None:
        raw_extra = request.get("raw_extra")
        source = raw_extra.get("external_source") if isinstance(raw_extra, dict) else None
        refused = isinstance(source, dict) and dingtalk_payment_refused(source)
    if refused:
        request["payment_status"] = "拒绝付款"
        request["pending_amount"] = 0
        if for_export:
            request["finance_review"] = "拒绝付款"
    elif payment_review:
        request["dingtalk_payment_review_reason"] = payment_review.reason
        request["dingtalk_payment_review_key"] = payment_review.key
        request["dingtalk_review_pending"] = True
        if for_export:
            request["finance_review"] = "付款待核对"
            request["pending_amount"] = 0
    return request


def dingtalk_execution_region_sql(raw_extra_column: str = "raw_extra_json") -> str:
    return (
        f"CASE WHEN json_valid(COALESCE({raw_extra_column}, '')) "
        f"THEN TRIM(COALESCE(json_extract({raw_extra_column}, '$.external_source.execution_region'), '')) "
        "ELSE '' END"
    )


def request_lifecycle_for_user(user: Dict[str, Any], requested: str) -> str:
    lifecycle = str(requested or "active").strip().lower() or "active"
    if lifecycle not in {"active", "inactive", "all"}:
        raise HTTPException(status_code=400, detail="钉钉流程范围无效")
    if user["role"] == ROLE_BUSINESS:
        return "active"
    return lifecycle


def payment_request_filter_parts(
    batch_id: int,
    q: str = "",
    payment_account: str = "",
    invoice_status: str = "",
    pending_amount_min: Optional[float] = None,
    pending_amount_max: Optional[float] = None,
    finance_review: str = "",
    general_manager_approval: str = "",
    payment_status: str = "",
    source_sheet: str = "",
    workbench_sheet: str = "",
    dingtalk_lifecycle: str = "active",
    execution_region: str = "",
) -> tuple[list[str], list[Any]]:
    q = q.strip()
    payment_account = payment_account.strip()
    invoice_status = invoice_status.strip()
    finance_review = finance_review.strip()
    general_manager_approval = general_manager_approval.strip()
    payment_status = payment_status.strip()
    source_sheet = canonical_sheet_name(source_sheet) if source_sheet.strip() else ""
    workbench_sheet = workbench_sheet.strip()
    execution_region = execution_region.strip().lower()
    if execution_region not in {"", "china", "mexico"}:
        raise HTTPException(status_code=400, detail="执行地区筛选值无效")
    conditions = ["batch_id = ?"]
    params: list[Any] = [batch_id]
    terminated = dingtalk_terminated_sql()
    refused = dingtalk_payment_refused_sql()
    if dingtalk_lifecycle == "active":
        conditions.append(f"NOT {terminated} AND NOT prior_period_auto_import(payment_requests.id)")
    elif dingtalk_lifecycle == "inactive":
        conditions.append(f"({terminated} OR {refused})")
    if q:
        conditions.append(
            """
            (
                dingding_id LIKE ?
                OR COALESCE(applicant, '') LIKE ?
                OR COALESCE(raw_extra_json, '') LIKE ?
                OR summary LIKE ? OR payee_name LIKE ? OR payee_account LIKE ?
                OR project LIKE ? OR expense_type LIKE ? OR general_manager_opinion LIKE ? OR remark LIKE ?
            )
            """
        )
        needle = f"%{q}%"
        params.extend([needle] * 10)
    if payment_account:
        conditions.append("payment_account LIKE ?")
        params.append(f"%{payment_account}%")
    if invoice_status:
        conditions.append("invoice_status LIKE ?")
        params.append(f"%{invoice_status}%")
    if pending_amount_min is not None:
        conditions.append(f"({workbench_pending_sql()}) * COALESCE(fx_rate_cny_per_unit, 1) >= ?")
        params.append(pending_amount_min)
    if pending_amount_max is not None:
        conditions.append(f"({workbench_pending_sql()}) * COALESCE(fx_rate_cny_per_unit, 1) <= ?")
        params.append(pending_amount_max)
    normalized_finance_review = finance_review or {"未支付": "未付款", "已支付": "已付款"}.get(payment_status, payment_status)
    if normalized_finance_review == "拒绝付款":
        conditions.append(refused)
    elif normalized_finance_review == "付款待核对":
        conditions.append(f"(workbench_payment_review(payment_requests.id) AND NOT {refused})")
    elif normalized_finance_review == "近期付款":
        conditions.append("recent_payment_needs_review(payment_requests.id)")
    elif normalized_finance_review == "已完成":
        conditions.append(f"(finance_review = '已付款' OR {refused})")
    elif normalized_finance_review:
        conditions.append(f"(finance_review = ? AND NOT {refused})")
        params.append(normalized_finance_review)
        if normalized_finance_review == "未付款":
            conditions.append("NOT workbench_payment_review(payment_requests.id)")
    if general_manager_approval == "__empty_general_manager_approval__":
        conditions.append("(general_manager_approval IS NULL OR TRIM(general_manager_approval) = '')")
    elif general_manager_approval:
        conditions.append("general_manager_approval = ?")
        params.append(general_manager_approval)
    if source_sheet:
        conditions.append("source_sheet = ?")
        params.append(source_sheet)
    if workbench_sheet:
        conditions.append("workbench_sheet(source_sheet, raw_extra_json) = ?")
        params.append(workbench_sheet)
    if execution_region:
        region_sql = dingtalk_execution_region_sql()
        if execution_region == "china":
            conditions.append(f"(({region_sql}) LIKE '%中国%' OR LOWER({region_sql}) LIKE '%china%')")
        else:
            conditions.append(
                f"(({region_sql}) LIKE '%墨西哥%' "
                f"OR LOWER({region_sql}) LIKE '%mexico%' "
                f"OR LOWER({region_sql}) LIKE '%méxico%' "
                f"OR (({region_sql}) = '' AND UPPER(TRIM(COALESCE(currency, ''))) = 'MXN'))"
            )
    return conditions, params


@app.get("/api/batches/{batch_id}/requests")
def list_requests(
    batch_id: int,
    q: str = "",
    payment_account: str = "",
    invoice_status: str = "",
    pending_amount_min: Optional[float] = Query(default=None, ge=0),
    pending_amount_max: Optional[float] = Query(default=None, ge=0),
    finance_review: str = "",
    general_manager_approval: str = "",
    payment_status: str = "",
    source_sheet: str = "",
    workbench_sheet: str = "",
    dingtalk_lifecycle: str = "active",
    execution_region: str = "",
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    resolved_lifecycle = request_lifecycle_for_user(user, dingtalk_lifecycle)
    conditions, params = payment_request_filter_parts(
        batch_id,
        q=q,
        payment_account=payment_account,
        invoice_status=invoice_status,
        pending_amount_min=pending_amount_min,
        pending_amount_max=pending_amount_max,
        finance_review=finance_review,
        general_manager_approval=general_manager_approval,
        payment_status=payment_status,
        source_sheet=source_sheet,
        workbench_sheet=workbench_sheet,
        dingtalk_lifecycle=resolved_lifecycle,
        execution_region=execution_region,
    )
    with connect() as conn:
        conn.execute("BEGIN")
        require_batch(conn, batch_id)
        holds = prepare_payment_reviews(conn, batch_id)
        prepare_recent_payment_filter(conn, batch_id)
        access_sql, access_params = sheet_access_filter(conn, user)
        conditions.append(access_sql)
        params.extend(access_params)
        conditions.append(workbench_scope(conn))
        rows = conn.execute(
            f"""
            SELECT payment_requests.*,
                   {dingtalk_payment_refused_sql('payment_requests.raw_extra_json')} AS payment_refused,
                   erp_ownership.owner AS erp_payment_owner,
                   dingtalk_review.run_day AS dingtalk_auto_import_day,
                   dingtalk_review.reviewed_at AS dingtalk_reviewed_at,
                   dingtalk_review.logical_request_id IS NOT NULL
                       AND dingtalk_review.reviewed_at IS NULL AS dingtalk_review_pending,
                   recent_payment_needs_review(payment_requests.id) AS recent_payment_review_pending,
                   (SELECT COUNT(*) FROM payment_records WHERE payment_records.request_id = payment_requests.id) AS payment_count,
                   (SELECT MAX(COALESCE(original.created_at, CASE WHEN pay.source_type!='rollover' THEN pay.created_at END))
                        FROM payment_records pay LEFT JOIN payment_records original
                            ON original.id=pay.root_payment_id AND original.source_type!='rollover'
                        WHERE pay.request_id=payment_requests.id) AS last_payment_registered_at
            FROM payment_requests
            LEFT JOIN (SELECT logical_request_id AS erp_logical_root, owner FROM erp_operating_expense_ownership) erp_ownership
                ON erp_ownership.erp_logical_root=COALESCE(NULLIF(payment_requests.logical_request_id,0), payment_requests.id)
            LEFT JOIN dingtalk_import_reviews dingtalk_review
                ON dingtalk_review.logical_request_id=COALESCE(NULLIF(payment_requests.logical_request_id,0), payment_requests.id)
            WHERE {' AND '.join(conditions)}
            ORDER BY payment_requests.id DESC
            """,
            params,
        ).fetchall()
        totals = conn.execute(
            f"""
            SELECT COUNT(*) AS count,
                   COALESCE(SUM(amount), 0) AS amount,
                   COALESCE(SUM(paid_amount), 0) AS paid_amount,
                   COALESCE(SUM({workbench_pending_sql()}), 0) AS pending_amount
            FROM payment_requests WHERE {' AND '.join(conditions)}
            """,
            params,
        ).fetchone()
    return {"requests": [workbench_request(row, payment_review=holds.get(row["id"])) for row in rows], "totals": row_to_dict(totals)}


@app.post("/api/batches/{batch_id}/requests")
def create_request(
    batch_id: int,
    payload: RequestIn,
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, Any]:
    data = payload.dict(exclude_unset=True)
    with connect() as conn:
        ensure_editable(require_batch(conn, batch_id), user)
        ensure_business_can_create_in_sheet(conn, user, batch_id, data.get("source_sheet"))
    reject_direct_payment_summary_changes(data, creating=True)
    data = enforce_request_field_permissions(data, user["role"], creating=True)
    prepare_new_request_currency([data])
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        ensure_editable(batch, user)
        ensure_business_can_create_in_sheet(conn, user, batch_id, data.get("source_sheet"))
        reject_direct_payment_summary_changes(data, creating=True)
        request_id = insert_request(conn, batch_id, data, user["id"], user["role"], create_summary_payment=False, manual_entry=True)
        row = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        write_audit(conn, user["id"], "request.create", "payment_request", request_id, batch_id, new_value=row_to_dict(row))
    return {"request": workbench_request(row)}


@app.patch("/api/batches/{batch_id}/requests/bulk")
def bulk_save_requests(
    batch_id: int,
    payload: BulkRequestsIn,
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, Any]:
    for item in payload.creates:
        reject_direct_payment_summary_changes(item, creating=True)
    creates = [enforce_request_field_permissions(item, user["role"], creating=True) for item in payload.creates]
    with connect() as conn:
        ensure_bulk_editable(require_batch(conn, batch_id), user, payload.reason)
        for item in creates:
            ensure_business_can_create_in_sheet(conn, user, batch_id, item.get("source_sheet"))
    prepare_new_request_currency(creates)
    operation_id = uuid.uuid4().hex
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        ensure_bulk_editable(batch, user, payload.reason)
        created: list[int] = []
        updated: list[int] = []
        deleted: list[int] = []

        # Validate every optimistic-lock token before applying any part of the batch.
        for item in payload.updates:
            request_id = item.get("id")
            if not request_id:
                raise HTTPException(status_code=400, detail="批量更新缺少记录 id")
            row = require_accessible_request(conn, batch_id, int(request_id), user)
            checked_expected_version(
                row,
                item.get("expected_version"),
                "payment_request",
                int(request_id),
            )
        normalized_deletes = [bulk_delete_target(item) for item in payload.deletes]
        for request_id, expected_version in normalized_deletes:
            row = require_accessible_request(conn, batch_id, request_id, user)
            checked_expected_version(row, expected_version, "payment_request", request_id)

        for item in creates:
            ensure_business_can_create_in_sheet(conn, user, batch_id, item.get("source_sheet"))
            reject_direct_payment_summary_changes(item, creating=True)
            request_id = insert_request(conn, batch_id, item, user["id"], user["role"], create_summary_payment=False, manual_entry=True)
            row = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
            write_audit(
                conn,
                user["id"],
                "request.correction.create" if batch["status"] == "archived" else "request.bulk_create",
                "payment_request",
                request_id,
                batch_id,
                new_value=row_to_dict(row),
                reason=payload.reason,
                operation_id=operation_id,
            )
            created.append(request_id)
        for item in payload.updates:
            request_id = item.get("id")
            if not request_id:
                raise HTTPException(status_code=400, detail="批量更新缺少记录 id")
            old_row = require_accessible_request(conn, batch_id, int(request_id), user)
            expected_version = item.get("expected_version")
            changes = {key: value for key, value in item.items() if key not in {"id", "expected_version"}}
            ensure_business_sheet_unchanged(user, row_to_dict(old_row), changes)
            if not changes:
                continue
            if not update_request_row(
                conn,
                int(request_id),
                changes,
                user["id"],
                user["role"],
                expected_version=expected_version,
            ):
                continue
            new_row = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
            write_audit(
                conn,
                user["id"],
                "request.correction" if batch["status"] == "archived" else "request.bulk_update",
                "payment_request",
                int(request_id),
                batch_id,
                row_to_dict(old_row),
                row_to_dict(new_row),
                payload.reason,
                operation_id,
            )
            updated.append(int(request_id))
        for request_id, expected_version in normalized_deletes:
            old_row = require_accessible_request(conn, batch_id, request_id, user)
            current_version = checked_expected_version(
                old_row,
                expected_version,
                "payment_request",
                request_id,
            )
            ensure_can_delete_request_with_payments(conn, request_id, user)
            file_paths = request_owned_file_paths(conn, [request_id])
            record_request_state(
                conn,
                request_id,
                event_type="request.delete",
                event_key=f"request:delete:{request_id}:{current_version}",
                actor_id=user["id"],
                deleted=True,
            )
            cursor = conn.execute(
                "DELETE FROM payment_requests WHERE id = ? AND version = ?",
                (request_id, current_version),
            )
            if cursor.rowcount != 1:
                current = conn.execute("SELECT version FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
                if current:
                    raise_version_conflict("payment_request", request_id, int(current["version"] or 1))
                raise HTTPException(status_code=404, detail="请款记录不存在")
            for file_path in file_paths:
                delete_file_if_unreferenced(conn, file_path)
            write_audit(
                conn,
                user["id"],
                "request.correction.delete" if batch["status"] == "archived" else "request.bulk_delete",
                "payment_request",
                int(request_id),
                batch_id,
                row_to_dict(old_row),
                None,
                payload.reason,
                operation_id,
            )
            deleted.append(int(request_id))
        if updated or deleted:
            touch_batch(conn, batch_id)
    return {
        "operation_id": operation_id,
        "created": created,
        "updated": updated,
        "deleted": deleted,
        "counts": {"created": len(created), "updated": len(updated), "deleted": len(deleted)},
    }


@app.patch("/api/batches/{batch_id}/requests/{request_id}")
def update_request(
    batch_id: int,
    request_id: int,
    payload: RequestPatch,
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        old_row = require_accessible_request(conn, batch_id, request_id, user)
        if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
            raise HTTPException(status_code=403, detail="归档批次只能由管理员或总经理更正")
        if batch["status"] == "archived" and not payload.reason:
            raise HTTPException(status_code=400, detail="归档后更正必须填写原因")
        data = payload.dict(exclude_unset=True)
        reason = data.pop("reason", None)
        expected_version = data.pop("expected_version", None)
        ensure_business_sheet_unchanged(user, row_to_dict(old_row), data)
        changed = update_request_row(
            conn,
            request_id,
            data,
            user["id"],
            user["role"],
            expected_version=expected_version,
        )
        new_row = require_request(conn, batch_id, request_id)
        if changed:
            touch_batch(conn, batch_id)
            write_audit(
                conn,
                user["id"],
                "request.correction" if batch["status"] == "archived" else "request.update",
                "payment_request",
                request_id,
                batch_id,
                row_to_dict(old_row),
                row_to_dict(new_row),
                reason,
            )
    return {"request": workbench_request(new_row)}


def parse_fx_rate_date(value: str) -> date:
    try:
        parsed = date.fromisoformat(str(value or "").strip())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="汇率日期格式无效") from exc
    if parsed > date.today():
        raise HTTPException(status_code=400, detail="汇率日期不能晚于今天")
    return parsed


def request_cny_anchor(request_row: Dict[str, Any]) -> float:
    if request_row.get("base_amount_cny") is not None:
        return money(request_row["base_amount_cny"])
    currency = normalize_currency(request_row.get("currency"), default="CNY")
    rate = float(request_row.get("fx_rate_cny_per_unit") or (1 if currency == "CNY" else 0))
    if rate <= 0:
        raise HTTPException(status_code=400, detail="当前记录缺少人民币基准金额，无法安全换算")
    return multiply_money(request_row.get("amount") or 0, rate)


def currency_conversion_preview_data(
    request_row: Dict[str, Any],
    payments: list[Dict[str, Any]],
    target_rate: Dict[str, Any],
    mode: str = "convert",
) -> Dict[str, Any]:
    if mode not in {"convert", "correct"}:
        raise HTTPException(status_code=400, detail="币种处理方式无效")
    source_currency = normalize_currency(request_row.get("currency"), default="CNY") or "CNY"
    target_currency = str(target_rate["currency"])
    source_rate = float(request_row.get("fx_rate_cny_per_unit") or (1 if source_currency == "CNY" else 0))
    before_base_amount = request_cny_anchor(request_row)
    target_rate_value = float(target_rate["cny_per_unit"])
    before_amount = money(request_row.get("amount") or 0)
    target_amount = (
        divide_money(before_base_amount, target_rate_value)
        if mode == "convert"
        else before_amount
    )
    base_amount = (
        before_base_amount
        if mode == "convert"
        else multiply_money(target_amount, target_rate_value)
    )
    converted_payments: list[Dict[str, Any]] = []
    payment_base_total = 0.0
    for payment in payments:
        before_payment_amount = money(payment.get("amount") or 0)
        if mode == "correct":
            after_payment_amount = before_payment_amount
            payment_base = multiply_money(after_payment_amount, target_rate_value)
        else:
            payment_base = payment.get("base_amount_cny")
            if payment_base is None:
                if source_rate <= 0:
                    raise HTTPException(status_code=400, detail="付款明细缺少人民币基准金额")
                payment_base = multiply_money(before_payment_amount, source_rate)
            payment_base = money(payment_base)
            after_payment_amount = divide_money(payment_base, target_rate_value)
        payment_base_total = money(payment_base_total + payment_base)
        converted_payments.append(
            {
                "id": int(payment["id"]),
                "before_amount": before_payment_amount,
                "after_amount": after_payment_amount,
                "base_amount_cny": payment_base,
                "payment_date": payment.get("payment_date"),
            }
        )
    target_paid = (
        divide_money(payment_base_total, target_rate_value)
        if mode == "convert"
        else money(sum(item["after_amount"] for item in converted_payments))
    )
    if converted_payments and mode == "convert":
        rounded_sum = money(sum(item["after_amount"] for item in converted_payments))
        correction = money(target_paid - rounded_sum)
        converted_payments[-1]["after_amount"] = money(converted_payments[-1]["after_amount"] + correction)
    target_pending = money(target_amount - target_paid)
    if target_pending < -0.01:
        raise HTTPException(status_code=400, detail="换算后累计已付超过应付金额")
    return {
        "request_id": int(request_row["id"]),
        "request_version": int(request_row.get("version") or 1),
        "mode": mode,
        "source_currency": source_currency,
        "target_currency": target_currency,
        "requested_rate_date": target_rate["requested_date"],
        "actual_rate_date": target_rate["actual_date"],
        "used_previous_rate": bool(target_rate.get("fallback")),
        "source_rate": source_rate or None,
        "target_rate": target_rate_value,
        "before_base_amount_cny": before_base_amount,
        "base_amount_cny": base_amount,
        "payment_count": len(converted_payments),
        "before": {
            "amount": before_amount,
            "paid_amount": money(request_row.get("paid_amount") or 0),
            "pending_amount": money(request_row.get("pending_amount") or 0),
        },
        "after": {
            "amount": target_amount,
            "paid_amount": target_paid,
            "pending_amount": max(0.0, target_pending),
        },
        "payments": converted_payments,
    }


def require_currency_conversion_permission(batch, user: Dict[str, Any], reason: Optional[str]) -> None:
    if user["role"] not in FINANCE_FIELD_ROLES:
        raise HTTPException(status_code=403, detail="只有财务、总经理或管理员可以切换币种")
    if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
        raise HTTPException(status_code=403, detail="归档批次只能由总经理或管理员更正币种")
    if batch["status"] == "archived" and not str(reason or "").strip():
        raise HTTPException(status_code=400, detail="归档后换算必须填写更正原因")


def foreign_amount_correction_preview_data(
    request_row: Dict[str, Any],
    payments: list[Dict[str, Any]],
    target_rate: Dict[str, Any],
    target_amount: float,
) -> Dict[str, Any]:
    currency = normalize_currency(request_row.get("currency"), default="CNY") or "CNY"
    if currency == "CNY":
        raise HTTPException(status_code=400, detail="人民币应付金额可直接修改，无需汇率确认")
    if str(target_rate.get("currency") or "") != currency:
        raise HTTPException(status_code=400, detail="汇率币种与请款币种不一致")
    try:
        amount = money(target_amount)
    except FxRateError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if amount <= 0:
        raise HTTPException(status_code=400, detail="应付金额必须大于 0")
    paid_amount = money(sum(float(payment.get("amount") or 0) for payment in payments))
    if paid_amount > amount + 0.000001:
        raise HTTPException(status_code=400, detail=f"应付金额不能低于累计已支付金额 {paid_amount:.2f}")
    rate = float(target_rate["cny_per_unit"])
    return {
        "request_id": int(request_row["id"]),
        "request_version": int(request_row.get("version") or 1),
        "currency": currency,
        "requested_rate_date": target_rate["requested_date"],
        "actual_rate_date": target_rate["actual_date"],
        "used_previous_rate": bool(target_rate.get("fallback")),
        "rate": rate,
        "before_base_amount_cny": request_cny_anchor(request_row),
        "base_amount_cny": multiply_money(amount, rate),
        "payment_count": len(payments),
        "before": {
            "amount": money(request_row.get("amount") or 0),
            "paid_amount": money(request_row.get("paid_amount") or paid_amount),
            "pending_amount": money(request_row.get("pending_amount") or 0),
        },
        "after": {
            "amount": amount,
            "paid_amount": paid_amount,
            "pending_amount": money(amount - paid_amount),
        },
    }


@app.post("/api/batches/{batch_id}/requests/{request_id}/amount-correction/preview")
def preview_foreign_request_amount_correction(
    batch_id: int,
    request_id: int,
    payload: ForeignAmountCorrectionIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    requested_date = parse_fx_rate_date(payload.rate_date)
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        require_currency_conversion_permission(batch, user, payload.reason)
        request_row = row_to_dict(require_accessible_request(conn, batch_id, request_id, user))
        currency = normalize_currency(request_row.get("currency"), default="CNY") or "CNY"
        payments = rows_to_dicts(
            conn.execute("SELECT * FROM payment_records WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
        )
    try:
        target_rate = fetch_rates(requested_date, [currency])[currency]
    except FxRateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"preview": foreign_amount_correction_preview_data(request_row, payments, target_rate, payload.amount)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/amount-correction/apply")
def apply_foreign_request_amount_correction(
    batch_id: int,
    request_id: int,
    payload: ForeignAmountCorrectionIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    requested_date = parse_fx_rate_date(payload.rate_date)
    with connect() as conn:
        initial_row = row_to_dict(require_accessible_request(conn, batch_id, request_id, user))
        currency = normalize_currency(initial_row.get("currency"), default="CNY") or "CNY"
    try:
        target_rate = fetch_rates(requested_date, [currency])[currency]
    except FxRateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        require_currency_conversion_permission(batch, user, payload.reason)
        request_row = row_to_dict(require_accessible_request(conn, batch_id, request_id, user))
        current_version = checked_expected_version(
            request_row,
            payload.expected_version,
            "payment_request",
            request_id,
        )
        current_currency = normalize_currency(request_row.get("currency"), default="CNY") or "CNY"
        if current_currency != currency:
            raise HTTPException(status_code=409, detail="请款币种已发生变化，请刷新后重试")
        payments = rows_to_dicts(
            conn.execute("SELECT * FROM payment_records WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
        )
        preview = foreign_amount_correction_preview_data(request_row, payments, target_rate, payload.amount)
        timestamp = now_iso()
        cursor = conn.execute(
            """
            UPDATE payment_requests
            SET amount = ?, base_amount_cny = ?, fx_rate_cny_per_unit = ?,
                fx_rate_date = ?, fx_rate_actual_date = ?, updated_by = ?, updated_at = ?,
                version = version + 1
            WHERE id = ? AND version = ?
            """,
            (
                preview["after"]["amount"],
                preview["base_amount_cny"],
                preview["rate"],
                preview["requested_rate_date"],
                preview["actual_rate_date"],
                user["id"],
                timestamp,
                request_id,
                current_version,
            ),
        )
        if cursor.rowcount != 1:
            current = require_accessible_request(conn, batch_id, request_id, user)
            raise_version_conflict("payment_request", request_id, int(current["version"] or 1))
        refresh_payment_summaries(conn, request_id, bump_version=False)
        updated = row_to_dict(conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone())
        conn.execute("UPDATE payment_requests SET content_hash = ? WHERE id = ?", (content_hash(updated), request_id))
        record_request_state(
            conn,
            request_id,
            event_type="request.amount_correct",
            event_key=f"request:amount-correct:{request_id}:{current_version + 1}",
            actor_id=user["id"],
        )
        touch_batch(conn, batch_id)
        write_audit(
            conn,
            user["id"],
            "request.amount_correct",
            "payment_request",
            request_id,
            batch_id=batch_id,
            old_value={
                "currency": currency,
                "amount": request_row.get("amount"),
                "base_amount_cny": request_row.get("base_amount_cny"),
            },
            new_value={
                "currency": currency,
                "amount": preview["after"]["amount"],
                "base_amount_cny": preview["base_amount_cny"],
                "rate_date": preview["requested_rate_date"],
                "actual_rate_date": preview["actual_rate_date"],
                "rate": preview["rate"],
                "payment_count": preview["payment_count"],
            },
            reason=payload.reason,
        )
    return {"status": "ok", "preview": preview, "request": workbench_request(updated)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/currency-conversion/preview")
def preview_request_currency_conversion(
    batch_id: int,
    request_id: int,
    payload: CurrencyConversionIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    target_currency = normalize_currency(payload.target_currency)
    if target_currency not in SUPPORTED_CURRENCIES:
        raise HTTPException(status_code=400, detail="仅支持 CNY、USD 和 MXN")
    requested_date = parse_fx_rate_date(payload.rate_date)
    mode = str(payload.mode or "convert").strip().lower()
    if mode not in {"convert", "correct"}:
        raise HTTPException(status_code=400, detail="币种处理方式无效")
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        require_currency_conversion_permission(batch, user, payload.reason)
        request_row = row_to_dict(require_accessible_request(conn, batch_id, request_id, user))
        if normalize_currency(request_row.get("currency"), default="CNY") == target_currency:
            raise HTTPException(status_code=400, detail="目标币种与当前币种相同")
        payments = rows_to_dicts(
            conn.execute("SELECT * FROM payment_records WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
        )
    try:
        target_rate = fetch_rates(requested_date, [target_currency])[target_currency]
    except FxRateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"preview": currency_conversion_preview_data(request_row, payments, target_rate, mode)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/currency-conversion/apply")
def apply_request_currency_conversion(
    batch_id: int,
    request_id: int,
    payload: CurrencyConversionIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    target_currency = normalize_currency(payload.target_currency)
    if target_currency not in SUPPORTED_CURRENCIES:
        raise HTTPException(status_code=400, detail="仅支持 CNY、USD 和 MXN")
    requested_date = parse_fx_rate_date(payload.rate_date)
    mode = str(payload.mode or "convert").strip().lower()
    if mode not in {"convert", "correct"}:
        raise HTTPException(status_code=400, detail="币种处理方式无效")
    try:
        target_rate = fetch_rates(requested_date, [target_currency])[target_currency]
    except FxRateError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        require_currency_conversion_permission(batch, user, payload.reason)
        request_row = row_to_dict(require_accessible_request(conn, batch_id, request_id, user))
        current_version = checked_expected_version(
            request_row,
            payload.expected_version,
            "payment_request",
            request_id,
        )
        if normalize_currency(request_row.get("currency"), default="CNY") == target_currency:
            raise HTTPException(status_code=400, detail="目标币种与当前币种相同")
        payments = rows_to_dicts(
            conn.execute("SELECT * FROM payment_records WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
        )
        preview = currency_conversion_preview_data(request_row, payments, target_rate, mode)
        timestamp = now_iso()
        cursor = conn.execute(
            """
            UPDATE payment_requests
            SET currency = ?, amount = ?, base_amount_cny = ?, fx_rate_cny_per_unit = ?,
                fx_rate_date = ?, fx_rate_actual_date = ?, updated_by = ?, updated_at = ?,
                version = version + 1
            WHERE id = ? AND version = ?
            """,
            (
                target_currency,
                preview["after"]["amount"],
                preview["base_amount_cny"],
                preview["target_rate"],
                preview["requested_rate_date"],
                preview["actual_rate_date"],
                user["id"],
                timestamp,
                request_id,
                current_version,
            ),
        )
        if cursor.rowcount != 1:
            current = require_accessible_request(conn, batch_id, request_id, user)
            raise_version_conflict("payment_request", request_id, int(current["version"] or 1))
        for converted in preview["payments"]:
            old_payment = next(item for item in payments if int(item["id"]) == int(converted["id"]))
            new_hash = payment_record_hash(
                request_id,
                converted["after_amount"],
                old_payment.get("payment_date"),
                old_payment.get("payer"),
                old_payment.get("bank_reference"),
            )
            conn.execute(
                """
                UPDATE payment_records
                SET amount = ?, base_amount_cny = ?, fx_rate_cny_per_unit = ?,
                    fx_rate_date = ?, fx_rate_actual_date = ?, content_hash = ?,
                    updated_by = ?, updated_at = ?, version = version + 1
                WHERE id = ? AND request_id = ?
                """,
                (
                    converted["after_amount"],
                    converted["base_amount_cny"],
                    preview["target_rate"],
                    preview["requested_rate_date"],
                    preview["actual_rate_date"],
                    new_hash,
                    user["id"],
                    timestamp,
                    converted["id"],
                    request_id,
                ),
            )
        refresh_payment_summaries(conn, request_id, bump_version=False)
        updated_row = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        updated = row_to_dict(updated_row)
        conn.execute("UPDATE payment_requests SET content_hash = ? WHERE id = ?", (content_hash(updated), request_id))
        record_request_state(
            conn,
            request_id,
            event_type="request.currency_correct" if mode == "correct" else "request.currency_convert",
            event_key=f"request:currency:{mode}:{request_id}:{current_version + 1}",
            actor_id=user["id"],
        )
        touch_batch(conn, batch_id)
        write_audit(
            conn,
            user["id"],
            "request.currency_correct" if mode == "correct" else "request.currency_convert",
            "payment_request",
            request_id,
            batch_id=batch_id,
            old_value={
                "currency": request_row.get("currency"),
                "amount": request_row.get("amount"),
                "paid_amount": request_row.get("paid_amount"),
                "pending_amount": request_row.get("pending_amount"),
            },
            new_value={
                "mode": mode,
                "currency": target_currency,
                **preview["after"],
                "rate_date": preview["requested_rate_date"],
                "actual_rate_date": preview["actual_rate_date"],
                "rate": preview["target_rate"],
                "payment_count": preview["payment_count"],
            },
            reason=payload.reason,
        )
        payment_rows = payment_records_public(conn, request_id)
    return {"status": "ok", "preview": preview, "request": workbench_request(updated), "payments": payment_rows}


def historical_currency_candidates(conn, batch_id: int) -> list[Dict[str, Any]]:
    rows = rows_to_dicts(
        conn.execute("SELECT * FROM payment_requests WHERE batch_id = ? ORDER BY id", (batch_id,)).fetchall()
    )
    candidates: list[Dict[str, Any]] = []
    for row in rows:
        external = (row.get("raw_extra") or {}).get("external_source") or {}
        source_currency = normalize_currency(external.get("source_currency"))
        source_currency_raw = str(external.get("source_currency_raw") or "").strip()
        currency_source = str(external.get("currency_source") or "").strip()
        execution_region = str(external.get("execution_region") or "").strip()
        explicit_currency = normalize_currency(source_currency_raw)
        region_currency = currency_from_execution_region(execution_region)
        summary_currency = currency_from_summary_text(row.get("summary"))
        summary_source_amount = currency_amount_from_summary_text(row.get("summary"), summary_currency)
        if summary_currency and summary_source_amount is not None:
            source_currency = summary_currency
            currency_source = "summary_text"
        elif explicit_currency:
            source_currency = explicit_currency
            currency_source = currency_source or "approval_currency"
        elif currency_source == "execution_region" and region_currency:
            source_currency = region_currency
        elif not currency_source and region_currency == "MXN":
            # Older imports defaulted every unrecognised currency to CNY and did not
            # preserve provenance. A freshly synced execution region is therefore
            # the only safe signal available for restoring those Mexico records.
            source_currency = "MXN"
            currency_source = "execution_region_legacy"
        source_amount = summary_source_amount if summary_source_amount is not None else external.get("source_amount")
        base_amount = external.get("base_currency_amount")
        if base_amount in (None, ""):
            base_amount = row.get("base_amount_cny") if row.get("base_amount_cny") is not None else row.get("amount")
        reasons: list[str] = []
        status = "recoverable"
        has_explicit_summary_amount = summary_currency in {"USD", "MXN"} and summary_source_amount is not None
        if external.get("system") != "dingtalk_expense_database" and not has_explicit_summary_amount:
            status = "undetermined"
            reasons.append("不是可验证的钉钉直连来源")
        if source_currency not in {"USD", "MXN"}:
            status = "undetermined"
            reasons.append("来源币种不是 USD 或 MXN")
        try:
            source_amount_number = money(source_amount)
            base_amount_number = money(base_amount)
            if source_amount_number <= 0 or base_amount_number <= 0:
                raise ValueError
        except (FxRateError, TypeError, ValueError):
            source_amount_number = 0.0
            base_amount_number = 0.0
            status = "amount_error"
            reasons.append("原币金额或人民币基准金额异常")
        current_currency = normalize_currency(row.get("currency"), default="CNY")
        if current_currency == source_currency:
            status = "already_restored"
            reasons = ["当前已是来源币种"]
        elif current_currency != "CNY":
            status = "undetermined"
            reasons.append("当前已是其他外币")
        if status == "recoverable" and abs(money(row.get("amount") or 0) - base_amount_number) > 0.02:
            status = "amount_error"
            reasons.append("当前 CNY 金额与来源人民币基准金额不一致")
        payment_count = int(
            conn.execute("SELECT COUNT(*) AS count FROM payment_records WHERE request_id = ?", (row["id"],)).fetchone()["count"]
        )
        candidates.append(
            {
                "request_id": int(row["id"]),
                "dingding_id": row.get("dingding_id"),
                "applicant": row.get("applicant") or external.get("applicant"),
                "summary": row.get("summary"),
                "source_sheet": row.get("source_sheet"),
                "workbench_sheet": workbench_sheet_name(row.get("source_sheet"), row.get("raw_extra")),
                "current_currency": current_currency,
                "current_amount": row.get("amount"),
                "source_currency": source_currency,
                "source_currency_raw": source_currency_raw or None,
                "currency_source": currency_source or None,
                "execution_region": execution_region or None,
                "source_amount": source_amount_number or None,
                "base_amount_cny": base_amount_number or None,
                "implied_rate": (
                    float(Decimal(str(base_amount_number)) / Decimal(str(source_amount_number)))
                    if source_amount_number > 0 and base_amount_number > 0
                    else None
                ),
                "rate_date": external.get("application_date"),
                "payment_count": payment_count,
                "status": status,
                "reasons": reasons,
            }
        )
    return candidates


@app.get("/api/batches/{batch_id}/historical-currency-restore/preview")
def preview_historical_currency_restore(
    batch_id: int,
    user: Dict[str, Any] = Depends(require_roles(ROLE_ADMIN)),
) -> Dict[str, Any]:
    with connect() as conn:
        require_batch(conn, batch_id)
        rows = historical_currency_candidates(conn, batch_id)
    return {
        "rows": rows,
        "summary": dict(Counter(row["status"] for row in rows)),
    }


@app.post("/api/batches/{batch_id}/historical-currency-restore/apply")
@leased_batch_operation("historical-currency-restore", lambda arguments: arguments["batch_id"])
def apply_historical_currency_restore(
    batch_id: int,
    payload: HistoricalCurrencyRestoreIn,
    user: Dict[str, Any] = Depends(require_roles(ROLE_ADMIN)),
) -> Dict[str, Any]:
    selected = {int(value) for value in payload.request_ids}
    if not selected:
        raise HTTPException(status_code=400, detail="请至少选择一条可恢复记录")
    operation_id = uuid.uuid4().hex
    restored: list[int] = []
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        checked_expected_version(
            batch,
            payload.expected_batch_version,
            "request_batch",
            batch_id,
        )
        original_sheet_order = batch_sheet_order(row_to_dict(batch))
        if batch["status"] == "archived" and not str(payload.reason or "").strip():
            raise HTTPException(status_code=400, detail="归档批次恢复历史币种必须填写原因")
        candidates = {row["request_id"]: row for row in historical_currency_candidates(conn, batch_id)}
        invalid = [request_id for request_id in selected if not candidates.get(request_id) or candidates[request_id]["status"] != "recoverable"]
        if invalid:
            raise HTTPException(status_code=409, detail=f"所选记录中有 {len(invalid)} 条已不可恢复，请重新预览")
        timestamp = now_iso()
        manifest: Dict[str, Any] = {
            "operation_id": operation_id,
            "created_requests": [],
            "updated_requests": [],
            "created_payments": [],
            "updated_payments": [],
            "created_attachments": [],
            "created_vouchers": [],
            "old_sheet_order": original_sheet_order,
            "new_sheet_order": original_sheet_order,
        }
        for request_id in sorted(selected):
            candidate = candidates[request_id]
            old = table_row_snapshot(conn, "payment_requests", request_id)
            manifest["updated_requests"].append({"id": request_id, "old": old})
            rate = float(candidate["implied_rate"])
            request_date = candidate.get("rate_date") or date.today().isoformat()
            payments = rows_to_dicts(
                conn.execute("SELECT * FROM payment_records WHERE request_id = ? ORDER BY id", (request_id,)).fetchall()
            )
            target_paid = divide_money(sum(money(payment.get("base_amount_cny") if payment.get("base_amount_cny") is not None else payment.get("amount")) for payment in payments), rate)
            converted_payments = []
            for payment in payments:
                manifest["updated_payments"].append(
                    {"id": int(payment["id"]), "old": table_row_snapshot(conn, "payment_records", int(payment["id"]))}
                )
                base_payment = money(payment.get("base_amount_cny") if payment.get("base_amount_cny") is not None else payment.get("amount"))
                converted_payments.append([payment, base_payment, divide_money(base_payment, rate)])
            if converted_payments:
                delta = money(target_paid - sum(item[2] for item in converted_payments))
                converted_payments[-1][2] = money(converted_payments[-1][2] + delta)
            conn.execute(
                """
                UPDATE payment_requests
                SET currency = ?, amount = ?, base_amount_cny = ?, fx_rate_cny_per_unit = ?,
                    fx_rate_date = ?, fx_rate_actual_date = ?, updated_by = ?, updated_at = ?,
                    version = version + 1
                WHERE id = ?
                """,
                (
                    candidate["source_currency"], candidate["source_amount"], candidate["base_amount_cny"], rate,
                    request_date, request_date, user["id"], timestamp, request_id,
                ),
            )
            for payment, base_payment, converted_amount in converted_payments:
                conn.execute(
                    """
                    UPDATE payment_records
                    SET amount = ?, base_amount_cny = ?, fx_rate_cny_per_unit = ?,
                        fx_rate_date = ?, fx_rate_actual_date = ?, updated_by = ?, updated_at = ?,
                        version = version + 1
                    WHERE id = ?
                    """,
                    (converted_amount, base_payment, rate, request_date, request_date, user["id"], timestamp, payment["id"]),
                )
            refresh_payment_summaries(conn, request_id, bump_version=False)
            updated = row_to_dict(conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone())
            conn.execute("UPDATE payment_requests SET content_hash = ? WHERE id = ?", (content_hash(updated), request_id))
            record_request_state(
                conn,
                request_id,
                event_type="request.historical_currency_restore",
                event_key=f"request:historical-currency:{operation_id}:{request_id}",
                actor_id=user["id"],
            )
            write_audit(
                conn, user["id"], "request.historical_currency_restore", "payment_request", request_id, batch_id,
                old_value={"currency": old.get("currency"), "amount": old.get("amount")},
                new_value={"currency": candidate["source_currency"], "amount": candidate["source_amount"], "rate": rate, "payment_count": len(payments)},
                reason=payload.reason, operation_id=operation_id,
            )
            restored.append(request_id)
        touch_batch(conn, batch_id)
        manifest["request_post_versions"] = {
            str(request_id): table_row_snapshot(conn, "payment_requests", request_id).get("updated_at")
            for request_id in restored
        }
        manifest["request_post_signatures"] = {
            str(request_id): merge_database_row_signature(table_row_snapshot(conn, "payment_requests", request_id))
            for request_id in restored
        }
        restored_payment_ids = [int(item["id"]) for item in manifest["updated_payments"]]
        manifest["payment_post_versions"] = {
            str(payment_id): table_row_snapshot(conn, "payment_records", payment_id).get("updated_at")
            for payment_id in restored_payment_ids
        }
        manifest["payment_post_signatures"] = {
            str(payment_id): merge_database_row_signature(table_row_snapshot(conn, "payment_records", payment_id))
            for payment_id in restored_payment_ids
        }
        manifest["request_payment_signatures"] = {
            str(request_id): request_payment_signature(conn, request_id) for request_id in restored
        }
        manifest["request_attachment_signatures"] = {
            str(request_id): merge_related_rows_signature(conn, "attachment_links", "request_id", request_id)
            for request_id in restored
        }
        manifest["payment_voucher_signatures"] = {
            str(payment_id): merge_related_rows_signature(conn, "payment_vouchers", "payment_id", payment_id)
            for payment_id in restored_payment_ids
        }
        manifest["batch_post_updated_at"] = require_batch(conn, batch_id)["updated_at"]
        write_import_job(
            conn,
            "historical-currency-restore",
            "历史币种恢复",
            "imported",
            batch_id,
            [{"request_id": request_id} for request_id in restored],
            [],
            {"rollback_manifest": manifest, "applied_summary": {"restored": len(restored)}},
            user["id"],
        )
        write_audit(
            conn, user["id"], "batch.historical_currency_restore", "batch", batch_id, batch_id,
            new_value={"restored_request_ids": restored, "count": len(restored)},
            reason=payload.reason, operation_id=operation_id,
        )
    return {"status": "ok", "operation_id": operation_id, "restored_request_ids": restored, "count": len(restored)}


@app.delete("/api/batches/{batch_id}/requests/{request_id}")
def delete_request(
    batch_id: int,
    request_id: int,
    reason: str = Query(""),
    expected_version: Optional[int] = Query(None),
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, str]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        old_row = require_accessible_request(conn, batch_id, request_id, user)
        current_version = checked_expected_version(
            old_row,
            expected_version,
            "payment_request",
            request_id,
        )
        if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
            raise HTTPException(status_code=403, detail="归档批次只能由管理员或总经理更正")
        if batch["status"] == "archived" and not reason.strip():
            raise HTTPException(status_code=400, detail="归档后删除必须填写原因")
        ensure_can_delete_request_with_payments(conn, request_id, user)
        file_paths = request_owned_file_paths(conn, [request_id])
        record_request_state(
            conn,
            request_id,
            event_type="request.delete",
            event_key=f"request:delete:{request_id}:{current_version}",
            actor_id=user["id"],
            deleted=True,
        )
        cursor = conn.execute(
            "DELETE FROM payment_requests WHERE id = ? AND version = ?",
            (request_id, current_version),
        )
        if cursor.rowcount != 1:
            current = conn.execute("SELECT version FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
            if current:
                raise_version_conflict("payment_request", request_id, int(current["version"] or 1))
            raise HTTPException(status_code=404, detail="请款记录不存在")
        touch_batch(conn, batch_id)
        for file_path in file_paths:
            delete_file_if_unreferenced(conn, file_path)
        write_audit(
            conn,
            user["id"],
            "request.delete" if batch["status"] != "archived" else "request.correction.delete",
            "payment_request",
            request_id,
            batch_id,
            row_to_dict(old_row),
            None,
            reason or None,
        )
    return {"status": "ok"}


def payment_draft_source(conn, batch, request_row):
    approval_no = str(request_row["dingding_id"] or "").strip()
    source = request_external_source(request_row)
    if (batch["status"] != "draft" or not approval_no or (request_row["pending_amount"] or 0) <= 0
            or not (source.get("process_instance_id") or source.get("workflow_process_instance_id"))
            or erp_owned_request_ids(conn, request_id=request_row["id"])
            or conn.execute("""
                SELECT 1 FROM payment_requests p WHERE TRIM(p.dingding_id)=? AND p.id!=?
                    AND (p.batch_id=? OR COALESCE(NULLIF(p.logical_request_id,0),p.id)!=?)
            """, (approval_no, request_row["id"], batch["id"], request_row["logical_request_id"] or request_row["id"])).fetchone()):
        return None
    return approval_no, source


@app.get("/api/batches/{batch_id}/requests/{request_id}/payments")
def list_request_payments(
    batch_id: int,
    request_id: int,
    user: Dict[str, Any] = Depends(current_china_user),
    suggest_dingtalk: bool = False,
) -> Dict[str, Any]:
    can_review = not user.get("permission_preview") and user["role"] in FINANCE_FIELD_ROLES
    with connect() as conn:
        require_batch(conn, batch_id)
        require_accessible_request(conn, batch_id, request_id, user)
        if not user.get("permission_preview"):
            refresh_payment_summaries(conn, request_id, bump_version=False)
            conn.commit()
        conn.execute("BEGIN")
        batch = require_batch(conn, batch_id)
        request_row = require_accessible_request(conn, batch_id, request_id, user)
        payments = payment_records_public(conn, request_id)
        initial_source = payment_draft_source(conn, batch, request_row) if suggest_dingtalk and can_review else None
        review_token = recent_payment_review_token(pending_recent_payments(conn, batch_id, request_id)) if can_review and not initial_source else None
    draft = None
    if initial_source:
        try:
            workflows = fetch_dingtalk_workflows([initial_source[0]], include_deleted=True)
        except ExternalExpenseError:
            workflows = []
        with connect() as conn:
            conn.execute("BEGIN")
            batch = require_batch(conn, batch_id)
            request_row = require_accessible_request(conn, batch_id, request_id, user)
            payments = payment_records_public(conn, request_id)
            review_token = recent_payment_review_token(pending_recent_payments(conn, batch_id, request_id))
            source = payment_draft_source(conn, batch, request_row)
            candidate = dingtalk_payment_draft(conn, request_row, source[1], workflows, payments) if source and workflows else None
            if candidate:
                amount, confirmation, evidence_key = candidate
                draft = {"amount": amount, "payment_date": confirmation.payment_date or "",
                         "remark": str(confirmation.event.get("comment") or "").strip(), "evidence_key": evidence_key}
    return {
        "payments": payments,
        "recent_payment_review_token": review_token,
        "dingtalk_payment_draft": draft,
        "summary": {
            "amount": request_row["amount"],
            "paid_amount": request_row["paid_amount"],
            "pending_amount": request_row["pending_amount"],
            "finance_review": request_row["finance_review"],
            "payment_count": len(payments),
            "actual_payment_date": request_row["actual_payment_date"],
            "payer": request_row["payer"],
        },
    }


@app.post("/api/batches/{batch_id}/requests/{request_id}/payments/review")
def confirm_recent_request_payments(
    batch_id: int, request_id: int, payload: RecentPaymentReviewIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        require_accessible_request(conn, batch_id, request_id, user)
        entries = pending_recent_payments(conn, batch_id, request_id)
        token = recent_payment_review_token(entries)
        if token and token != payload.review_token:
            raise HTTPException(status_code=409, detail={"code": "RECENT_PAYMENT_REVIEW_CHANGED",
                "message": "付款明细有更新，请查看后再确认核对"})
        if entries:
            timestamp = now_iso()
            conn.executemany("""
                INSERT OR IGNORE INTO recent_payment_review_receipts(payment_root_id,fingerprint,reviewed_at,reviewed_by)
                VALUES (?,?,?,?)
            """, [(entry["payment_root_id"], entry["fingerprint"], timestamp, user["id"]) for entry in entries])
    return {"recent_payment_review_pending": False}


@app.get("/api/batches/{batch_id}/requests/{request_id}/dingtalk-original")
def get_request_dingtalk_original(
    batch_id: int, request_id: int,
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    with connect() as conn:
        request = require_accessible_request(conn, batch_id, request_id, user)
        number = str(request["dingding_id"] or "").strip()
    if not number:
        return {"status": "unmatched"}
    try:
        workflows = fetch_dingtalk_workflows([number], include_deleted=True)
    except ExternalExpenseError:
        return {"status": "unavailable"}
    if not workflows:
        return {"status": "unmatched"}
    with connect() as conn:
        current = require_accessible_request(conn, batch_id, request_id, user)
        if str(current["dingding_id"] or "").strip() != number:
            return {"status": "conflict"}
        source = request_external_source(current)
    workflow = workflows[0]
    instance = workflow.get("process_instance_id")
    instances = {value for value in (source.get("process_instance_id"), source.get("workflow_process_instance_id")) if value}
    workbench_corp = os.getenv("PAYMENT_DINGTALK_OA_CORP_ID", "").strip()
    expected_corp = source.get("corp_id") or workbench_corp
    if (len(workflows) != 1 or workflow.get("approval_no") != number or workflow.get("ambiguous_instance_identity")
            or len(instances) > 1 or (instances and instance not in instances) or source.get("lookup_status") == "conflict"
            or (source.get("approval_no") and source["approval_no"] != number)
            or (source.get("process_code") and source["process_code"] != workflow.get("process_code"))
            or (expected_corp and expected_corp != workflow.get("corp_id"))):
        return {"status": "conflict"}
    if not instances:
        allowed_codes = {code for kind in ALLOWED_SOURCE_TYPES for code in source_process_codes(kind)}
        if not workbench_corp or workbench_corp != workflow.get("corp_id") or workflow.get("process_code") not in allowed_codes:
            return {"status": "unmatched"}
    if workflow.get("deleted_at") or workflow.get("status") == "DELETED":
        return {"status": "deleted"}
    url, desktop_url = cached_approval_links(approval_applink(workflow.get("corp_id"), instance), instance)
    if not url:
        return {"status": "unmatched"}
    return {"status": "matched", "workflow_url": url, "workflow_desktop_url": desktop_url}


@app.get("/api/batches/{batch_id}/requests/{request_id}/dingtalk-workflow")
def get_request_dingtalk_workflow(
    batch_id: int,
    request_id: int,
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    with connect() as conn:
        require_batch(conn, batch_id)
        request_row = require_accessible_request(conn, batch_id, request_id, user)
        event_rows = conn.execute(
            """
            SELECT events.*, payments.amount AS payment_amount, payments.payment_date
            FROM dingtalk_workflow_events AS events
            LEFT JOIN payment_records AS payments ON payments.id = events.payment_record_id
            WHERE events.request_id = ?
            ORDER BY CASE WHEN events.event_time IS NULL THEN 1 ELSE 0 END,
                     events.event_time,
                     events.sequence_index,
                     events.id
            """,
            (request_id,),
        ).fetchall()
        events: list[Dict[str, Any]] = []
        for row in event_rows:
            item = dict(row)
            for field in ("images_json", "attachments_json"):
                try:
                    item[field.removesuffix("_json")] = json.loads(item.get(field) or "[]")
                except (TypeError, json.JSONDecodeError):
                    item[field.removesuffix("_json")] = []
                item.pop(field, None)
            item["trusted_finance"] = bool(item.get("trusted_finance"))
            item["active"] = bool(item.get("active"))
            item["current"] = bool(item.get("is_current"))
            events.append(item)
        if events and not any(item.get("current") for item in events):
            active_ids = [int(item["id"]) for item in events if item.get("active")]
            current_event_id = active_ids[-1] if active_ids else None
            for item in events:
                item["current"] = int(item["id"]) == current_event_id
        external_source = (row_to_dict(request_row).get("raw_extra") or {}).get("external_source") or {}
    return {
        "request_id": request_id,
        "approval_no": str(request_row["dingding_id"] or "").strip() or None,
        "lookup_status": external_source.get("lookup_status"),
        "approval_status": external_source.get("approval_status"),
        "last_synced_at": max((item.get("synced_at") or "" for item in events), default="") or None,
        "events": events,
        "summary": {
            "total": len(events),
            "active": sum(1 for item in events if item.get("active")),
            "applied": sum(1 for item in events if item.get("payment_record_id")),
            "review_required": sum(
                1
                for item in events
                if item.get("classification") in {"review_required", "source_missing"}
            ),
        },
    }


@app.post("/api/batches/{batch_id}/requests/{request_id}/payments")
def create_request_payment(
    batch_id: int,
    request_id: int,
    payload: PaymentRecordIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    evidence_key = payload.dingtalk_payment_evidence_key
    workflows = []
    if evidence_key:
        with connect() as conn:
            batch = require_batch(conn, batch_id)
            request_row = require_accessible_request(conn, batch_id, request_id, user)
            source = payment_draft_source(conn, batch, request_row)
        if source:
            try:
                workflows = fetch_dingtalk_workflows([source[0]], include_deleted=True)
            except ExternalExpenseError as exc:
                raise HTTPException(status_code=503, detail="暂时无法核对钉钉付款信息，请稍后再保存") from exc
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        ensure_can_manage_payments(batch, user, payload.reason)
        request_row = require_accessible_request(conn, batch_id, request_id, user)
        checked_expected_version(
            request_row,
            payload.expected_request_version,
            "payment_request",
            request_id,
        )
        if workbench_request(request_row)["payment_status"] == "拒绝付款":
            raise HTTPException(status_code=409, detail="该请款已拒绝付款，不能新增付款明细")
        linked_evidence = None
        if evidence_key:
            source = payment_draft_source(conn, batch, request_row)
            existing = conn.execute("SELECT amount,payment_date FROM payment_records WHERE request_id=?", (request_id,)).fetchall()
            candidate = dingtalk_payment_draft(conn, request_row, source[1], workflows, existing) if source and workflows else None
            if not candidate or candidate[2] != evidence_key:
                raise HTTPException(status_code=409, detail={"code": "DINGTALK_PAYMENT_DRAFT_CHANGED",
                    "message": "这条钉钉付款信息已登记或发生变化，请核对最新明细"})
            linked_evidence = candidate[1].event
        payment_id = insert_payment_record_internal(
            conn,
            request_id,
            amount=payload.amount,
            payment_date=payload.payment_date,
            payer=payload.payer,
            payment_account=payload.payment_account or request_row["payment_account"],
            bank_reference=payload.bank_reference,
            remark=payload.remark,
            source_type="manual",
            user_id=user["id"],
        )
        row = conn.execute(
            """
            SELECT payment_records.*, users.display_name AS creator_name
            FROM payment_records LEFT JOIN users ON users.id = payment_records.created_by
            WHERE payment_records.id = ?
            """,
            (payment_id,),
        ).fetchone()
        receipt = row_to_dict(row)
        if linked_evidence:
            workflow = workflows[0]
            store_workflow_event(conn, request_id, linked_evidence, "applied", "财务核对后已登记", payment_id, now_iso())
            receipt.update(approval_no=workflow["approval_no"], process_instance_id=workflow["process_instance_id"],
                           corp_id=workflow.get("corp_id"), event_key=linked_evidence["event_key"], payment_evidence_key=evidence_key)
        write_audit(
            conn,
            user["id"],
            "payment.create" if batch["status"] != "archived" else "payment.correction.create",
            "payment_record",
            payment_id,
            batch_id,
            new_value=receipt,
            reason=payload.reason,
        )
        request_after = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        touch_batch(conn, batch_id)
        payment = payment_record_public(conn, row)
    return {"payment": payment, "request": workbench_request(request_after)}


@app.patch("/api/batches/{batch_id}/requests/{request_id}/payments/{payment_id}")
def update_request_payment(
    batch_id: int,
    request_id: int,
    payment_id: int,
    payload: PaymentRecordPatch,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        data = payload.dict(exclude_unset=True)
        reason = data.pop("reason", None)
        expected_request_version = data.pop("expected_request_version", None)
        expected_payment_version = data.pop("expected_payment_version", None)
        ensure_can_manage_payments(batch, user, reason)
        request_row = require_accessible_request(conn, batch_id, request_id, user)
        checked_expected_version(
            request_row,
            expected_request_version,
            "payment_request",
            request_id,
        )
        old = require_payment_record(conn, request_id, payment_id)
        current_payment_version = checked_expected_version(
            old,
            expected_payment_version,
            "payment_record",
            payment_id,
        )
        if payment_record_is_inherited(row_to_dict(old)):
            raise HTTPException(status_code=400, detail="结转继承的付款明细只读")
        amount = payment_record_amount(data.get("amount", old["amount"]))
        payment_date = normalize_payment_date(data.get("payment_date", old["payment_date"]))
        validate_payment_total(conn, request_id, amount, payment_id)
        merged = {
            "amount": amount,
            "payment_date": payment_date,
            "payer": data.get("payer", old["payer"]),
            "payment_account": data.get("payment_account", old["payment_account"]),
            "bank_reference": data.get("bank_reference", old["bank_reference"]),
            "remark": data.get("remark", old["remark"]),
        }
        merged["content_hash"] = payment_record_hash(
            request_id,
            merged["amount"],
            merged["payment_date"],
            merged["payer"],
            merged["bank_reference"],
        )
        request_currency = conn.execute(
            "SELECT fx_rate_cny_per_unit, fx_rate_date, fx_rate_actual_date FROM payment_requests WHERE id = ?",
            (request_id,),
        ).fetchone()
        payment_rate = float(request_currency["fx_rate_cny_per_unit"] or 1)
        payment_base_amount = multiply_money(merged["amount"], payment_rate)
        cursor = conn.execute(
            """
            UPDATE payment_records
            SET amount = ?, payment_date = ?, payer = ?, payment_account = ?,
                bank_reference = ?, remark = ?, content_hash = ?,
                base_amount_cny = ?, fx_rate_cny_per_unit = ?, fx_rate_date = ?, fx_rate_actual_date = ?,
                updated_by = ?, updated_at = ?, version = version + 1
            WHERE id = ? AND version = ?
            """,
            (
                merged["amount"],
                merged["payment_date"],
                str(merged["payer"] or "").strip() or None,
                str(merged["payment_account"] or "").strip() or None,
                str(merged["bank_reference"] or "").strip() or None,
                str(merged["remark"] or "").strip() or None,
                merged["content_hash"],
                payment_base_amount,
                payment_rate,
                request_currency["fx_rate_date"],
                request_currency["fx_rate_actual_date"],
                user["id"],
                now_iso(),
                payment_id,
                current_payment_version,
            ),
        )
        if cursor.rowcount != 1:
            current = require_payment_record(conn, request_id, payment_id)
            raise_version_conflict("payment_record", payment_id, int(current["version"] or 1))
        refresh_payment_summaries(conn, request_id)
        request_version = conn.execute(
            "SELECT version FROM payment_requests WHERE id = ?",
            (request_id,),
        ).fetchone()["version"]
        record_request_state(
            conn,
            request_id,
            event_type="payment.update",
            event_key=f"payment:update:{payment_id}:{current_payment_version + 1}:request:{request_version}",
            actor_id=user["id"],
        )
        row = conn.execute(
            """
            SELECT payment_records.*, users.display_name AS creator_name
            FROM payment_records LEFT JOIN users ON users.id = payment_records.created_by
            WHERE payment_records.id = ?
            """,
            (payment_id,),
        ).fetchone()
        write_audit(
            conn,
            user["id"],
            "payment.update" if batch["status"] != "archived" else "payment.correction",
            "payment_record",
            payment_id,
            batch_id,
            old_value=row_to_dict(old),
            new_value=row_to_dict(row),
            reason=reason,
        )
        request_after = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        touch_batch(conn, batch_id)
        payment = payment_record_public(conn, row)
    return {"payment": payment, "request": workbench_request(request_after)}


@app.delete("/api/batches/{batch_id}/requests/{request_id}/payments/{payment_id}")
def delete_request_payment(
    batch_id: int,
    request_id: int,
    payment_id: int,
    reason: str = Query(""),
    expected_request_version: Optional[int] = Query(None),
    expected_payment_version: Optional[int] = Query(None),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        ensure_can_manage_payments(batch, user, reason)
        request_row = require_accessible_request(conn, batch_id, request_id, user)
        checked_expected_version(
            request_row,
            expected_request_version,
            "payment_request",
            request_id,
        )
        old = require_payment_record(conn, request_id, payment_id)
        current_payment_version = checked_expected_version(
            old,
            expected_payment_version,
            "payment_record",
            payment_id,
        )
        if payment_record_is_inherited(row_to_dict(old)):
            raise HTTPException(status_code=400, detail="结转继承的付款明细只读")
        vouchers = rows_to_dicts(conn.execute("SELECT * FROM payment_vouchers WHERE payment_id = ?", (payment_id,)).fetchall())
        cursor = conn.execute(
            "DELETE FROM payment_records WHERE id = ? AND version = ?",
            (payment_id, current_payment_version),
        )
        if cursor.rowcount != 1:
            current = require_payment_record(conn, request_id, payment_id)
            raise_version_conflict("payment_record", payment_id, int(current["version"] or 1))
        refresh_payment_summaries(conn, request_id)
        request_version = conn.execute(
            "SELECT version FROM payment_requests WHERE id = ?",
            (request_id,),
        ).fetchone()["version"]
        record_request_state(
            conn,
            request_id,
            event_type="payment.delete",
            event_key=f"payment:delete:{payment_id}:{current_payment_version}:request:{request_version}",
            actor_id=user["id"],
        )
        write_audit(
            conn,
            user["id"],
            "payment.delete" if batch["status"] != "archived" else "payment.correction.delete",
            "payment_record",
            payment_id,
            batch_id,
            old_value=row_to_dict(old),
            reason=reason or None,
        )
        request_after = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        touch_batch(conn, batch_id)
        for voucher in vouchers:
            delete_payment_voucher_file_if_unused(conn, voucher)
    return {"status": "ok", "request": workbench_request(request_after)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/payments/{payment_id}/vouchers")
async def upload_payment_voucher(
    batch_id: int,
    request_id: int,
    payment_id: int,
    file: UploadFile = File(...),
    label: Optional[str] = Form(None),
    reason: Optional[str] = Form(None),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        ensure_can_manage_payments(batch, user, reason)
        require_accessible_request(conn, batch_id, request_id, user)
        payment = require_payment_record(conn, request_id, payment_id)
        if payment_record_is_inherited(row_to_dict(payment)):
            raise HTTPException(status_code=400, detail="结转继承的付款凭证只读")

    staged = await save_payment_voucher_upload(file, batch_id, payment_id)
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        ensure_can_manage_payments(batch, user, reason)
        require_accessible_request(conn, batch_id, request_id, user)
        payment = require_payment_record(conn, request_id, payment_id)
        if payment_record_is_inherited(row_to_dict(payment)):
            raise HTTPException(status_code=400, detail="结转继承的付款凭证只读")
        file_object = register_file_object(conn, staged)
        cursor = conn.execute(
            """
            INSERT INTO payment_vouchers (
                payment_id, label, file_path, original_filename, mime_type,
                file_size, file_object_id, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                payment_id,
                str(label or "").strip() or None,
                staged["storage_path"],
                file.filename,
                staged["mime_type"],
                staged["size_bytes"],
                file_object["id"],
                user["id"],
                now_iso(),
            ),
        )
        row = conn.execute("SELECT * FROM payment_vouchers WHERE id = ?", (cursor.lastrowid,)).fetchone()
        write_audit(
            conn,
            user["id"],
            "payment.voucher_upload",
            "payment_voucher",
            cursor.lastrowid,
            batch_id,
            new_value=row_to_dict(row),
            reason=reason,
        )
    return {"voucher": payment_voucher_public(row)}


@app.get("/api/payment-vouchers/{voucher_id}/file")
def get_payment_voucher_file(voucher_id: int, user: Dict[str, Any] = Depends(current_china_user)) -> FileResponse:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT payment_vouchers.*, payment_requests.source_sheet, payment_requests.raw_extra_json
            FROM payment_vouchers
            JOIN payment_records ON payment_records.id = payment_vouchers.payment_id
            JOIN payment_requests ON payment_requests.id = payment_records.request_id
            WHERE payment_vouchers.id = ?
            """,
            (voucher_id,),
        ).fetchone()
        if row:
            ensure_request_access(conn, user, row)
            path, _ = resolve_attachment_path(row, conn)
    if not row:
        raise HTTPException(status_code=404, detail="付款凭证不存在")
    if path is None:
        raise HTTPException(status_code=404, detail="付款凭证文件不存在")
    return FileResponse(
        path,
        media_type=row["mime_type"] or "application/octet-stream",
        filename=row["original_filename"] or path.name,
        content_disposition_type="inline",
        headers={"Cache-Control": "private, no-store"},
    )


@app.delete("/api/batches/{batch_id}/requests/{request_id}/payments/{payment_id}/vouchers/{voucher_id}")
def delete_payment_voucher(
    batch_id: int,
    request_id: int,
    payment_id: int,
    voucher_id: int,
    reason: str = Query(""),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, str]:
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        ensure_can_manage_payments(batch, user, reason)
        require_accessible_request(conn, batch_id, request_id, user)
        payment = require_payment_record(conn, request_id, payment_id)
        if payment_record_is_inherited(row_to_dict(payment)):
            raise HTTPException(status_code=400, detail="结转继承的付款凭证只读")
        old = conn.execute("SELECT * FROM payment_vouchers WHERE id = ? AND payment_id = ?", (voucher_id, payment_id)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="付款凭证不存在")
        conn.execute("DELETE FROM payment_vouchers WHERE id = ?", (voucher_id,))
        delete_payment_voucher_file_if_unused(conn, row_to_dict(old))
        write_audit(
            conn,
            user["id"],
            "payment.voucher_delete",
            "payment_voucher",
            voucher_id,
            batch_id,
            old_value=row_to_dict(old),
            reason=reason or None,
        )
    return {"status": "ok"}


@app.get("/api/batches/{batch_id}/attachments")
def list_batch_attachments(batch_id: int, user: Dict[str, Any] = Depends(current_china_user)) -> Dict[str, Any]:
    with connect() as conn:
        require_batch(conn, batch_id)
        access_sql, access_params = sheet_access_filter(conn, user, "payment_requests.source_sheet")
        rows = conn.execute(
            f"""
            SELECT attachment_links.* FROM attachment_links
            JOIN payment_requests ON payment_requests.id = attachment_links.request_id
            WHERE payment_requests.batch_id = ? AND {access_sql}
            ORDER BY payment_requests.id, attachment_links.id
            """,
            [batch_id, *access_params],
        ).fetchall()
    return {"attachments": attachments_public(rows)}


@app.get("/api/batches/{batch_id}/requests/{request_id}/attachments")
def list_attachments(
    batch_id: int,
    request_id: int,
    user: Dict[str, Any] = Depends(current_china_user),
) -> Dict[str, Any]:
    with connect() as conn:
        require_batch(conn, batch_id)
        require_accessible_request(conn, batch_id, request_id, user)
        rows = conn.execute(
            "SELECT * FROM attachment_links WHERE request_id = ? ORDER BY id",
            (request_id,),
        ).fetchall()
    return {"attachments": attachments_public(rows)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/attachments")
def create_attachment(
    batch_id: int,
    request_id: int,
    payload: AttachmentIn,
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, Any]:
    if not payload.url_path.strip():
        raise HTTPException(status_code=400, detail="附件链接不能为空")
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        ensure_editable(batch, user)
        require_accessible_request(conn, batch_id, request_id, user)
        cursor = conn.execute(
            """
            INSERT INTO attachment_links (request_id, label, url_path, created_by, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (request_id, payload.label, payload.url_path, user["id"], now_iso()),
        )
        row = conn.execute("SELECT * FROM attachment_links WHERE id = ?", (cursor.lastrowid,)).fetchone()
        write_audit(conn, user["id"], "attachment.create", "attachment", cursor.lastrowid, batch_id, new_value=row_to_dict(row))
    return {"attachment": attachment_public(row)}


@app.post("/api/batches/{batch_id}/requests/{request_id}/attachments/image")
async def upload_image_attachment(
    batch_id: int,
    request_id: int,
    file: UploadFile = File(...),
    label: Optional[str] = Form(None),
    reason: Optional[str] = Form(None),
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        ensure_bulk_editable(batch, user, reason)
        require_accessible_request(conn, batch_id, request_id, user)

    staged = await save_image_upload(file, batch_id)
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        ensure_bulk_editable(batch, user, reason)
        require_accessible_request(conn, batch_id, request_id, user)
        file_object = register_file_object(conn, staged)
        cursor = conn.execute(
            """
            INSERT INTO attachment_links (
                request_id, label, url_path, attachment_type, file_path,
                original_filename, mime_type, file_size, file_object_id, created_by, created_at
            )
            VALUES (?, ?, ?, 'image', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                request_id,
                label,
                staged["storage_path"],
                staged["storage_path"],
                file.filename,
                staged["mime_type"],
                staged["size_bytes"],
                file_object["id"],
                user["id"],
                now_iso(),
            ),
        )
        row = conn.execute("SELECT * FROM attachment_links WHERE id = ?", (cursor.lastrowid,)).fetchone()
        write_audit(
            conn,
            user["id"],
            "attachment.image_upload",
            "attachment",
            cursor.lastrowid,
            batch_id,
            new_value=row_to_dict(row),
            reason=reason or None,
        )
    return {"attachment": attachment_public(row)}


@app.delete("/api/batches/{batch_id}/requests/{request_id}/attachments/{attachment_id}")
def delete_attachment(
    batch_id: int,
    request_id: int,
    attachment_id: int,
    reason: str = Query(""),
    user: Dict[str, Any] = Depends(require_roles(*ALL_ROLES)),
) -> Dict[str, str]:
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
            raise HTTPException(status_code=403, detail="归档批次只能由管理员或总经理更正")
        if batch["status"] == "archived" and not reason.strip():
            raise HTTPException(status_code=400, detail="归档后删除附件必须填写原因")
        require_accessible_request(conn, batch_id, request_id, user)
        old = conn.execute(
            "SELECT * FROM attachment_links WHERE id = ? AND request_id = ?",
            (attachment_id, request_id),
        ).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="附件链接不存在")
        if old["source_system"] == DINGTALK_ATTACHMENT_SOURCE:
            raise HTTPException(status_code=400, detail="钉钉同步附件不能手动删除")
        conn.execute("DELETE FROM attachment_links WHERE id = ?", (attachment_id,))
        delete_attachment_file_if_unused(conn, row_to_dict(old))
        write_audit(conn, user["id"], "attachment.delete", "attachment", attachment_id, batch_id, row_to_dict(old), None, reason or None)
    return {"status": "ok"}


@app.get("/api/attachments/{attachment_id}/file")
def get_attachment_file(attachment_id: int, user: Dict[str, Any] = Depends(current_china_user)) -> FileResponse:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT attachment_links.*, payment_requests.source_sheet, payment_requests.raw_extra_json
            FROM attachment_links
            JOIN payment_requests ON payment_requests.id = attachment_links.request_id
            WHERE attachment_links.id = ?
            """,
            (attachment_id,),
        ).fetchone()
        if row:
            ensure_request_access(conn, user, row)
            path, _ = resolve_attachment_path(row, conn)
    if not row:
        raise HTTPException(status_code=404, detail="附件不存在")
    attachment = row_to_dict(row)
    if path is None:
        raise HTTPException(status_code=404, detail="附件文件不存在")
    return FileResponse(
        path,
        media_type=attachment.get("mime_type") or "application/octet-stream",
        filename=attachment.get("original_filename") or path.name,
        headers={"Cache-Control": "private, no-store"},
        content_disposition_type=(
            "inline"
            if attachment.get("attachment_type") == "image"
            or attachment.get("mime_type") == "application/pdf"
            else "attachment"
        ),
    )


MERGE_REQUEST_FIELDS = {
    "dingding_id",
    "applicant",
    "payment_account",
    "expected_payment_account",
    "expense_type",
    "summary",
    "style_name",
    "amount",
    "currency",
    "project",
    "bu",
    "payee_account",
    "payee_name",
    "bank_name",
    "invoice_status",
    "needed_payment_date",
    "owner_confirmation",
    "finance_manager_approval",
    "general_manager_approval",
    "general_manager_approval_date",
    "general_manager_opinion",
    "remark",
    "overdue_status",
}
MERGE_PAYMENT_FIELDS = ("amount", "payment_date", "payer", "payment_account", "bank_reference", "remark")


def weekly_merge_row_id(row: Dict[str, Any]) -> str:
    sheet = row.get("_workbook_sheet") or canonical_sheet_name(row.get("source_sheet"))
    return f"request:{sheet}:{int(row.get('source_row') or 0)}"


def weekly_merge_payment_key(detail: Dict[str, Any]) -> str:
    return f"payment:{int(detail.get('source_row') or 0)}"


def merge_request_payload(row: Dict[str, Any], *, creating: bool) -> Dict[str, Any]:
    present = set(row.get("_present_fields") or [])
    payload = {
        field: row.get(field)
        for field in MERGE_REQUEST_FIELDS
        if creating or field in present
    }
    payload["source_sheet"] = canonical_sheet_name(row.get("source_sheet"))
    payload["source_row"] = row.get("source_row")
    if creating:
        for field in ("base_amount_cny", "fx_rate_cny_per_unit", "fx_rate_date", "fx_rate_actual_date"):
            if row.get(field) not in (None, ""):
                payload[field] = row[field]
        try:
            payload["raw_extra"] = json.loads(row.get("raw_extra_json") or "{}")
        except json.JSONDecodeError:
            payload["raw_extra"] = {}
    return payload


def merge_field_changes(existing: Dict[str, Any], payload: Dict[str, Any]) -> list[Dict[str, Any]]:
    changes = []
    for field, value in payload.items():
        if field in {"raw_extra", "source_row", "workbench_sheet_target"}:
            continue
        group_target = payload.get("workbench_sheet_target") if field == "source_sheet" else None
        if group_target or not request_values_equal(existing.get(field), value):
            change = {
                "field": field,
                "label": CORE_FIELDS.get(field, {"source_sheet": "所属 Sheet"}.get(field, field)),
                "old": existing.get(field),
                "new": value,
            }
            if field == "source_sheet":
                change["display_old"] = workbench_sheet_name(existing.get(field), existing.get("raw_extra"))
                change["display_new"] = group_target or workbench_sheet_name(value, existing.get("raw_extra"))
            changes.append(change)
    return changes


def merge_payment_changes(existing: Dict[str, Any], detail: Dict[str, Any]) -> list[Dict[str, Any]]:
    present = set(detail.get("_present_fields") or [])
    changes = []
    for field in MERGE_PAYMENT_FIELDS:
        if field not in present:
            continue
        value = detail.get(field)
        if field == "amount":
            equal = request_values_equal(float(existing.get(field) or 0), float(value or 0))
        else:
            equal = request_values_equal(existing.get(field), value)
        if not equal:
            changes.append({"field": field, "old": existing.get(field), "new": value})
    return changes


def merge_request_lookup(conn, batch_id: int) -> tuple[Dict[int, Dict[str, Any]], Dict[tuple[str, str], list[Dict[str, Any]]]]:
    records = rows_to_dicts(
        conn.execute("SELECT * FROM payment_requests WHERE batch_id = ? ORDER BY id", (batch_id,)).fetchall()
    )
    by_id = {int(record["id"]): record for record in records}
    by_legacy: Dict[tuple[str, str], list[Dict[str, Any]]] = {}
    for record in records:
        key = (
            str(record.get("dingding_id") or "").strip(),
            canonical_sheet_name(record.get("source_sheet")),
        )
        if key[0]:
            by_legacy.setdefault(key, []).append(record)
    return by_id, by_legacy


def build_weekly_merge_plan(
    conn,
    batch_id: int,
    rows: list[Dict[str, Any]],
    meta: Dict[str, Any],
    resolutions: Optional[Dict[str, Dict[str, Any]]] = None,
    payment_dates: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    resolutions = resolutions or {}
    payment_dates = payment_dates or {}
    by_id, by_legacy = merge_request_lookup(conn, batch_id)
    format_version = int(meta.get("format_version") or 0)
    export_batch_id = meta.get("export_batch_id")
    duplicate_ids = Counter(
        int(row["_request_id"])
        for row in rows
        if row.get("_request_id")
    )
    request_plans: list[Dict[str, Any]] = []
    plan_by_row_id: Dict[str, Dict[str, Any]] = {}
    plan_by_request_id: Dict[int, Dict[str, Any]] = {}

    for row in rows:
        row_id = weekly_merge_row_id(row)
        request_id = int(row["_request_id"]) if row.get("_request_id") else None
        resolution = resolutions.get(row_id) or {}
        action = ""
        existing: Optional[Dict[str, Any]] = None
        candidates: list[Dict[str, Any]] = []
        errors: list[str] = []
        warnings: list[str] = []

        if resolution.get("action") == "skip":
            action = "skip"
        elif request_id:
            if duplicate_ids[request_id] > 1:
                action = "conflict"
                errors.append("同一请款标识在 Excel 中出现多次")
            elif request_id not in by_id:
                other = conn.execute("SELECT batch_id FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
                action = "conflict"
                errors.append("请款标识属于其他批次" if other else "请款标识对应的记录已不存在")
            else:
                existing = by_id[request_id]
                action = "update"
        elif format_version >= EXPORT_FORMAT_VERSION:
            action = "create"
        else:
            key = (
                str(row.get("dingding_id") or "").strip(),
                canonical_sheet_name(row.get("source_sheet")),
            )
            matches = by_legacy.get(key, []) if key[0] else []
            candidates = [
                {
                    "id": item["id"],
                    "dingding_id": item.get("dingding_id"),
                    "applicant": item.get("applicant"),
                    "source_sheet": item.get("source_sheet"),
                    "amount": item.get("amount"),
                    "summary": item.get("summary"),
                }
                for item in matches
            ]
            exact_matches = [item for item in matches if
                str(item.get("summary") or "").strip() == str(row.get("summary") or "").strip()
                and str(item.get("needed_payment_date") or "") == str(row.get("needed_payment_date") or "")]
            if resolution.get("action") == "create":
                action = "create"
            elif (
                resolution.get("action") == "update"
                and resolution.get("request_id") in {int(item["id"]) for item in matches}
            ):
                existing = by_id[int(resolution["request_id"])]
                action = "update"
                request_id = int(existing["id"])
            elif len(exact_matches) == 1:
                existing = exact_matches[0]
                action = "update"
            elif len(matches) == 0:
                action = "create"
            else:
                action = "conflict"
                errors.append("同单号存在不同请款或多条匹配，请选择关联记录、作为新增或跳过")

        if format_version >= EXPORT_FORMAT_VERSION and export_batch_id and int(export_batch_id) != batch_id:
            action = "conflict"
            errors.append("该文件由其他批次导出，不能直接合并到当前批次")

        payload = merge_request_payload(row, creating=action == "create")
        incoming_group = row.get("_workbench_sheet")
        if (
            existing and incoming_group in DINGTALK_WORKBENCH_SHEETS
            and incoming_group == payload["source_sheet"]
            and incoming_group != workbench_sheet_name(existing.get("source_sheet"), existing.get("raw_extra"))
        ):
            payload["workbench_sheet_target"] = incoming_group
        if existing and "currency" in payload:
            incoming_currency = normalize_currency(payload.get("currency"), default="CNY")
            existing_currency = normalize_currency(existing.get("currency"), default="CNY")
            if incoming_currency != existing_currency:
                action = "conflict"
                errors.append("币种不能通过 Excel 合并修改，请在网页使用币种换算")
        if existing and "applicant" in payload and existing.get("applicant") is None:
            external_source = (existing.get("raw_extra") or {}).get("external_source") or {}
            if request_values_equal(payload.get("applicant"), external_source.get("applicant")):
                payload.pop("applicant", None)
        if "amount" in payload and payload.get("amount") is None:
            action = "conflict"
            errors.append("应付金额不能为空")
        if payload.get("amount") is not None and float(payload["amount"]) < 0:
            action = "conflict"
            errors.append("应付金额不能为负数")

        changes = merge_field_changes(existing, payload) if existing else []
        attachment_change = bool(row.get("_embedded_images"))
        if existing and attachment_change:
            existing_hashes = existing_binary_hashes(conn, "attachment_links", "request_id", int(existing["id"]))
            attachment_change = any(
                isinstance(image.get("data"), bytes)
                and hashlib.sha256(image["data"]).hexdigest() not in existing_hashes
                for image in row.get("_embedded_images", []) or []
            )
        if action == "update" and not changes:
            action = "unchanged"
        if action == "unchanged" and attachment_change:
            action = "update"
        if action == "create":
            dingding_id = str(row.get("dingding_id") or "").strip()
            if dingding_id:
                duplicates = rows_to_dicts(
                    conn.execute(
                        """
                        SELECT payment_requests.id, payment_requests.batch_id, request_batches.name AS batch_name
                        FROM payment_requests
                        JOIN request_batches ON request_batches.id = payment_requests.batch_id
                        WHERE TRIM(COALESCE(payment_requests.dingding_id, '')) = ?
                        ORDER BY payment_requests.id
                        """,
                        (dingding_id,),
                    ).fetchall()
                )
                if duplicates:
                    warnings.append(f"钉钉单号已存在 {len(duplicates)} 条记录；确认后仍可作为拆分请款新增")

        plan = {
            "row_id": row_id,
            "action": action,
            "request_id": int(existing["id"]) if existing else None,
            "incoming_request_id": request_id,
            "row": row,
            "payload": payload,
            "existing": existing,
            "changes": changes,
            "candidates": candidates,
            "errors": errors,
            "warnings": warnings,
            "payment_change": False,
            "attachment_change": attachment_change,
            "payment_changes": [],
            "payment_date_keys": [],
            "old_paid_amount": round(float(existing.get("paid_amount") or 0), 2) if existing else 0.0,
            "new_paid_amount": round(float(row.get("paid_amount") or 0), 2),
        }
        request_plans.append(plan)
        plan_by_row_id[row_id] = plan
        if existing:
            plan_by_request_id[int(existing["id"])] = plan
        if request_id:
            plan_by_request_id[request_id] = plan

    target_counts = Counter(int(item["existing"]["id"]) for item in request_plans if item.get("existing"))
    for item in request_plans:
        if item.get("existing") and target_counts[int(item["existing"]["id"])] > 1:
            item["action"] = "conflict"
            item["errors"].append("多行匹配到同一请款，请分别选择新增或跳过，避免覆盖")

    payment_details = list(meta.get("payment_details") or [])
    payment_actions: list[Dict[str, Any]] = []
    detail_changed_by_plan: Dict[str, bool] = {}
    simulated_additions: Dict[str, float] = {}
    simulated_replacements: Dict[str, Dict[int, float]] = {}

    def preserved_request_plan(request: Dict[str, Any]) -> Dict[str, Any]:
        request_id = int(request["id"])
        existing_plan = plan_by_request_id.get(request_id)
        if existing_plan:
            return existing_plan
        row_id = f"preserved:{request_id}"
        preserved_row = {
            **request,
            "_request_id": request_id,
            "_present_fields": [],
            "source_row": request.get("source_row"),
        }
        preserved = {
            "row_id": row_id,
            "action": "unchanged",
            "request_id": request_id,
            "incoming_request_id": None,
            "row": preserved_row,
            "payload": {},
            "existing": request,
            "changes": [],
            "candidates": [],
            "errors": [],
            "warnings": ["该请款未出现在主表中，系统记录将保留"],
            "payment_change": False,
            "attachment_change": False,
            "payment_changes": [],
            "payment_date_keys": [],
            "old_paid_amount": round(float(request.get("paid_amount") or 0), 2),
            "new_paid_amount": round(float(request.get("paid_amount") or 0), 2),
        }
        request_plans.append(preserved)
        plan_by_row_id[row_id] = preserved
        plan_by_request_id[request_id] = preserved
        return preserved

    def payment_target_plan(detail: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if detail.get("request_id"):
            request_id = int(detail["request_id"])
            if request_id in plan_by_request_id:
                return plan_by_request_id[request_id]
            if request_id in by_id:
                return preserved_request_plan(by_id[request_id])
        dingding_id = str(detail.get("dingding_id") or "").strip()
        source_sheet = str(detail.get("source_sheet") or "").strip()
        matches = [
            item
            for item in request_plans
            if str(item["row"].get("dingding_id") or "").strip() == dingding_id
            and str(item["row"].get("source_sheet") or "").strip() == source_sheet
            and item["action"] != "skip"
        ]
        return matches[0] if len(matches) == 1 else None

    seen_payment_ids = Counter(
        int(detail["payment_id"])
        for detail in payment_details
        if detail.get("payment_id")
    )
    for detail in payment_details:
        key = weekly_merge_payment_key(detail)
        target = payment_target_plan(detail)
        errors: list[str] = []
        warnings: list[str] = []
        changes: list[Dict[str, Any]] = []
        existing_payment: Optional[Dict[str, Any]] = None
        action = "unchanged"
        if target is None:
            errors.append("无法唯一匹配付款明细所属请款")
            action = "conflict"
        payment_id = int(detail["payment_id"]) if detail.get("payment_id") else None
        if target and target["action"] == "skip":
            payment_actions.append(
                {
                    "key": key,
                    "action": "unchanged",
                    "target_row_id": target["row_id"],
                    "request_id": target.get("request_id") or target.get("incoming_request_id"),
                    "payment_id": payment_id,
                    "detail": detail,
                    "existing": None,
                    "changes": [],
                    "errors": [],
                    "warnings": [],
                }
            )
            continue
        if payment_id:
            if seen_payment_ids[payment_id] > 1:
                errors.append("同一付款标识在 Excel 中出现多次")
                action = "conflict"
            payment_row = conn.execute(
                """
                SELECT payment_records.* FROM payment_records
                JOIN payment_requests ON payment_requests.id = payment_records.request_id
                WHERE payment_records.id = ? AND payment_requests.batch_id = ?
                """,
                (payment_id, batch_id),
            ).fetchone()
            if not payment_row:
                errors.append("付款标识对应的记录不存在或属于其他批次")
                action = "conflict"
            else:
                existing_payment = row_to_dict(payment_row)
                if target and int(existing_payment["request_id"]) != int(target.get("request_id") or detail.get("request_id") or 0):
                    errors.append("付款标识与所属请款不一致")
                    action = "conflict"
                elif payment_record_is_inherited(existing_payment):
                    changes = merge_payment_changes(existing_payment, detail)
                    if changes:
                        errors.append("结转继承付款只读，不能通过 Excel 修改")
                        action = "conflict"
                    else:
                        changes = []
                else:
                    changes = merge_payment_changes(existing_payment, detail)
                    action = "update" if changes else "unchanged"
        else:
            changes = []
            action = "create" if target else "conflict"

        voucher_change = bool(detail.get("_embedded_images"))
        if existing_payment and voucher_change:
            voucher_hashes = existing_binary_hashes(conn, "payment_vouchers", "payment_id", int(existing_payment["id"]))
            voucher_change = any(
                isinstance(image.get("data"), bytes)
                and hashlib.sha256(image["data"]).hexdigest() not in voucher_hashes
                for image in detail.get("_embedded_images", []) or []
            )
        if action == "unchanged" and voucher_change:
            action = "update"

        if action in {"create", "update"}:
            amount = detail.get("amount")
            if amount is None or float(amount) <= 0:
                errors.append("本次付款金额必须大于 0")
                action = "conflict"
            payment_date = detail.get("payment_date") or payment_dates.get(key)
            if not payment_date:
                if target:
                    target["payment_date_keys"].append(key)
            else:
                try:
                    date.fromisoformat(str(payment_date))
                except (TypeError, ValueError):
                    errors.append("付款日期格式无效")
                    action = "conflict"
            detail["payment_date"] = payment_date
            if target and action != "conflict":
                detail_changed_by_plan[target["row_id"]] = True
                target["payment_change"] = True
                target["payment_changes"].append(
                    {
                        "key": key,
                        "action": action,
                        "payment_id": payment_id,
                        "old_amount": existing_payment.get("amount") if existing_payment else None,
                        "new_amount": amount,
                        "voucher_change": voucher_change,
                    }
                )
                if action == "create":
                    simulated_additions[target["row_id"]] = simulated_additions.get(target["row_id"], 0.0) + float(amount)
                elif existing_payment:
                    simulated_replacements.setdefault(target["row_id"], {})[payment_id] = float(amount)
        payment_actions.append(
            {
                "key": key,
                "action": action,
                "target_row_id": target["row_id"] if target else None,
                "request_id": target.get("request_id") if target else None,
                "payment_id": payment_id,
                "detail": detail,
                "existing": existing_payment,
                "changes": changes,
                "errors": errors,
                "warnings": warnings,
            }
        )

    for plan in request_plans:
        if plan["action"] in {"skip", "conflict"}:
            continue
        existing = plan.get("existing")
        current_total = round(float(existing.get("paid_amount") or 0), 2) if existing else 0.0
        target_paid = round(float(plan["row"].get("paid_amount") or 0), 2)
        detail_changed = bool(detail_changed_by_plan.get(plan["row_id"]))
        simulated_total = current_total
        for payment_id, replacement in simulated_replacements.get(plan["row_id"], {}).items():
            old_payment = conn.execute("SELECT amount FROM payment_records WHERE id = ?", (payment_id,)).fetchone()
            simulated_total += replacement - float(old_payment["amount"] or 0)
        simulated_total += simulated_additions.get(plan["row_id"], 0.0)
        simulated_total = round(simulated_total, 2)
        payable = plan["payload"].get("amount")
        if payable is None and existing:
            payable = existing.get("amount")
        if detail_changed:
            if abs(target_paid - current_total) > 0.000001 and abs(target_paid - simulated_total) > 0.000001:
                plan["action"] = "conflict"
                plan["errors"].append(
                    f"主表累计已付 {target_paid:.2f} 与修改后的付款明细合计 {simulated_total:.2f} 不一致"
                )
            elif abs(target_paid - current_total) <= 0.000001 and abs(simulated_total - current_total) > 0.000001:
                plan["warnings"].append(f"主表累计已付未同步，提交后将按付款明细更新为 {simulated_total:.2f}")
            plan["new_paid_amount"] = simulated_total
        elif target_paid < current_total - 0.000001:
            plan["action"] = "conflict"
            plan["errors"].append("累计已付不能通过主表减少，请在付款明细 Sheet 中处理")
        elif target_paid > current_total + 0.000001:
            key = f"summary:{plan['row_id']}"
            payment_date = payment_dates.get(key)
            plan["payment_change"] = True
            plan["payment_date_keys"].append(key) if not payment_date else None
            delta = round(target_paid - current_total, 2)
            plan["payment_changes"].append(
                {"key": key, "action": "create_summary", "old_amount": current_total, "new_amount": target_paid, "delta": delta}
            )
            payment_actions.append(
                {
                    "key": key,
                    "action": "create_summary",
                    "target_row_id": plan["row_id"],
                    "request_id": plan.get("request_id"),
                    "payment_id": None,
                    "detail": {
                        "amount": delta,
                        "payment_date": payment_date,
                        "payer": plan["row"].get("payer"),
                        "payment_account": plan["row"].get("payment_account"),
                        "bank_reference": None,
                        "remark": "由 Excel 主表累计已付差额生成",
                    },
                    "existing": None,
                    "changes": [],
                    "errors": [],
                    "warnings": [],
                }
            )
        final_paid = simulated_total if detail_changed else target_paid
        if payable is not None and final_paid > float(payable) + 0.000001:
            plan["action"] = "conflict"
            plan["errors"].append(f"付款合计 {final_paid:.2f} 超过应付金额 {float(payable):.2f}")
        if plan["action"] == "unchanged" and plan["payment_change"]:
            plan["action"] = "update"

    incoming_order = canonical_sheet_order(meta.get("workbook_sheet_order") or [])
    old_order = batch_sheet_order(row_to_dict(require_batch(conn, batch_id)))
    existing_sheets = [
        canonical_sheet_name(row["sheet_name"])
        for row in conn.execute(
            f"""SELECT DISTINCT workbench_registered_sheet(source_sheet, raw_extra_json) AS sheet_name
            FROM payment_requests WHERE batch_id = ? AND NOT {dingtalk_terminated_sql()} ORDER BY id""",
            (batch_id,),
        ).fetchall()
    ]
    final_order: list[str] = []
    for name in [*incoming_order, *old_order, *existing_sheets]:
        if name and name not in final_order:
            final_order.append(name)

    summary = {
        "create": sum(1 for item in request_plans if item["action"] == "create"),
        "update": sum(1 for item in request_plans if item["action"] == "update"),
        "payment": sum(1 for item in request_plans if item["payment_change"]),
        "unchanged": sum(1 for item in request_plans if item["action"] in {"unchanged", "skip"}),
        "conflict": sum(1 for item in request_plans if item["action"] == "conflict")
        + sum(1 for item in payment_actions if item["action"] == "conflict"),
        "warning": sum(1 for item in request_plans if item["warnings"])
        + sum(1 for item in payment_actions if item["warnings"]),
    }
    public_rows = [
        {
            "row_id": item["row_id"],
            "action": item["action"],
            "request_id": item.get("request_id"),
            "incoming_request_id": item.get("incoming_request_id"),
            "dingding_id": item["row"].get("dingding_id"),
            "applicant": item["row"].get("applicant"),
            "source_sheet": item["row"].get("source_sheet"),
            "workbench_sheet": item["row"].get("_workbench_sheet") or workbench_sheet_name(
                item["row"].get("source_sheet"),
                (item["existing"] or {}).get("raw_extra") or item["row"].get("raw_extra_json"),
            ),
            "amount": item["row"].get("amount"),
            "old_paid_amount": item["old_paid_amount"],
            "new_paid_amount": item["new_paid_amount"],
            "changes": item["changes"],
            "payment_change": item["payment_change"],
            "attachment_change": item["attachment_change"],
            "payment_changes": item["payment_changes"],
            "payment_date_keys": list(dict.fromkeys(item["payment_date_keys"])),
            "candidates": item["candidates"],
            "errors": item["errors"],
            "warnings": item["warnings"],
        }
        for item in request_plans
    ]
    return {
        "summary": summary,
        "rows": public_rows,
        "request_plans": request_plans,
        "payment_actions": payment_actions,
        "sheet_order": {"old": old_order, "new": final_order, "changed": old_order != final_order},
        "can_apply": summary["conflict"] == 0
        and not any(item["payment_date_keys"] for item in request_plans),
    }


def merge_file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def merge_database_row_signature(row: Dict[str, Any]) -> str:
    return hashlib.sha256(
        json.dumps(row, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def merge_related_rows_signature(conn, table: str, owner_column: str, owner_id: int) -> str:
    rows = rows_to_dicts(
        conn.execute(
            f"SELECT * FROM {table} WHERE {owner_column} = ? ORDER BY id",
            (owner_id,),
        ).fetchall()
    )
    return hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def cleanup_expired_weekly_merge_jobs(conn) -> None:
    cutoff = (datetime.now() - timedelta(hours=24)).replace(microsecond=0).isoformat()
    jobs = conn.execute(
        """
        SELECT id, mapping_json FROM import_jobs
        WHERE kind = 'weekly-excel-merge' AND status = 'previewed' AND created_at < ?
        """,
        (cutoff,),
    ).fetchall()
    for job in jobs:
        try:
            mapping = json.loads(job["mapping_json"] or "{}")
        except json.JSONDecodeError:
            mapping = {}
        source_copy = mapping.get("source_copy")
        if source_copy:
            path = resolve_data_file(source_copy)
            if path.exists():
                path.unlink()
        conn.execute("UPDATE import_jobs SET status = 'expired' WHERE id = ?", (job["id"],))


def apply_import_target_sheet(rows: list[Dict[str, Any]], meta: Dict[str, Any], target_sheet: Optional[str]) -> None:
    if not str(target_sheet or "").strip():
        return
    if len({row.get("_workbook_sheet") or row.get("source_sheet") for row in rows}) > 1:
        raise HTTPException(status_code=400, detail="指定目标 Sheet 时，请上传仅包含一张请款明细的文件")
    if any(row.get("_request_id") for row in rows) or meta.get("payment_details"):
        raise HTTPException(status_code=400, detail="包含请款标识或付款明细的系统导出文件，请保留原 Sheet 合并")
    sheet = canonical_sheet_name(target_sheet)
    for row in rows:
        row["source_sheet"] = sheet
        row["_workbench_sheet"] = workbench_sheet_name(sheet)
    meta["workbook_sheet_order"] = [sheet]


def canonicalize_import_sheet_names(rows: list[Dict[str, Any]], meta: Dict[str, Any]) -> None:
    for row in rows:
        row["source_sheet"] = canonical_sheet_name(row.get("source_sheet"))
        row["content_hash"] = content_hash(row)
    for detail in meta.get("payment_details") or []:
        detail["source_sheet"] = canonical_sheet_name(detail.get("source_sheet"))
    if "workbook_sheet_order" in meta:
        meta["workbook_sheet_order"] = canonical_sheet_order(meta.get("workbook_sheet_order") or [])


@app.post("/api/import/weekly-excel/merge-preview")
async def preview_weekly_excel_merge(
    file: UploadFile = File(...),
    batch_id: int = Form(...),
    target_sheet: Optional[str] = Form(None),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    saved_path = await save_upload(file)
    try:
        rows, meta = await run_in_threadpool(parse_weekly_excel, saved_path)
        apply_import_target_sheet(rows, meta, target_sheet)
        canonicalize_import_sheet_names(rows, meta)
    except HTTPException:
        saved_path.unlink(missing_ok=True)
        raise
    except Exception as exc:
        saved_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=f"Excel 解析失败：{exc}") from exc
    with connect() as conn:
        cleanup_expired_weekly_merge_jobs(conn)
        batch = require_batch(conn, batch_id)
        plan = build_weekly_merge_plan(conn, batch_id, rows, meta)
        job_meta = {
            "target_sheet": target_sheet,
            "source_copy": str(saved_path.relative_to(DATA_DIR)),
            "file_sha256": merge_file_sha256(saved_path),
            "batch_updated_at": batch["updated_at"],
            "format_version": meta.get("format_version"),
            "export_batch_id": meta.get("export_batch_id"),
            "preview_summary": plan["summary"],
            "request_versions": {
                str(item["request_id"]): item["existing"].get("updated_at")
                for item in plan["request_plans"]
                if item.get("request_id") and item.get("existing")
            },
            "request_signatures": {
                str(item["request_id"]): merge_database_row_signature(item["existing"])
                for item in plan["request_plans"]
                if item.get("request_id") and item.get("existing")
            },
            "request_attachment_signatures": {
                str(item["request_id"]): merge_related_rows_signature(
                    conn, "attachment_links", "request_id", int(item["request_id"])
                )
                for item in plan["request_plans"]
                if item.get("request_id") and item.get("existing")
            },
            "payment_versions": {
                str(item["payment_id"]): item["existing"].get("updated_at")
                for item in plan["payment_actions"]
                if item.get("payment_id") and item.get("existing")
            },
            "payment_signatures": {
                str(item["payment_id"]): merge_database_row_signature(item["existing"])
                for item in plan["payment_actions"]
                if item.get("payment_id") and item.get("existing")
            },
            "payment_voucher_signatures": {
                str(item["payment_id"]): merge_related_rows_signature(
                    conn, "payment_vouchers", "payment_id", int(item["payment_id"])
                )
                for item in plan["payment_actions"]
                if item.get("payment_id") and item.get("existing")
            },
            "expires_at": (datetime.now() + timedelta(hours=24)).replace(microsecond=0).isoformat(),
        }
        job_id = write_import_job(
            conn,
            "weekly-excel-merge",
            file.filename or saved_path.name,
            "previewed",
            batch_id,
            rows,
            [],
            job_meta,
            user["id"],
        )
        conn.execute("UPDATE import_jobs SET imported_rows = 0 WHERE id = ?", (job_id,))
    return {
        "job_id": job_id,
        "batch_id": batch_id,
        "format_version": meta.get("format_version") or 1,
        "summary": plan["summary"],
        "rows": plan["rows"],
        "sheet_order": plan["sheet_order"],
        "can_apply": plan["can_apply"],
        "expires_at": job_meta["expires_at"],
    }


def existing_binary_hashes(conn, table: str, owner_column: str, owner_id: int) -> set[str]:
    hashes: set[str] = set()
    rows = conn.execute(
        f"SELECT file_path FROM {table} WHERE {owner_column} = ? AND file_path IS NOT NULL",
        (owner_id,),
    ).fetchall()
    for row in rows:
        try:
            path = resolve_data_file(row["file_path"])
            if path.exists():
                hashes.add(hashlib.sha256(path.read_bytes()).hexdigest())
        except (HTTPException, OSError):
            continue
    return hashes


def filter_new_embedded_images(row: Dict[str, Any], existing_hashes: set[str]) -> Dict[str, Any]:
    filtered = dict(row)
    images = []
    for image in row.get("_embedded_images", []) or []:
        data = image.get("data")
        if not isinstance(data, bytes) or not data:
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest in existing_hashes:
            continue
        existing_hashes.add(digest)
        images.append(image)
    filtered["_embedded_images"] = images
    return filtered


def update_payment_from_merge(
    conn,
    payment_id: int,
    detail: Dict[str, Any],
    user_id: int,
) -> None:
    existing = row_to_dict(conn.execute("SELECT * FROM payment_records WHERE id = ?", (payment_id,)).fetchone())
    present = set(detail.get("_present_fields") or [])
    payload = {field: detail.get(field) for field in MERGE_PAYMENT_FIELDS if field in present}
    if "amount" in payload:
        payload["amount"] = payment_record_amount(payload["amount"])
    if "payment_date" in payload:
        payload["payment_date"] = normalize_payment_date(payload["payment_date"], required=True)
    merged = {**existing, **payload}
    if "amount" in payload:
        request_currency = conn.execute(
            "SELECT fx_rate_cny_per_unit, fx_rate_date, fx_rate_actual_date FROM payment_requests WHERE id = ?",
            (int(existing["request_id"]),),
        ).fetchone()
        payment_rate = float(request_currency["fx_rate_cny_per_unit"] or 1)
        payload["base_amount_cny"] = multiply_money(payload["amount"], payment_rate)
        payload["fx_rate_cny_per_unit"] = payment_rate
        payload["fx_rate_date"] = request_currency["fx_rate_date"]
        payload["fx_rate_actual_date"] = request_currency["fx_rate_actual_date"]
    payload["content_hash"] = payment_record_hash(
        int(existing["request_id"]),
        merged.get("amount"),
        merged.get("payment_date"),
        merged.get("payer"),
        merged.get("bank_reference"),
    )
    payload["updated_by"] = user_id
    payload["updated_at"] = now_iso()
    columns = list(payload)
    conn.execute(
        f"UPDATE payment_records SET {', '.join(f'{column} = ?' for column in columns)}, version = version + 1 WHERE id = ?",
        [payload[column] for column in columns] + [payment_id],
    )


def table_row_snapshot(conn, table: str, row_id: int) -> Dict[str, Any]:
    row = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (row_id,)).fetchone()
    return row_to_dict(row) if row else {}


def request_payment_signature(conn, request_id: int) -> str:
    rows = rows_to_dicts(
        conn.execute(
            """
            SELECT id, amount, payment_date, payer, payment_account, bank_reference,
                   remark, source_type, updated_at
            FROM payment_records WHERE request_id = ? ORDER BY id
            """,
            (request_id,),
        ).fetchall()
    )
    return hashlib.sha256(
        json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()


def merge_job_batch_id(arguments: Dict[str, Any]) -> int:
    job_id = int(arguments["job_id"])
    with connect() as conn:
        row = conn.execute(
            "SELECT batch_id FROM import_jobs WHERE id = ? AND kind = 'weekly-excel-merge'",
            (job_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="合并预览任务不存在")
    return int(row["batch_id"])


@app.post("/api/import-jobs/{job_id}/apply-merge")
@leased_batch_operation("weekly-excel-merge-apply", merge_job_batch_id)
def apply_weekly_excel_merge(
    job_id: int,
    payload: WeeklyMergeApplyIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    resolutions = {
        item.row_id: {"action": item.action, "request_id": item.request_id}
        for item in payload.resolutions
    }
    created_file_paths: set[str] = set()
    # Parse and build the candidate plan before acquiring SQLite's write lock.
    # The transaction below revalidates every captured version/signature before
    # applying the already-built plan.
    with connect() as preview_conn:
        preview_job = preview_conn.execute(
            "SELECT * FROM import_jobs WHERE id = ? AND kind = 'weekly-excel-merge'",
            (job_id,),
        ).fetchone()
        if not preview_job:
            raise HTTPException(status_code=404, detail="合并预览任务不存在")
        try:
            preview_meta = json.loads(preview_job["mapping_json"] or "{}")
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=409, detail="合并预览任务数据损坏，请重新预览") from exc
        preview_source_copy = preview_meta.get("source_copy")
        if not preview_source_copy:
            raise HTTPException(status_code=409, detail="合并源文件不存在，请重新预览")
        preview_source_path = resolve_data_file(preview_source_copy)
        if not preview_source_path.exists():
            raise HTTPException(status_code=409, detail="合并源文件已变化或丢失，请重新预览")
        parsed_rows, parsed_meta = parse_weekly_excel(preview_source_path)
        apply_import_target_sheet(parsed_rows, parsed_meta, preview_meta.get("target_sheet"))
        canonicalize_import_sheet_names(parsed_rows, parsed_meta)
        prepared_plan = build_weekly_merge_plan(
            preview_conn,
            int(preview_job["batch_id"]),
            parsed_rows,
            parsed_meta,
            resolutions,
            payload.payment_dates,
        )
        prepared_file_sha256 = merge_file_sha256(preview_source_path)
    prepare_new_request_currency([item["payload"] for item in prepared_plan["request_plans"] if item["action"] == "create"])
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        job = conn.execute(
            "SELECT * FROM import_jobs WHERE id = ? AND kind = 'weekly-excel-merge'",
            (job_id,),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="合并预览任务不存在")
        if job["status"] != "previewed":
            raise HTTPException(status_code=409, detail="该预览任务已提交、撤回或过期")
        if job["created_by"] != user["id"] and user["role"] != ROLE_ADMIN:
            raise HTTPException(status_code=403, detail="只能提交自己创建的合并预览")
        try:
            job_meta = json.loads(job["mapping_json"] or "{}")
        except json.JSONDecodeError as exc:
            raise HTTPException(status_code=409, detail="合并预览任务数据损坏，请重新预览") from exc
        expires_at = job_meta.get("expires_at")
        if expires_at and expires_at < now_iso():
            conn.execute("UPDATE import_jobs SET status = 'expired' WHERE id = ?", (job_id,))
            raise HTTPException(status_code=409, detail="合并预览已超过 24 小时，请重新上传预览")
        source_copy = job_meta.get("source_copy")
        if not source_copy:
            raise HTTPException(status_code=409, detail="合并源文件不存在，请重新预览")
        source_path = resolve_data_file(source_copy)
        if not source_path.exists() or prepared_file_sha256 != job_meta.get("file_sha256"):
            raise HTTPException(status_code=409, detail="合并源文件已变化或丢失，请重新预览")
        batch_id = int(job["batch_id"])
        batch = require_batch(conn, batch_id)
        ensure_bulk_editable(batch, user, payload.reason)
        if batch["updated_at"] != job_meta.get("batch_updated_at"):
            raise HTTPException(status_code=409, detail="预览后批次数据已被修改，请重新预览")
        for request_id, expected in (job_meta.get("request_versions") or {}).items():
            current = conn.execute(
                "SELECT * FROM payment_requests WHERE id = ? AND batch_id = ?",
                (int(request_id), batch_id),
            ).fetchone()
            if not current or current["updated_at"] != expected:
                raise HTTPException(status_code=409, detail=f"预览后请款 {request_id} 已被修改，请重新预览")
            if merge_database_row_signature(row_to_dict(current)) != (job_meta.get("request_signatures") or {}).get(request_id):
                raise HTTPException(status_code=409, detail=f"预览后请款 {request_id} 已被修改，请重新预览")
            if merge_related_rows_signature(conn, "attachment_links", "request_id", int(request_id)) != (
                job_meta.get("request_attachment_signatures") or {}
            ).get(request_id):
                raise HTTPException(status_code=409, detail=f"预览后请款 {request_id} 的附件已变化，请重新预览")
        for payment_id, expected in (job_meta.get("payment_versions") or {}).items():
            current = conn.execute(
                """
                SELECT payment_records.* FROM payment_records
                JOIN payment_requests ON payment_requests.id = payment_records.request_id
                WHERE payment_records.id = ? AND payment_requests.batch_id = ?
                """,
                (int(payment_id), batch_id),
            ).fetchone()
            if not current or current["updated_at"] != expected:
                raise HTTPException(status_code=409, detail=f"预览后付款 {payment_id} 已被修改，请重新预览")
            if merge_database_row_signature(row_to_dict(current)) != (job_meta.get("payment_signatures") or {}).get(payment_id):
                raise HTTPException(status_code=409, detail=f"预览后付款 {payment_id} 已被修改，请重新预览")
            if merge_related_rows_signature(conn, "payment_vouchers", "payment_id", int(payment_id)) != (
                job_meta.get("payment_voucher_signatures") or {}
            ).get(payment_id):
                raise HTTPException(status_code=409, detail=f"预览后付款 {payment_id} 的凭证已变化，请重新预览")
        plan = prepared_plan
        if not plan["can_apply"]:
            unresolved = [
                *[
                    message
                    for item in plan["rows"]
                    for message in item["errors"]
                ],
                *[
                    f"{item['dingding_id'] or item['row_id']} 缺少付款日期"
                    for item in plan["rows"]
                    if item["payment_date_keys"]
                ],
            ]
            raise HTTPException(status_code=400, detail="；".join(unresolved[:8]) or "仍有未解决的冲突")
        if any(item["payment_change"] for item in plan["request_plans"]) and user["role"] not in FINANCE_FIELD_ROLES:
            raise HTTPException(status_code=403, detail="包含付款变化的合并只能由财务、总经理或管理员提交")

        operation_id = uuid.uuid4().hex
        manifest: Dict[str, Any] = {
            "operation_id": operation_id,
            "created_requests": [],
            "updated_requests": [],
            "created_payments": [],
            "updated_payments": [],
            "created_attachments": [],
            "created_vouchers": [],
            "old_sheet_order": plan["sheet_order"]["old"],
            "new_sheet_order": plan["sheet_order"]["new"],
        }
        request_ids_by_row: Dict[str, int] = {}
        try:
            for item in plan["request_plans"]:
                if item["action"] in {"skip", "unchanged"} and not item["payment_change"] and not item["attachment_change"]:
                    if item.get("request_id"):
                        request_ids_by_row[item["row_id"]] = int(item["request_id"])
                    continue
                if item["action"] == "create":
                    request_id = insert_request(
                        conn,
                        batch_id,
                        item["payload"],
                        user["id"],
                        user["role"],
                        create_summary_payment=False,
                        manual_entry=True,
                    )
                    request_ids_by_row[item["row_id"]] = request_id
                    manifest["created_requests"].append({"id": request_id})
                    write_audit(
                        conn,
                        user["id"],
                        "import.merge.request.create",
                        "payment_request",
                        request_id,
                        batch_id,
                        new_value=table_row_snapshot(conn, "payment_requests", request_id),
                        reason=payload.reason,
                        operation_id=operation_id,
                    )
                else:
                    request_id = int(item["request_id"])
                    request_ids_by_row[item["row_id"]] = request_id
                    if item["changes"]:
                        old = table_row_snapshot(conn, "payment_requests", request_id)
                        changed = update_request_row(
                            conn,
                            request_id,
                            item["payload"],
                            user["id"],
                            user["role"],
                        )
                        if changed:
                            new = table_row_snapshot(conn, "payment_requests", request_id)
                            manifest["updated_requests"].append({"id": request_id, "old": old})
                            write_audit(
                                conn,
                                user["id"],
                                "import.merge.request.update",
                                "payment_request",
                                request_id,
                                batch_id,
                                old_value=old,
                                new_value=new,
                                reason=payload.reason,
                                operation_id=operation_id,
                            )

                request_id = request_ids_by_row[item["row_id"]]
                hashes = existing_binary_hashes(conn, "attachment_links", "request_id", request_id)
                filtered_row = filter_new_embedded_images(item["row"], hashes)
                before_ids = {
                    int(row["id"])
                    for row in conn.execute(
                        "SELECT id FROM attachment_links WHERE request_id = ?",
                        (request_id,),
                    ).fetchall()
                }
                save_embedded_image_attachments(conn, batch_id, request_id, filtered_row, user["id"])
                new_rows = rows_to_dicts(
                    conn.execute(
                        "SELECT * FROM attachment_links WHERE request_id = ? ORDER BY id",
                        (request_id,),
                    ).fetchall()
                )
                for attachment in new_rows:
                    if int(attachment["id"]) in before_ids:
                        continue
                    manifest["created_attachments"].append(
                        {"id": int(attachment["id"]), "file_path": attachment.get("file_path")}
                    )
                    if attachment.get("file_path"):
                        created_file_paths.add(str(attachment["file_path"]))

            for action in sorted(
                plan["payment_actions"],
                key=lambda item: 0 if item["action"] == "update" and float(item["detail"].get("amount") or 0) < float((item.get("existing") or {}).get("amount") or 0) else 1,
            ):
                if action["action"] == "unchanged":
                    continue
                request_id = request_ids_by_row.get(action["target_row_id"]) or action.get("request_id")
                if not request_id:
                    raise HTTPException(status_code=400, detail="无法确定付款所属请款")
                detail = action["detail"]
                if action["action"] == "update":
                    payment_id = int(action["payment_id"])
                    old_payment = table_row_snapshot(conn, "payment_records", payment_id)
                    update_payment_from_merge(conn, payment_id, detail, user["id"])
                    manifest["updated_payments"].append({"id": payment_id, "old": old_payment})
                    write_audit(
                        conn,
                        user["id"],
                        "import.merge.payment.update",
                        "payment_record",
                        payment_id,
                        batch_id,
                        old_value=old_payment,
                        new_value=table_row_snapshot(conn, "payment_records", payment_id),
                        reason=payload.reason,
                        operation_id=operation_id,
                    )
                else:
                    payment_id = insert_payment_record_internal(
                        conn,
                        int(request_id),
                        amount=detail.get("amount"),
                        payment_date=detail.get("payment_date"),
                        payer=detail.get("payer"),
                        payment_account=detail.get("payment_account"),
                        bank_reference=detail.get("bank_reference"),
                        remark=detail.get("remark"),
                        source_type="excel_summary" if action["action"] == "create_summary" else "excel_detail",
                        user_id=user["id"],
                    )
                    manifest["created_payments"].append({"id": payment_id})
                    write_audit(
                        conn,
                        user["id"],
                        "import.merge.payment.create",
                        "payment_record",
                        payment_id,
                        batch_id,
                        new_value=table_row_snapshot(conn, "payment_records", payment_id),
                        reason=payload.reason,
                        operation_id=operation_id,
                    )
                hashes = existing_binary_hashes(conn, "payment_vouchers", "payment_id", payment_id)
                filtered_detail = filter_new_embedded_images(detail, hashes)
                before_ids = {
                    int(row["id"])
                    for row in conn.execute(
                        "SELECT id FROM payment_vouchers WHERE payment_id = ?",
                        (payment_id,),
                    ).fetchall()
                }
                save_embedded_payment_vouchers(conn, batch_id, payment_id, filtered_detail, user["id"])
                voucher_rows = rows_to_dicts(
                    conn.execute(
                        "SELECT * FROM payment_vouchers WHERE payment_id = ? ORDER BY id",
                        (payment_id,),
                    ).fetchall()
                )
                for voucher in voucher_rows:
                    if int(voucher["id"]) in before_ids:
                        continue
                    manifest["created_vouchers"].append(
                        {"id": int(voucher["id"]), "file_path": voucher.get("file_path")}
                    )
                    if voucher.get("file_path"):
                        created_file_paths.add(str(voucher["file_path"]))
                refresh_payment_summaries(conn, int(request_id))

            timestamp = now_iso()
            next_sheet_order = canonical_sheet_order(plan["sheet_order"]["new"])
            conn.execute(
                "UPDATE request_batches SET sheet_order_json = ?, updated_at = ?, version = version + 1 WHERE id = ?",
                (json.dumps(next_sheet_order, ensure_ascii=False), timestamp, batch_id),
            )
            touched_request_ids = {
                *[int(item["id"]) for item in manifest["created_requests"]],
                *[int(item["id"]) for item in manifest["updated_requests"]],
                *[int(request_ids_by_row[item["row_id"]]) for item in plan["request_plans"] if item["payment_change"]],
            }
            for touched_request_id in touched_request_ids:
                touched_version = conn.execute(
                    "SELECT version FROM payment_requests WHERE id = ?",
                    (touched_request_id,),
                ).fetchone()["version"]
                record_request_state(
                    conn,
                    touched_request_id,
                    event_type="import.merge.apply",
                    event_key=f"import:merge:{operation_id}:{touched_request_id}:{touched_version}",
                    actor_id=user["id"],
                )
            manifest["request_post_versions"] = {
                str(request_id): table_row_snapshot(conn, "payment_requests", request_id).get("updated_at")
                for request_id in touched_request_ids
            }
            manifest["request_post_signatures"] = {
                str(request_id): merge_database_row_signature(table_row_snapshot(conn, "payment_requests", request_id))
                for request_id in touched_request_ids
            }
            touched_payment_ids = {
                *[int(item["id"]) for item in manifest["created_payments"]],
                *[int(item["id"]) for item in manifest["updated_payments"]],
            }
            manifest["payment_post_versions"] = {
                str(payment_id): table_row_snapshot(conn, "payment_records", payment_id).get("updated_at")
                for payment_id in touched_payment_ids
            }
            manifest["payment_post_signatures"] = {
                str(payment_id): merge_database_row_signature(table_row_snapshot(conn, "payment_records", payment_id))
                for payment_id in touched_payment_ids
            }
            manifest["request_payment_signatures"] = {
                str(request_id): request_payment_signature(conn, request_id)
                for request_id in touched_request_ids
            }
            manifest["request_attachment_signatures"] = {
                str(request_id): merge_related_rows_signature(conn, "attachment_links", "request_id", request_id)
                for request_id in touched_request_ids
            }
            manifest["payment_voucher_signatures"] = {
                str(payment_id): merge_related_rows_signature(conn, "payment_vouchers", "payment_id", payment_id)
                for payment_id in touched_payment_ids
            }
            manifest["batch_post_updated_at"] = timestamp
            job_meta["rollback_manifest"] = manifest
            job_meta["applied_summary"] = plan["summary"]
            conn.execute(
                """
                UPDATE import_jobs
                SET status = 'imported', imported_rows = ?, duplicate_rows = 0, mapping_json = ?
                WHERE id = ?
                """,
                (
                    plan["summary"]["create"] + plan["summary"]["update"],
                    json.dumps(job_meta, ensure_ascii=False, default=str),
                    job_id,
                ),
            )
            write_audit(
                conn,
                user["id"],
                "import.weekly_excel.merge",
                "import_job",
                job_id,
                batch_id,
                new_value={
                    "summary": plan["summary"],
                    "sheet_order_changed": plan["sheet_order"]["changed"],
                },
                reason=payload.reason,
                operation_id=operation_id,
            )
        except Exception:
            for file_path in created_file_paths:
                try:
                    resolve_data_file(file_path).unlink(missing_ok=True)
                except (HTTPException, OSError):
                    pass
            raise
    return {
        "status": "imported",
        "job_id": job_id,
        "batch_id": batch_id,
        "operation_id": operation_id,
        "summary": plan["summary"],
        "sheet_order": plan["sheet_order"]["new"],
    }


@app.post("/api/import/weekly-excel")
@leased_batch_operation("weekly-excel-import", lambda arguments: arguments.get("batch_id"))
async def import_weekly_excel(
    file: UploadFile = File(...),
    batch_id: Optional[int] = Form(None),
    target_sheet: Optional[str] = Form(None),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    saved_path = await save_upload(file)
    rows, meta = await run_in_threadpool(parse_weekly_excel, saved_path)
    apply_import_target_sheet(rows, meta, target_sheet)
    canonicalize_import_sheet_names(rows, meta)
    payment_details = meta.pop("payment_details", [])
    payment_detail_sheet_present = bool(meta.get("payment_detail_sheet_present"))
    if (payment_detail_sheet_present or any(float(row.get("paid_amount") or 0) > 0 for row in rows)) and user["role"] not in FINANCE_FIELD_ROLES:
        raise HTTPException(status_code=403, detail="包含付款数据的 Excel 只能由财务、总经理或管理员导入")
    meta["source_copy"] = str(saved_path.relative_to(DATA_DIR))
    start_date, end_date, default_name = parse_batch_dates(file.filename or saved_path.name)
    if batch_id is not None:
        with connect() as precheck:
            ensure_editable(require_batch(precheck, batch_id), user)
    await run_in_threadpool(prepare_new_request_currency, rows)
    with connect() as conn:
        created_new_batch = batch_id is None
        existing_request_count = 0
        if batch_id is None:
            timestamp = now_iso()
            cursor = conn.execute(
                """
                INSERT INTO request_batches (name, start_date, end_date, status, source_file, created_by, created_at, updated_at)
                VALUES (?, ?, ?, 'draft', ?, ?, ?, ?)
                """,
                (default_name, start_date, end_date, file.filename, user["id"], timestamp, timestamp),
            )
            batch_id = cursor.lastrowid
        else:
            batch = require_batch(conn, batch_id)
            ensure_editable(batch, user)
            existing_request_count = conn.execute(
                "SELECT COUNT(*) AS count FROM payment_requests WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()["count"]
        duplicates = duplicate_candidates(conn, batch_id, rows)
        imported = []
        imported_summaries: Dict[int, float] = {}
        saved_images = 0
        skipped_images = 0
        for row in rows:
            request_id = insert_request(
                conn,
                batch_id,
                row,
                user["id"],
                user["role"],
                create_summary_payment=not payment_detail_sheet_present,
                manual_entry=True,
            )
            imported.append(request_id)
            imported_summaries[request_id] = round(float(row.get("paid_amount") or 0), 2)
            row_saved_images, row_skipped_images = save_embedded_image_attachments(conn, batch_id, request_id, row, user["id"])
            saved_images += row_saved_images
            skipped_images += row_skipped_images
        meta.setdefault("images", {})["saved"] = saved_images
        meta["images"]["save_skipped"] = skipped_images
        if payment_detail_sheet_present:
            meta["payment_details"] = import_excel_payment_details(
                conn,
                int(batch_id),
                payment_details,
                user["id"],
                imported_summaries,
            )
        meta["request_ids"] = imported
        job_id = write_import_job(conn, "weekly-excel", file.filename or saved_path.name, "imported", batch_id, rows, duplicates, meta, user["id"])
        write_audit(
            conn,
            user["id"],
            "import.weekly_excel",
            "batch",
            batch_id,
            batch_id,
            new_value={"filename": file.filename, "rows": len(rows), "images": saved_images, "job_id": job_id},
        )
        if created_new_batch or existing_request_count == 0:
            create_batch_snapshot(conn, int(batch_id), "baseline", user["id"], replace_existing=True)
    return {
        "job_id": job_id,
        "batch_id": batch_id,
        "imported_rows": len(imported),
        "duplicate_rows": len(duplicates),
        "duplicates": duplicates[:100],
        "meta": meta,
    }


def apply_dingtalk_workbench_assignment(data: Dict[str, Any], sheet: str, *, automatic: bool) -> None:
    source = canonical_sheet_name(data.get("source_sheet"))
    raw_extra = dict(data.get("raw_extra") or {})
    raw_extra["dingtalk_workbench_assignment"] = {
        "source_sheet": source,
        "sheet": sheet,
        "mode": "auto" if automatic else "manual",
    }
    data.update(source_sheet=source, raw_extra=raw_extra)
    data.pop("raw_extra_json", None)


def dingtalk_file_group_value(values: Dict[str, Any], *prefixes: str) -> Optional[str]:
    matched = {
        str(value).strip() for header, value in values.items()
        if value not in (None, "") and normalize_header(header).casefold().startswith(prefixes)
    } - {""}
    return next(iter(matched)) if len(matched) == 1 else None


@app.post("/api/import/dingtalk")
@leased_batch_operation("dingtalk-file-import", lambda arguments: arguments.get("batch_id"))
async def import_dingtalk(
    file: UploadFile = File(...),
    batch_id: Optional[int] = Form(None),
    mapping_json: Optional[str] = Form(None),
    workbench_sheet: Optional[str] = Form(None),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    saved_path = await save_upload(file)
    if not mapping_json:
        headers, preview = await run_in_threadpool(detect_table_headers, saved_path)
        return {
            "status": "needs_mapping",
            "headers": headers,
            "target_fields": TARGET_FIELDS,
            "suggested_mapping": suggest_mapping(headers),
            "preview": preview,
            "workbench_sheet_options": list(DINGTALK_WORKBENCH_SHEETS),
        }
    fallback_group = str(workbench_sheet or "").strip() or None
    if fallback_group and fallback_group not in DINGTALK_WORKBENCH_SHEETS:
        raise HTTPException(status_code=400, detail="钉钉导入只能选择已有公司分组")
    mapping = json.loads(mapping_json)
    rows, meta = await run_in_threadpool(parse_dingtalk_file, saved_path, mapping)
    canonicalize_import_sheet_names(rows, meta)
    if any(float(row.get("paid_amount") or 0) > 0 for row in rows) and user["role"] not in FINANCE_FIELD_ROLES:
        raise HTTPException(status_code=403, detail="包含付款数据的文件只能由财务、总经理或管理员导入")
    meta["source_copy"] = str(saved_path.relative_to(DATA_DIR))
    start_date, end_date, default_name = parse_batch_dates(file.filename or saved_path.name)
    with connect() as conn:
        assigned_rows = []
        unresolved = 0
        for row in rows:
            raw = json.loads(row.get("raw_extra_json") or "{}")
            department = dingtalk_file_group_value(raw, "申请人部门", "申请人所属部门", "发起人部门", "部门")
            subject = dingtalk_file_group_value(raw, "服务主体", "sujetodeservicio")
            extra = {**raw, "service_subject": subject} if subject else raw
            mapped, _, _ = apply_employee_department_mapping(conn, {
                **row, "source_sheet": department or row["source_sheet"], "raw_extra": extra,
            })
            automatic_group = resolve_dingtalk_workbench_sheet(mapped.get("source_sheet"), mapped.get("raw_extra"))
            group = automatic_group or fallback_group
            if not group:
                unresolved += 1
                continue
            apply_dingtalk_workbench_assignment(mapped, group, automatic=bool(automatic_group))
            assigned_rows.append(mapped)
        if unresolved:
            raise HTTPException(status_code=400, detail=f"有 {unresolved} 条钉钉记录无法自动归组，请为它们选择已有公司分组")
        rows = assigned_rows
        created_new_batch = batch_id is None
        existing_request_count = 0
        if batch_id is None:
            timestamp = now_iso()
            cursor = conn.execute(
                """
                INSERT INTO request_batches (name, start_date, end_date, status, source_file, created_by, created_at, updated_at)
                VALUES (?, ?, ?, 'draft', ?, ?, ?, ?)
                """,
                (default_name or "钉钉导入批次", start_date, end_date, file.filename, user["id"], timestamp, timestamp),
            )
            batch_id = cursor.lastrowid
        else:
            batch = require_batch(conn, batch_id)
            ensure_editable(batch, user)
            existing_request_count = conn.execute(
                "SELECT COUNT(*) AS count FROM payment_requests WHERE batch_id = ?",
                (batch_id,),
            ).fetchone()["count"]
        duplicates = duplicate_candidates(conn, batch_id, rows)
        imported = [insert_request(conn, batch_id, row, user["id"], user["role"]) for row in rows]
        conn.execute(
            """
            INSERT INTO import_mappings (name, mapping_json, created_at, updated_at)
            VALUES ('dingtalk-default', ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET mapping_json = excluded.mapping_json, updated_at = excluded.updated_at
            """,
            (json.dumps(mapping, ensure_ascii=False), now_iso(), now_iso()),
        )
        meta["request_ids"] = imported
        job_id = write_import_job(conn, "dingtalk", file.filename or saved_path.name, "imported", batch_id, rows, duplicates, {"mapping": mapping, **meta}, user["id"])
        write_audit(conn, user["id"], "import.dingtalk", "batch", batch_id, batch_id, new_value={"filename": file.filename, "rows": len(rows), "job_id": job_id})
        if created_new_batch or existing_request_count == 0:
            create_batch_snapshot(conn, int(batch_id), "baseline", user["id"], replace_existing=True)
    return {"status": "imported", "job_id": job_id, "batch_id": batch_id, "imported_rows": len(imported), "duplicate_rows": len(duplicates), "duplicates": duplicates[:100], "meta": meta}


@app.post("/api/batches/{batch_id}/employee-departments/import")
@leased_batch_operation("employee-department-grouping", lambda arguments: arguments["batch_id"])
async def import_employee_departments(
    batch_id: int,
    file: UploadFile = File(...),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    content = await file.read()
    try:
        parsed = await run_in_threadpool(
            parse_employee_department_workbook,
            content,
            file.filename or "员工信息.xls",
        )
    except EmployeeDepartmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        batch = require_batch(conn, batch_id)
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能调整草稿批次的 Sheet 归属")

        old_order = batch_sheet_order(row_to_dict(batch))
        before_sheet_rows = conn.execute(
            """
            SELECT workbench_registered_sheet(source_sheet, raw_extra_json) AS sheet_name,
                   COUNT(*) AS row_count
            FROM payment_requests
            WHERE batch_id = ?
            GROUP BY sheet_name
            """,
            (batch_id,),
        ).fetchall()
        before_nonempty = {canonical_sheet_name(row["sheet_name"]) for row in before_sheet_rows}

        replace_employee_department_mappings(
            conn,
            parsed["records"],
            filename=parsed["filename"],
            file_hash=parsed["file_hash"],
            actor_id=int(user["id"]),
        )

        counts = Counter()
        changed_request_ids: list[int] = []
        request_rows = conn.execute(
            "SELECT * FROM payment_requests WHERE batch_id = ? ORDER BY id",
            (batch_id,),
        ).fetchall()
        timestamp = now_iso()
        for request_row in request_rows:
            current = row_to_dict(request_row)
            mapped, mapping, reason = apply_employee_department_mapping(conn, current)
            if not mapping:
                counts[reason] += 1
                continue
            counts["matched"] += 1
            old_sheet = canonical_sheet_name(current.get("source_sheet"))
            new_sheet = canonical_sheet_name(mapped.get("source_sheet"))
            raw_extra_json = json.dumps(mapped.get("raw_extra") or {}, ensure_ascii=False, default=str)
            if old_sheet == new_sheet:
                counts["unchanged"] += 1
            else:
                counts["moved"] += 1
            conn.execute(
                """
                UPDATE payment_requests
                SET source_sheet = ?, raw_extra_json = ?, updated_by = ?, updated_at = ?,
                    version = version + 1
                WHERE id = ?
                """,
                (new_sheet, raw_extra_json, user["id"], timestamp, current["id"]),
            )
            persist_request_region(conn, int(current["id"]), actor_id=int(user["id"]))
            refreshed = row_to_dict(
                conn.execute("SELECT * FROM payment_requests WHERE id = ?", (current["id"],)).fetchone()
            )
            conn.execute(
                "UPDATE payment_requests SET content_hash = ? WHERE id = ?",
                (content_hash(refreshed), current["id"]),
            )
            record_request_state(
                conn,
                int(current["id"]),
                event_type="request.employee_department_regroup",
                event_key=(
                    f"request:employee_department_regroup:{current['id']}:"
                    f"{int(current.get('version') or 1) + 1}"
                ),
                actor_id=int(user["id"]),
            )
            changed_request_ids.append(int(current["id"]))

        after_sheet_rows = conn.execute(
            """
            SELECT workbench_registered_sheet(source_sheet, raw_extra_json) AS sheet_name,
                   MIN(id) AS first_request_id
            FROM payment_requests
            WHERE batch_id = ?
            GROUP BY sheet_name
            ORDER BY first_request_id
            """,
            (batch_id,),
        ).fetchall()
        after_nonempty_order = [canonical_sheet_name(row["sheet_name"]) for row in after_sheet_rows]
        after_nonempty = set(after_nonempty_order)
        emptied_sheets = before_nonempty - after_nonempty
        final_order = canonical_sheet_order(
            [sheet for sheet in old_order if canonical_sheet_name(sheet) not in emptied_sheets]
            + after_nonempty_order
        )
        conn.execute(
            "UPDATE request_batches SET sheet_order_json = ?, updated_at = ?, version = version + 1 WHERE id = ?",
            (json.dumps(final_order, ensure_ascii=False), timestamp, batch_id),
        )
        result = {
            "status": "ok",
            "batch_id": batch_id,
            "mapping_rows": parsed["imported_rows"],
            "employee_rows": parsed["total_rows"],
            "skipped_employee_no_name": parsed["skipped_no_name"],
            "skipped_employee_no_department": parsed["skipped_no_department"],
            "ambiguous_employee_names": parsed["ambiguous_names"],
            "departments": parsed["departments"],
            "matched_requests": counts["matched"],
            "moved_requests": counts["moved"],
            "unchanged_requests": counts["unchanged"],
            "missing_applicant": counts["missing_applicant"],
            "unmatched_applicant": counts["unmatched"],
            "ambiguous_applicant": counts["ambiguous"],
            "removed_empty_sheets": sorted(emptied_sheets),
            "sheet_order": final_order,
            "permissions_unchanged": True,
        }
        write_audit(
            conn,
            user["id"],
            "employee_departments.import_and_regroup",
            "batch",
            batch_id,
            batch_id=batch_id,
            old_value={"sheet_order": old_order},
            new_value={
                **result,
                "filename": parsed["filename"],
                "file_hash": parsed["file_hash"],
                "changed_request_ids": changed_request_ids,
            },
        )
    return result


def load_external_expense_preview_rows(
    conn, source_rows: list[Dict[str, Any]], *, include_request_data: bool = False,
) -> list[Dict[str, Any]]:
    approval_counts = Counter(row.get("approval_no") for row in source_rows if row.get("approval_no"))
    approval_nos = [row.get("approval_no") for row in source_rows]
    approval_nos.extend(number for row in source_rows for number in (row.get("related_approval_nos") or []))
    duplicates = external_expense_duplicate_map(conn, approval_nos)
    source_duplicates = imported_source_map(conn, source_rows)
    rows = []
    for source in source_rows:
        # Both preview and commit may inspect this same source snapshot.
        row = {**source, "errors": list(source.get("errors") or []), "warnings": list(source.get("warnings") or [])}
        mark_china_workbench_external_expense(row)
        mapped, mapping, _ = apply_employee_department_mapping(conn, row.pop("request_data", None) or {})
        raw = mapped.get("raw_extra") or {}
        external = raw.get("external_source") or {}
        source_ids = {str(external[field]) for field in ("record_id", "source_id") if external.get(field)}
        if ((source_ids and source_ids != {str(row["source_id"])})
                or (external.get("source_type") and external["source_type"] != row["source_type"])):
            row["source_conflict"] = True
            row["errors"].append("来源记录标识不一致，请核对")
        elif include_request_data:
            mapped["raw_extra"] = {**raw, "external_source": {
                **external, "source_type": row["source_type"], "record_id": str(row["source_id"]),
            }}
        if mapping:
            row["original_applicant_department"] = row.get("applicant_department")
            row["applicant_department"] = mapping["second_level_department"]
        row["workbench_sheet"] = resolve_dingtalk_workbench_sheet(mapped.get("source_sheet"), mapped.get("raw_extra"))
        approval_no = row.get("approval_no") or ""
        if approval_counts[approval_no] > 1:
            row["source_conflict"] = True
            if "同一钉钉单号存在多条来源记录" not in row["errors"]:
                row["errors"].append("同一钉钉单号存在多条来源记录")
        related_existing = [number for number in (row.get("related_approval_nos") or []) if number in duplicates]
        if related_existing:
            row["warnings"].append(f"关联审批已存在：{'、'.join(related_existing)}")
        row["duplicate"] = duplicates.get(approval_no) or source_duplicates.get((row["source_type"], str(row["source_id"])))
        row["importable"] = not row["errors"] and row["duplicate"] is None
        row["needs_workbench_sheet"] = row["importable"] and row["workbench_sheet"] is None
        if include_request_data:
            row["request_data"] = mapped
        rows.append(row)
    return rows


def fetch_manual_import_workflows(rows: list[dict], *, verify_all: bool) -> dict:
    """Read upstream outside the write transaction, only for selected sources that require verification."""
    with connect() as conn:
        tracked = tracked_import_issues(conn, rows)
        if not tracked and not verify_all:
            return {}
        preview = load_external_expense_preview_rows(conn, rows)
    matches = {r["approval_no"]: [] for r in preview if r["approval_no"] and r["importable"] and
               (verify_all or (r["source_type"], str(r["source_id"])) in tracked)}
    if matches:
        for workflow in fetch_dingtalk_workflows(sorted(matches), include_deleted=True):
            if workflow["approval_no"] in matches:
                matches[workflow["approval_no"]].append(workflow)
    return matches


def review_manual_import_sources(conn, rows: list[dict], workflows: dict, *, verify_all: bool):
    tracked = tracked_import_issues(conn, rows)
    if not tracked and not verify_all:
        return rows, {}
    checked = []
    receipts = {}
    apply_payments = dingtalk_auto_payment_mode() == "apply"
    for original, preview in zip(rows, load_external_expense_preview_rows(conn, rows)):
        key = (original["source_type"], str(original["source_id"]))
        prior = tracked.get(key)
        if not preview["importable"] or (prior is None and not verify_all):
            checked.append(original)
            continue
        number = original["approval_no"]
        matches = workflows.get(number, [])
        row, problem = review_workflow(original, matches)
        if not problem and erp_owns_import(conn, original, row):
            problem = "付款由 ERP 管理，请在 ERP 核对"
        if not problem:
            payment, problem = import_payment_evidence(conn, row, matches[0], apply_payments=apply_payments)
            if prior is not None and prior["reason"].startswith(PAID_REVIEW_PREFIX) and (
                    not payment or prior["approval_no"] != number):
                problem = "来源已有全额付款证据，当前审批无法确认这笔付款，请核对此前流水"
            if payment and not problem:
                receipts[key] = (number, payment.event["event_key"])
        checked.append({**row, "errors": [*(row.get("errors") or []), problem]} if problem else row)
    return checked, receipts


@app.post("/api/external-expenses/preview")
def preview_external_expense_rows(
    payload: ExternalExpensePreviewIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    date_from, date_to = validate_external_expense_filter(payload)
    with connect() as conn:
        require_batch(conn, payload.batch_id)
    try:
        exact_source = bool(payload.source_id.strip())
        if exact_source:
            key = {"source_type": payload.source_types[0].strip(), "source_id": payload.source_id.strip()}
            rows = [row for row in fetch_external_expenses([key]) if row["source_type"] == key["source_type"]
                    and str(row["source_id"]) == key["source_id"] and china_workbench_external_expense_allowed(row)]
            source_result = {"rows": rows, "applicant_options": []}
        else:
            source_result = preview_external_expenses(
                date_from=date_from,
                date_to=date_to,
                source_types=payload.source_types,
                approval_no=payload.approval_no,
                applicant_ids=payload.applicant_ids,
            )
        exact_lookup = exact_source or bool(payload.approval_no.strip())
        workflows = fetch_manual_import_workflows(source_result["rows"], verify_all=exact_lookup)
    except ExternalExpenseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    with connect() as conn:
        checked, receipts = review_manual_import_sources(conn, source_result["rows"], workflows, verify_all=exact_lookup)
        public_rows = load_external_expense_preview_rows(conn, checked)
        for row in public_rows:
            if (row["source_type"], str(row["source_id"])) in receipts:
                row["warnings"].append("钉钉已付款，导入时将登记实付")
        applicant_options = []
        for option in source_result["applicant_options"]:
            mapping, _ = resolve_employee_department(
                conn,
                applicant_id=option.get("id"),
                applicant_name=option.get("name"),
            )
            applicant_options.append({
                **option,
                "original_department": option.get("department"),
                "department": mapping["second_level_department"] if mapping else option.get("department"),
            })

    summary = {
        "matched": len(public_rows),
        "importable": sum(1 for row in public_rows if row["importable"]),
        "duplicates": sum(1 for row in public_rows if row["duplicate"] is not None),
        "warnings": sum(1 for row in public_rows if row["warnings"]),
        "invalid": sum(1 for row in public_rows if row["errors"]),
    }
    result_predicates = {
        "matched": lambda row: True,
        "importable": lambda row: row["importable"],
        "duplicates": lambda row: row["duplicate"] is not None,
        "warnings": lambda row: bool(row["warnings"]),
        "invalid": lambda row: bool(row["errors"]),
    }
    filtered_rows = [row for row in public_rows if result_predicates[payload.result_filter](row)]

    page_size = min(50, max(1, payload.page_size))
    total = len(filtered_rows)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(1, payload.page), total_pages)
    start = (page - 1) * page_size
    page_rows = filtered_rows[start : start + page_size]
    return {
        "rows": page_rows,
        "all_rows": public_rows,
        "workbench_sheet_options": list(DINGTALK_WORKBENCH_SHEETS),
        "applicant_options": applicant_options,
        "summary": summary,
        "pagination": {
            "page": page,
            "page_size": page_size,
            "total": total,
            "total_pages": total_pages,
        },
    }


@app.post("/api/batches/{batch_id}/imports/external-expenses")
def import_external_expense_rows(
    batch_id: int,
    payload: ExternalExpenseImportIn,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    if not payload.items:
        raise HTTPException(status_code=400, detail="请至少选择一条来源记录")
    if len(payload.items) > 200:
        raise HTTPException(status_code=400, detail="单次最多导入 200 条来源记录")
    keys: list[Dict[str, str]] = []
    selected_sheets: dict[tuple[str, str], Optional[str]] = {}
    for item in payload.items:
        source_type = item.source_type.strip()
        source_id = item.source_id.strip()
        if source_type not in ALLOWED_SOURCE_TYPES or not source_id.isdigit():
            raise HTTPException(status_code=400, detail="来源记录标识无效")
        selected_sheet = (item.workbench_sheet or "").strip() or None
        if selected_sheet and selected_sheet not in DINGTALK_WORKBENCH_SHEETS:
            raise HTTPException(status_code=400, detail="钉钉导入只能选择已有公司分组")
        key = (source_type, source_id)
        if key in selected_sheets and selected_sheets[key] != selected_sheet:
            raise HTTPException(status_code=400, detail="同一来源记录不能选择多个分组")
        if key not in selected_sheets:
            selected_sheets[key] = selected_sheet
            keys.append({"source_type": source_type, "source_id": source_id})
    with connect() as conn:
        initial_batch = require_batch(conn, batch_id)
        if initial_batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能向草稿批次导入中间表数据")
        initial_batch_version = int(initial_batch["version"] or 1)
    try:
        source_rows = [row for row in fetch_external_expenses(keys)
                       if (row["source_type"], str(row["source_id"])) in selected_sheets]
        workflows = fetch_manual_import_workflows(source_rows, verify_all=True)
    except ExternalExpenseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    with BatchOperationLease(batch_id, "external-expense-import", user.get("id")) as operation, connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能向草稿批次导入中间表数据")
        checked_expected_version(batch, initial_batch_version, "request_batch", batch_id)
        checked_rows, receipts = review_manual_import_sources(conn, source_rows, workflows, verify_all=True)
        result = persist_external_expense_rows(
            conn, batch, checked_rows, selected_sheets, actor_id=user["id"], actor_role=user["role"],
        )
        skipped = {(r["source_type"], str(r["source_id"])) for r in [*result["errors"], *result["duplicates"]]}
        expected = [receipt for key, receipt in receipts.items() if key not in skipped]
        if expected:
            reconcile_confirmed_workflow_payments(conn, batch_id, {no: workflows[no] for no, _ in expected}, actor_id=user["id"])
            if any(not payment_event_recorded(conn, no, key) for no, key in expected):
                raise HTTPException(status_code=409, detail="新增请款未能同时登记已确认的钉钉付款，本次导入已回退")
        operation.set_result(result)
    return result


def persist_external_expense_rows(
    conn, batch, source_rows: list[Dict[str, Any]],
    selected_sheets: dict[tuple[str, str], Optional[str]], *,
    actor_id: Optional[int], actor_role: str, scheduled_day: Optional[str] = None,
) -> Dict[str, Any]:
    """Write selected sources in the caller's locked, version-checked draft transaction."""
    batch_id = batch["id"]
    prepared = load_external_expense_preview_rows(conn, source_rows, include_request_data=True)
    found_keys = {(row["source_type"], row["source_id"]) for row in prepared}
    missing_keys = [key for key in selected_sheets if key not in found_keys]
    invalid_rows = [row for row in prepared if row["errors"]]
    candidate_rows = [row for row in prepared if not row["errors"]]
    imported_ids: list[int] = []
    imported_rows: list[Dict[str, Any]] = []
    skipped_duplicates: list[Dict[str, Any]] = []
    existing_request_count = conn.execute(
        "SELECT COUNT(*) AS count FROM payment_requests WHERE batch_id = ?",
        (batch_id,),
    ).fetchone()["count"]
    for source_row in candidate_rows:
        approval_no = source_row.get("approval_no") or ""
        duplicate = source_row["duplicate"]
        if duplicate:
            resolve_import_issue(conn, source_row["source_type"], source_row["source_id"])
            skipped_duplicates.append({
                "source_type": source_row["source_type"],
                "source_id": source_row["source_id"],
                "approval_no": approval_no,
                "existing": duplicate,
            })
            continue
        request_data = source_row["request_data"]
        automatic_sheet = source_row["workbench_sheet"]
        selected_sheet = selected_sheets.get((source_row["source_type"], source_row["source_id"]))
        target_sheet = automatic_sheet or selected_sheet
        if not target_sheet or (automatic_sheet and selected_sheet and automatic_sheet != selected_sheet):
            detail = (
                "钉钉归组已更新，请重新查询后导入" if target_sheet else "无法确认钉钉归属，请在预览中选择已有公司分组"
            )
            invalid_rows.append({**source_row, "errors": [detail]})
            continue
        apply_dingtalk_workbench_assignment(request_data, target_sheet, automatic=bool(automatic_sheet))
        request_id = insert_request(
            conn,
            batch_id,
            request_data,
            actor_id,
            actor_role,
            create_summary_payment=False,
            preserve_expected_payment_account_source=True,
        )
        imported_ids.append(request_id)
        imported_rows.append({
            "source_type": source_row["source_type"],
            "source_id": source_row["source_id"],
            "approval_no": approval_no,
            "warnings": source_row.get("warnings", []),
            "request_data": request_data,
        })
        resolve_import_issue(conn, source_row["source_type"], source_row["source_id"])
        record_import_review(conn, request_id, scheduled_day, now_iso())

    job_id: Optional[int] = None
    if imported_ids:
        meta = {
            "request_ids": imported_ids,
            "source_items": [
                {key: row[key] for key in ("source_type", "source_id", "approval_no")}
                for row in imported_rows
            ],
            "warnings": [
                {"approval_no": row["approval_no"], "messages": row["warnings"]}
                for row in imported_rows
                if row["warnings"]
            ],
            "errors": [
                {"source_type": row["source_type"], "source_id": row["source_id"], "messages": row["errors"]}
                for row in invalid_rows
            ],
            "missing_source_items": [
                {"source_type": source_type, "source_id": source_id}
                for source_type, source_id in missing_keys
            ],
        }
        if scheduled_day is not None:
            meta["scheduled_day"] = scheduled_day
        job_id = write_import_job(
            conn,
            "external-expenses",
            f"中间表拉取-{scheduled_day or date.today().isoformat()}",
            "imported",
            batch_id,
            imported_rows,
            skipped_duplicates,
            meta,
            actor_id,
        )
        write_audit(
            conn,
            actor_id,
            "import.external_expenses",
            "batch",
            batch_id,
            batch_id,
            new_value={
                **({"scheduled_day": scheduled_day} if scheduled_day is not None else {}),
                "job_id": job_id,
                "imported_rows": len(imported_ids),
                "duplicate_rows": len(skipped_duplicates),
                "invalid_rows": len(invalid_rows) + len(missing_keys),
            },
        )
        if existing_request_count == 0:
            create_batch_snapshot(conn, batch_id, "baseline", actor_id, replace_existing=True)

    return {
        "status": "imported",
        "job_id": job_id,
        "batch_id": batch_id,
        "imported_rows": len(imported_ids),
        "duplicate_rows": len(skipped_duplicates),
        "invalid_rows": len(invalid_rows) + len(missing_keys),
        "warnings": sum(1 for row in imported_rows if row["warnings"]),
        "duplicates": skipped_duplicates,
        "errors": [
            {"source_type": row["source_type"], "source_id": row["source_id"], "messages": row["errors"]}
            for row in invalid_rows
        ] + [
            {"source_type": source_type, "source_id": source_id, "messages": ["来源记录不存在"]}
            for source_type, source_id in missing_keys
        ],
    }


@contextmanager
def cleanup_downloaded_dingtalk_files_on_error(downloaded_attachments: list[Dict[str, Any]]):
    """Keep staged hash objects on failure so concurrent syncs cannot lose a blob.

    The object is content-addressed and may already be shared by another request.
    Unreferenced staged objects are handled by the explicit storage cleanup command.
    """

    del downloaded_attachments
    yield


def upsert_dingtalk_attachment_link(
    conn,
    *,
    request_id: int,
    attachment: Dict[str, Any],
    file_object_id: int,
    user_id: int,
    timestamp: str,
) -> int:
    """Create one logical DingTalk attachment or upgrade a legacy identity."""

    process_instance_id = str(attachment["process_instance_id"])
    source_attachment_id = str(attachment["file_id"])
    legacy = conn.execute(
        """
        SELECT id
        FROM attachment_links
        WHERE request_id = ?
          AND source_system = ?
          AND file_object_id = ?
          AND TRIM(COALESCE(source_instance_id, '')) = ''
          AND COALESCE(original_filename, '') = COALESCE(?, '')
        ORDER BY id
        LIMIT 1
        """,
        (
            request_id,
            DINGTALK_ATTACHMENT_SOURCE,
            file_object_id,
            attachment.get("file_name"),
        ),
    ).fetchone()
    if legacy is not None:
        try:
            cursor = conn.execute(
                """
                UPDATE attachment_links
                SET source_instance_id = ?, source_attachment_id = ?,
                    file_path = ?, url_path = ?
                WHERE id = ?
                """,
                (
                    process_instance_id,
                    source_attachment_id,
                    attachment["relative_path"],
                    attachment["relative_path"],
                    legacy["id"],
                ),
            )
            return max(0, cursor.rowcount)
        except sqlite3.IntegrityError:
            return 0

    cursor = conn.execute(
        """
        INSERT OR IGNORE INTO attachment_links (
            request_id, label, url_path, attachment_type, file_path,
            original_filename, mime_type, file_size, file_object_id,
            source_system, source_instance_id, source_attachment_id,
            created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            request_id,
            attachment["file_name"],
            attachment["relative_path"],
            attachment["attachment_type"],
            attachment["relative_path"],
            attachment["file_name"],
            attachment["mime_type"],
            attachment["file_size"],
            file_object_id,
            DINGTALK_ATTACHMENT_SOURCE,
            process_instance_id,
            source_attachment_id,
            user_id,
            timestamp,
        ),
    )
    return max(0, cursor.rowcount)


def download_dingtalk_attachment_candidates(
    attachment_candidates: list[Dict[str, Any]],
    *,
    max_workers: int = 4,
    progress_callback=None,
) -> tuple[list[Dict[str, Any]], int, list[Dict[str, Any]]]:
    """Download DingTalk files with bounded parallelism and per-file progress."""

    downloaded_attachments: list[Dict[str, Any]] = []
    attachment_errors: list[Dict[str, Any]] = []
    total = len(attachment_candidates)
    if not total:
        return downloaded_attachments, 0, attachment_errors
    worker_count = max(1, min(5, int(max_workers or 1), total))
    completed = 0
    try:
        with DingtalkAttachmentClient() as downloader:
            def download_one(attachment: Dict[str, Any]) -> Dict[str, Any]:
                content, content_type = downloader.download(
                    str(attachment["process_instance_id"]),
                    str(attachment["file_id"]),
                )
                saved = save_dingtalk_attachment_file(attachment, content, content_type)
                return {**attachment, **saved}

            with ThreadPoolExecutor(max_workers=worker_count, thread_name_prefix="dingtalk-attachment") as executor:
                futures = {
                    executor.submit(download_one, attachment): attachment
                    for attachment in attachment_candidates
                }
                for future in as_completed(futures):
                    attachment = futures[future]
                    try:
                        downloaded_attachments.append(future.result())
                    except Exception as exc:
                        attachment_errors.append(
                            {
                                "approval_no": attachment.get("approval_no"),
                                "attachment_id": attachment.get("attachment_id"),
                                "file_name": attachment.get("file_name"),
                                "message": str(exc),
                            }
                        )
                    completed += 1
                    if progress_callback is not None:
                        progress_callback(completed, total)
    except Exception as exc:
        attachment_errors.extend(
            {
                "approval_no": attachment.get("approval_no"),
                "attachment_id": attachment.get("attachment_id"),
                "file_name": attachment.get("file_name"),
                "message": str(exc),
            }
            for attachment in attachment_candidates
        )
    return downloaded_attachments, len(attachment_errors), attachment_errors


def external_needed_payment_date(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def external_payment_account(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text if text in {"公户", "私户"} else None


def external_project(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    return text or None


def external_expected_payment_account_candidate(
    metadata: Dict[str, Any],
) -> ExpectedPaymentAccountCandidate:
    value = str(metadata.get("expected_payment_account") or "").strip()
    source = str(metadata.get("expected_payment_account_source") or "").strip()
    if not value or source not in AUTO_EXPECTED_PAYMENT_ACCOUNT_SOURCES:
        return ExpectedPaymentAccountCandidate(value=None, source=None)
    if (
        source == SOURCE_SERVICE_SUBJECT_DEFAULT
        and value not in SERVICE_SUBJECT_DEFAULT_ACCOUNTS
    ):
        return ExpectedPaymentAccountCandidate(value=None, source=None)
    return ExpectedPaymentAccountCandidate(value=value, source=source)


def legacy_dingtalk_account_is_automatic(conn, row, previous_source, metadata) -> bool:
    """Use original import or sync evidence, including for weekly copies."""
    account = str(row["payee_account"] or "").strip()
    identity = {
        "source_type": metadata.get("source_type"),
        "source_id": str(metadata.get("source_id") or ""),
        "approval_no": str(row["dingding_id"] or "").strip(),
    }
    if not account or not all(identity.values()):
        return False

    def source_is_same(candidate, source):
        return (
            str(candidate["dingding_id"] or "").strip() == identity["approval_no"]
            and source.get("system") == "dingtalk_expense_database"
            and str(source.get("record_id") or source.get("source_id") or "") == identity["source_id"]
            and all(not source.get(key) or not metadata.get(key) or source[key] == metadata[key]
                    for key in ("source_type", "table", "process_instance_id", "corp_id"))
        )

    seen = set()
    proven_sync = False
    while True:
        request_id = row["id"]
        if request_id in seen or not source_is_same(row, previous_source):
            return False
        seen.add(request_id)
        fallback_key = ("payee_account" if previous_source.get("payee_account_source") == "beneficiary_fallback"
                        else "beneficiary")
        matches_fallback = account == str(previous_source.get(fallback_key) or "").strip()
        repaired_fallback = False
        for audit in conn.execute(
            "SELECT action,old_value_json,new_value_json FROM audit_logs WHERE entity_type='payment_request' AND entity_id=?",
            (request_id,),
        ):
            try:
                old, new = (json.loads(audit[key] or "{}") for key in ("old_value_json", "new_value_json"))
                before = str(old.get("payee_account") or "").strip()
                after = str(new.get("payee_account") or "").strip()
            except (ValueError, TypeError, AttributeError):
                return False
            if before == after:
                continue
            if audit["action"] != "external_expenses.metadata_sync.request_fields":
                return False
            if not before and after == account:
                proven_sync = True
            elif before == account and after == str(row["payee_account"] or "").strip():
                repaired_fallback = True
            else:
                return False

        parent_id = row["copied_from_request_id"]
        if not parent_id:
            if not (matches_fallback or repaired_fallback or proven_sync):
                return False
            break

        # The rollover baseline proves which value came from the parent. The
        # latest DingTalk metadata can already contain the correct account.
        snapshot = latest_baseline_snapshot(conn, row["batch_id"])
        try:
            original = next((entry for entry in json.loads(snapshot["payload_json"]).get("requests", [])
                             if entry.get("id") == request_id), None) if snapshot else None
            if not original or original.get("copied_from_request_id") != parent_id:
                return False
            original_source = json.loads(original.get("raw_extra_json") or "{}").get("external_source") or {}
            if (str(original.get("payee_account") or "").strip() != account
                or not source_is_same(original, original_source)):
                return False
            parent = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (parent_id,)).fetchone()
            if parent is None or parent["logical_request_id"] != row["logical_request_id"]:
                return False
            previous_source = (row_to_dict(parent).get("raw_extra") or {}).get("external_source") or {}
        except (ValueError, TypeError, KeyError, AttributeError):
            return False
        row = parent

    if proven_sync:
        return True
    for job in conn.execute(
        "SELECT mapping_json FROM import_jobs WHERE batch_id=? AND kind='external-expenses' AND status='imported'",
        (row["batch_id"],),
    ):
        try:
            mapping = json.loads(job["mapping_json"] or "{}")
            request_ids, items = mapping["request_ids"], mapping["source_items"]
            if len(request_ids) == len(items) and any(
                request_id == row["id"] and item == identity for request_id, item in zip(request_ids, items)
            ):
                return True
        except (ValueError, TypeError, KeyError):
            return False
    return False


def store_workflow_event(conn, request_id, event, classification, classification_reason, linked_payment_id, timestamp):
    event_key = str(event.get("event_key") or "")
    conn.execute(
        """
        INSERT INTO dingtalk_workflow_events (
            request_id, event_key, process_instance_id, activity_id, event_type,
            stage_name, result, operator_id, operator_name, event_time, sequence_index, comment,
            images_json, attachments_json, trusted_finance, classification,
            classification_reason, payment_record_id, is_current, active, synced_at, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
        ON CONFLICT(request_id, event_key) DO UPDATE SET
            process_instance_id = excluded.process_instance_id,
            activity_id = excluded.activity_id,
            event_type = excluded.event_type,
            stage_name = excluded.stage_name,
            result = excluded.result,
            operator_id = excluded.operator_id,
            operator_name = excluded.operator_name,
            event_time = excluded.event_time,
            sequence_index = excluded.sequence_index,
            comment = excluded.comment,
            images_json = excluded.images_json,
            attachments_json = excluded.attachments_json,
            trusted_finance = excluded.trusted_finance,
            classification = excluded.classification,
            classification_reason = excluded.classification_reason,
            payment_record_id = COALESCE(excluded.payment_record_id, dingtalk_workflow_events.payment_record_id),
            is_current = excluded.is_current,
            active = 1,
            synced_at = excluded.synced_at,
            updated_at = excluded.updated_at
        """,
        (
            request_id,
            event_key,
            event.get("process_instance_id"),
            event.get("activity_id"),
            event.get("event_type"),
            event.get("stage_name"),
            event.get("result"),
            event.get("operator_id"),
            event.get("operator_name"),
            event.get("event_time"),
            int(event.get("sequence_index") or 0),
            event.get("comment"),
            json.dumps(event.get("images") or [], ensure_ascii=False, default=str),
            json.dumps(event.get("attachments") or [], ensure_ascii=False, default=str),
            1 if event.get("trusted_finance") else 0,
            classification,
            classification_reason,
            linked_payment_id,
            1 if event.get("current") else 0,
            timestamp,
            timestamp,
            timestamp,
        ),
    )


def reconcile_confirmed_workflow_payments(conn, batch_id, workflows, *, actor_id=None, touch=True, include_prior_imports=False):
    """Register actual payments reported in fresh approvals inside the caller's write transaction."""
    if dingtalk_auto_payment_mode() != "apply" or not workflows:
        return {}
    posted = {}
    candidates = confirmed_payment_candidates(conn, batch_id, workflows, include_prior_imports=include_prior_imports)
    for request_id, (row, confirmation) in candidates.items():
        event = confirmation.event
        approval = row["approval_no"]
        instance = workflows[approval][0]["process_instance_id"]
        key = event["event_key"]
        operator = str(event.get("operator_name") or "").strip()
        amount = row["amount"]
        payment_id = insert_payment_record_internal(
            conn, request_id, amount=amount, payment_date=confirmation.payment_date,
            payer=None, payment_account=None, bank_reference=f"dingtalk_workflow:{key}",
            remark=f"钉钉付款评论｜{operator}｜{event.get('comment') or ''}",
            source_type="dingtalk_workflow", user_id=None,
        )
        timestamp = now_iso()
        store_workflow_event(conn, request_id, {**event, "process_instance_id": instance},
                             "applied", "已按钉钉付款评论登记", payment_id, timestamp)
        conn.execute("""
            UPDATE dingtalk_import_reviews SET reviewed_at=?
            WHERE logical_request_id=? AND reviewed_at IS NULL
        """, (timestamp, row["root"]))
        write_audit(conn, actor_id, "payment.auto_create_from_dingtalk", "payment_record", payment_id,
                    batch_id=batch_id, new_value={"request_id": request_id, "approval_no": approval,
                        "process_instance_id": instance, "corp_id": workflows[approval][0].get("corp_id"),
                        "event_key": key, "payment_evidence_key": workflow_payment_evidence_key(event), "amount": amount,
                        "currency": row["currency"], "payment_date": confirmation.payment_date, "operator": operator})
        posted[request_id] = key
    if posted and touch:
        touch_batch(conn, batch_id)
    return posted


def dingtalk_sync_business_state(
    conn: sqlite3.Connection,
    request_id: int,
) -> Dict[str, Any]:
    """Return DingTalk-managed business state without synchronization timestamps."""

    request_row = conn.execute(
        "SELECT * FROM payment_requests WHERE id = ?",
        (request_id,),
    ).fetchone()
    if request_row is None:
        raise ValueError(f"payment request {request_id} does not exist")

    request_state = dict(request_row)
    raw_extra_value = request_state.pop("raw_extra_json", None)
    for field in (
        "id",
        "batch_id",
        "logical_request_id",
        "created_by",
        "updated_by",
        "created_at",
        "updated_at",
        "version",
    ):
        request_state.pop(field, None)
    try:
        raw_extra = json.loads(raw_extra_value or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        raw_extra = raw_extra_value
    if isinstance(raw_extra, dict):
        raw_extra = dict(raw_extra)
        external_source = raw_extra.get("external_source")
        if isinstance(external_source, dict):
            external_source = dict(external_source)
            external_source.pop("metadata_synced_at", None)
            raw_extra["external_source"] = external_source
    request_state["raw_extra"] = raw_extra

    workflow_states: list[Dict[str, Any]] = []
    for workflow_row in conn.execute(
        "SELECT * FROM dingtalk_workflow_events WHERE request_id = ? ORDER BY event_key, id",
        (request_id,),
    ).fetchall():
        workflow_state = dict(workflow_row)
        for field in ("id", "request_id", "synced_at", "created_at", "updated_at"):
            workflow_state.pop(field, None)
        workflow_states.append(workflow_state)
    return {"request": request_state, "workflow_events": workflow_states}


def _sync_external_expense_metadata_blocking(
    batch_id: int,
    only_if_stale_seconds: int,
    user: Dict[str, Any],
    *,
    operation_id: Optional[str] = None,
    include_attachments: bool = True,
) -> Dict[str, Any]:
    timings: Dict[str, float] = {}
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        initial_batch_version = int(batch["version"] or 1)
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能同步草稿批次的钉钉流程")
        if only_if_stale_seconds:
            latest_sync = conn.execute(
                """
                SELECT new_value_json, created_at
                FROM audit_logs
                WHERE batch_id = ?
                  AND action = 'external_expenses.metadata_sync'
                  AND new_value_json LIKE '%"workflow_events"%'
                ORDER BY id DESC
                LIMIT 1
                """,
                (batch_id,),
            ).fetchone()
            if latest_sync:
                try:
                    synced_at = datetime.fromisoformat(str(latest_sync["created_at"]))
                    if datetime.now() - synced_at < timedelta(seconds=only_if_stale_seconds):
                        previous_summary = json.loads(latest_sync["new_value_json"] or "{}")
                        return {
                            "status": "fresh",
                            "batch_id": batch_id,
                            **previous_summary,
                        }
                except (TypeError, ValueError, json.JSONDecodeError):
                    pass
        initial_rows = conn.execute(
            """
            SELECT id, dingding_id, version
            FROM payment_requests
            WHERE batch_id = ? AND TRIM(COALESCE(dingding_id, '')) <> ''
            ORDER BY id
            """,
            (batch_id,),
        ).fetchall()

    initial_approval_by_request = {
        int(row["id"]): str(row["dingding_id"] or "").strip()
        for row in initial_rows
        if str(row["dingding_id"] or "").strip()
    }
    initial_version_by_request = {
        int(row["id"]): int(row["version"] or 1)
        for row in initial_rows
        if str(row["dingding_id"] or "").strip()
    }
    approval_nos = sorted(set(initial_approval_by_request.values()))
    request_counts_by_approval = Counter(initial_approval_by_request.values())
    try:
        phase_started = perf_counter()
        if operation_id:
            update_batch_operation_progress(
                operation_id,
                stage="metadata",
                progress_message="正在查询审批元数据",
                timings=timings,
            )
        source_metadata = fetch_external_expense_metadata(approval_nos)
        timings["metadata_query_ms"] = round((perf_counter() - phase_started) * 1000, 1)

        phase_started = perf_counter()
        if operation_id:
            update_batch_operation_progress(
                operation_id,
                stage="workflow",
                progress_message="正在查询流程状态和评论",
                timings=timings,
            )
        source_workflows = fetch_dingtalk_workflows(approval_nos, include_deleted=True)
        timings["workflow_query_ms"] = round((perf_counter() - phase_started) * 1000, 1)

        source_attachments = []
        if include_attachments:
            phase_started = perf_counter()
            if operation_id:
                update_batch_operation_progress(
                    operation_id,
                    stage="attachment_inventory",
                    progress_message="正在查询附件清单",
                    timings=timings,
                )
            source_attachments = fetch_external_expense_attachments(approval_nos)
            timings["attachment_query_ms"] = round((perf_counter() - phase_started) * 1000, 1)
    except ExternalExpenseError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    metadata_by_approval: Dict[str, list[Dict[str, Any]]] = {}
    for metadata in source_metadata:
        approval_no = str(metadata.get("approval_no") or "").strip()
        if approval_no:
            metadata_by_approval.setdefault(approval_no, []).append(metadata)

    matched = {approval_no for approval_no, values in metadata_by_approval.items() if len(values) == 1}
    conflicts = {approval_no for approval_no, values in metadata_by_approval.items() if len(values) > 1}
    unmatched = set(approval_nos) - matched - conflicts
    workflows_by_approval: Dict[str, list[Dict[str, Any]]] = {}
    for workflow in source_workflows:
        approval_no = str(workflow.get("approval_no") or "").strip()
        if approval_no:
            workflows_by_approval.setdefault(approval_no, []).append(workflow)

    attachments_by_approval: Dict[str, list[Dict[str, Any]]] = {}
    for attachment in source_attachments:
        approval_no = str(attachment.get("approval_no") or "").strip()
        if approval_no:
            attachments_by_approval.setdefault(approval_no, []).append(attachment)

    with connect() as conn:
        existing_source_attachments = {
            (
                int(row["request_id"]),
                str(row["source_instance_id"] or ""),
                str(row["source_attachment_id"]),
            )
            for row in conn.execute(
                """
                SELECT attachment_links.request_id, attachment_links.source_instance_id,
                       attachment_links.source_attachment_id
                FROM attachment_links
                JOIN payment_requests ON payment_requests.id = attachment_links.request_id
                WHERE payment_requests.batch_id = ?
                  AND attachment_links.source_system = ?
                  AND attachment_links.source_attachment_id IS NOT NULL
                """,
                (batch_id, DINGTALK_ATTACHMENT_SOURCE),
            ).fetchall()
        }

    request_ids_by_approval: Dict[str, list[int]] = {}
    for request_id, approval_no in initial_approval_by_request.items():
        request_ids_by_approval.setdefault(approval_no, []).append(request_id)

    attachment_existing = 0
    attachment_failed = 0
    attachment_errors: list[Dict[str, Any]] = []
    attachment_candidates: list[Dict[str, Any]] = []
    for approval_no in sorted(matched):
        metadata = metadata_by_approval[approval_no][0]
        matching_attachments = [
            attachment
            for attachment in attachments_by_approval.get(approval_no, [])
            if str(attachment.get("source_type") or "") == str(metadata.get("source_type") or "")
            and str(attachment.get("source_id") or "") == str(metadata.get("source_id") or "")
        ]
        # The source table can contain multiple rows for the same DingTalk file.
        # fileId is the stable identity; the source row id is not.
        matching_attachments = list(
            {
                str(attachment.get("file_id") or "").strip(): attachment
                for attachment in matching_attachments
                if str(attachment.get("file_id") or "").strip()
            }.values()
        )
        if not matching_attachments:
            continue
        request_ids = request_ids_by_approval.get(approval_no, [])
        request_workflows = workflows_by_approval.get(approval_no, [])
        process_instance_id = (
            str(request_workflows[0].get("process_instance_id") or "").strip()
            if len(request_workflows) == 1
            else ""
        )
        for attachment in matching_attachments:
            source_attachment_id = str(attachment.get("file_id") or "").strip()
            pending_request_ids = [
                request_id
                for request_id in request_ids
                if (request_id, process_instance_id, source_attachment_id) not in existing_source_attachments
            ]
            attachment_existing += len(request_ids) - len(pending_request_ids)
            if not pending_request_ids:
                continue
            if not source_attachment_id or not attachment.get("file_id") or not process_instance_id:
                attachment_failed += 1
                attachment_errors.append(
                    {
                        "approval_no": approval_no,
                        "attachment_id": source_attachment_id or None,
                        "file_name": attachment.get("file_name"),
                        "message": "附件缺少流程实例或文件标识",
                    }
                )
                continue
            attachment_candidates.append(
                {
                    **attachment,
                    "approval_no": approval_no,
                    "process_instance_id": process_instance_id,
                    "request_ids": pending_request_ids,
                }
            )

    downloaded_attachments: list[Dict[str, Any]] = []
    if attachment_candidates:
        phase_started = perf_counter()
        concurrency = max(1, min(5, int(os.getenv("DINGTALK_ATTACHMENT_DOWNLOAD_CONCURRENCY", "4") or 4)))

        def report_attachment_progress(current: int, total: int) -> None:
            if operation_id:
                update_batch_operation_progress(
                    operation_id,
                    stage="attachment_download",
                    progress_current=current,
                    progress_total=total,
                    progress_message=f"正在同步 {current}/{total} 个附件",
                    timings=timings,
                )

        downloaded_attachments, download_failed, download_errors = download_dingtalk_attachment_candidates(
            attachment_candidates,
            max_workers=concurrency,
            progress_callback=report_attachment_progress,
        )
        attachment_failed += download_failed
        attachment_errors.extend(download_errors)
        timings["attachment_download_ms"] = round((perf_counter() - phase_started) * 1000, 1)

    auto_payment_mode = dingtalk_auto_payment_mode()
    timestamp = now_iso()
    updated_requests = 0
    workflow_events = 0
    payment_candidates = 0
    auto_payments = 0
    review_required = 0
    already_applied = 0
    skipped = 0
    attachment_synced = 0
    candidate_request_ids: set[int] = set()
    previously_counted_reviews: set[tuple[int, str]] = set()
    commit_started = perf_counter()
    if operation_id:
        update_batch_operation_progress(
            operation_id,
            stage="status_commit" if not include_attachments else "commit",
            progress_message="正在更新流程状态和评论" if not include_attachments else "正在保存同步结果",
            timings=timings,
        )
    with (
        cleanup_downloaded_dingtalk_files_on_error(downloaded_attachments),
        BatchOperationLease(
            batch_id,
            "dingtalk-workflow-sync",
            user.get("id"),
            operation_id=operation_id,
            manage_lifecycle=operation_id is None,
        ) as operation,
        connect() as conn,
    ):
        conn.execute("BEGIN IMMEDIATE")
        ensure_batch_operation_available(conn, batch_id)
        batch = require_batch(conn, batch_id)
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能同步草稿批次的钉钉状态")
        current_rows = conn.execute(
            """
            SELECT r.*, (EXISTS (
                SELECT 1 FROM dingtalk_import_reviews review
                WHERE review.logical_request_id = COALESCE(NULLIF(r.logical_request_id, 0), r.id)
            ) OR COALESCE(NULLIF(r.logical_request_id, 0),r.id) IN (
                SELECT a.entity_id FROM audit_logs a WHERE a.action=?
            )) AS requires_manual_payment
            FROM payment_requests r WHERE r.batch_id = ? ORDER BY r.id
            """,
            (REVIEW_ACTION, batch_id),
        ).fetchall()
        current_sync_rows = {
            int(row["id"]): row
            for row in current_rows
            if str(row["dingding_id"] or "").strip()
        }
        if set(current_sync_rows) != set(initial_version_by_request):
            raise_version_conflict("request_batch", batch_id, int(batch["version"] or 1))
        for request_id, row in current_sync_rows.items():
            current_version = int(row["version"] or 1)
            current_approval_no = str(row["dingding_id"] or "").strip()
            if (
                current_version != initial_version_by_request[request_id]
                or current_approval_no != initial_approval_by_request[request_id]
            ):
                raise_version_conflict("payment_request", request_id, current_version)
        if int(batch["version"] or 1) != initial_batch_version:
            raise_version_conflict("request_batch", batch_id, int(batch["version"] or 1))
        erp_owned_ids = erp_owned_request_ids(conn, batch_id)
        for row in current_rows:
            request_id = int(row["id"])
            approval_no = str(row["dingding_id"] or "").strip()
            if not approval_no or initial_approval_by_request.get(request_id) != approval_no:
                continue
            previous_business_state = dingtalk_sync_business_state(conn, request_id)
            request_data = row_to_dict(row)
            raw_extra = dict(request_data.get("raw_extra") or {})
            existing_source = dict(raw_extra.get("external_source") or {})
            metadata = metadata_by_approval.get(approval_no, [{}])[0]
            metadata_matches_existing_source = all(
                not old or not new or str(old) == str(new)
                for old, new in (
                    (existing_source.get("record_id") or existing_source.get("source_id"),
                     metadata.get("record_id") or metadata.get("source_id")),
                    (existing_source.get("source_type"), metadata.get("source_type")),
                    (existing_source.get("table"), metadata.get("table")),
                    (existing_source.get("process_instance_id"), metadata.get("process_instance_id")),
                    (existing_source.get("corp_id"), metadata.get("corp_id")),
                )
            )
            request_workflows = workflows_by_approval.get(approval_no, [])
            workflow_process_instance_id = (
                str(request_workflows[0].get("process_instance_id") or "").strip()
                if len(request_workflows) == 1
                else ""
            )
            previous_instance = linked_dingtalk_workflow_instance(existing_source)
            if previous_instance and workflow_process_instance_id and previous_instance != workflow_process_instance_id:
                metadata_matches_existing_source = False
            if approval_no in matched and metadata_matches_existing_source:
                external_source = {
                    **existing_source,
                    **metadata_by_approval[approval_no][0],
                    "system": "dingtalk_expense_database",
                    "lookup_status": "matched",
                    "metadata_synced_at": timestamp,
                    "workflow_process_instance_id": workflow_process_instance_id or None,
                }
            elif approval_no in conflicts or (approval_no in matched and not metadata_matches_existing_source):
                request_workflows = []
                external_source = {
                    **existing_source,
                    "system": "dingtalk_expense_database",
                    "approval_no": approval_no,
                    "approval_status": None,
                    "approval_result": None,
                    "lookup_status": "conflict",
                    "metadata_synced_at": timestamp,
                }
            else:
                external_source = {
                    **existing_source,
                    "system": "dingtalk_expense_database",
                    "approval_no": approval_no,
                    "approval_status": None,
                    "approval_result": None,
                    "lookup_status": "unmatched",
                    "metadata_synced_at": timestamp,
                }
            if request_id in erp_owned_ids:
                # Continue approval caching, while original money and identity
                # remain the exact facts frozen when ERP claimed ownership.
                identity = dingtalk_identity(dict(row), existing_source)
                metadata = metadata_by_approval.get(approval_no, [{}])[0]
                source_matches = (str(metadata.get("record_id") or metadata.get("source_id") or "")
                                  == str(existing_source.get("record_id") or existing_source.get("source_id") or "")
                                  and metadata.get("source_type") == existing_source.get("source_type"))
                workflow_matches = (not workflow_process_instance_id or not identity["process_instance_id"]
                                    or workflow_process_instance_id == identity["process_instance_id"])
                approval_fields = {field: external_source.get(field) for field in
                                   ("approval_status", "approval_result", "lookup_status", "metadata_synced_at")}
                if not source_matches or not workflow_matches:
                    approval_fields.update(approval_status=None, approval_result=None, lookup_status="conflict")
                    request_workflows = []
                external_source = {**existing_source, **approval_fields}
            else:
                confirmed_refusal = existing_source.get("workflow_payment_refused") is True
                if metadata_matches_existing_source and approval_no not in conflicts and len(request_workflows) == 1:
                    workflow_source = {**existing_source, **metadata, "approval_status": None, "approval_result": None}
                    effective = resolve_effective_dingtalk_approval(workflow_source, request_workflows[0])
                    confirmed_refusal = confirmed_refusal or effective["approval_result"] == "refuse"
                if confirmed_refusal:
                    # Delayed or conflicting metadata cannot reopen an
                    # instance whose final refusal was already verified.
                    external_source.update(approval_status="COMPLETED", approval_result="refuse", workflow_payment_refused=True)
            raw_extra["external_source"] = external_source
            beneficiary = (
                str(external_source.get("beneficiary") or "").strip()
                if approval_no in matched
                else ""
            )
            payment_details = {field: row[field] for field in (
                "payee_name", "payee_account", "bank_name", "invoice_status",
            )}
            if approval_no in matched and metadata_matches_existing_source and request_id not in erp_owned_ids:
                metadata = metadata_by_approval[approval_no][0]
                for field in payment_details:
                    candidate = str(metadata.get(field) or "").strip()
                    if field == "payee_name" and field not in metadata:
                        candidate = beneficiary
                    if field == "payee_account" and (
                        metadata.get("payee_account_source") != "form"
                        or not valid_dingtalk_payee_account(candidate, payee_names=(metadata.get("payee_name"), beneficiary))
                    ):
                        continue
                    replace_legacy = (
                        field == "payee_account" and candidate
                        and candidate != str(payment_details[field] or "").strip()
                        and legacy_dingtalk_account_is_automatic(conn, row, existing_source, metadata)
                    )
                    if candidate and (not str(payment_details[field] or "").strip() or replace_legacy):
                        payment_details[field] = candidate
            manager_approval = row["general_manager_approval"]
            manager_approval_date = row["general_manager_approval_date"]
            if not str(manager_approval or "").strip() and len(request_workflows) == 1:
                derived_manager = general_manager_approval_from_workflow_events(
                    request_workflows[0].get("events") or []
                )
                if derived_manager:
                    manager_approval = derived_manager[0]
                    manager_approval_date = manager_approval_date or derived_manager[1]
            needed_payment_date = row["needed_payment_date"]
            if not str(needed_payment_date or "").strip() and approval_no in matched and metadata_matches_existing_source:
                needed_payment_date = (
                    external_needed_payment_date(
                        metadata_by_approval[approval_no][0].get("needed_payment_date")
                    )
                    or needed_payment_date
                )
            payment_account = row["payment_account"]
            project = row["project"]
            expected_payment_account = row["expected_payment_account"]
            expected_payment_account_source = row["expected_payment_account_source"]
            if approval_no in matched and metadata_matches_existing_source:
                metadata = metadata_by_approval[approval_no][0]
                if not str(payment_account or "").strip():
                    payment_account = external_payment_account(metadata.get("payment_account")) or payment_account
                if not str(project or "").strip():
                    project = external_project(metadata.get("project")) or project
                (
                    expected_payment_account,
                    expected_payment_account_source,
                ) = transition_synced_expected_payment_account(
                    expected_payment_account,
                    expected_payment_account_source,
                    external_expected_payment_account_candidate(metadata),
                )
            if request_id in erp_owned_ids:
                needed_payment_date, payment_account = row["needed_payment_date"], row["payment_account"]
                expected_payment_account = row["expected_payment_account"]
                expected_payment_account_source = row["expected_payment_account_source"]
            field_old_values: Dict[str, Any] = {}
            field_new_values: Dict[str, Any] = {}
            for field, value in payment_details.items():
                if value != row[field]:
                    field_old_values[field] = row[field]
                    field_new_values[field] = value
            if payment_account != row["payment_account"] or project != row["project"]:
                field_old_values.update({
                    "payment_account": row["payment_account"],
                    "project": row["project"],
                })
                field_new_values.update({
                    "payment_account": payment_account,
                    "project": project,
                })
            if (
                expected_payment_account != row["expected_payment_account"]
                or expected_payment_account_source
                != row["expected_payment_account_source"]
            ):
                field_old_values.update({
                    "expected_payment_account": row["expected_payment_account"],
                    "expected_payment_account_source": row["expected_payment_account_source"],
                })
                field_new_values.update({
                    "expected_payment_account": expected_payment_account,
                    "expected_payment_account_source": expected_payment_account_source,
                })
            if field_old_values:
                write_audit(
                    conn,
                    user["id"],
                    "external_expenses.metadata_sync.request_fields",
                    "payment_request",
                    request_id,
                    batch_id,
                    old_value=field_old_values,
                    new_value=field_new_values,
                    operation_id=operation_id,
                )
            conn.execute(
                """
                UPDATE payment_requests
                SET raw_extra_json = ?, payee_name = ?, payee_account = ?,
                    bank_name = ?, invoice_status = ?,
                    needed_payment_date = ?, payment_account = ?, project = ?,
                    expected_payment_account = ?,
                    expected_payment_account_source = ?,
                    general_manager_approval = ?, general_manager_approval_date = ?
                WHERE id = ? AND batch_id = ?
                """,
                (
                    json.dumps(raw_extra, ensure_ascii=False, default=str),
                    payment_details["payee_name"],
                    payment_details["payee_account"],
                    payment_details["bank_name"],
                    payment_details["invoice_status"],
                    needed_payment_date,
                    payment_account,
                    project,
                    expected_payment_account,
                    expected_payment_account_source,
                    manager_approval,
                    manager_approval_date,
                    request_id,
                    batch_id,
                ),
            )
            persist_request_region(conn, request_id, actor_id=int(user["id"]))
            refresh_payment_summaries(conn, request_id, bump_version=False)

            conn.execute(
                "UPDATE dingtalk_workflow_events SET active = 0, synced_at = ?, updated_at = ? WHERE request_id = ?",
                (timestamp, timestamp, request_id),
            )
            if len(request_workflows) == 1:
                workflow = request_workflows[0]
                cashier_approved = cashier_approval_passed(workflow)
                request_amount = round(float(row["amount"] or 0), 2)
                paid_row = conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) AS total FROM payment_records WHERE request_id = ?",
                    (request_id,),
                ).fetchone()
                paid_amount = round(float(paid_row["total"] or 0), 2)
                pending_amount = max(0.0, round(request_amount - paid_amount, 2))
                manual_payment = bool(row["requires_manual_payment"])
                remaining_evidence = None
                if cashier_approved and paid_amount > 0 and pending_amount > 0 and not manual_payment and auto_payment_mode == "apply":
                    matched_events = matching_payment_events(external_source, approval_no, [], [workflow])
                    remaining_evidence = confirmed_remaining_payment(matched_events, approval_no=approval_no,
                        remaining=pending_amount, currency=row["currency"])
                for event in workflow.get("events") or []:
                    workflow_events += 1
                    event_key = str(event.get("event_key") or "")
                    evidence_reference = f"dingtalk_workflow:{event_key}"
                    existing_event = conn.execute(
                        """
                        SELECT payment_record_id, classification, classification_reason
                        FROM dingtalk_workflow_events
                        WHERE request_id = ? AND event_key = ?
                        """,
                        (request_id, event_key),
                    ).fetchone()
                    existing_payment = conn.execute(
                        """
                        SELECT id
                        FROM payment_records
                        WHERE request_id = ?
                          AND source_type = 'dingtalk_workflow'
                          AND bank_reference = ?
                        LIMIT 1
                        """,
                        (request_id, evidence_reference),
                    ).fetchone()
                    linked_payment_id = (
                        int(existing_payment["id"])
                        if existing_payment
                        else int(existing_event["payment_record_id"])
                        if existing_event and existing_event["payment_record_id"]
                        else None
                    )
                    classification, classification_reason = classify_dingtalk_payment_event(
                        event,
                        approval_no=approval_no,
                        pending_amount=pending_amount,
                        workflow_status=str(workflow.get("status") or ""),
                        workflow_result=str(workflow.get("result") or ""),
                        paid_amount=paid_amount,
                    )
                    source_inactive = (
                        str(external_source.get("approval_status") or "").strip().upper() == "TERMINATED"
                        or dingtalk_payment_refused(external_source)
                    )
                    if source_inactive and classification == "eligible":
                        classification = "ignored"
                        classification_reason = "钉钉流程已终止或已拒绝，不自动生成付款"
                    if classification == "eligible" and request_counts_by_approval[approval_no] > 1:
                        classification = "review_required"
                        classification_reason = "同一钉钉单号关联多条请款，无法自动分配付款"
                    if request_id in erp_owned_ids:
                        classification = "erp_owned"
                        classification_reason = "付款由ERP管理，出纳端仅保留审批历史"
                        skipped += 1
                    elif linked_payment_id:
                        if (
                            existing_event
                            and existing_event["payment_record_id"]
                            and int(existing_event["payment_record_id"]) == linked_payment_id
                            and existing_event["classification"] == "applied"
                        ):
                            classification = "applied"
                            classification_reason = existing_event["classification_reason"]
                        else:
                            classification = "already_applied"
                            classification_reason = "该流程证据已生成付款"
                        already_applied += 1
                    elif classification == "eligible":
                        if pending_amount <= 0 or request_amount <= 0:
                            classification = "already_applied"
                            classification_reason = "请款已无待付款金额"
                            already_applied += 1
                        elif request_id in candidate_request_ids:
                            classification = "ignored"
                            classification_reason = "同一请款已有更早的付款候选"
                            skipped += 1
                        elif auto_payment_mode == "apply" and not cashier_approved:
                            classification = "review_required"
                            classification_reason = "钉钉出纳节点尚未通过"
                            review_required += 1
                        elif paid_amount == 0 and auto_payment_mode == "apply":
                            # Full settlement is decided from the entire, identity-checked workflow below.
                            classification = "review_required"
                            classification_reason = "付款评论待核对"
                            review_required += 1
                        elif manual_payment or auto_payment_mode == "preview":
                            candidate_request_ids.add(request_id)
                            payment_candidates += 1
                            classification = "preview_candidate"
                            classification_reason = (
                                "请由财务核对后在付款记录中手动登记" if manual_payment
                                else "预览模式：核对后切换 apply 可自动生成付款"
                            )
                        elif auto_payment_mode == "apply" and not (
                            remaining_evidence and remaining_evidence.payment_date and event_key and
                            remaining_evidence.event.get("event_key") == event_key
                        ):
                            classification = "review_required"
                            classification_reason = "付款评论未能确认剩余金额"
                            review_required += 1
                        elif auto_payment_mode == "apply" and payment_event_recorded(
                            conn, approval_no, event_key, process_instance_id=workflow["process_instance_id"],
                            corp_id=workflow.get("corp_id"), evidence_key=workflow_payment_evidence_key(event), exact=True,
                        ):
                            classification = "already_applied"
                            classification_reason = "该流程证据已登记付款"
                            already_applied += 1
                        elif auto_payment_mode == "apply":
                            candidate_request_ids.add(request_id)
                            payment_candidates += 1
                            payment_date = remaining_evidence.payment_date
                            comment = str(event.get("comment") or "").strip()
                            linked_payment_id = insert_payment_record_internal(
                                conn,
                                request_id,
                                amount=pending_amount,
                                payment_date=payment_date,
                                payer=str(event.get("operator_name") or "").strip() or None,
                                payment_account=payment_account,
                                bank_reference=evidence_reference,
                                remark=(
                                    f"钉钉流程自动识别｜{event.get('stage_name') or '流程评论'}｜"
                                    f"{event.get('operator_name') or '未识别人员'}｜{comment[:160]}"
                                ),
                                source_type="dingtalk_workflow",
                                user_id=None,
                            )
                            classification = "applied"
                            classification_reason = "已按当前待付款金额自动生成付款"
                            auto_payments += 1
                            write_audit(
                                conn,
                                user["id"],
                                "payment.auto_create_from_dingtalk",
                                "payment_record",
                                linked_payment_id,
                                batch_id=batch_id,
                                new_value={
                                    "request_id": request_id,
                                    "approval_no": approval_no,
                                    "event_key": event_key,
                                    "process_instance_id": workflow["process_instance_id"],
                                    "corp_id": workflow.get("corp_id"),
                                    "payment_evidence_key": workflow_payment_evidence_key(event),
                                    "amount": pending_amount,
                                    "payment_date": payment_date,
                                    "operator": event.get("operator_name"),
                                },
                            )
                            pending_amount = 0
                        else:
                            classification = "ignored"
                            classification_reason = "自动付款功能已关闭"
                            skipped += 1
                    elif classification == "review_required":
                        review_required += 1
                    else:
                        skipped += 1

                    if classification == "review_required":
                        previously_counted_reviews.add((request_id, event_key))
                    store_workflow_event(conn, request_id, event, classification, classification_reason, linked_payment_id, timestamp)

            conn.execute(
                """
                UPDATE dingtalk_workflow_events
                SET classification = 'source_missing',
                    classification_reason = '本次同步未再找到原流程事件，请人工核对',
                    updated_at = ?
                WHERE request_id = ? AND active = 0 AND payment_record_id IS NOT NULL
                """,
                (timestamp, request_id),
            )
            refresh_payment_summaries(conn, request_id, bump_version=False)
            current_business_state = dingtalk_sync_business_state(conn, request_id)
            if current_business_state == previous_business_state:
                continue
            current_request_version = conn.execute(
                "SELECT version FROM payment_requests WHERE id = ?",
                (request_id,),
            ).fetchone()["version"]
            if int(current_request_version or 1) == int(row["version"] or 1):
                conn.execute(
                    """
                    UPDATE payment_requests
                    SET updated_by = ?, updated_at = ?, version = version + 1
                    WHERE id = ? AND batch_id = ?
                    """,
                    (user["id"], timestamp, request_id, batch_id),
                )
                current_request_version = int(current_request_version or 1) + 1
            record_request_state(
                conn,
                request_id,
                event_type="dingtalk.sync",
                event_key=f"dingtalk:sync:{operation_id}:{request_id}:{current_request_version}",
                actor_id=user["id"],
            )
            updated_requests += 1

        confirmed = reconcile_confirmed_workflow_payments(conn, batch_id, workflows_by_approval, actor_id=user["id"], touch=False)
        if confirmed:
            auto_payments += len(confirmed)
            payment_candidates += len(confirmed)
            review_required -= len(previously_counted_reviews & set(confirmed.items()))

        for attachment in downloaded_attachments:
            file_object = register_file_object(conn, attachment)
            for request_id in attachment["request_ids"]:
                if int(request_id) in erp_owned_ids:
                    continue
                attachment_synced += upsert_dingtalk_attachment_link(
                    conn,
                    request_id=int(request_id),
                    attachment=attachment,
                    file_object_id=int(file_object["id"]),
                    user_id=int(user["id"]),
                    timestamp=timestamp,
                )

        summary = {
            "unique_approval_nos": len(approval_nos),
            "matched": len(matched),
            "unmatched": len(unmatched),
            "conflicts": len(conflicts),
            "updated_requests": updated_requests,
            "workflow_events": workflow_events,
            "payment_candidates": payment_candidates,
            "auto_payments": auto_payments,
            "review_required": review_required,
            "already_applied": already_applied,
            "skipped": skipped,
            "auto_payment_mode": auto_payment_mode,
            "attachment_downloaded": len(downloaded_attachments),
            "attachment_synced": attachment_synced,
            "attachment_existing": attachment_existing,
            "attachment_failed": attachment_failed,
            "attachment_errors": attachment_errors[:50],
            "timings": timings,
        }
        if updated_requests or attachment_synced or auto_payments:
            touch_batch(conn, batch_id, expected_version=initial_batch_version)
        write_audit(
            conn,
            user["id"],
            "external_expenses.metadata_sync",
            "batch",
            batch_id,
            batch_id=batch_id,
            new_value=summary,
        )
        operation.set_result({"status": "synced", "batch_id": batch_id, **summary})
    timings["status_commit_ms" if not include_attachments else "commit_ms"] = round(
        (perf_counter() - commit_started) * 1000,
        1,
    )
    summary["timings"] = timings
    if operation_id and not include_attachments:
        update_batch_operation_progress(
            operation_id,
            stage="status_committed",
            progress_message="流程状态和评论已更新，正在继续补齐附件",
            timings=timings,
            partial_result={"status_committed": True, **summary},
        )
    return {"status": "synced", "batch_id": batch_id, **summary}


def _sync_dingtalk_attachments_phase(
    operation_id: str,
    batch_id: int,
    user: Dict[str, Any],
    timings: Dict[str, Any],
) -> Dict[str, Any]:
    phase_started = perf_counter()
    update_batch_operation_progress(
        operation_id,
        stage="attachment_inventory",
        progress_message="正在查询附件清单",
        timings=timings,
    )
    with connect() as conn:
        erp_owned_ids = erp_owned_request_ids(conn, batch_id)
        rows = conn.execute(
            """
            SELECT * FROM payment_requests
            WHERE batch_id = ? AND TRIM(COALESCE(dingding_id, '')) <> ''
            ORDER BY id
            """,
            (batch_id,),
        ).fetchall()
        existing_source_attachments = {
            (
                int(row["request_id"]),
                str(row["source_instance_id"] or ""),
                str(row["source_attachment_id"]),
            )
            for row in conn.execute(
                """
                SELECT attachment_links.request_id, attachment_links.source_instance_id,
                       attachment_links.source_attachment_id
                FROM attachment_links
                JOIN payment_requests ON payment_requests.id = attachment_links.request_id
                WHERE payment_requests.batch_id = ?
                  AND attachment_links.source_system = ?
                  AND attachment_links.source_attachment_id IS NOT NULL
                """,
                (batch_id, DINGTALK_ATTACHMENT_SOURCE),
            ).fetchall()
        }
    request_contexts: Dict[str, list[Dict[str, Any]]] = {}
    for row in rows:
        if int(row["id"]) in erp_owned_ids:
            continue
        request_data = row_to_dict(row)
        approval_no = str(row["dingding_id"] or "").strip()
        external_source = dict((request_data.get("raw_extra") or {}).get("external_source") or {})
        if external_source.get("lookup_status") != "matched":
            continue
        process_instance_id = str(external_source.get("workflow_process_instance_id") or "").strip()
        request_contexts.setdefault(approval_no, []).append(
            {
                "request_id": int(row["id"]),
                "source_type": str(external_source.get("source_type") or ""),
                "source_id": str(external_source.get("source_id") or ""),
                "process_instance_id": process_instance_id,
            }
        )
    approval_nos = sorted(request_contexts)
    source_attachments = fetch_external_expense_attachments(approval_nos)
    timings["attachment_query_ms"] = round((perf_counter() - phase_started) * 1000, 1)

    attachment_existing = 0
    attachment_failed = 0
    attachment_errors: list[Dict[str, Any]] = []
    candidates_by_key: Dict[tuple[str, str, str], Dict[str, Any]] = {}
    counted_existing: set[tuple[int, str, str]] = set()
    counted_invalid: set[tuple[str, str, str]] = set()
    for attachment in source_attachments:
        approval_no = str(attachment.get("approval_no") or "").strip()
        source_attachment_id = str(attachment.get("file_id") or "").strip()
        for context in request_contexts.get(approval_no, []):
            if (
                str(attachment.get("source_type") or "") != context["source_type"]
                or str(attachment.get("source_id") or "") != context["source_id"]
            ):
                continue
            request_id = int(context["request_id"])
            process_instance_id = str(context["process_instance_id"] or "")
            identity = (request_id, process_instance_id, source_attachment_id)
            if identity in existing_source_attachments:
                if identity not in counted_existing:
                    attachment_existing += 1
                    counted_existing.add(identity)
                continue
            if not source_attachment_id or not attachment.get("file_id") or not process_instance_id:
                invalid_identity = (approval_no, process_instance_id, source_attachment_id)
                if invalid_identity not in counted_invalid:
                    attachment_failed += 1
                    counted_invalid.add(invalid_identity)
                    attachment_errors.append(
                        {
                            "approval_no": approval_no,
                            "attachment_id": source_attachment_id or None,
                            "file_name": attachment.get("file_name"),
                            "message": "附件缺少流程实例或文件标识",
                        }
                    )
                continue
            key = (approval_no, process_instance_id, source_attachment_id)
            candidate = candidates_by_key.setdefault(
                key,
                {
                    **attachment,
                    "approval_no": approval_no,
                    "process_instance_id": process_instance_id,
                    "request_ids": [],
                },
            )
            if request_id not in candidate["request_ids"]:
                candidate["request_ids"].append(request_id)

    attachment_candidates = list(candidates_by_key.values())
    download_started = perf_counter()
    concurrency = max(1, min(5, int(os.getenv("DINGTALK_ATTACHMENT_DOWNLOAD_CONCURRENCY", "4") or 4)))

    def report_progress(current: int, total: int) -> None:
        update_batch_operation_progress(
            operation_id,
            stage="attachment_download",
            progress_current=current,
            progress_total=total,
            progress_message=f"正在同步 {current}/{total} 个附件",
            timings=timings,
        )

    downloaded_attachments, download_failed, download_errors = download_dingtalk_attachment_candidates(
        attachment_candidates,
        max_workers=concurrency,
        progress_callback=report_progress,
    )
    attachment_failed += download_failed
    attachment_errors.extend(download_errors)
    timings["attachment_download_ms"] = round((perf_counter() - download_started) * 1000, 1)

    commit_started = perf_counter()
    update_batch_operation_progress(
        operation_id,
        stage="attachment_commit",
        progress_current=len(downloaded_attachments),
        progress_total=len(attachment_candidates),
        progress_message="正在保存已下载附件",
        timings=timings,
    )
    attachment_synced = 0
    timestamp = now_iso()
    with cleanup_downloaded_dingtalk_files_on_error(downloaded_attachments), connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        erp_owned_ids = erp_owned_request_ids(conn, batch_id)
        batch = require_batch(conn, batch_id)
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能同步草稿批次的钉钉附件")
        current_request_ids = {
            int(row["id"])
            for row in conn.execute("SELECT id FROM payment_requests WHERE batch_id = ?", (batch_id,)).fetchall()
        }
        for attachment in downloaded_attachments:
            file_object = register_file_object(conn, attachment)
            for request_id in attachment["request_ids"]:
                if int(request_id) in erp_owned_ids:
                    continue
                if int(request_id) not in current_request_ids:
                    continue
                attachment_synced += upsert_dingtalk_attachment_link(
                    conn,
                    request_id=int(request_id),
                    attachment=attachment,
                    file_object_id=int(file_object["id"]),
                    user_id=int(user["id"]),
                    timestamp=timestamp,
                )
        attachment_summary = {
            "attachment_downloaded": len(downloaded_attachments),
            "attachment_synced": attachment_synced,
            "attachment_existing": attachment_existing,
            "attachment_failed": attachment_failed,
            "attachment_errors": attachment_errors[:50],
        }
        write_audit(
            conn,
            user["id"],
            "external_expenses.attachment_sync",
            "batch",
            batch_id,
            batch_id=batch_id,
            new_value=attachment_summary,
        )
    timings["attachment_commit_ms"] = round((perf_counter() - commit_started) * 1000, 1)
    return attachment_summary


def run_dingtalk_sync_task(operation_id: str, batch_id: int, user: Dict[str, Any]) -> None:
    started = perf_counter()
    try:
        update_batch_operation_progress(
            operation_id,
            stage="metadata",
            progress_message="正在查询审批元数据",
        )
        result = _sync_external_expense_metadata_blocking(
            batch_id,
            0,
            user,
            operation_id=operation_id,
            include_attachments=False,
        )
        timings = dict(result.get("timings") or {})
        try:
            attachment_result = _sync_dingtalk_attachments_phase(
                operation_id,
                batch_id,
                user,
                timings,
            )
        except BaseException as attachment_exc:
            attachment_result = {
                "attachment_downloaded": 0,
                "attachment_synced": 0,
                "attachment_existing": 0,
                "attachment_failed": 1,
                "attachment_errors": [{"message": str(attachment_exc)}],
            }
        result.update(attachment_result)
        timings["total_ms"] = round((perf_counter() - started) * 1000, 1)
        result["timings"] = timings
        with connect() as conn:
            write_audit(
                conn,
                user["id"],
                "external_expenses.sync_timing",
                "batch",
                batch_id,
                batch_id=batch_id,
                new_value={
                    "operation_id": operation_id,
                    "timings": timings,
                    "updated_requests": result.get("updated_requests", 0),
                    "workflow_events": result.get("workflow_events", 0),
                    "attachment_synced": result.get("attachment_synced", 0),
                    "attachment_failed": result.get("attachment_failed", 0),
                },
            )
        complete_batch_operation(operation_id, result)
    except BaseException as exc:
        fail_batch_operation(operation_id, exc)


def _discard_dingtalk_sync_future(operation_id: str) -> None:
    with _DINGTALK_SYNC_FUTURES_LOCK:
        _DINGTALK_SYNC_FUTURES.pop(operation_id, None)


def _submit_dingtalk_sync_task(operation_id: str, batch_id: int, user: Dict[str, Any]) -> None:
    with _DINGTALK_SYNC_FUTURES_LOCK:
        if operation_id in _DINGTALK_SYNC_FUTURES:
            return
        future = _DINGTALK_SYNC_EXECUTOR.submit(run_dingtalk_sync_task, operation_id, batch_id, dict(user))
        _DINGTALK_SYNC_FUTURES[operation_id] = future
        future.add_done_callback(lambda _: _discard_dingtalk_sync_future(operation_id))


def _latest_mexico_source_cursors() -> Dict[str, Any]:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT source_cursors_json
            FROM mexico_sync_runs
            WHERE kind = 'mexico-tracking' AND status = 'completed'
            ORDER BY completed_at DESC LIMIT 1
            """
        ).fetchone()
    if row is None or not row["source_cursors_json"]:
        return {}
    try:
        value = json.loads(row["source_cursors_json"])
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def _run_mexico_tracking_sync(run_id: str, user: Dict[str, Any]) -> None:
    """Refresh the global Mexico cache without holding a lock during I/O."""

    timings: Dict[str, Any] = {}
    started = perf_counter()
    try:
        source_cursors = _latest_mexico_source_cursors()
        with connect() as conn:
            running_approval_nos = [
                row["approval_no"]
                for row in conn.execute(
                    """
                    SELECT approval_no FROM mexico_approval_tracking
                    WHERE workflow_status = 'RUNNING'
                    ORDER BY approval_no
                    """
                ).fetchall()
            ]
            existing_mexico_nos = {
                row["approval_no"]
                for row in conn.execute(
                    """
                    SELECT approval_no FROM mexico_approval_tracking
                    WHERE resolved_region IN ('mexico', 'review')
                    ORDER BY approval_no
                    """
                ).fetchall()
            }
            update_mexico_sync_run(conn, run_id, phase="querying_sources")

        source_started = perf_counter()
        discovery = discover_expense_workflows(
            source_cursors,
            running_approval_nos,
            gateway=PostgresDiscoveryGateway(),
        )
        timings["source_seconds"] = round(perf_counter() - source_started, 3)
        timings["source_queries"] = discovery.query_timings

        with connect() as conn:
            update_mexico_sync_run(
                conn,
                run_id,
                phase="resolving_regions",
                processed_count=len(discovery.candidates),
                total_count=len(discovery.candidates),
                stage_timings=timings,
            )

        workflow_approval_nos = set(existing_mexico_nos)
        workflow_approval_nos.update(
            str(candidate.get("approval_no") or "").strip()
            for candidate in discovery.candidates
            if str(candidate.get("resolved_region") or "") in {"mexico", "review"}
        )
        workflow_approval_nos.discard("")
        with connect() as conn:
            update_mexico_sync_run(
                conn,
                run_id,
                phase="querying_workflows",
                total_count=len(workflow_approval_nos),
                stage_timings=timings,
            )

        workflow_started = perf_counter()
        workflows = fetch_dingtalk_workflows(workflow_approval_nos, include_deleted=True)
        timings["workflow_seconds"] = round(perf_counter() - workflow_started, 3)

        with connect() as conn:
            update_mexico_sync_run(
                conn,
                run_id,
                phase="committing_state",
                processed_count=len(workflows),
                total_count=len(workflow_approval_nos),
                stage_timings=timings,
            )

        commit_started = perf_counter()
        with connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                discovery_summary = cache_mexico_discovery_candidates(
                    conn,
                    discovery.candidates,
                    manage_transaction=False,
                )
                workflow_summary = cache_mexico_workflow_snapshots(
                    conn,
                    workflows,
                    requested_approval_nos=workflow_approval_nos,
                    manage_transaction=False,
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        timings["commit_seconds"] = round(perf_counter() - commit_started, 3)

        # Attachment discovery/download is deliberately separated from the
        # state transaction. Workflow status is already committed at this
        # point, so a slow or broken attachment cannot hold it back.
        with connect() as conn:
            update_mexico_sync_run(
                conn,
                run_id,
                phase="querying_attachments",
                processed_count=len(workflows),
                total_count=len(workflow_approval_nos),
                stage_timings=timings,
                state_committed=True,
            )

        attachment_query_started = perf_counter()
        attachment_query_error: Optional[str] = None
        try:
            source_attachments = fetch_external_expense_attachments(
                workflow_approval_nos
            )
        except Exception as exc:
            # Workflow comments can also contain attachment descriptors. Keep
            # those candidates usable even when the source inventory query is
            # temporarily unavailable.
            source_attachments = []
            attachment_query_error = str(exc)
        attachment_candidates = collect_mexico_attachment_candidates(
            workflows,
            source_attachments,
        )
        timings["attachment_query_seconds"] = round(
            perf_counter() - attachment_query_started, 3
        )

        attachment_inventory_started = perf_counter()
        with connect() as conn:
            inventory_summary = upsert_mexico_attachment_candidates(
                conn,
                attachment_candidates,
            )
            attachment_queue = summarize_mexico_attachment_queue(conn)
            attachment_run, attachment_run_reused = acquire_or_reuse_mexico_sync_run(
                conn,
                actor_id=user.get("id"),
                trigger_type="automatic",
                kind="mexico-attachments",
            )
        timings["attachment_inventory_seconds"] = round(
            perf_counter() - attachment_inventory_started, 3
        )
        _submit_mexico_attachment_task(str(attachment_run["id"]))
        timings["total_seconds"] = round(perf_counter() - started, 3)
        result = {
            "discovered": len(discovery.candidates),
            "source_conflicts": len(discovery.source_conflicts),
            "workflows_queried": len(workflows),
            "discovery": discovery_summary,
            "workflow": workflow_summary,
            "attachments": {
                **inventory_summary,
                **attachment_queue,
                "run_id": attachment_run["id"],
                "run_reused": attachment_run_reused,
                "query_error": attachment_query_error,
            },
        }
        with connect() as conn:
            complete_mexico_sync_run(
                conn,
                run_id,
                source_cursors=discovery.next_cursors,
                result=result,
                stage_timings=timings,
            )
    except BaseException as exc:
        try:
            with connect() as conn:
                fail_mexico_sync_run(conn, run_id, str(exc))
        except Exception:
            pass


def _discard_mexico_sync_future(run_id: str) -> None:
    with _MEXICO_SYNC_FUTURES_LOCK:
        _MEXICO_SYNC_FUTURES.pop(run_id, None)


def _submit_mexico_sync_task(run_id: str, user: Dict[str, Any]) -> None:
    with _MEXICO_SYNC_FUTURES_LOCK:
        if run_id in _MEXICO_SYNC_FUTURES:
            return
        future = _MEXICO_SYNC_EXECUTOR.submit(
            _run_mexico_tracking_sync, run_id, dict(user)
        )
        _MEXICO_SYNC_FUTURES[run_id] = future
        future.add_done_callback(lambda _: _discard_mexico_sync_future(run_id))


def _run_mexico_attachment_queue(run_id: str) -> None:
    processed = 0
    total = 0
    try:
        with connect() as conn:
            initial = summarize_mexico_attachment_queue(conn)
            total = int(initial["queued"] + initial["downloading"])
            update_mexico_sync_run(
                conn,
                run_id,
                phase="syncing_attachments",
                attachment_processed_count=processed,
                attachment_total_count=total,
            )

        while True:
            claim_token = uuid.uuid4().hex
            with connect() as conn:
                candidate = claim_next_mexico_attachment(
                    conn,
                    claim_token=claim_token,
                )
            if candidate is None:
                with connect() as conn:
                    if complete_mexico_attachment_run_if_empty(conn, run_id):
                        break
                sleep(0.1)
                continue

            try:
                downloaded, failed, errors = download_dingtalk_attachment_candidates(
                    [candidate],
                    max_workers=1,
                )
                if failed or not downloaded:
                    raise RuntimeError(
                        str(errors[0].get("message"))
                        if errors
                        else "附件下载失败"
                    )
                with connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        file_object = register_file_object(conn, downloaded[0])
                        mark_mexico_attachment_ready(
                            conn,
                            int(candidate["attachment_id"]),
                            file_object_id=int(file_object["id"]),
                            claim_token=claim_token,
                            manage_transaction=False,
                        )
                        synced_at = now_iso()
                        conn.execute(
                            """
                            UPDATE mexico_approval_tracking
                            SET last_attachment_synced_at = ?, updated_at = ?
                            WHERE approval_no = ?
                            """,
                            (synced_at, synced_at, candidate["approval_no"]),
                        )
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise
            except Exception as exc:
                with connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        mark_mexico_attachment_failed(
                            conn,
                            int(candidate["attachment_id"]),
                            str(exc),
                            claim_token=claim_token,
                            manage_transaction=False,
                        )
                        synced_at = now_iso()
                        conn.execute(
                            """
                            UPDATE mexico_approval_tracking
                            SET last_attachment_synced_at = ?, updated_at = ?
                            WHERE approval_no = ?
                            """,
                            (synced_at, synced_at, candidate["approval_no"]),
                        )
                        conn.commit()
                    except Exception:
                        conn.rollback()
                        raise

            processed += 1
            with connect() as conn:
                queue = summarize_mexico_attachment_queue(conn)
                total = max(
                    total,
                    processed + int(queue["queued"] + queue["downloading"]),
                )
                update_mexico_sync_run(
                    conn,
                    run_id,
                    phase="syncing_attachments",
                    attachment_processed_count=processed,
                    attachment_total_count=total,
                )
    except BaseException as exc:
        try:
            with connect() as conn:
                fail_mexico_sync_run(conn, run_id, str(exc))
        except Exception:
            pass


def _discard_mexico_attachment_future(run_id: str) -> None:
    with _MEXICO_ATTACHMENT_FUTURES_LOCK:
        _MEXICO_ATTACHMENT_FUTURES.pop(run_id, None)


def _submit_mexico_attachment_task(run_id: str) -> None:
    with _MEXICO_ATTACHMENT_FUTURES_LOCK:
        if run_id in _MEXICO_ATTACHMENT_FUTURES:
            return
        future = _MEXICO_ATTACHMENT_EXECUTOR.submit(
            _run_mexico_attachment_queue,
            run_id,
        )
        _MEXICO_ATTACHMENT_FUTURES[run_id] = future
        future.add_done_callback(
            lambda _: _discard_mexico_attachment_future(run_id)
        )


def _fresh_dingtalk_sync_result(batch_id: int, stale_seconds: int) -> Optional[Dict[str, Any]]:
    if stale_seconds <= 0:
        return None
    with connect() as conn:
        latest_sync = conn.execute(
            """
            SELECT new_value_json, created_at
            FROM audit_logs
            WHERE batch_id = ?
              AND action = 'external_expenses.metadata_sync'
              AND new_value_json LIKE '%"workflow_events"%'
            ORDER BY id DESC
            LIMIT 1
            """,
            (batch_id,),
        ).fetchone()
    if not latest_sync:
        return None
    try:
        synced_at = datetime.fromisoformat(str(latest_sync["created_at"]))
        if datetime.now() - synced_at >= timedelta(seconds=stale_seconds):
            return None
        return {
            "status": "fresh",
            "batch_id": batch_id,
            **json.loads(latest_sync["new_value_json"] or "{}"),
        }
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


@app.post("/api/batches/{batch_id}/external-expenses/sync-metadata")
def sync_external_expense_metadata(
    batch_id: int,
    only_if_stale_seconds: int = Query(default=0, ge=0, le=86400),
    task_mode: bool = Query(default=False),
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Any:
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        if batch["status"] != "draft":
            raise HTTPException(status_code=400, detail="只能同步草稿批次的钉钉流程")
    if not task_mode:
        return _sync_external_expense_metadata_blocking(batch_id, only_if_stale_seconds, user)
    fresh = _fresh_dingtalk_sync_result(batch_id, only_if_stale_seconds)
    if fresh is not None:
        return fresh
    operation, reused = acquire_or_reuse_batch_operation(
        batch_id,
        "dingtalk-workflow-sync",
        user.get("id"),
        blocks_writes=False,
    )
    if not reused:
        _submit_dingtalk_sync_task(str(operation["id"]), batch_id, user)
    return JSONResponse(
        status_code=202,
        content={"status": "running", "reused": reused, "operation": operation},
    )


@app.get("/api/batch-operations/{operation_id}")
def get_batch_operation_status(
    operation_id: str,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    operation = get_batch_operation(operation_id)
    with connect() as conn:
        require_batch(conn, int(operation["batch_id"]))
    return {"operation": operation}


@app.post("/api/mexico-tracking/sync")
def start_mexico_tracking_sync(
    only_if_stale_seconds: int = Query(default=300, ge=0, le=86400),
    trigger_type: str = Query(default="manual", pattern="^(manual|automatic)$"),
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Any:
    with connect() as conn:
        run, reused = acquire_or_reuse_mexico_sync_run(
            conn,
            actor_id=user.get("id"),
            trigger_type=trigger_type,
            only_if_stale_seconds=only_if_stale_seconds,
        )
    if run["status"] in {"queued", "running"}:
        # Reusing the same id is intentional: a manual click observes the
        # already-running automatic refresh instead of starting duplicate work.
        _submit_mexico_sync_task(str(run["id"]), user)
    return JSONResponse(
        status_code=202,
        content={"status": run["status"], "reused": reused, "run": mexico_sync_run_for_user(run, user)},
    )


@app.get("/api/mexico-tracking/sync-runs/{run_id}")
def get_mexico_tracking_sync_status(
    run_id: str,
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with connect() as conn:
        try:
            run = get_mexico_sync_run(conn, run_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="墨西哥同步任务不存在")
    return {"run": mexico_sync_run_for_user(run, user)}


@app.get("/api/mexico-tracking/summary")
def get_mexico_tracking_summary(
    company_sheet_id: Optional[int] = Query(default=None, ge=0),
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with connect() as conn:
        return {
            "summary": summarize_mexico_tracking(
                conn,
                **mexico_tracking_access(conn, user),
                company_sheet_id=company_sheet_id,
                include_review=user["role"] == ROLE_ADMIN,
            )
        }


@app.get("/api/mexico-tracking/filter-options")
def get_mexico_tracking_filter_options(
    company_sheet_id: Optional[int] = Query(default=None, ge=0),
    view: str = Query(default="pending", pattern="^(pending|history)$"),
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with connect() as conn:
        return {
            "options": mexico_tracking_filter_options(
                conn,
                **mexico_tracking_access(conn, user),
                company_sheet_id=company_sheet_id,
                view=view,
            )
        }


@app.get("/api/mexico-tracking/approver-stats")
def get_mexico_approver_stats(
    company_sheet_id: Optional[int] = Query(default=None, ge=0),
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with connect() as conn:
        return {
            "items": summarize_mexico_approvers(
                conn,
                **mexico_tracking_access(conn, user),
                company_sheet_id=company_sheet_id,
            )
        }


@app.get("/api/mexico-tracking/settings")
def get_mexico_settings(
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with connect() as conn:
        return {"settings": get_mexico_tracking_settings(conn)}


@app.put("/api/mexico-tracking/settings")
def save_mexico_settings(
    payload: MexicoTrackingSettingsIn,
    user: Dict[str, Any] = Depends(require_roles(ROLE_ADMIN, china=False)),
) -> Dict[str, Any]:
    with connect() as conn:
        old_settings = get_mexico_tracking_settings(conn)
        try:
            settings = update_mexico_tracking_settings(
                conn,
                yellow_days=payload.yellow_days,
                red_days=payload.red_days,
                cache_stale_seconds=payload.cache_stale_seconds,
                china_region_isolation_enabled=payload.china_region_isolation_enabled,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        write_audit(
            conn,
            user.get("id"),
            "mexico.settings_update",
            "app_settings",
            old_value=old_settings,
            new_value=settings,
        )
    return {"settings": settings}


@contextmanager
def mexico_sheet_write(user: Dict[str, Any]):
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        actor = conn.execute(
            "SELECT * FROM users WHERE id = ? AND active = 1 AND deleted_at IS NULL", (user["id"],),
        ).fetchone()
        if not actor or not can_manage_mexico_sheets(actor):
            raise HTTPException(status_code=403, detail="无权维护墨西哥分公司 Sheet")
        try:
            yield conn
        except MexicoSheetConflict as exc:
            raise HTTPException(status_code=409, detail={"code": "VERSION_CONFLICT", "message": str(exc)}) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="分公司 Sheet 或审批记录不存在") from exc


@app.get("/api/mexico-tracking/sheets")
def get_mexico_company_sheets(user: Dict[str, Any] = Depends(current_mexico_user)) -> Dict[str, Any]:
    with connect() as conn:
        return {"sheets": list_mexico_company_sheets(
            conn, **mexico_tracking_access(conn, user), can_manage=can_manage_mexico_sheets(user),
        )}


@app.post("/api/mexico-tracking/sheets")
def add_mexico_company_sheet(
    payload: MexicoSheetIn, user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with mexico_sheet_write(user) as conn:
        return {"sheet": create_mexico_company_sheet(conn, name=payload.name, actor_id=user["id"])}


@app.post("/api/mexico-tracking/sheets/move")
def move_mexico_approvals_to_sheet(
    payload: MexicoSheetMoveIn, user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    rows = {row.id: row.version for row in payload.rows}
    if len(rows) != len(payload.rows):
        raise HTTPException(status_code=400, detail="不能重复选择同一笔审批")
    with mexico_sheet_write(user) as conn:
        moved = move_mexico_company_approvals(
            conn, rows=rows, target_sheet_id=payload.target_sheet_id, actor_id=user["id"],
        )
    return {"moved": moved}


@app.patch("/api/mexico-tracking/sheets/{sheet_id}")
def update_mexico_company_sheet(
    sheet_id: int, payload: MexicoSheetRenameIn, user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with mexico_sheet_write(user) as conn:
        sheet = rename_mexico_company_sheet(
            conn, sheet_id, name=payload.name, expected_version=payload.expected_version, actor_id=user["id"],
        )
    return {"sheet": sheet}


@app.delete("/api/mexico-tracking/sheets/{sheet_id}")
def remove_mexico_company_sheet(
    sheet_id: int, payload: MexicoSheetDeleteIn, user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with mexico_sheet_write(user) as conn:
        moved = delete_mexico_company_sheet(
            conn, sheet_id, target_sheet_id=payload.target_sheet_id,
            expected_version=payload.expected_version, actor_id=user["id"],
        )
    return {"moved": moved}


@app.get("/api/mexico-tracking")
def get_mexico_tracking_list(
    view: str = Query(default="pending", pattern="^(pending|history|review)$"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=100),
    keyword: Optional[str] = Query(default=None),
    company: Optional[str] = Query(default=None),
    company_sheet_id: Optional[int] = Query(default=None, ge=0),
    source_type: Optional[str] = Query(default=None),
    applicant: Optional[str] = Query(default=None),
    approver: Optional[str] = Query(default=None),
    node: Optional[str] = Query(default=None),
    warning: Optional[str] = Query(default=None),
    request_date_from: Optional[str] = Query(default=None),
    request_date_to: Optional[str] = Query(default=None),
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    if view == "review" and user["role"] != ROLE_ADMIN:
        raise HTTPException(status_code=403, detail="仅管理员可查看地区待核对记录")
    with connect() as conn:
        try:
            return list_mexico_tracking(
                conn,
                view=view,
                page=page,
                page_size=page_size,
                **mexico_tracking_access(conn, user),
                company_sheet_id=company_sheet_id,
                keyword=keyword,
                company=company,
                source_type=source_type,
                applicant=applicant,
                approver=approver,
                node=node,
                warning=warning,
                request_date_from=request_date_from,
                request_date_to=request_date_to,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/mexico-tracking/{tracking_id}/resolve-region")
def resolve_mexico_region(
    tracking_id: int,
    payload: MexicoRegionResolutionIn,
    user: Dict[str, Any] = Depends(require_roles(ROLE_ADMIN, china=False)),
) -> Dict[str, Any]:
    with connect() as conn:
        try:
            item = resolve_mexico_tracking_region(
                conn,
                tracking_id,
                region=payload.region,
                expected_version=payload.expected_version,
                actor_id=user.get("id"),
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="墨西哥审批记录不存在")
        except ValueError as exc:
            message = str(exc)
            if "VERSION_CONFLICT" in message:
                current = conn.execute(
                    "SELECT version FROM mexico_approval_tracking WHERE id = ?",
                    (tracking_id,),
                ).fetchone()
                raise HTTPException(
                    status_code=409,
                    detail={
                        "code": "VERSION_CONFLICT",
                        "entity_type": "mexico_approval_tracking",
                        "entity_id": tracking_id,
                        "current_version": int(current["version"]) if current else None,
                        "message": "记录已被其他操作更新，请刷新后重试",
                    },
                )
            raise HTTPException(status_code=400, detail=message)
    return {"item": item}


@app.get("/api/mexico-tracking/{tracking_id}")
def get_mexico_tracking_item(
    tracking_id: int,
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> Dict[str, Any]:
    with connect() as conn:
        try:
            item = get_mexico_tracking_detail(
                conn,
                tracking_id,
                **mexico_tracking_access(conn, user),
                allow_review=user["role"] == ROLE_ADMIN,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="墨西哥审批记录不存在")
        except PermissionError:
            raise HTTPException(status_code=404, detail="墨西哥审批记录不存在")
    if user["role"] != ROLE_ADMIN:
        item["linked_requests"] = []
        item.pop("linked_request_id", None)
    return {"item": item}


@app.post("/api/mexico-tracking/{tracking_id}/attachments/sync")
def sync_mexico_tracking_row_attachments(
    tracking_id: int,
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> JSONResponse:
    with connect() as conn:
        try:
            detail = get_mexico_tracking_detail(
                conn,
                tracking_id,
                **mexico_tracking_access(conn, user),
                allow_review=user["role"] == ROLE_ADMIN,
            )
        except KeyError:
            raise HTTPException(status_code=404, detail="墨西哥审批记录不存在")
        except PermissionError:
            raise HTTPException(status_code=404, detail="墨西哥审批记录不存在")

    approval_no = str(detail["approval_no"])
    workflows = fetch_dingtalk_workflows([approval_no])
    source_rows = fetch_external_expense_attachments([approval_no])
    candidates = collect_mexico_attachment_candidates(workflows, source_rows)
    with connect() as conn:
        upsert_mexico_attachment_candidates(conn, candidates)
        attachment_status = prioritize_mexico_attachments(conn, approval_no)
        run, reused = acquire_or_reuse_mexico_sync_run(
            conn,
            actor_id=user.get("id"),
            trigger_type="manual",
            kind="mexico-attachments",
        )
    _submit_mexico_attachment_task(str(run["id"]))
    return JSONResponse(
        status_code=202,
        content={
            "run": mexico_sync_run_for_user(run, user),
            "reused": reused,
            "attachment_status": attachment_status,
        },
    )


@app.get("/api/mexico-tracking/{tracking_id}/attachments/{attachment_id}/content")
def get_mexico_tracking_attachment(
    tracking_id: int,
    attachment_id: int,
    user: Dict[str, Any] = Depends(current_mexico_user),
) -> FileResponse:
    with connect() as conn:
        try:
            get_mexico_tracking_detail(
                conn,
                tracking_id,
                **mexico_tracking_access(conn, user),
                allow_review=user["role"] == ROLE_ADMIN,
            )
        except (KeyError, PermissionError):
            raise HTTPException(status_code=404, detail="附件不存在")
        row = conn.execute(
            """
            SELECT a.*, t.source_sheet, t.resolved_region, t.region_review_status
            FROM mexico_approval_attachments AS a
            JOIN mexico_approval_tracking AS t ON t.approval_no = a.approval_no
            WHERE a.id = ? AND t.id = ?
            """,
            (attachment_id, tracking_id),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="附件不存在")
        if row["status"] != "ready" or not row["file_object_id"]:
            raise HTTPException(status_code=404, detail="附件尚未同步完成")
        path, _ = resolve_attachment_path(row, conn)
        file_name = str(row["file_name"] or path.name)
        mime_type = str(row["mime_type"] or "application/octet-stream")
    return FileResponse(
        path,
        media_type=mime_type,
        filename=file_name,
        headers={"Cache-Control": "private, no-store"},
        content_disposition_type=(
            "inline" if mime_type.startswith("image/") or mime_type == "application/pdf" else "attachment"
        ),
    )


@app.get("/api/import-jobs/{job_id}")
def get_import_job(
    job_id: int,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        row = conn.execute("SELECT * FROM import_jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="导入任务不存在")
    return {"job": row_to_dict(row)}


def restore_table_snapshot(conn, table: str, snapshot: Dict[str, Any]) -> None:
    current = conn.execute(f"SELECT version FROM {table} WHERE id = ?", (snapshot["id"],)).fetchone()
    columns = [
        row["name"]
        for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        if row["name"] != "id"
    ]
    payload = {column: snapshot.get(column) for column in columns}
    if table == "payment_requests" and "source_sheet" in payload:
        payload["source_sheet"] = canonical_sheet_name(payload["source_sheet"])
    if "version" in payload:
        payload["version"] = max(int(payload.get("version") or 1), int(current["version"] or 1)) + 1
    if "updated_at" in payload:
        payload["updated_at"] = now_iso()
    conn.execute(
        f"UPDATE {table} SET {', '.join(f'{column} = ?' for column in columns)} WHERE id = ?",
        [payload[column] for column in columns] + [snapshot["id"]],
    )
    if table == "payment_requests":
        persist_request_region(conn, int(snapshot["id"]), actor_id=None)


def rollback_weekly_merge_job(
    conn,
    batch,
    job,
    meta: Dict[str, Any],
    user: Dict[str, Any],
) -> Dict[str, Any]:
    manifest = meta.get("rollback_manifest") or {}
    if not manifest:
        raise HTTPException(status_code=409, detail="该合并任务缺少撤回信息")
    batch_id = int(job["batch_id"])
    if batch["updated_at"] != manifest.get("batch_post_updated_at"):
        raise HTTPException(status_code=409, detail="合并后批次又发生了修改，不能整次撤回")
    if batch_sheet_order(row_to_dict(batch)) != canonical_sheet_order(manifest.get("new_sheet_order") or []):
        raise HTTPException(status_code=409, detail="合并后 Sheet 顺序又发生了修改，不能整次撤回")
    for request_id, expected in (manifest.get("request_post_versions") or {}).items():
        row = conn.execute(
            "SELECT * FROM payment_requests WHERE id = ? AND batch_id = ?",
            (int(request_id), batch_id),
        ).fetchone()
        if not row or row["updated_at"] != expected:
            raise HTTPException(status_code=409, detail=f"请款 {request_id} 在合并后又被修改，不能撤回")
        expected_signature = (manifest.get("request_post_signatures") or {}).get(request_id)
        if expected_signature and merge_database_row_signature(row_to_dict(row)) != expected_signature:
            raise HTTPException(status_code=409, detail=f"请款 {request_id} 在合并后又被修改，不能撤回")
    for payment_id, expected in (manifest.get("payment_post_versions") or {}).items():
        row = conn.execute("SELECT * FROM payment_records WHERE id = ?", (int(payment_id),)).fetchone()
        if not row or row["updated_at"] != expected:
            raise HTTPException(status_code=409, detail=f"付款 {payment_id} 在合并后又被修改，不能撤回")
        expected_signature = (manifest.get("payment_post_signatures") or {}).get(payment_id)
        if expected_signature and merge_database_row_signature(row_to_dict(row)) != expected_signature:
            raise HTTPException(status_code=409, detail=f"付款 {payment_id} 在合并后又被修改，不能撤回")
    for request_id, expected in (manifest.get("request_payment_signatures") or {}).items():
        if request_payment_signature(conn, int(request_id)) != expected:
            raise HTTPException(status_code=409, detail=f"请款 {request_id} 的付款明细在合并后又发生变化，不能撤回")
    for request_id, expected in (manifest.get("request_attachment_signatures") or {}).items():
        if merge_related_rows_signature(conn, "attachment_links", "request_id", int(request_id)) != expected:
            raise HTTPException(status_code=409, detail=f"请款 {request_id} 的附件在合并后又发生变化，不能撤回")
    for payment_id, expected in (manifest.get("payment_voucher_signatures") or {}).items():
        if merge_related_rows_signature(conn, "payment_vouchers", "payment_id", int(payment_id)) != expected:
            raise HTTPException(status_code=409, detail=f"付款 {payment_id} 的凭证在合并后又发生变化，不能撤回")

    created_request_ids = [int(item["id"]) for item in manifest.get("created_requests", [])]
    created_payment_ids = [int(item["id"]) for item in manifest.get("created_payments", [])]
    created_attachment_ids = [int(item["id"]) for item in manifest.get("created_attachments", [])]
    created_voucher_ids = [int(item["id"]) for item in manifest.get("created_vouchers", [])]
    file_paths = {
        str(item["file_path"])
        for item in [*manifest.get("created_attachments", []), *manifest.get("created_vouchers", [])]
        if item.get("file_path")
    }
    for table, ids in (
        ("attachment_links", created_attachment_ids),
        ("payment_vouchers", created_voucher_ids),
        ("payment_records", created_payment_ids),
    ):
        if ids:
            placeholders = ", ".join("?" for _ in ids)
            conn.execute(f"DELETE FROM {table} WHERE id IN ({placeholders})", ids)
    if created_request_ids:
        for created_request_id in created_request_ids:
            record_request_state(
                conn,
                created_request_id,
                event_type="import.merge.rollback_delete",
                event_key=f"import:merge-rollback-delete:{job['id']}:{created_request_id}",
                actor_id=user["id"],
                deleted=True,
            )
        placeholders = ", ".join("?" for _ in created_request_ids)
        conn.execute(
            f"DELETE FROM payment_requests WHERE batch_id = ? AND id IN ({placeholders})",
            [batch_id, *created_request_ids],
        )

    restored_request_ids: set[int] = set()
    for item in manifest.get("updated_requests", []):
        old = item.get("old") or {}
        if old:
            restore_table_snapshot(conn, "payment_requests", old)
            restored_request_ids.add(int(old["id"]))
    for item in manifest.get("updated_payments", []):
        old = item.get("old") or {}
        if old:
            restore_table_snapshot(conn, "payment_records", old)
            restored_request_ids.add(int(old["request_id"]))
    for request_id in restored_request_ids:
        refresh_payment_summaries(conn, request_id)
        current = table_row_snapshot(conn, "payment_requests", request_id)
        conn.execute(
            "UPDATE payment_requests SET content_hash = ? WHERE id = ?",
            (content_hash(current), request_id),
        )
        current_version = conn.execute(
            "SELECT version FROM payment_requests WHERE id = ?",
            (request_id,),
        ).fetchone()["version"]
        record_request_state(
            conn,
            request_id,
            event_type="import.merge.rollback",
            event_key=f"import:merge-rollback:{job['id']}:{request_id}:{current_version}",
            actor_id=user["id"],
        )

    timestamp = now_iso()
    restored_sheet_order = canonical_sheet_order(manifest.get("old_sheet_order") or [])
    conn.execute(
        "UPDATE request_batches SET sheet_order_json = ?, updated_at = ?, version = version + 1 WHERE id = ?",
        (json.dumps(restored_sheet_order, ensure_ascii=False), timestamp, batch_id),
    )
    conn.execute(
        "UPDATE import_jobs SET status = 'rolled_back', imported_rows = 0 WHERE id = ?",
        (job["id"],),
    )
    removed_files = 0
    for file_path in file_paths:
        path = resolve_data_file(file_path)
        delete_file_if_unreferenced(conn, file_path)
        if not path.exists():
            removed_files += 1
    source_copy = meta.get("source_copy")
    if source_copy:
        path = resolve_data_file(source_copy)
        if path.exists():
            path.unlink()
            removed_files += 1
    write_audit(
        conn,
        user["id"],
        "import.merge.rollback",
        "import_job",
        job["id"],
        batch_id,
        old_value={"job_id": job["id"], "summary": meta.get("applied_summary")},
        new_value={
            "deleted_requests": len(created_request_ids),
            "restored_requests": len(manifest.get("updated_requests", [])),
            "deleted_payments": len(created_payment_ids),
            "restored_payments": len(manifest.get("updated_payments", [])),
            "removed_files": removed_files,
        },
        reason="撤回最近合并更新",
        operation_id=manifest.get("operation_id"),
    )
    return {
        "status": "rolled_back",
        "job_id": int(job["id"]),
        "batch_id": batch_id,
        "deleted_requests": len(created_request_ids),
        "restored_requests": len(manifest.get("updated_requests", [])),
        "deleted_attachments": len(created_attachment_ids),
        "deleted_payments": len(created_payment_ids),
        "restored_payments": len(manifest.get("updated_payments", [])),
        "deleted_payment_vouchers": len(created_voucher_ids),
        "removed_files": removed_files,
    }


@app.post("/api/batches/{batch_id}/imports/latest/rollback")
@leased_batch_operation("import-rollback", lambda arguments: arguments["batch_id"])
def rollback_latest_import(batch_id: int, user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES))) -> Dict[str, Any]:
    with connect() as conn:
        batch = require_batch(conn, batch_id)
        if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
            raise HTTPException(status_code=403, detail="归档批次只能由管理员或总经理撤回导入")
        job = conn.execute(
            """
            SELECT * FROM import_jobs
            WHERE batch_id = ?
              AND status = 'imported'
              AND kind IN ('weekly-excel', 'weekly-excel-merge', 'dingtalk', 'external-expenses', 'historical-currency-restore')
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            """,
            (batch_id,),
        ).fetchone()
        if not job:
            raise HTTPException(status_code=404, detail="没有可撤回的导入任务")
        try:
            meta = json.loads(job["mapping_json"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        if job["kind"] in {"weekly-excel-merge", "historical-currency-restore"}:
            return rollback_weekly_merge_job(conn, batch, job, meta, user)
        raw_payment_ids = [
            int(value)
            for value in (meta.get("payment_details") or {}).get("payment_ids", [])
            if str(value).isdigit()
        ]
        raw_request_ids = [int(value) for value in meta.get("request_ids", []) if str(value).isdigit()]
        if raw_request_ids:
            request_placeholders = ", ".join("?" for _ in raw_request_ids)
            request_rows = conn.execute(
                f"SELECT id FROM payment_requests WHERE batch_id = ? AND id IN ({request_placeholders}) ORDER BY id",
                [batch_id, *raw_request_ids],
            ).fetchall()
            request_ids = [row["id"] for row in request_rows]
        else:
            request_rows = conn.execute(
                """
                SELECT id FROM payment_requests
                WHERE batch_id = ? AND created_at = ? AND created_by = ?
                ORDER BY id
                """,
                (job["batch_id"], job["created_at"], job["created_by"]),
            ).fetchall()
            request_ids = [row["id"] for row in request_rows]
        if raw_payment_ids:
            raw_payment_placeholders = ", ".join("?" for _ in raw_payment_ids)
            explicit_payment_rows = rows_to_dicts(
                conn.execute(
                    f"""
                    SELECT payment_records.* FROM payment_records
                    JOIN payment_requests ON payment_requests.id = payment_records.request_id
                    WHERE payment_requests.batch_id = ?
                      AND payment_records.id IN ({raw_payment_placeholders})
                    """,
                    [batch_id, *raw_payment_ids],
                ).fetchall()
            )
        else:
            explicit_payment_rows = []
        if not request_ids and not explicit_payment_rows:
            raise HTTPException(status_code=404, detail="未找到这次导入生成的请款或付款明细")
        if request_ids:
            placeholders = ", ".join("?" for _ in request_ids)
            attachment_rows = rows_to_dicts(
                conn.execute(f"SELECT * FROM attachment_links WHERE request_id IN ({placeholders})", request_ids).fetchall()
            )
            request_payment_rows = rows_to_dicts(
                conn.execute(f"SELECT * FROM payment_records WHERE request_id IN ({placeholders})", request_ids).fetchall()
            )
        else:
            placeholders = ""
            attachment_rows = []
            request_payment_rows = []
        payment_rows_by_id = {
            int(row["id"]): row for row in [*request_payment_rows, *explicit_payment_rows]
        }
        payment_rows = list(payment_rows_by_id.values())
        payment_ids = [int(row["id"]) for row in payment_rows]
        if payment_ids:
            payment_placeholders = ", ".join("?" for _ in payment_ids)
            voucher_rows = rows_to_dicts(
                conn.execute(
                    f"SELECT * FROM payment_vouchers WHERE payment_id IN ({payment_placeholders})",
                    payment_ids,
                ).fetchall()
            )
        else:
            voucher_rows = []
        owned_file_paths = {
            str(row["file_path"])
            for row in [*attachment_rows, *voucher_rows]
            if row.get("file_path")
        }
        surviving_request_ids = {
            int(row["request_id"])
            for row in explicit_payment_rows
            if int(row["request_id"]) not in set(request_ids)
        }
        if explicit_payment_rows:
            explicit_ids = [int(row["id"]) for row in explicit_payment_rows]
            explicit_placeholders = ", ".join("?" for _ in explicit_ids)
            conn.execute(f"DELETE FROM payment_records WHERE id IN ({explicit_placeholders})", explicit_ids)
        if request_ids:
            conn.execute(f"DELETE FROM attachment_links WHERE request_id IN ({placeholders})", request_ids)
            for request_id in request_ids:
                record_request_state(
                    conn,
                    int(request_id),
                    event_type="import.rollback_delete",
                    event_key=f"import:rollback-delete:{job['id']}:{request_id}",
                    actor_id=user["id"],
                    deleted=True,
                )
            conn.execute(f"DELETE FROM payment_requests WHERE id IN ({placeholders})", request_ids)
        for surviving_request_id in surviving_request_ids:
            refresh_payment_summaries(conn, surviving_request_id)
            surviving_version = conn.execute(
                "SELECT version FROM payment_requests WHERE id = ?",
                (surviving_request_id,),
            ).fetchone()["version"]
            record_request_state(
                conn,
                surviving_request_id,
                event_type="import.rollback_payment",
                event_key=f"import:rollback-payment:{job['id']}:{surviving_request_id}:{surviving_version}",
                actor_id=user["id"],
            )
        conn.execute("UPDATE import_jobs SET status = 'rolled_back', imported_rows = 0 WHERE id = ?", (job["id"],))
        conn.execute(
            "UPDATE request_batches SET updated_at = ?, version = version + 1 WHERE id = ?",
            (now_iso(), batch_id),
        )
        removed_files = 0
        for file_path in owned_file_paths:
            before = resolve_data_file(file_path)
            delete_file_if_unreferenced(conn, file_path)
            if not before.exists():
                removed_files += 1
        source_copy = meta.get("source_copy")
        if source_copy:
            path = resolve_data_file(source_copy)
            if path.exists():
                path.unlink()
                removed_files += 1
        write_audit(
            conn,
            user["id"],
            "import.rollback",
            "import_job",
            job["id"],
            batch_id,
            old_value={"job_id": job["id"], "kind": job["kind"], "filename": job["filename"], "imported_rows": job["imported_rows"]},
            new_value={
                "deleted_requests": len(request_ids),
                "deleted_attachments": len(attachment_rows),
                "deleted_payments": len(payment_rows),
                "deleted_payment_vouchers": len(voucher_rows),
                "removed_files": removed_files,
            },
            reason="撤回最近导入",
        )
    return {
        "status": "rolled_back",
        "job_id": job["id"],
        "batch_id": batch_id,
        "deleted_requests": len(request_ids),
        "deleted_attachments": len(attachment_rows),
        "deleted_payments": len(payment_rows),
        "deleted_payment_vouchers": len(voucher_rows),
        "removed_files": removed_files,
    }


@app.get("/api/batches/{batch_id}/export.xlsx")
def export_batch(
    batch_id: int,
    filtered: bool = False,
    q: str = "",
    payment_account: str = "",
    invoice_status: str = "",
    pending_amount_min: Optional[float] = Query(default=None, ge=0),
    pending_amount_max: Optional[float] = Query(default=None, ge=0),
    finance_review: str = "",
    general_manager_approval: str = "",
    source_sheet: str = "",
    workbench_sheet: str = "",
    dingtalk_lifecycle: str = "active",
    execution_region: str = "",
    dingtalk_auto_import_day: str = "",
    dingtalk_review_pending: bool = False,
    user: Dict[str, Any] = Depends(current_china_user),
) -> StreamingResponse:
    with connect() as conn:
        conn.execute("BEGIN")
        batch = require_batch(conn, batch_id)
        holds = prepare_payment_reviews(conn, batch_id)
        resolved_lifecycle = request_lifecycle_for_user(user, dingtalk_lifecycle)
        if filtered and finance_review == "近期付款":
            prepare_recent_payment_filter(conn, batch_id)
        if filtered:
            conditions, params = payment_request_filter_parts(
                batch_id,
                q=q,
                payment_account=payment_account,
                invoice_status=invoice_status,
                pending_amount_min=pending_amount_min,
                pending_amount_max=pending_amount_max,
                finance_review=finance_review,
                general_manager_approval=general_manager_approval,
                source_sheet=source_sheet,
                workbench_sheet=workbench_sheet,
                dingtalk_lifecycle=resolved_lifecycle,
                execution_region=execution_region,
            )
            review_root = "COALESCE(NULLIF(payment_requests.logical_request_id, 0), payment_requests.id)"
            if dingtalk_auto_import_day:
                today = shanghai_today()
                target = daily_import_batch(conn, today)
                if target is None or target["id"] != batch_id:
                    conditions.append("0 = 1")
                else:
                    start, end = daily_import_period(conn, target, today)
                    conditions.append(
                        "copied_from_request_id IS NULL AND EXISTS (SELECT 1 FROM dingtalk_import_reviews r "
                        f"WHERE r.logical_request_id = {review_root} AND r.run_day = ? AND r.run_day BETWEEN ? AND ? "
                        f"AND {application_date_sql('payment_requests')} BETWEEN ? AND MIN(?, r.run_day))"
                    )
                    params.extend((dingtalk_auto_import_day, start.isoformat(), end.isoformat(), start.isoformat(), end.isoformat()))
            if dingtalk_review_pending:
                conditions.append(
                    "(workbench_payment_review(payment_requests.id) OR EXISTS (SELECT 1 FROM dingtalk_import_reviews r "
                    f"WHERE r.logical_request_id = {review_root} AND r.reviewed_at IS NULL))"
                )
        else:
            conditions, params = payment_request_filter_parts(
                batch_id,
                dingtalk_lifecycle=resolved_lifecycle,
            )
        access_sql, access_params = sheet_access_filter(conn, user)
        conditions.append(access_sql)
        params.extend(access_params)
        conditions.append(workbench_scope(conn))
        records = [workbench_request(row, for_export=True, payment_review=holds.get(row["id"])) for row in conn.execute(
            f"""
            SELECT *, {dingtalk_payment_refused_sql()} AS payment_refused FROM payment_requests
            WHERE {' AND '.join(conditions)}
            ORDER BY source_sheet, source_row, id
            """,
            params,
        )]
        record_ids = {int(record["id"]) for record in records}
        links = rows_to_dicts(
            conn.execute(
                """
                SELECT attachment_links.* FROM attachment_links
                JOIN payment_requests ON payment_requests.id = attachment_links.request_id
                WHERE payment_requests.batch_id = ?
                """,
                (batch_id,),
            ).fetchall()
        )
        attachments: Dict[int, list[Dict[str, Any]]] = {}
        for link in links:
            if int(link["request_id"]) not in record_ids:
                continue
            resolved_path, _ = resolve_attachment_path(link, conn)
            if resolved_path is not None:
                link["absolute_path"] = str(resolved_path)
            attachments.setdefault(link["request_id"], []).append(link)
        payments = rows_to_dicts(
            conn.execute(
                """
                SELECT payment_records.*, payment_requests.dingding_id,
                       payment_requests.source_sheet AS request_source_sheet,
                       payment_requests.currency AS request_currency
                FROM payment_records
                JOIN payment_requests ON payment_requests.id = payment_records.request_id
                WHERE payment_requests.batch_id = ?
                ORDER BY payment_records.payment_date, payment_records.id
                """,
                (batch_id,),
            ).fetchall()
        )
        payments = [payment for payment in payments if int(payment["request_id"]) in record_ids]
        payment_ids = {int(payment["id"]) for payment in payments}
        voucher_rows = rows_to_dicts(
            conn.execute(
                """
                SELECT payment_vouchers.* FROM payment_vouchers
                JOIN payment_records ON payment_records.id = payment_vouchers.payment_id
                JOIN payment_requests ON payment_requests.id = payment_records.request_id
                WHERE payment_requests.batch_id = ?
                ORDER BY payment_vouchers.id
                """,
                (batch_id,),
            ).fetchall()
        )
        vouchers_by_payment: Dict[int, list[Dict[str, Any]]] = {}
        for voucher in voucher_rows:
            if int(voucher["payment_id"]) not in payment_ids:
                continue
            voucher["file_url"] = f"/api/payment-vouchers/{voucher['id']}/file"
            resolved_path, _ = resolve_attachment_path(voucher, conn)
            if str(voucher.get("mime_type") or "").startswith("image/") and resolved_path is not None:
                voucher["absolute_path"] = str(resolved_path)
            vouchers_by_payment.setdefault(int(voucher["payment_id"]), []).append(voucher)
        for payment in payments:
            payment["vouchers"] = vouchers_by_payment.get(int(payment["id"]), [])
        content = export_workbook(
            batch_public_for_user(conn, batch, user), records, attachments, payments, project_workbench_sheets=True,
        )
    suffix = "_筛选结果" if filtered else ""
    filename = f"{batch['name']}{suffix}.xlsx".replace("/", "_")
    return StreamingResponse(
        iter([content]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}", "Cache-Control": "private, no-store"},
    )


@app.get("/api/batches/{batch_id}/audit")
def list_audit(
    batch_id: int,
    user: Dict[str, Any] = Depends(require_roles(*FINANCE_FIELD_ROLES)),
) -> Dict[str, Any]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT audit_logs.*, users.display_name AS actor_name
            FROM audit_logs
            LEFT JOIN users ON users.id = audit_logs.actor_id
            WHERE audit_logs.batch_id = ?
            ORDER BY audit_logs.id DESC
            LIMIT 300
            """,
            (batch_id,),
        ).fetchall()
    return {"logs": rows_to_dicts(rows)}


@app.get("/api/admin/users")
def list_users(user: Dict[str, Any] = Depends(require_user_management)) -> Dict[str, Any]:
    with connect() as conn:
        administrator = user["role"] == ROLE_ADMIN
        rows = conn.execute(
            """
            SELECT * FROM users WHERE deleted_at IS NULL
              AND (? OR (china_access = 1 AND mexico_access_scope = 'none' AND role <> 'admin'))
            ORDER BY id
            """,
            (administrator,),
        ).fetchall()
        groups_by_source = sheet_permission_display_groups(conn)
        public_users = [admin_user_public(conn, row, groups_by_source) for row in rows]
        sheets = available_sheet_names(conn)
        mexico_sheets = list_mexico_company_sheets(conn, can_manage=True) if administrator else []
    return {
        "users": public_users, "available_sheets": sheets, "available_sheet_groups": list(DINGTALK_WORKBENCH_SHEETS),
        "available_mexico_sheets": mexico_sheets,
    }


@contextmanager
def user_identity_conflicts():
    try:
        yield
    except sqlite3.IntegrityError as exc:
        if "UNIQUE constraint failed: users.dingtalk_user_id" in str(exc):
            raise HTTPException(status_code=409, detail="该钉钉员工 UserID 已绑定其他账号") from exc
        if "UNIQUE constraint failed: users.username" in str(exc):
            raise HTTPException(status_code=400, detail="账号已存在") from exc
        raise


@app.post("/api/admin/users")
def create_user(payload: UserIn, user: Dict[str, Any] = Depends(require_user_management)) -> Dict[str, Any]:
    mode = auth_mode()
    mexico_access_scope, mexico_identity_name = validate_mexico_user_access(
        payload.mexico_access_scope,
        payload.mexico_identity_name,
    )
    validate_workspaces(payload.role, payload.china_access, mexico_access_scope)
    if user["role"] != ROLE_ADMIN and (
        not payload.china_access or payload.role == ROLE_ADMIN
        or mexico_access_scope != "none" or payload.mexico_sheet_ids is not None or payload.mexico_sheet_manage
    ):
        raise HTTPException(status_code=403, detail="仅管理员可分配工作台权限")
    if not payload.username.strip() or not payload.display_name.strip():
        raise HTTPException(status_code=400, detail="账号和姓名不能为空")
    if mode != "eims" and not payload.password:
        raise HTTPException(status_code=400, detail="初始密码不能为空")
    initial_password = secrets.token_urlsafe(32) if mode == "eims" else str(payload.password)
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        sheet_ids = validate_mexico_sheet_grants(conn, payload.mexico_sheet_ids, mexico_access_scope)
        sheet_manage = can_assign_mexico_sheet_management(mexico_access_scope, sheet_ids is not None, payload.mexico_sheet_manage)
        with user_identity_conflicts():
            cursor = conn.execute(
                """
                INSERT INTO users (
                    username, password_hash, role, display_name, active,
                    china_access, mexico_access_scope, mexico_identity_name, mexico_sheet_manage, dingtalk_user_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.username.strip(),
                    hash_password(initial_password),
                    payload.role,
                    payload.display_name.strip(),
                    int(payload.active),
                    int(payload.china_access),
                    mexico_access_scope,
                    mexico_identity_name,
                    int(sheet_manage),
                    (payload.dingtalk_user_id or "").strip() or None,
                    now_iso(),
                ),
            )
        if sheet_ids is not None:
            replace_mexico_sheet_grants(conn, int(cursor.lastrowid), sheet_ids)
        replace_user_sheet_permissions(
            conn,
            int(cursor.lastrowid),
            payload.sheet_permissions,
            int(user["id"]),
        )
        save_sheet_group_changes(conn, int(cursor.lastrowid), payload.sheet_group_changes)
        row = conn.execute("SELECT * FROM users WHERE id = ?", (cursor.lastrowid,)).fetchone()
        public_user = admin_user_public(conn, row, sheet_permission_display_groups(conn))
        write_audit(conn, user["id"], "user.create", "user", cursor.lastrowid, new_value={
            **public_user, "sheet_group_overrides": payload.sheet_group_changes,
        })
    return {"user": public_user}


@app.patch("/api/admin/users/{user_id}")
def update_user(user_id: int, payload: UserPatch, user: Dict[str, Any] = Depends(require_user_management)) -> Dict[str, Any]:
    updates = payload.model_dump(exclude_unset=True)
    has_mexico_sheet_update = "mexico_sheet_ids" in updates
    mexico_sheet_ids = updates.pop("mexico_sheet_ids", None)
    if user["role"] != ROLE_ADMIN and (
        has_mexico_sheet_update
        or {"china_access", "mexico_access_scope", "mexico_identity_name", "mexico_sheet_manage"} & updates.keys()
    ):
        raise HTTPException(status_code=403, detail="仅管理员可分配工作台权限")
    sheet_permissions = updates.pop("sheet_permissions", None)
    sheet_group_changes = updates.pop("sheet_group_changes", None) or {}
    if "dingtalk_user_id" in updates:
        updates["dingtalk_user_id"] = (updates["dingtalk_user_id"] or "").strip() or None
    if "password" in updates:
        password = updates.pop("password")
        if password:
            if auth_mode() == "eims":
                raise HTTPException(status_code=403, detail="SSO 模式下不能修改本地密码")
            updates["password_hash"] = hash_password(password)
    if "active" in updates:
        updates["active"] = int(updates["active"])
    if not updates and sheet_permissions is None and not sheet_group_changes and not has_mexico_sheet_update:
        raise HTTPException(status_code=400, detail="没有需要更新的字段")
    allowed = {
        "password_hash",
        "role",
        "display_name",
        "active",
        "china_access",
        "mexico_access_scope",
        "mexico_identity_name",
        "mexico_sheet_manage",
        "dingtalk_user_id",
    }
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="用户不存在")
        ensure_can_change_user(conn, old, user, updates)
        if "mexico_access_scope" in updates or "mexico_identity_name" in updates:
            normalized_scope, normalized_identity = validate_mexico_user_access(
                updates.get("mexico_access_scope", old["mexico_access_scope"]),
                updates.get("mexico_identity_name", old["mexico_identity_name"]),
            )
            updates["mexico_access_scope"] = normalized_scope
            updates["mexico_identity_name"] = normalized_identity
        scope = updates.get("mexico_access_scope", old["mexico_access_scope"])
        validate_workspaces(updates.get("role", old["role"]), updates.get("china_access", bool(old["china_access"])), scope)
        restricted = bool(old["mexico_sheets_restricted"])
        if has_mexico_sheet_update:
            mexico_sheet_ids = validate_mexico_sheet_grants(conn, mexico_sheet_ids, scope)
            restricted = mexico_sheet_ids is not None
        if "mexico_sheet_manage" in updates:
            updates["mexico_sheet_manage"] = int(can_assign_mexico_sheet_management(
                scope, restricted, bool(updates["mexico_sheet_manage"]),
            ))
        elif old["mexico_sheet_manage"] and (scope != "all" or restricted):
            updates["mexico_sheet_manage"] = 0
        columns = [key for key in updates if key in allowed]
        if not columns and sheet_permissions is None and not sheet_group_changes and not has_mexico_sheet_update:
            raise HTTPException(status_code=400, detail="没有需要更新的字段")
        old_public = user_public_with_permissions(conn, old)
        old_public["dingtalk_user_id"] = old["dingtalk_user_id"]
        old_public["sheet_group_overrides"] = load_user_sheet_group_overrides(conn, user_id)
        if "display_name" in updates:
            updates["display_name"] = str(updates["display_name"]).strip()
        if columns:
            with user_identity_conflicts():
                conn.execute(
                    f"UPDATE users SET {', '.join(f'{col} = ?' for col in columns)} WHERE id = ?",
                    [updates[col] for col in columns] + [user_id],
                )
        binding_changed = "dingtalk_user_id" in updates and updates["dingtalk_user_id"] != old["dingtalk_user_id"]
        if binding_changed:
            conn.execute("DELETE FROM sessions WHERE user_id = ? AND auth_source = 'dingtalk'", (user_id,))
        if sheet_permissions is not None:
            replace_user_sheet_permissions(conn, user_id, sheet_permissions, int(user["id"]))
        if sheet_group_changes:
            save_sheet_group_changes(conn, user_id, sheet_group_changes)
        if has_mexico_sheet_update:
            replace_mexico_sheet_grants(conn, user_id, mexico_sheet_ids)
        if "active" in updates and updates["active"] == 0:
            conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        public_user = admin_user_public(conn, row, sheet_permission_display_groups(conn))
        audit_new_value = {**public_user, "sheet_group_overrides": load_user_sheet_group_overrides(conn, user_id)}
        if "password_hash" in updates:
            audit_new_value["password_reset"] = True
        action = "user.update"
        if "active" in updates and len(columns) == 1:
            action = "user.activate" if updates["active"] else "user.deactivate"
        elif "active" in updates and old["active"] != updates["active"]:
            action = "user.activate" if updates["active"] else "user.deactivate"
        write_audit(conn, user["id"], action, "user", user_id, old_value=old_public, new_value=audit_new_value)
    result = {"user": {**public_user, **({"password_reset": True} if "password_hash" in updates else {})}}
    if binding_changed and user["id"] == user_id and user["session_auth_source"] == "dingtalk":
        result["session_revoked"] = True
    return result


@app.post("/api/admin/users/{user_id}/reset-password")
def reset_user_password(user_id: int, user: Dict[str, Any] = Depends(require_user_management)) -> Dict[str, Any]:
    if auth_mode() == "eims":
        raise HTTPException(status_code=403, detail="SSO 模式下不能重置本地密码")
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="用户不存在")
        ensure_can_change_user(conn, old, user, {})
        conn.execute("UPDATE users SET password_hash = ? WHERE id = ?", (hash_password(DEFAULT_RESET_PASSWORD), user_id))
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        audit_new_value = user_public_with_permissions(conn, row)
        audit_new_value["password_reset"] = True
        write_audit(conn, user["id"], "user.reset_password", "user", user_id, old_value=user_public(row_to_dict(old)), new_value=audit_new_value)
    return {"user": audit_new_value, "password": DEFAULT_RESET_PASSWORD}


@app.delete("/api/admin/users/{user_id}")
def delete_user(user_id: int, user: Dict[str, Any] = Depends(require_user_management)) -> Dict[str, str]:
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute("SELECT * FROM users WHERE id = ? AND deleted_at IS NULL", (user_id,)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="用户不存在")
        timestamp = now_iso()
        ensure_can_change_user(conn, old, user, {"active": 0, "deleted_at": timestamp})
        conn.execute("UPDATE users SET active = 0, deleted_at = ?, deleted_by = ? WHERE id = ?", (timestamp, user["id"], user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        write_audit(conn, user["id"], "user.delete", "user", user_id, old_value=user_public(row_to_dict(old)), new_value={**user_public(row_to_dict(row)), "deleted": True})
    return {"status": "ok"}


@app.get("/api/admin/dictionaries")
def list_dictionaries(user: Dict[str, Any] = Depends(current_china_user)) -> Dict[str, Any]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM dictionaries ORDER BY kind, value").fetchall()
    return {"dictionaries": rows_to_dicts(rows)}


@app.post("/api/admin/dictionaries")
def create_dictionary(payload: DictionaryIn, user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES))) -> Dict[str, Any]:
    with connect() as conn:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO dictionaries (kind, value, active, created_at) VALUES (?, ?, ?, ?)",
            (payload.kind, payload.value, int(payload.active), now_iso()),
        )
        row_id = cursor.lastrowid or conn.execute("SELECT id FROM dictionaries WHERE kind = ? AND value = ?", (payload.kind, payload.value)).fetchone()["id"]
        row = conn.execute("SELECT * FROM dictionaries WHERE id = ?", (row_id,)).fetchone()
        write_audit(conn, user["id"], "dictionary.create", "dictionary", row_id, new_value=row_to_dict(row))
    return {"dictionary": row_to_dict(row)}


@app.patch("/api/admin/dictionaries/{dictionary_id}")
def update_dictionary(dictionary_id: int, payload: DictionaryIn, user: Dict[str, Any] = Depends(require_roles(*GENERAL_MANAGER_ROLES))) -> Dict[str, Any]:
    with connect() as conn:
        old = conn.execute("SELECT * FROM dictionaries WHERE id = ?", (dictionary_id,)).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="字典项不存在")
        conn.execute(
            "UPDATE dictionaries SET kind = ?, value = ?, active = ? WHERE id = ?",
            (payload.kind, payload.value, int(payload.active), dictionary_id),
        )
        row = conn.execute("SELECT * FROM dictionaries WHERE id = ?", (dictionary_id,)).fetchone()
        write_audit(conn, user["id"], "dictionary.update", "dictionary", dictionary_id, old_value=row_to_dict(old), new_value=row_to_dict(row))
    return {"dictionary": row_to_dict(row)}


def raise_version_conflict(entity_type: str, entity_id: int, current_version: int) -> None:
    labels = {
        "payment_request": "请款",
        "payment_record": "付款明细",
        "request_batch": "批次",
    }
    label = labels.get(entity_type, "记录")
    raise HTTPException(
        status_code=409,
        detail={
            "code": "VERSION_CONFLICT",
            "entity_type": entity_type,
            "entity_id": entity_id,
            "current_version": int(current_version),
            "message": f"{label}已被其他操作修改，请刷新后重试",
        },
    )


def checked_expected_version(
    row: Any,
    expected_version: Optional[int],
    entity_type: str,
    entity_id: int,
) -> int:
    current_version = int(row["version"] or 1)
    # One-release compatibility for older API clients. The web client always sends a version.
    if expected_version is None:
        return current_version
    if int(expected_version) != current_version:
        raise_version_conflict(entity_type, entity_id, current_version)
    return current_version


def touch_batch(conn, batch_id: int, *, expected_version: Optional[int] = None) -> int:
    row = require_batch(conn, batch_id)
    current_version = checked_expected_version(row, expected_version, "request_batch", batch_id)
    cursor = conn.execute(
        """
        UPDATE request_batches
        SET updated_at = ?, version = version + 1
        WHERE id = ? AND version = ?
        """,
        (now_iso(), batch_id, current_version),
    )
    if cursor.rowcount != 1:
        current = require_batch(conn, batch_id)
        raise_version_conflict("request_batch", batch_id, int(current["version"] or 1))
    return current_version + 1


def bulk_delete_target(item: Any) -> tuple[int, Optional[int]]:
    if isinstance(item, dict):
        request_id = item.get("id")
        expected_version = item.get("expected_version")
    else:
        request_id = item
        expected_version = None
    if not request_id:
        raise HTTPException(status_code=400, detail="批量删除缺少记录 id")
    return int(request_id), int(expected_version) if expected_version is not None else None


def require_batch(conn, batch_id: int):
    row = conn.execute("SELECT * FROM request_batches WHERE id = ?", (batch_id,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="批次不存在")
    return row


def batch_sheet_order(batch: Dict[str, Any]) -> list[str]:
    value = batch.get("sheet_order")
    if value is None and batch.get("sheet_order_json"):
        try:
            value = json.loads(batch["sheet_order_json"])
        except (TypeError, json.JSONDecodeError):
            value = []
    if not isinstance(value, list):
        return []
    return canonical_sheet_order(value)


def validate_external_expense_filter(payload: ExternalExpensePreviewIn) -> tuple[Optional[date], Optional[date]]:
    source_types = {value.strip() for value in payload.source_types}
    if not source_types or not source_types <= set(ALLOWED_SOURCE_TYPES):
        raise HTTPException(status_code=400, detail="请选择有效的支出来源")
    if payload.result_filter not in {"matched", "importable", "duplicates", "warnings", "invalid"}:
        raise HTTPException(status_code=400, detail="请选择有效的校验结果筛选")
    if payload.page < 1 or payload.page_size < 1 or payload.page_size > 50:
        raise HTTPException(status_code=400, detail="分页参数无效")
    if payload.source_id.strip():
        if len(payload.source_types) != 1 or not payload.source_id.strip().isdigit():
            raise HTTPException(status_code=400, detail="按来源记录查单需要一个有效的来源类型和记录标识")
        return None, None
    if payload.approval_no.strip():
        return None, None
    if not payload.date_from.strip() or not payload.date_to.strip():
        raise HTTPException(status_code=400, detail="请选择申请开始和结束日期")
    try:
        date_from = date.fromisoformat(payload.date_from)
        date_to = date.fromisoformat(payload.date_to)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="申请日期格式无效") from exc
    if date_to < date_from:
        raise HTTPException(status_code=400, detail="申请结束日期不能早于开始日期")
    if (date_to - date_from).days > 30:
        raise HTTPException(status_code=400, detail="单次查询的申请日期范围不能超过 31 天")
    return date_from, date_to


def external_expense_duplicate_map(conn, approval_nos: Iterable[Any]) -> Dict[str, Dict[str, Any]]:
    normalized = sorted({str(value or "").strip() for value in approval_nos if str(value or "").strip()})
    duplicates: Dict[str, Dict[str, Any]] = {}
    for start in range(0, len(normalized), 500):
        chunk = normalized[start : start + 500]
        placeholders = ", ".join("?" for _ in chunk)
        rows = conn.execute(
            f"""
            SELECT payment_requests.id AS request_id,
                   TRIM(payment_requests.dingding_id) AS approval_no,
                   payment_requests.batch_id,
                   payment_requests.source_sheet,
                   workbench_sheet(payment_requests.source_sheet, payment_requests.raw_extra_json) AS workbench_sheet,
                   request_batches.name AS batch_name
            FROM payment_requests
            JOIN request_batches ON request_batches.id = payment_requests.batch_id
            WHERE TRIM(payment_requests.dingding_id) IN ({placeholders})
            ORDER BY payment_requests.id DESC
            """,
            chunk,
        ).fetchall()
        for row in rows:
            approval_no = str(row["approval_no"])
            duplicates.setdefault(
                approval_no,
                {
                    "request_id": row["request_id"],
                    "batch_id": row["batch_id"],
                    "batch_name": row["batch_name"],
                    "source_sheet": row["source_sheet"],
                    "workbench_sheet": row["workbench_sheet"],
                },
            )
    return duplicates


def require_request(conn, batch_id: int, request_id: int):
    row = conn.execute("""SELECT requests.*, ownership.owner AS erp_payment_owner
        FROM payment_requests requests LEFT JOIN erp_operating_expense_ownership ownership
            ON ownership.logical_request_id=COALESCE(NULLIF(requests.logical_request_id,0), requests.id)
        WHERE requests.id = ? AND requests.batch_id = ?""", (request_id, batch_id)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="请款记录不存在")
    return row


def request_owned_file_paths(conn, request_ids: list[int]) -> set[str]:
    if not request_ids:
        return set()
    placeholders = ", ".join("?" for _ in request_ids)
    rows = conn.execute(
        f"""
        SELECT file_path FROM attachment_links
        WHERE request_id IN ({placeholders}) AND file_path IS NOT NULL
        UNION ALL
        SELECT payment_vouchers.file_path FROM payment_vouchers
        JOIN payment_records ON payment_records.id = payment_vouchers.payment_id
        WHERE payment_records.request_id IN ({placeholders})
          AND payment_vouchers.file_path IS NOT NULL
        """,
        [*request_ids, *request_ids],
    ).fetchall()
    return {str(row["file_path"]) for row in rows if row["file_path"]}


def ensure_can_delete_request_with_payments(conn, request_id: int, user: Dict[str, Any]) -> None:
    has_payments = conn.execute(
        "SELECT 1 FROM payment_records WHERE request_id = ? LIMIT 1",
        (request_id,),
    ).fetchone()
    if has_payments and user["role"] not in FINANCE_FIELD_ROLES:
        raise HTTPException(status_code=403, detail="包含付款明细的请款只能由财务、总经理或管理员删除")


def require_payment_record(conn, request_id: int, payment_id: int):
    row = conn.execute(
        "SELECT * FROM payment_records WHERE id = ? AND request_id = ?",
        (payment_id, request_id),
    ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="付款明细不存在")
    return row


def normalize_payment_date(value: Optional[str], *, required: bool = True) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        if required:
            raise HTTPException(status_code=400, detail="付款日期不能为空")
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="付款日期格式无效") from exc


def payment_record_amount(value: Any) -> float:
    try:
        amount = round(float(value), 2)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="付款金额无效") from exc
    if amount <= 0:
        raise HTTPException(status_code=400, detail="付款金额必须大于 0")
    return amount


def validate_payment_total(conn, request_id: int, amount: float, exclude_payment_id: Optional[int] = None) -> None:
    request = conn.execute("SELECT amount FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
    if not request or request["amount"] is None:
        raise HTTPException(status_code=400, detail="请先填写应付金额")
    if exclude_payment_id is None:
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS amount FROM payment_records WHERE request_id = ?",
            (request_id,),
        ).fetchone()["amount"]
    else:
        paid = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) AS amount FROM payment_records WHERE request_id = ? AND id != ?",
            (request_id, exclude_payment_id),
        ).fetchone()["amount"]
    remaining = round(float(request["amount"]) - float(paid or 0), 2)
    if amount > remaining + 0.000001:
        raise HTTPException(status_code=400, detail=f"本次付款超过剩余可付金额 {remaining:.2f}")


def ensure_can_manage_payments(batch, user: Dict[str, Any], reason: Optional[str] = None) -> None:
    if user["role"] not in FINANCE_FIELD_ROLES:
        raise HTTPException(status_code=403, detail="只有财务、总经理或管理员可以维护付款明细")
    ensure_bulk_editable(batch, user, reason)


def ensure_editable(batch, user: Dict[str, Any]) -> None:
    if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
        raise HTTPException(status_code=403, detail="归档批次已锁定")


def ensure_bulk_editable(batch, user: Dict[str, Any], reason: Optional[str]) -> None:
    if batch["status"] == "archived" and user["role"] not in PRIVILEGED_ROLES:
        raise HTTPException(status_code=403, detail="归档批次已锁定")
    if batch["status"] == "archived" and not (reason or "").strip():
        raise HTTPException(status_code=400, detail="归档后更正必须填写原因")


def copy_attachment_links(conn, source_request_id: int, target_request_id: int, user_id: int) -> None:
    links = conn.execute(
        """
        SELECT label, url_path, attachment_type, file_path, original_filename, mime_type,
               file_size, file_object_id, source_system, source_instance_id, source_attachment_id
        FROM attachment_links
        WHERE request_id = ?
        ORDER BY id
        """,
        (source_request_id,),
    ).fetchall()
    for link in links:
        conn.execute(
            """
            INSERT INTO attachment_links (
                request_id, label, url_path, attachment_type, file_path,
                original_filename, mime_type, file_size, file_object_id, source_system,
                source_instance_id, source_attachment_id, created_by, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                target_request_id,
                link["label"],
                link["url_path"],
                link["attachment_type"],
                link["file_path"],
                link["original_filename"],
                link["mime_type"],
                link["file_size"],
                link["file_object_id"],
                link["source_system"],
                link["source_instance_id"],
                link["source_attachment_id"],
                user_id,
                now_iso(),
            ),
        )


def insert_payment_record_internal(
    conn,
    request_id: int,
    *,
    amount: Any,
    payment_date: Optional[str],
    payer: Optional[str],
    payment_account: Optional[str],
    bank_reference: Optional[str],
    remark: Optional[str],
    source_type: str,
    user_id: Optional[int],
    copied_from_payment_id: Optional[int] = None,
    root_payment_id: Optional[int] = None,
    validate_total: bool = True,
    record_history: bool = True,
) -> int:
    normalized_amount = payment_record_amount(amount)
    normalized_date = normalize_payment_date(
        payment_date,
        required=source_type not in {"legacy_migration", "snapshot_legacy", "excel_summary", "rollover"},
    )
    if validate_total:
        validate_payment_total(conn, request_id, normalized_amount)
    request_currency = conn.execute(
        """
        SELECT currency, fx_rate_cny_per_unit, fx_rate_date, fx_rate_actual_date
        FROM payment_requests WHERE id = ?
        """,
        (request_id,),
    ).fetchone()
    if not request_currency:
        raise HTTPException(status_code=404, detail="请款记录不存在")
    payment_rate = float(request_currency["fx_rate_cny_per_unit"] or 1)
    payment_base_amount = multiply_money(normalized_amount, payment_rate)
    timestamp = now_iso()
    record_hash = payment_record_hash(request_id, normalized_amount, normalized_date, payer, bank_reference)
    cursor = conn.execute(
        """
        INSERT INTO payment_records (
            request_id, copied_from_payment_id, root_payment_id, amount,
            base_amount_cny, fx_rate_cny_per_unit, fx_rate_date, fx_rate_actual_date, payment_date,
            payer, payment_account, bank_reference, remark, source_type, content_hash,
            created_by, updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            request_id,
            copied_from_payment_id,
            root_payment_id,
            normalized_amount,
            payment_base_amount,
            payment_rate,
            request_currency["fx_rate_date"],
            request_currency["fx_rate_actual_date"],
            normalized_date,
            str(payer or "").strip() or None,
            str(payment_account or "").strip() or None,
            str(bank_reference or "").strip() or None,
            str(remark or "").strip() or None,
            source_type,
            record_hash,
            user_id,
            user_id,
            timestamp,
            timestamp,
        ),
    )
    payment_id = int(cursor.lastrowid)
    if root_payment_id is None:
        conn.execute("UPDATE payment_records SET root_payment_id = ? WHERE id = ?", (payment_id, payment_id))
    refresh_payment_summaries(conn, request_id)
    if record_history:
        request_version = conn.execute(
            "SELECT version FROM payment_requests WHERE id = ?",
            (request_id,),
        ).fetchone()["version"]
        effective_at = payment_effective_at(normalized_date, recorded_at=timestamp)
        record_request_state(
            conn,
            request_id,
            event_type="payment.create",
            event_key=f"payment:create:{payment_id}:request:{request_version}",
            effective_at=effective_at,
            actor_id=user_id,
        )
        if source_type == "dingtalk_workflow" and effective_at < timestamp:
            # A request created after the transfer already has a later unpaid snapshot.
            record_request_state(conn, request_id, event_type="dingtalk.payment_booked",
                                 event_key=f"dingtalk:booked:{payment_id}", effective_at=timestamp, actor_id=user_id)
    return payment_id


def copy_payment_records(conn, source_request_id: int, target_request_id: int, user_id: int) -> int:
    payments = conn.execute(
        "SELECT * FROM payment_records WHERE request_id = ? ORDER BY id",
        (source_request_id,),
    ).fetchall()
    copied = 0
    for payment in payments:
        target_payment_id = insert_payment_record_internal(
            conn,
            target_request_id,
            amount=payment["amount"],
            payment_date=payment["payment_date"],
            payer=payment["payer"],
            payment_account=payment["payment_account"],
            bank_reference=payment["bank_reference"],
            remark=payment["remark"],
            source_type="rollover",
            user_id=user_id,
            copied_from_payment_id=payment["id"],
            root_payment_id=payment["root_payment_id"] or payment["id"],
            validate_total=False,
            record_history=False,
        )
        vouchers = conn.execute("SELECT * FROM payment_vouchers WHERE payment_id = ? ORDER BY id", (payment["id"],)).fetchall()
        for voucher in vouchers:
            conn.execute(
                """
                INSERT INTO payment_vouchers (
                    payment_id, label, file_path, original_filename, mime_type,
                    file_size, file_object_id, created_by, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    target_payment_id,
                    voucher["label"],
                    voucher["file_path"],
                    voucher["original_filename"],
                    voucher["mime_type"],
                    voucher["file_size"],
                    voucher["file_object_id"],
                    user_id,
                    now_iso(),
                ),
            )
        copied += 1
    refresh_payment_summaries(conn, target_request_id)
    record_request_state(
        conn,
        target_request_id,
        event_type="request.rollover",
        event_key=f"request:rollover:final:{target_request_id}",
        actor_id=user_id,
    )
    return copied


def ensure_rollover_currency_anchors(data: Dict[str, Any]) -> None:
    """Keep legacy foreign-currency rows copyable without changing displayed amounts.

    Some rows created before exchange-rate support have a foreign currency but no
    CNY anchor.  Rollover is a snapshot operation, so preserve the source row's
    current CNY valuation.  Prefer the stored anchor/rate when either exists and
    only fall back to the legacy valuation (1:1, which is also how old summaries
    were calculated) when both are absent.
    """
    currency = normalize_currency(data.get("currency"), default="CNY")
    amount_value = data.get("amount")
    if currency == "CNY" or amount_value in (None, ""):
        return
    try:
        amount = money(amount_value)
        rate_value = data.get("fx_rate_cny_per_unit")
        base_value = data.get("base_amount_cny")
        rate = float(rate_value) if rate_value not in (None, "") else None
        base = money(base_value) if base_value not in (None, "") else None
        if rate is None and base is not None and amount:
            rate = float(Decimal(str(base)) / Decimal(str(amount)))
        if base is None and rate is not None:
            base = multiply_money(amount, rate)
        if rate is None or rate <= 0:
            rate = 1.0
        if base is None:
            base = multiply_money(amount, rate)
        data["fx_rate_cny_per_unit"] = rate
        data["base_amount_cny"] = base
    except (ArithmeticError, TypeError, ValueError, FxRateError) as exc:
        raise HTTPException(status_code=400, detail="历史外币请款的汇率信息无效，请先更正币种") from exc


def insert_request(
    conn,
    batch_id: int,
    data: Dict[str, Any],
    user_id: Optional[int],
    user_role: str = ROLE_GENERAL_MANAGER,
    *,
    create_summary_payment: bool = True,
    manual_entry: bool = False,
    preserve_expected_payment_account_source: bool = False,
) -> int:
    data = enforce_request_field_permissions(data, user_role, creating=True)
    data = apply_expected_payment_account_write_source(
        data,
        preserve_trusted_source=preserve_expected_payment_account_source,
    )
    pinned = pinned_dingtalk_workbench_sheet(data.get("source_sheet"), data.get("raw_extra") or data.get("raw_extra_json"))
    # Rollover inherits the saved Sheet just as manual creation honors an explicit Sheet.
    preserve_sheet = (manual_entry or data.get("copied_from_request_id")) and str(data.get("source_sheet") or "").strip()
    if user_role != ROLE_BUSINESS and not pinned and not preserve_sheet:
        data, _, _ = apply_employee_department_mapping(conn, data)
    summary_paid_amount = data.get("paid_amount")
    summary_payment_date = data.get("actual_payment_date")
    summary_payer = data.get("payer")
    summary_payment_account = data.get("payment_account")
    summary_source_type = str(data.get("_payment_source_type") or "excel_summary")
    payload = normalize_request_payload(data)
    timestamp = now_iso()
    columns = [
        "batch_id",
        *payload.keys(),
        "created_by",
        "updated_by",
        "created_at",
        "updated_at",
    ]
    values = [batch_id, *payload.values(), user_id, user_id, timestamp, timestamp]
    placeholders = ", ".join(["?"] * len(columns))
    cursor = conn.execute(f"INSERT INTO payment_requests ({', '.join(columns)}) VALUES ({placeholders})", values)
    request_id = int(cursor.lastrowid)
    if payload.get("copied_from_request_id"):
        conn.execute(
            "UPDATE payment_requests SET payable_item_key = (SELECT payable_item_key FROM payment_requests WHERE id = ?) WHERE id = ?",
            (payload["copied_from_request_id"], request_id),
        )
    elif manual_entry and str(payload.get("dingding_id") or "").strip():
        # Reimports reuse the existing obligation's identity, including legacy
        # unkeyed records. Different installments receive independent stable keys.
        previous = conn.execute(
            """SELECT payable_item_key FROM payment_requests
               WHERE id != ? AND TRIM(COALESCE(dingding_id, '')) = ?
                 AND COALESCE(summary, '') = ? AND COALESCE(needed_payment_date, '') = ?
               ORDER BY id DESC LIMIT 1""",
            (request_id, str(payload["dingding_id"]).strip(), payload.get("summary") or "", payload.get("needed_payment_date") or ""),
        ).fetchone()
        item_key = previous["payable_item_key"] if previous else hashlib.sha256(
            json.dumps([str(payload["dingding_id"]).strip(), payload.get("summary") or "", payload.get("needed_payment_date") or ""], ensure_ascii=False).encode()
        ).hexdigest()
        conn.execute("UPDATE payment_requests SET payable_item_key = ? WHERE id = ?", (item_key, request_id))
    elif manual_entry:
        conn.execute("UPDATE payment_requests SET payable_item_key = ? WHERE id = ?", (uuid.uuid4().hex, request_id))
    register_batch_sheet(conn, batch_id, workbench_registered_sheet(payload.get("source_sheet"), payload.get("raw_extra_json")))
    if create_summary_payment and summary_paid_amount not in (None, "") and float(summary_paid_amount or 0) > 0:
        insert_payment_record_internal(
            conn,
            request_id,
            amount=summary_paid_amount,
            payment_date=summary_payment_date,
            payer=summary_payer,
            payment_account=summary_payment_account,
            bank_reference=None,
            remark="由导入汇总金额生成",
            source_type=summary_source_type,
            user_id=user_id,
            validate_total=True,
        )
    else:
        refresh_payment_summaries(conn, request_id, bump_version=False)
    persist_request_region(conn, request_id, actor_id=user_id)
    record_request_state(
        conn,
        request_id,
        event_type="request.rollover" if payload.get("copied_from_request_id") else "request.create",
        event_key=f"request:create:{request_id}",
        effective_at=timestamp,
        actor_id=user_id,
    )
    conn.execute(
        "UPDATE request_batches SET updated_at = ?, version = version + 1 WHERE id = ?",
        (timestamp, batch_id),
    )
    return request_id


def apply_expected_payment_account_write_source(
    data: Dict[str, Any],
    *,
    preserve_trusted_source: bool,
) -> Dict[str, Any]:
    result = dict(data)
    if "expected_payment_account" not in result:
        result.pop("expected_payment_account_source", None)
        return result
    value = str(result.get("expected_payment_account") or "").strip()
    result["expected_payment_account"] = value or None
    if not value:
        result["expected_payment_account_source"] = None
    elif (
        preserve_trusted_source
        and result.get("expected_payment_account_source")
        in VALID_EXPECTED_PAYMENT_ACCOUNT_SOURCES
    ):
        pass
    else:
        result["expected_payment_account_source"] = SOURCE_MANUAL
    return result


def prepare_new_request_currency(rows: list[Dict[str, Any]]) -> None:
    """Keep original-currency amounts; fill missing anchors before taking a write lock."""
    requested_date = date.today()
    missing: Dict[str, list[Dict[str, Any]]] = {}
    for row in rows:
        raw_currency = row.get("currency")
        currency = normalize_currency(raw_currency, default="CNY" if not raw_currency else None)
        if currency not in SUPPORTED_CURRENCIES:
            raise HTTPException(status_code=400, detail="仅支持 CNY、USD 和 MXN")
        row["currency"] = currency
        if currency != "CNY" and row.get("amount") not in (None, "") and row.get("fx_rate_cny_per_unit") in (None, ""):
            missing.setdefault(currency, []).append(row)
    if not missing:
        return
    try:
        rates = fetch_rates(requested_date, missing)
        for currency, items in missing.items():
            rate = rates[currency]
            for row in items:
                row.update(
                    fx_rate_cny_per_unit=rate["cny_per_unit"],
                    base_amount_cny=multiply_money(row["amount"], rate["cny_per_unit"]),
                    fx_rate_date=rate["requested_date"],
                    fx_rate_actual_date=rate["actual_date"],
                )
    except FxRateError as exc:
        raise HTTPException(status_code=400, detail=f"无法保存外币请款：{exc}。请补齐汇率后重试，原币金额未改动。") from exc


def normalize_request_payload(data: Dict[str, Any]) -> Dict[str, Any]:
    payload = {key: value for key, value in data.items() if key in REQUEST_WRITE_FIELDS}
    if "source_sheet" in payload:
        payload["source_sheet"] = canonical_sheet_name(payload["source_sheet"])
    if "raw_extra" in data and "raw_extra_json" not in payload:
        payload["raw_extra_json"] = json.dumps(data["raw_extra"], ensure_ascii=False, default=str)
    if "raw_extra_json" not in payload:
        payload["raw_extra_json"] = json.dumps({}, ensure_ascii=False)
    currency = normalize_currency(payload.get("currency"), default="CNY")
    if currency not in SUPPORTED_CURRENCIES:
        raise HTTPException(status_code=400, detail="仅支持 CNY、USD 和 MXN")
    payload["currency"] = currency
    if payload.get("amount") not in (None, ""):
        try:
            payload["amount"] = money(payload["amount"])
        except FxRateError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if not math.isfinite(payload["amount"]) or payload["amount"] < 0:
            raise HTTPException(status_code=400, detail="应付金额必须为非负有限数值")
        rate = payload.get("fx_rate_cny_per_unit")
        if currency == "CNY":
            payload["fx_rate_cny_per_unit"] = 1.0
            payload["base_amount_cny"] = payload["amount"]
        elif rate not in (None, ""):
            try:
                payload["fx_rate_cny_per_unit"] = float(rate)
                if not math.isfinite(float(rate)) or float(rate) <= 0:
                    raise ValueError("invalid rate")
                payload["base_amount_cny"] = money(
                    payload.get("base_amount_cny")
                    if payload.get("base_amount_cny") not in (None, "")
                    else multiply_money(payload["amount"], rate)
                )
            except (TypeError, ValueError, FxRateError) as exc:
                raise HTTPException(status_code=400, detail="外币汇率或人民币基准金额无效") from exc
        else:
            raise HTTPException(status_code=400, detail="外币请款必须包含汇率和人民币基准金额")
    normalize_request_business_fields(payload)
    if "content_hash" not in payload:
        payload["content_hash"] = content_hash(payload)
    return payload


def update_request_row(
    conn,
    request_id: int,
    data: Dict[str, Any],
    user_id: int,
    user_role: str = ROLE_GENERAL_MANAGER,
    *,
    expected_version: Optional[int] = None,
) -> bool:
    allowed = REQUEST_WRITE_FIELDS - {"content_hash"}
    payload = {key: value for key, value in data.items() if key in allowed}
    if "source_sheet" in payload:
        payload["source_sheet"] = canonical_sheet_name(payload["source_sheet"])
    if "raw_extra" in data:
        payload["raw_extra_json"] = json.dumps(data["raw_extra"], ensure_ascii=False, default=str)
    elif "raw_extra_json" in data:
        payload["raw_extra_json"] = data["raw_extra_json"]
    existing_row = conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
    if not existing_row:
        raise HTTPException(status_code=404, detail="请款记录不存在")
    existing = row_to_dict(existing_row)
    sheet_target = data.get("workbench_sheet_target")
    if sheet_target is not None:
        if user_role == ROLE_BUSINESS:
            raise HTTPException(status_code=403, detail="业务人员不能修改请款所属 Sheet")
        if sheet_target not in DINGTALK_WORKBENCH_SHEETS:
            raise HTTPException(status_code=400, detail="请选择已有的公司分组")
        raw_extra = existing.get("raw_extra")
        raw_extra = dict(raw_extra) if isinstance(raw_extra, dict) else {}
        raw_extra.pop("dingtalk_workbench_assignment", None)
        payload["source_sheet"] = sheet_target
        payload["raw_extra_json"] = json.dumps(raw_extra, ensure_ascii=False, default=str)
    if (
        "expected_payment_account" in payload
        and request_values_equal(
            str(payload.get("expected_payment_account") or "").strip() or None,
            existing.get("expected_payment_account"),
        )
    ):
        payload.pop("expected_payment_account", None)
        payload.pop("expected_payment_account_source", None)
    else:
        payload = apply_expected_payment_account_write_source(
            payload,
            preserve_trusted_source=False,
        )
    current_version = checked_expected_version(
        existing_row,
        expected_version,
        "payment_request",
        request_id,
    )
    if "currency" in payload:
        requested_currency = normalize_currency(payload.get("currency"), default="CNY")
        existing_currency = normalize_currency(existing.get("currency"), default="CNY")
        if requested_currency != existing_currency:
            raise HTTPException(status_code=400, detail="请使用币种换算功能修改货币类型")
        payload.pop("currency", None)
    for field in ("base_amount_cny", "fx_rate_cny_per_unit", "fx_rate_date", "fx_rate_actual_date"):
        payload.pop(field, None)
    # Full-form saves include source_sheet even when the user did not touch it.
    # A submitted Sheet is the user's explicit destination, including when an
    # applicant changes while keeping the currently selected Sheet.
    source_sheet_was_explicitly_changed = "source_sheet" in payload
    mapping_input = {**existing, **data}
    if "raw_extra" in data:
        mapping_input["raw_extra"] = data["raw_extra"]
    elif "raw_extra_json" in data:
        # Do not let the parsed raw_extra from the existing row mask a newly
        # submitted raw_extra_json value when comparing applicant identities.
        mapping_input.pop("raw_extra", None)
    else:
        mapping_input["raw_extra"] = existing.get("raw_extra") or {}
    applicant_identity_changed = (
        request_applicant_identity(mapping_input)
        != request_applicant_identity(existing)
    )
    if user_role != ROLE_BUSINESS and not source_sheet_was_explicitly_changed and applicant_identity_changed:
        mapped, mapping, _ = apply_employee_department_mapping(conn, mapping_input)
        if mapping:
            payload["source_sheet"] = canonical_sheet_name(mapped.get("source_sheet"))
            payload["raw_extra_json"] = json.dumps(mapped.get("raw_extra") or {}, ensure_ascii=False, default=str)
    reject_direct_payment_summary_changes(payload, existing)
    for field in DERIVED_PAYMENT_FIELDS:
        payload.pop(field, None)
    payload = enforce_request_field_permissions(payload, user_role, existing, creating=False)
    if not payload:
        return False
    if "amount" in payload:
        try:
            next_amount = round(float(payload["amount"]), 2) if payload["amount"] not in (None, "") else None
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="应付金额无效") from exc
        if request_values_equal(next_amount, existing.get("amount")):
            payload.pop("amount", None)
            next_amount = None
        if "amount" not in payload:
            next_amount = None
        else:
            paid_amount = float(
                conn.execute(
                    "SELECT COALESCE(SUM(amount), 0) AS amount FROM payment_records WHERE request_id = ?",
                    (request_id,),
                ).fetchone()["amount"]
                or 0
            )
            if next_amount is not None and paid_amount > next_amount + 0.000001:
                raise HTTPException(status_code=400, detail=f"应付金额不能低于累计已支付金额 {paid_amount:.2f}")
            if normalize_currency(existing.get("currency"), default="CNY") != "CNY":
                raise HTTPException(status_code=400, detail="外币应付金额请通过汇率确认功能调整")
            payload["base_amount_cny"] = next_amount
            payload["fx_rate_cny_per_unit"] = 1.0
    merged = {**existing, **payload}
    normalize_request_business_fields(merged)
    for key in (
        "general_manager_approval",
        "general_manager_approval_date",
        "general_manager_opinion",
        "remark",
    ):
        if key in payload or merged.get(key) != existing.get(key):
            payload[key] = merged.get(key)
    changed_payload = {
        key: value
        for key, value in payload.items()
        if not request_values_equal(value, existing.get(key))
    }
    if not changed_payload:
        return False
    changed_payload["updated_by"] = user_id
    changed_payload["updated_at"] = now_iso()
    columns = list(changed_payload.keys())
    cursor = conn.execute(
        f"""
        UPDATE payment_requests
        SET {', '.join(f'{col} = ?' for col in columns)}, version = version + 1
        WHERE id = ? AND version = ?
        """,
        [changed_payload[col] for col in columns] + [request_id, current_version],
    )
    if cursor.rowcount != 1:
        current = conn.execute("SELECT version FROM payment_requests WHERE id = ?", (request_id,)).fetchone()
        if not current:
            raise HTTPException(status_code=404, detail="请款记录不存在")
        raise_version_conflict("payment_request", request_id, int(current["version"] or 1))
    if sheet_target or "source_sheet" in changed_payload:
        register_batch_sheet(conn, int(existing["batch_id"]), workbench_registered_sheet(
            merged.get("source_sheet"), merged.get("raw_extra_json"),
        ))
    refresh_payment_summaries(conn, request_id, bump_version=False)
    persist_request_region(conn, request_id, actor_id=user_id)
    row = row_to_dict(conn.execute("SELECT * FROM payment_requests WHERE id = ?", (request_id,)).fetchone())
    conn.execute("UPDATE payment_requests SET content_hash = ? WHERE id = ?", (content_hash(row), request_id))
    record_request_state(
        conn,
        request_id,
        event_type="request.update",
        event_key=f"request:update:{request_id}:{current_version + 1}",
        actor_id=user_id,
    )
    return True


def import_excel_payment_details(
    conn,
    batch_id: int,
    details: list[Dict[str, Any]],
    user_id: int,
    imported_summaries: Dict[int, float],
) -> Dict[str, Any]:
    imported_ids: list[int] = []
    errors: list[Dict[str, Any]] = []
    warnings: list[Dict[str, Any]] = []
    skipped_duplicates = 0
    saved_vouchers = 0
    skipped_vouchers = 0

    for detail in details:
        source_row = detail.get("source_row")
        request = None
        if detail.get("request_id"):
            request = conn.execute(
                "SELECT * FROM payment_requests WHERE id = ? AND batch_id = ?",
                (detail["request_id"], batch_id),
            ).fetchone()
        if request is None:
            dingding_id = str(detail.get("dingding_id") or "").strip()
            source_sheet = canonical_sheet_name(detail.get("source_sheet"))
            if not dingding_id or not source_sheet:
                errors.append({"row": source_row, "message": "无法匹配请款：请款标识无效，且缺少钉钉单号或来源 Sheet"})
                continue
            matches = conn.execute(
                """
                SELECT * FROM payment_requests
                WHERE batch_id = ? AND dingding_id = ? AND source_sheet = ?
                ORDER BY id
                """,
                (batch_id, dingding_id, source_sheet),
            ).fetchall()
            if len(matches) != 1:
                message = "未找到匹配请款" if not matches else "匹配到多条请款"
                errors.append({"row": source_row, "message": f"{message}：{dingding_id} + {source_sheet}"})
                continue
            request = matches[0]

        request_id = int(request["id"])
        try:
            amount = payment_record_amount(detail.get("amount"))
            source_type = str(detail.get("source_type") or "excel_detail").strip() or "excel_detail"
            payment_date = normalize_payment_date(
                detail.get("payment_date"),
                required=source_type not in {"legacy_migration", "snapshot_legacy"},
            )
        except HTTPException as exc:
            errors.append({"row": source_row, "message": str(exc.detail)})
            continue

        duplicate = conn.execute(
            """
            SELECT id FROM payment_records
            WHERE request_id = ?
              AND COALESCE(payment_date, '') = COALESCE(?, '')
              AND ABS(amount - ?) < 0.000001
              AND COALESCE(bank_reference, '') = COALESCE(?, '')
              AND COALESCE(payer, '') = COALESCE(?, '')
            LIMIT 1
            """,
            (
                request_id,
                payment_date,
                amount,
                str(detail.get("bank_reference") or "").strip() or None,
                str(detail.get("payer") or "").strip() or None,
            ),
        ).fetchone()
        if duplicate:
            skipped_duplicates += 1
            warnings.append({"row": source_row, "message": f"重复付款明细已跳过（付款标识 {duplicate['id']}）"})
            continue
        try:
            payment_id = insert_payment_record_internal(
                conn,
                request_id,
                amount=amount,
                payment_date=payment_date,
                payer=detail.get("payer"),
                payment_account=detail.get("payment_account") or request["payment_account"],
                bank_reference=detail.get("bank_reference"),
                remark=detail.get("remark"),
                source_type=source_type,
                user_id=user_id,
            )
        except HTTPException as exc:
            errors.append({"row": source_row, "message": str(exc.detail)})
            continue
        row_saved, row_skipped = save_embedded_payment_vouchers(conn, batch_id, payment_id, detail, user_id)
        saved_vouchers += row_saved
        skipped_vouchers += row_skipped
        imported_ids.append(payment_id)
        inserted = conn.execute("SELECT * FROM payment_records WHERE id = ?", (payment_id,)).fetchone()
        write_audit(
            conn,
            user_id,
            "payment.import",
            "payment_record",
            payment_id,
            batch_id,
            new_value=row_to_dict(inserted),
            reason=f"Excel 付款明细第 {source_row} 行",
        )

    for request_id, summary_amount in imported_summaries.items():
        detail_total = float(
            conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS amount FROM payment_records WHERE request_id = ?",
                (request_id,),
            ).fetchone()["amount"]
            or 0
        )
        if abs(round(detail_total - summary_amount, 2)) > 0.000001:
            warnings.append(
                {
                    "request_id": request_id,
                    "message": f"主表累计已付 {summary_amount:.2f} 与付款明细合计 {detail_total:.2f} 不一致，已以付款明细为准",
                }
            )

    return {
        "rows": len(details),
        "imported": len(imported_ids),
        "payment_ids": imported_ids,
        "duplicates": skipped_duplicates,
        "errors": errors,
        "warnings": warnings,
        "saved_vouchers": saved_vouchers,
        "skipped_vouchers": skipped_vouchers,
    }


def duplicate_candidates(conn, batch_id: int, rows: list[Dict[str, Any]]) -> list[Dict[str, Any]]:
    duplicates = []
    for index, row in enumerate(rows, start=1):
        found = conn.execute(
            "SELECT id, dingding_id, amount, payee_name, source_sheet FROM payment_requests WHERE batch_id = ? AND content_hash = ?",
            (batch_id, row.get("content_hash")),
        ).fetchone()
        if found:
            incoming = {key: value for key, value in row.items() if not key.startswith("_")}
            duplicates.append({"import_index": index, "existing": row_to_dict(found), "incoming": incoming})
    return duplicates


def write_import_job(
    conn,
    kind: str,
    filename: str,
    status: str,
    batch_id: int,
    rows: list[Dict[str, Any]],
    duplicates: list[Dict[str, Any]],
    meta: Dict[str, Any],
    user_id: Optional[int],
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO import_jobs (
            kind, filename, status, total_rows, imported_rows, duplicate_rows,
            errors_json, mapping_json, batch_id, created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            kind,
            filename,
            status,
            len(rows),
            len(rows),
            len(duplicates),
            json.dumps(meta.get("errors", []), ensure_ascii=False, default=str),
            json.dumps(meta, ensure_ascii=False, default=str),
            batch_id,
            user_id,
            now_iso(),
        ),
    )
    return cursor.lastrowid


async def save_upload(file: UploadFile) -> Path:
    suffix = Path(file.filename or "upload.xlsx").suffix or ".xlsx"
    target = DATA_DIR / "uploads" / f"{now_iso().replace(':', '-')}-{Path(file.filename or 'upload').stem}{suffix}"
    with target.open("wb") as handle:
        shutil.copyfileobj(file.file, handle)
    return target


async def save_image_upload(file: UploadFile, batch_id: int) -> Dict[str, Any]:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in IMAGE_EXTENSIONS:
        raise HTTPException(status_code=400, detail="只支持 PNG、JPG、WEBP、GIF、BMP 图片")
    content_type = file.content_type or ""
    if content_type and not content_type.startswith("image/") and content_type != "application/octet-stream":
        raise HTTPException(status_code=400, detail="上传文件不是图片")
    content = await file.read(MAX_IMAGE_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="图片不能为空")
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="图片不能超过 12MB")
    mime_type = content_type if content_type.startswith("image/") else mimetypes.guess_type(file.filename or "")[0] or "application/octet-stream"
    return write_stream(io.BytesIO(content), mime_type=mime_type)


def save_dingtalk_attachment_file(
    attachment: Dict[str, Any],
    content: bytes,
    response_content_type: Optional[str],
) -> Dict[str, Any]:
    expected_size = attachment.get("file_size")
    if expected_size is not None and int(expected_size) > 0 and int(expected_size) != len(content):
        raise ExternalExpenseError(
            f"附件大小校验失败：来源 {int(expected_size)} 字节，实际 {len(content)} 字节"
        )
    original_name = Path(str(attachment.get("file_name") or "")).name.strip()
    if not original_name:
        original_name = f"钉钉附件-{attachment.get('attachment_id')}"
    file_type = str(attachment.get("file_type") or "").strip().lower().lstrip(".")
    if not Path(original_name).suffix and file_type:
        original_name = f"{original_name}.{file_type}"
    safe_name = "".join(
        "_" if character in {'/', '\\'} or ord(character) < 32 else character
        for character in original_name
    ).strip(" .")
    if not safe_name:
        safe_name = f"钉钉附件-{attachment.get('attachment_id')}"
    if len(safe_name) > 180:
        suffix = Path(safe_name).suffix[:20]
        safe_name = f"{Path(safe_name).stem[:150]}{suffix}"
    source_file_id = str(attachment.get("file_id") or "").strip()
    if not source_file_id:
        raise ExternalExpenseError("附件缺少来源标识")
    suffix = Path(original_name).suffix.lower()
    header_type = str(response_content_type or "").split(";", 1)[0].strip()
    guessed_type = mimetypes.guess_type(original_name)[0]
    mime_type = (
        guessed_type
        if not header_type or header_type == "application/octet-stream"
        else header_type
    ) or "application/octet-stream"
    staged = write_stream(io.BytesIO(content), mime_type=mime_type)
    return {
        **staged,
        "relative_path": staged["storage_path"],
        "file_size": staged["size_bytes"],
        "attachment_type": "image" if suffix in IMAGE_EXTENSIONS or mime_type.startswith("image/") else "file",
    }


async def save_payment_voucher_upload(file: UploadFile, batch_id: int, payment_id: int) -> Dict[str, Any]:
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in PAYMENT_VOUCHER_EXTENSIONS:
        raise HTTPException(status_code=400, detail="付款凭证只支持图片或 PDF")
    content_type = file.content_type or ""
    expected_pdf = suffix == ".pdf"
    if content_type and content_type != "application/octet-stream":
        if expected_pdf and content_type != "application/pdf":
            raise HTTPException(status_code=400, detail="上传文件不是 PDF")
        if not expected_pdf and not content_type.startswith("image/"):
            raise HTTPException(status_code=400, detail="上传文件不是图片")
    content = await file.read(MAX_IMAGE_BYTES + 1)
    if not content:
        raise HTTPException(status_code=400, detail="付款凭证不能为空")
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=400, detail="付款凭证不能超过 12MB")
    mime_type = "application/pdf" if expected_pdf else (content_type if content_type.startswith("image/") else mimetypes.guess_type(file.filename or "")[0] or "application/octet-stream")
    return write_stream(io.BytesIO(content), mime_type=mime_type)


def resolve_data_file(relative_path: str) -> Path:
    root = DATA_DIR.resolve()
    target = (DATA_DIR / relative_path).resolve()
    if target != root and root not in target.parents:
        raise HTTPException(status_code=400, detail="附件路径无效")
    return target


def delete_attachment_file_if_unused(conn, attachment: Dict[str, Any]) -> None:
    if attachment.get("file_object_id"):
        # 内容对象可能仍被其他请款、付款凭证或快照引用。
        # 线上清理由专用迁移工具在完整扫描后执行。
        return
    file_path = attachment.get("file_path")
    if not file_path:
        return
    delete_file_if_unreferenced(conn, file_path, attachment["id"])


def delete_payment_voucher_file_if_unused(conn, voucher: Dict[str, Any]) -> None:
    if voucher.get("file_object_id"):
        return
    file_path = voucher.get("file_path")
    if file_path:
        delete_file_if_unreferenced(conn, file_path)


def delete_file_if_unreferenced(conn, file_path: str, excluding_attachment_id: Optional[int] = None) -> None:
    if excluding_attachment_id is None:
        remaining = conn.execute(
            "SELECT COUNT(*) AS count FROM attachment_links WHERE file_path = ?",
            (file_path,),
        ).fetchone()["count"]
    else:
        remaining = conn.execute(
            "SELECT COUNT(*) AS count FROM attachment_links WHERE file_path = ? AND id != ?",
            (file_path, excluding_attachment_id),
        ).fetchone()["count"]
    voucher_remaining = conn.execute(
        "SELECT COUNT(*) AS count FROM payment_vouchers WHERE file_path = ?",
        (file_path,),
    ).fetchone()["count"]
    if remaining or voucher_remaining:
        return
    path = resolve_data_file(file_path)
    if path.exists():
        path.unlink()


dist_dir = ROOT_DIR / "frontend" / "dist"
if dist_dir.exists():
    def frontend_response(path: Path) -> Response:
        root = dist_dir.resolve()
        target = path.resolve()
        if target != root and root not in target.parents:
            raise HTTPException(status_code=404, detail="文件不存在")
        if not target.is_file():
            raise HTTPException(status_code=404, detail="文件不存在")
        media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return Response(content=target.read_bytes(), media_type=media_type)

    @app.get("/assets/{asset_path:path}", include_in_schema=False)
    def frontend_asset(asset_path: str) -> Response:
        return frontend_response(dist_dir / "assets" / asset_path)

    @app.get("/{full_path:path}", include_in_schema=False)
    def frontend_app(full_path: str) -> Response:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not Found")
        candidate = dist_dir / full_path
        if full_path and candidate.is_file():
            return frontend_response(candidate)
        return frontend_response(dist_dir / "index.html")
