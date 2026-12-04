"""Project DingTalk reconciliation into the workbench without posting a payment."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
import sqlite3
from zoneinfo import ZoneInfo

from .db import erp_ownership_predicate
from .dingtalk_import_state import PAID_REVIEW_PREFIX
from .dingtalk_payment_review import payment_review_event_signature, workflow_payment_evidence
from .external_expenses import ALLOWED_APPROVAL_STATUSES, PROCESS_SOURCE_CODES, SOURCE_TABLES, approval_result_is_disallowed


REVIEW_ACTION = "dingtalk.payment_review_outstanding"


@dataclass(frozen=True)
class PaymentReview:
    reason: str
    key: str


def _json(value, default):
    try:
        decoded = json.loads(value or "null")
    except (ValueError, TypeError):
        return default
    return decoded if isinstance(decoded, type(default)) else default


def _cached_events(conn, ids):
    events = defaultdict(list)
    ids = sorted(ids)
    for offset in range(0, len(ids), 400):
        chunk = ids[offset:offset + 400]
        placeholders = ",".join("?" for _ in chunk)
        for row in conn.execute(f"""
            WITH RECURSIVE lineage(request_id, source_id) AS (
                SELECT id,id FROM payment_requests WHERE id IN ({placeholders})
                UNION
                SELECT l.request_id, parent.id FROM lineage l
                JOIN payment_requests child ON child.id=l.source_id
                JOIN payment_requests parent ON parent.id=child.copied_from_request_id
                WHERE TRIM(child.dingding_id)=TRIM(parent.dingding_id)
                  AND COALESCE(NULLIF(child.logical_request_id,0),child.id)=COALESCE(NULLIF(parent.logical_request_id,0),parent.id)
                  AND NOT EXISTS (SELECT 1 FROM dingtalk_workflow_events e WHERE e.request_id=child.id AND e.active=1)
            )
            SELECT l.request_id, e.process_instance_id, e.event_key, e.event_type, e.result, e.event_time, e.sequence_index,
                   e.stage_name, e.trusted_finance, e.comment, e.images_json, e.attachments_json
            FROM lineage l JOIN dingtalk_workflow_events e ON e.request_id=l.source_id AND e.active=1
            ORDER BY l.request_id,e.event_time,e.sequence_index,e.id""", chunk):
            event = dict(row)
            event["images"] = _json(event.pop("images_json"), [])
            event["attachments"] = _json(event.pop("attachments_json"), [])
            events[event["request_id"]].append(event)
    return events


def _events_for_request(source, no, cached, live):
    identities = {v for v in (source.get("process_instance_id"), source.get("workflow_process_instance_id")) if v}
    if len(identities) != 1:
        return []
    instance = identities.pop()
    if source.get("lookup_status") == "conflict" or (source.get("approval_no") or no) != no:
        return []
    if str(source.get("approval_status") or "").upper() == "TERMINATED" or approval_result_is_disallowed(source.get("approval_result")):
        return []
    if live:
        if len(live) != 1:
            return []
        workflow = live[0]
        if (workflow.get("process_instance_id") != instance or workflow.get("deleted_at") or workflow.get("ambiguous_instance_identity")
                or str(workflow.get("status") or "").upper() not in ALLOWED_APPROVAL_STATUSES
                or approval_result_is_disallowed(workflow.get("result"))
                or any(source.get(k) and workflow.get(k) and source[k] != workflow[k]
                       for k in ("corp_id", "process_code"))):
            return []
        events = workflow.get("events") or []
        if not isinstance(events, list) or any(not isinstance(e, dict) or e.get("process_instance_id") not in (None, "", instance) for e in events):
            return []
        if events:
            return events
    return [event for event in cached if event["process_instance_id"] == instance]


def payment_predates_request(row, source, workflow):
    """A first sync can discover a payment made before this ledger row existed."""
    events = _events_for_request(source, str(row["dingding_id"] or "").strip(), [], [workflow])
    if not events or row["paid_amount"]:
        return False
    def timestamp(value):
        try:
            at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            return at if at.tzinfo else at.replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        except ValueError:
            return None
    created = timestamp(row["created_at"])
    if not created:
        return False
    earlier = [e for e in events if (at := timestamp(e.get("event_time"))) and at < created]
    args = dict(approval_no=row["dingding_id"], amount=row["amount"], currency=row["currency"])
    return bool(earlier and workflow_payment_evidence(earlier, **args) and workflow_payment_evidence(events, **args))


def _outside_import_period(row, source):
    if not row["run_day"] or row["reviewed_at"]:
        return False
    try:
        applied = date.fromisoformat(str(source.get("application_date") or ""))
        end = min(date.fromisoformat(row["original_end"]), date.fromisoformat(row["run_day"]))
        return not date.fromisoformat(row["original_start"]) <= applied <= end
    except (TypeError, ValueError):
        return False


def _review_key(row, reason, events):
    identity = [row["root"], row["dingding_id"], row["amount"], row["currency"], row["paid_amount"],
                reason, payment_review_event_signature(events)]
    return hashlib.sha256(json.dumps(identity, ensure_ascii=False).encode()).hexdigest()


def payment_reviews(conn: sqlite3.Connection, batch_id=None, *, for_rollover=False, workflows=None):
    """Return actionable holds for draft rows (and archived sources being rolled)."""
    conditions = ["NULLIF(TRIM(p.dingding_id),'') IS NOT NULL"]
    params = []
    if batch_id is not None:
        conditions.append("p.batch_id=?")
        params.append(batch_id)
    if not for_rollover:
        conditions.append("b.status='draft'")
    data = conn.execute(f"""
        SELECT p.id, p.batch_id, p.copied_from_request_id, p.dingding_id, p.amount, p.currency,
               p.paid_amount, p.pending_amount, p.finance_review,
               CASE WHEN json_valid(p.raw_extra_json) THEN json_extract(p.raw_extra_json,'$.external_source') END AS source,
               COALESCE(NULLIF(p.logical_request_id,0),p.id) AS root, ob.start_date AS original_start, ob.end_date AS original_end,
               ir.run_day, ir.reviewed_at
        FROM payment_requests p JOIN request_batches b ON b.id=p.batch_id
        LEFT JOIN payment_requests original ON original.id=COALESCE(NULLIF(p.logical_request_id,0),p.id)
        LEFT JOIN request_batches ob ON ob.id=original.batch_id
        LEFT JOIN dingtalk_import_reviews ir ON ir.logical_request_id=COALESCE(NULLIF(p.logical_request_id,0),p.id)
        WHERE {' AND '.join(conditions)}""", params).fetchall()
    counts = Counter((row["batch_id"], row["dingding_id"].strip()) for row in data)
    candidates = [r for r in data if r["source"] and r["finance_review"] != "已付款" and (r["amount"] or 0) > 0
                  and (r["pending_amount"] is None or r["pending_amount"] > 0) and not r["paid_amount"]]
    if not candidates:
        return {}
    cached = _cached_events(conn, [r["id"] for r in candidates])
    # An explicit manual import resolves its source issue. Keep the observed
    # payment visible while the request is waiting for its first workflow sync.
    observed = {(r["source_type"], str(r["source_id"]), r["approval_no"]): r["reason"][len(PAID_REVIEW_PREFIX):]
                for r in conn.execute("SELECT source_type,source_id,approval_no,reason FROM dingtalk_import_issues WHERE reason LIKE ?",
                                      (PAID_REVIEW_PREFIX + "%",))}
    acknowledged = {row[0] for row in conn.execute(
        "SELECT json_extract(new_value_json, '$.payment_review_key') FROM audit_logs WHERE action=?", (REVIEW_ACTION,))}
    holds = {}
    for row in candidates:
        no = row["dingding_id"].strip()
        source = _json(row["source"], {})
        events = []
        reason = None
        if counts[row["batch_id"], no] == 1:
            events = _events_for_request(source, no, cached.get(row["id"], []),
                                         (workflows or {}).get(no))
            if events:
                reason = workflow_payment_evidence(events, approval_no=no, amount=row["amount"], currency=row["currency"],
                                                   paid_amount=row["paid_amount"] or 0)
            elif not cached.get(row["id"]) and not (workflows or {}).get(no) and source.get("lookup_status") != "conflict":
                kind = source.get("source_type") or next((k for k, table in SOURCE_TABLES.items()
                    if source.get("table") == table and (k not in PROCESS_SOURCE_CODES or source.get("process_code") == PROCESS_SOURCE_CODES[k])), None)
                reason = observed.get((kind, str(source.get("record_id") or source.get("source_id") or ""), no))
        if not reason and _outside_import_period(row, source):
            reason = f"申请日期 {source['application_date']} 不在原自动导入批次内，请核对是否仍需付款"
            events = []
        if reason:
            key = _review_key(row, reason, events)
            if key not in acknowledged:
                holds[row["id"]] = PaymentReview(reason, key)
    if holds:
        # Preserve ERP ownership even for a legacy row whose local root was replaced.
        ids = list(holds)
        for offset in range(0, len(ids), 400):
            chunk = ids[offset:offset+400]
            marks = ",".join("?" for _ in chunk)
            for erp in conn.execute(f"SELECT p.id FROM payment_requests p WHERE p.id IN ({marks}) AND {erp_ownership_predicate('p')}", chunk):
                holds.pop(erp[0])
    return holds


def prepare_payment_reviews(conn, batch_id=None):
    holds = payment_reviews(conn, batch_id)
    conn.create_function("workbench_payment_review", 1, holds.__contains__, deterministic=True)
    return holds
