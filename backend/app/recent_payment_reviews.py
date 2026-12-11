"""Shared confirmations for payment entries registered in the last seven calendar days."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import timedelta

from .db import erp_ownership_predicate
from .dingtalk_import_state import shanghai_today


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def pending_recent_payments(conn: sqlite3.Connection, batch_id: int, request_id: int | None = None):
    today = shanghai_today()
    start = (today - timedelta(days=6)).isoformat()
    end = (today + timedelta(days=1)).isoformat()
    conn.create_function("payment_review_digest", 1, digest, deterministic=True)
    return conn.execute(f"""
        WITH recent AS (
            SELECT pay.request_id, COALESCE(NULLIF(pay.root_payment_id,0),pay.id) AS payment_root_id,
                   COALESCE(original.created_at, CASE WHEN pay.source_type!='rollover' THEN pay.created_at END) AS registered_at,
                   payment_review_digest(json_array(request.currency, pay.amount, pay.payment_date,
                       pay.payer, pay.payment_account, pay.bank_reference, pay.remark)) AS fingerprint
            FROM payment_records pay JOIN payment_requests request ON request.id=pay.request_id
            LEFT JOIN payment_records original ON original.id=pay.root_payment_id AND original.source_type!='rollover'
            WHERE request.batch_id=? AND NOT {erp_ownership_predicate('request')}
              AND (? IS NULL OR pay.request_id=?)
        )
        SELECT recent.request_id, recent.payment_root_id, recent.fingerprint
        FROM recent LEFT JOIN recent_payment_review_receipts receipt
              ON receipt.payment_root_id=recent.payment_root_id AND receipt.fingerprint=recent.fingerprint
        WHERE recent.registered_at>=? AND recent.registered_at<? AND receipt.payment_root_id IS NULL
        ORDER BY recent.payment_root_id, recent.fingerprint
    """, (batch_id, request_id, request_id, start, end)).fetchall()


def prepare_recent_payment_filter(conn: sqlite3.Connection, batch_id: int) -> None:
    request_ids = {entry["request_id"] for entry in pending_recent_payments(conn, batch_id)}
    conn.create_function("recent_payment_needs_review", 1, request_ids.__contains__, deterministic=True)


def recent_payment_review_token(entries) -> str | None:
    if not entries:
        return None
    return digest(json.dumps([(entry["payment_root_id"], entry["fingerprint"]) for entry in entries]))
