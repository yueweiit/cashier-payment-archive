from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, replace
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .dingtalk_status import DINGTALK_EXPLICIT_REFUSAL_RESULTS
from .external_expenses import APPROVAL_REFERENCE_RE, DISALLOWED_APPROVAL_RESULT_RE, SHANGHAI_TZ
from .fx_rates import CURRENCY_ALIASES


_MENTION = re.compile(r"\[[^\]]*\]\(\d+\)")
_NUMBER = r"[+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_UNIT = r"人民币(?:元)?|墨西哥比索|比索|美[元金]|港[币元]|日[元圆]|欧元|英镑|澳元|加元|新台币|MX\$|US\$|D[ÓO]LARES?|PESOS?|[A-Z]{3}(?![A-Z])|元|[¥$€£]"
_MONEY = re.compile(
    rf"(?:(?P<prefix>{_UNIT})\s*(?P<first>{_NUMBER})\s*(?P<first_scale>[万千])?(?:\s*(?P<suffix>{_UNIT}))?"
    rf"|(?P<second>{_NUMBER})\s*(?P<second_scale>[万千])?\s*(?P<unit>{_UNIT}))",
    re.IGNORECASE,
)
_DATE = r"(?:(?:\d{2,4}年)?\d{1,2}月\d{1,2}[日号]?|\d{4}[-/.]\d{1,2}[-/.]\d{1,2})"
# Money in these clause patterns is replaced with = for an exact currency/amount match, ≠ otherwise.
_PAYMENT_VERB = r"(?:支付|付款|付清|付完|付|打款|转账|汇款|转款|转(?:至|入|到)?工资卡|结清)"
_DONE = re.compile(
    rf"(?:{_DATE}:?)?(?:上述|[本该这此](?:流程|审批单|单|笔|次))?(?:款项?|费用|货款|报销款)?(?:财务|出纳|我司|我)?"
    rf"(?:实际)?(?:已(?:经)?(?:于{_DATE})?(?:全部|全额|实际|完成)?{_PAYMENT_VERB}"
    r"(?:了)?[=≠]?(?:完毕|完结|完成|成功)?|(?:付款|支付|打款|转账|汇款)(?:完成|成功))(?:了)?"
)
_CASHIER_OUTLAY = re.compile(r"付(?!款[前后时]|[^,。;!?=≠]*(?:请|申请|审批|预计|计划|预算))[^,。;!?=≠]{0,36}(?:报销|费用?|补贴|货款|房租|租金):?[=≠]")
_PROOF_NOTE = re.compile(
    r"(?:请|烦请|敬请)?(?:查收|知悉)|(?:(?:可(?:以)?|请)?(?:查看|核对|查收|参见|详见|见)|附上?|补充|补传)?"
    r"(?:付款|支付|转账|银行|汇款)?(?:截图|水单|凭证|回单|附件|图)(?:如[上下图]|见附件|已上传)?"
)
_PAYMENT_STAGE = re.compile(r"出纳(?:付款|支付)|付款\s*(?:\+|及上传|节点|后评论)|^(?:付款|支付)$|cajero\s+paga|pago\s*\+\s*comprobante", re.I)
_CASHIER_APPROVAL_STAGE = re.compile(
    r"(?:(?:CN|中国)?出纳(?:审批|审核|确认|执行|支付|付款(?:及上传(?:明细|凭证))?)?"
    r"(?:cajer[oa](?:pagaycargadetalles)?)?|cajer[oa]|"
    r"付款\+凭证(?:pago\+comprobante)?|pago\+comprobante)(?:\(抄送或签审批人\))?",
    re.I,
)
_VOUCHER = re.compile(r"(?:付款|支付|转账|汇款|银行|电子)(?:电子)?(?:水单|回单|凭证|回执)|银行转账记录")
_EXPENSE_IMAGE = re.compile(r"发票|合同|(?:费用|报销)(?:明细|截图)")
_SUPERSEDED_RECEIPT = re.compile(r"(?:上面|之前|前面|先前|前一)(?:那?[张个份]|的)?(?:付款|银行)?(?:回单|水单|凭证)(?:是|属于|发错|贴错|传错)[^,。;!\n]*")
_CONTRADICTION = re.compile(
    rf"(?:未|没(?:有)?)(?:完成|实际|全额|全部)?(?:{_PAYMENT_VERB}|到账|成功)|待(?:付款|支付|付清)|"
    rf"部分(?:已)?(?:付款|支付)|一部分|尚欠|欠付|剩余|余款|尾款|首款|首付|预付[款金]|定金|订金|(?:仅|只|先)(?:已)?{_PAYMENT_VERB}|"
    r"退(?:款|汇|回|还|票|账)|冲正|冲销|撤销|撤回|作废|失败|付错|错付|误付|重复付|"
    rf"驳回|拒绝|拒付|撤单|止付|审批未通过|(?:取消|不要|请勿|暂停|暂缓|停止)(?:再)?{_PAYMENT_VERB}|"
    r"(?:客户|买方|对方).{0,12}(?:已(?:经|全部)?(?:付|支|转)|付款|支付|代付|垫付)"
)
_OTHER_REQUEST = re.compile(r"(?:另[一外]?|别的|其他|其它)(?:一?[张笔个份])?(?:审批|单据|请款|流程)|上一?[笔单]的?(?:付款|款项|转账)")
_PENDING_STATEMENT = re.compile(
    rf"(?:[本该这此](?:单|笔|次)(?:款项?)?)?(?:目前|当前|暂时)?"
    rf"(?:(?:尚|还)?(?:未|没(?:有)?)|待|(?:请|烦请|麻烦)(?:财务|出纳)?(?:尽快)?(?:安排)?)"
    rf"(?:实际|完成)?{_PAYMENT_VERB}[。!]*"
)
_REIMBURSEMENT_PENDING = re.compile(
    r"(?:等待|待|尚未|未|申请|请|需要)(?:由)?(?:公司|财务)?报销|"
    r"(?:申请人|员工|个人|本人|我)(?:已(?:经)?)?(?:先行?|自行)?(?:垫付|代垫|自付)"
)
_PAID_LANGUAGE = re.compile(rf"已(?:经)?(?:全部|全额|实际|完成)?{_PAYMENT_VERB}|(?:支付|付款|转账|打款|汇款)(?:完成|成功)")
_REPORTED_AMOUNT = re.compile(
    rf"(?:实付款?|实际(?:已(?:经)?)?{_PAYMENT_VERB}|{_PAYMENT_VERB}了|(?:更正|纠正|订正):?(?:本[单笔])?{_PAYMENT_VERB})"
    r"(?:了)?(?:金额)?(?:为|是)?:?([=≠]|[+-]?\d)"
)
_UNQUALIFIED_AMOUNT = re.compile(rf"{_PAYMENT_VERB}(?:了)?[:：]?[+-]?\d")
_CASHIER_PAYMENT_AMOUNT = re.compile(rf"已(?:经)?{_PAYMENT_VERB}(?:了)?:?(?P<amount>{_NUMBER})[。!]?")
_UNCERTAIN = re.compile(r"[?？]|是否|尚未确认|假如|如(?:果|已|本|该)|若|(?:计划|预计|准备|拟|将要|将于|申请|同意).{0,10}(?:付|支付)|(?:请|待)确认(?:.*已)?")
_COMBINED = re.compile(r"合并|合付|并付|一(?:并|起)(?:付|支付)")
_LOCAL_CLOSE = re.compile(r"本(?:流程|单|审批单)([=≠])(?:货款|款项|费用)?(?:已)?(?:支付|付款)(?:完结|完成|完毕|结清)")
_INSTALMENT = re.compile(
    r"分期|分[一二两三四五六七八九十\d]+[次笔批]|分批(?:付|支)|每(?:次|期)|第[一二三四五六七八九十\d]+期|"
    r"(?:每|按)(?:个?月|年|季(?:度)?)(?:分|付|支)|(?:月|季)付"
)
_EACH = re.compile(r"每(?:次|期)(?:支付|付款)?([=≠])")
_ORDINAL = re.compile(r"第([一二三四五六七八九十\d]+)期")
_FIRST_PAID = re.compile(r"第(?:一|1)期(?:(?:已(?:经)?(?:支付|付款)([=≠]))|(?:支付|付款)([=≠])[,;。]?付款后已开票)")
_REASONS = {
    "combined": "钉钉合并付款注明本单款项已付清，请核对合并付款回单",
    "local": "钉钉注明本单款项已付清并附凭证，请核对银行流水",
    "local_statement": "钉钉审批评论注明本单款项已付清，请核对银行流水",
    "outlay": "钉钉出纳付款备注与本单金额一致并附凭证，请核对银行流水",
    "voucher": "钉钉付款评论附有付款水单，请核对银行流水",
    "finance": "钉钉财务已确认付款，请核对银行流水",
    "participant": "钉钉审批评论确认本笔已付款，请核对银行流水",
    "first": "钉钉确认第一期已付，金额与本单一致，请核对该期银行流水",
    "first_voucher": "钉钉第一期付款与本单金额一致并有付款水单，请核对该期银行流水",
}


def _decimal(value):
    try:
        parsed = Decimal(str(value).replace(",", ""))
        return parsed if parsed.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _money(match):
    units = [unit.upper() for unit in (match["prefix"], match["suffix"], match["unit"]) if unit]
    # A bare dollar sign in a workflow could mean MXN as well as USD.
    aliases = {"元": "CNY", "¥": "CNY", "$": None}
    currencies = {aliases.get(unit, CURRENCY_ALIASES.get(unit)) for unit in units}
    scale = {"万": 10000, "千": 1000}.get(match["first_scale"] or match["second_scale"], 1)
    value = _decimal(match["first"] or match["second"]) * scale
    return value, currencies.pop() if len(currencies) == 1 else None


def _proof_media(event, field):
    media = event.get(field)
    keys = []
    for item in media if isinstance(media, (list, tuple)) else ():
        if isinstance(item, dict):
            name = str(item.get("fileName") or item.get("file_name") or item.get("name") or "")
            file_id = str(item.get("fileId") or item.get("file_id") or item.get("mediaId") or item.get("attachmentId") or "")
            has_image = file_id or item.get("url") or item.get("imageUrl") or item.get("downloadUrl")
        elif isinstance(item, str):
            name = item if field == "attachments" and "://" not in item else ""
            file_id = ""
            has_image = item.strip()
        else:
            continue
        if re.search(r"退款|退回|未付|待付|样[表本例]|示例|模板|申请|说明", name):
            continue
        if field == "attachments" and not _VOUCHER.search(name):
            continue
        if field == "images" and (not has_image or (_EXPENSE_IMAGE.search(name) and not _VOUCHER.search(name))):
            continue
        # URL-only images have no stable identity. Preserve their count across signed URL refreshes.
        keys.append((file_id if "://" not in file_id else "", name if "://" not in name else ""))
    return tuple(sorted(keys))


@dataclass(frozen=True)
class _Note:
    event: dict
    comment: str
    time: str
    trusted: bool
    payment_stage: bool
    refused: bool
    pending: bool
    can_confirm: bool
    vouchers: tuple
    images: tuple


def _notes(events):
    for event in events:
        if event.get("active", True) not in (True, 1, "1"):
            continue
        comment = _MENTION.sub("", unicodedata.normalize("NFKC", str(event.get("comment") or ""))).strip()
        stage = unicodedata.normalize("NFKC", str(event.get("stage_name") or ""))
        result = str(event.get("result") or "").strip().lower()
        kind = str(event.get("event_type") or "").strip().upper()
        refused = bool(result in DINGTALK_EXPLICIT_REFUSAL_RESULTS or DISALLOWED_APPROVAL_RESULT_RE.search(result)
                       or DISALLOWED_APPROVAL_RESULT_RE.search(kind) or "WITHDRAW" in kind)
        can_confirm = kind in {"", "ADD_REMARK", "EXECUTE_TASK_NORMAL"} and not _UNCERTAIN.search(comment)
        compact = re.sub(r"\s+", "", comment)
        pending = bool(_PENDING_STATEMENT.fullmatch(compact) or _REIMBURSEMENT_PENDING.search(compact))
        yield _Note(event, comment, str(event.get("payment_evidence_time", event.get("event_time")) or ""), event.get("trusted_finance") == 1,
                    bool(_PAYMENT_STAGE.search(stage)), refused, pending,
                    bool(can_confirm and not refused),
                    _proof_media(event, "attachments"), _proof_media(event, "images"))


def _marked_comment(comment, target=None):
    text = comment.replace("=", ":").replace("≠", "不等于")
    return _MONEY.sub(lambda m: "=" if target is None or _money(m) == target else "≠", text)


def _conflicting_reported_amount(compact):
    return any(value != "=" for value in _REPORTED_AMOUNT.findall(compact))


def _clauses(marked):
    for part in re.split(r"[,。;!\n]", APPROVAL_REFERENCE_RE.sub("", marked)):
        clause = re.sub(r"\s+", "", part)
        if clause:
            yield clause


def _statement_types(marked):
    kinds = set()
    for clause in _clauses(marked):
        if _DONE.fullmatch(clause):
            kinds.add("paid")
        elif _CASHIER_OUTLAY.fullmatch(clause):
            kinds.add("outlay")
        elif not _PROOF_NOTE.fullmatch(clause):
            kinds.add("other")
    return kinds


def _simple_reason(note, kinds):
    if "other" in kinds:
        return None
    if "paid" in kinds:
        if note.vouchers:
            return "voucher"
        return "finance" if note.trusted else "participant"
    if "outlay" in kinds and note.trusted and note.payment_stage and (note.vouchers or note.images):
        return "outlay"
    return None


def payment_review_event_signature(events):
    """Return JSON-serializable evidence for a finance decision, stable across routine workflow refreshes."""
    items = []
    for note in _notes(events):
        marked = _marked_comment(note.comment)
        kinds = _statement_types(marked)
        compact = re.sub(r"\s+", "", marked)
        specific = bool(_LOCAL_CLOSE.search(compact) or _COMBINED.search(note.comment))
        financial = bool(note.refused or note.pending or _CONTRADICTION.search(note.comment) or _INSTALMENT.search(note.comment)
                         or _REPORTED_AMOUNT.search(compact)
                         or (note.trusted and _CASHIER_PAYMENT_AMOUNT.fullmatch(compact))
                         or (note.can_confirm and (specific or _simple_reason(note, kinds))))
        if financial or note.vouchers:
            items.append((str(note.event.get("event_time") or ""), note.comment if financial else "", note.trusted, note.payment_stage,
                          note.vouchers, note.images if financial else ()))
    return sorted(items)


def _combined_matches(comment, marked, target, approval_no):
    local = list(_LOCAL_CLOSE.finditer(marked))
    if len(local) != 1 or local[0][1] != "=":
        return False
    tail = marked[local[0].end():]
    if any(not _PROOF_NOTE.fullmatch(part) for part in re.split(r"[,。;!]", tail) if part):
        return False
    # Reconcile an itemized transfer against its listed approvals and stated total.
    parts = _COMBINED.split(comment, maxsplit=1)
    if len(parts) == 1:
        return _LOCAL_CLOSE.fullmatch(marked) is not None
    before, after = parts
    allocations = {}
    refs = list(APPROVAL_REFERENCE_RE.finditer(before))
    totals = [_money(m) for m in _MONEY.finditer(re.split(r"本(?:流程|单|审批单)", after)[0])]
    if not refs:
        if APPROVAL_REFERENCE_RE.search(comment) or len(totals) > 1:
            return False
        return not totals or (totals[0][1] == target[1] and totals[0][0] >= target[0])
    for index, ref in enumerate(refs):
        stop = refs[index + 1].start() if index + 1 < len(refs) else len(before)
        values = [_money(m) for m in _MONEY.finditer(before[ref.end():stop])]
        if ref[0] in allocations or len(values) != 1 or values[0][1] != target[1] or values[0][0] <= 0:
            return False
        allocations[ref[0]] = values[0][0]
    return allocations.get(approval_no) == target[0] and (
        not totals or totals == [(sum(allocations.values()), target[1])]
    )


@dataclass(frozen=True)
class ConfirmedWorkflowPayment:
    event: dict
    reason: str
    payment_date: str | None


def _stated_day(value, source_day):
    numbers = [int(n) for n in re.findall(r"\d+", value)]
    month, day = numbers[-2:]
    if len(numbers) == 3:
        year = numbers[0] if numbers[0] >= 100 else 2000 + numbers[0]
    elif source_day:
        year = source_day.year - ((month, day) > (source_day.month, source_day.day))
    else:
        return None
    try:
        stated = date(year, month, day)
    except ValueError:
        return None
    return stated if not source_day or stated <= source_day else None


def _source_time(note):
    try:
        stamp = datetime.fromisoformat(note.time.replace("Z", "+00:00"))
        return stamp.astimezone(SHANGHAI_TZ) if stamp.tzinfo else stamp.replace(tzinfo=SHANGHAI_TZ)
    except (ValueError, OverflowError):
        return None


def _stated_payment_dates(note, source_day):
    stated = set()
    for clause in _clauses(_marked_comment(note.comment)):
        if _DONE.fullmatch(clause):
            stated.update(_stated_day(value, source_day) for value in re.findall(_DATE, clause))
    return stated


def _confirmation(candidates, pending_at, *, reason=None):
    """Prefer the dated transfer, then the earliest confirmation. Tie-break independently of refresh order."""
    choices = []
    stated_days = set()
    for kind, note in candidates:
        stamp = _source_time(note)
        source_day = stamp.date() if stamp else None
        stated = _stated_payment_dates(note, source_day)
        if pending_at and (not stamp or stamp <= pending_at or any(not day or day < pending_at.date() for day in stated)):
            continue
        stated_days.update(stated - {None})
        if len(stated) > 1 or len(stated_days) > 1:
            return None
        day = next(iter(stated), source_day)
        iso_day = day.isoformat() if day else None
        key = str(note.event.get("event_key") or "")
        priority = (day is None, not key, not stated, iso_day or "", note.time, not note.vouchers, not note.trusted,
                    key, note.comment)
        choices.append((priority, ConfirmedWorkflowPayment(note.event, _REASONS[reason or kind], iso_day)))
    return min(choices, key=lambda choice: choice[0])[1] if choices else None


def _is_cashier_stage(name) -> bool:
    text = unicodedata.normalize("NFKC", str(name or ""))
    return _CASHIER_APPROVAL_STAGE.fullmatch(re.sub(r"\s+", "", text)) is not None


def _cashier_approval_events(workflow: dict) -> tuple[dict, ...]:
    instance = workflow.get("process_instance_id")
    if not instance:
        return ()
    completed = {}
    for task in workflow.get("task_results") or []:
        assignees = task.get("assignee_ids") or []
        if (len(assignees) == 1 and task.get("activity_id") and task.get("status") in {"COMPLETED", "FINISHED"}
                and task.get("result") == "AGREE"):
            completed.setdefault(task["activity_id"], set()).add(assignees[0])
    approvals = tuple(
        event for event in (workflow.get("events") or [])
        if event.get("process_instance_id") == instance
        and event.get("event_type") == "EXECUTE_TASK_NORMAL"
        and event.get("result") == "AGREE"
        and event.get("operator_id") in completed.get(event.get("activity_id"), set())
        and _is_cashier_stage(event.get("stage_name"))
    )
    approved_activities = {event["activity_id"] for event in approvals}
    # A returned or restarted cashier task can coexist with an older approval in the timeline.
    if any(
        task.get("activity_id") in approved_activities or _is_cashier_stage(task.get("node_name"))
        for task in (workflow.get("current_tasks") or [])
    ):
        return ()
    return approvals


def cashier_approval_passed(workflow: dict) -> bool:
    return bool(_cashier_approval_events(workflow))


def confirmed_workflow_payment(
    events, *, approval_no, amount, currency, paid_amount=0, workflow=None, source=None,
) -> ConfirmedWorkflowPayment | None:
    """Return the source confirming full payment of this unpaid request in its identified workflow."""
    target = (_decimal(amount), CURRENCY_ALIASES.get(str(currency or "").strip().upper()))
    approval_no = str(approval_no or "").strip()
    if not approval_no or target[0] is None or target[0] <= 0 or not target[1] or _decimal(paid_amount) != 0:
        return None

    cashier_approvals = ()
    if (workflow and source and source.get("source_currency") == target[1]
            and source.get("currency_source") in {"approval_currency", "summary_text"}):
        cashier_approvals = _cashier_approval_events(workflow)
    candidates = []
    settlements = []
    first_transfers = []
    recurring = first_paid = False
    pending_at = None
    corrected_receipt = None
    each = set()
    for note in _notes(events):
        comment = note.comment
        if _SUPERSEDED_RECEIPT.search(comment):
            stamp = _source_time(note)
            original = re.sub(r"\s+", "", _marked_comment(comment, target))
            if not stamp or not note.can_confirm or not (note.vouchers or note.images) or _conflicting_reported_amount(original):
                return None
            if corrected_receipt is None or stamp > corrected_receipt[0]:
                corrected_receipt = (stamp, note.event)
            comment = _SUPERSEDED_RECEIPT.sub("", comment)
            note = replace(note, comment=comment)
        if note.refused:
            return None
        if note.pending:
            stamp = _source_time(note)
            if not stamp:
                return None
            pending_at = max(pending_at, stamp) if pending_at else stamp
            continue
        if _CONTRADICTION.search(comment):
            return None
        if not comment:
            continue
        if any(ordinal not in {"1", "一"} for ordinal in _ORDINAL.findall(comment)):
            return None
        recurring |= bool(_INSTALMENT.search(comment))
        marked = _marked_comment(comment, target)
        if note.trusted and any(note.event is approval for approval in cashier_approvals):
            bare_payment = _CASHIER_PAYMENT_AMOUNT.fullmatch(re.sub(r"\s+", "", comment))
            if bare_payment and _decimal(bare_payment["amount"]) == target[0]:
                marked = "已支付="
        compact = re.sub(r"\s+", "", marked)
        # A stated actual amount can disprove full payment even when the author asks finance to check it.
        # An itemized combined transfer reconciles each approval and its total separately below.
        combined = _COMBINED.search(comment)
        if (not combined or not note.can_confirm) and _conflicting_reported_amount(compact):
            return None
        if not note.can_confirm:
            continue

        if combined or _LOCAL_CLOSE.search(compact):
            if not _combined_matches(comment, compact, target, approval_no):
                return None
            if combined:
                kind = "combined"
            else:
                kind = "local" if note.vouchers or note.images else "local_statement"
            settlements.append((kind, note))
            continue
        if _OTHER_REQUEST.search(comment) or set(APPROVAL_REFERENCE_RE.findall(comment)) - {approval_no}:
            return None
        if _INSTALMENT.search(comment):
            each.update(_EACH.findall(compact))
            paid_markers = [a or b for a, b in _FIRST_PAID.findall(compact)]
            if "≠" in paid_markers:
                return None
            if "=" in paid_markers:
                first_paid = True
                direct = _FIRST_PAID.fullmatch(compact.rstrip(",。;!"))
                if direct and direct[1] == "=":
                    first_transfers.append(("first", note))
            continue

        kinds = _statement_types(marked)
        if "outlay" in kinds and "≠" in marked:
            return None
        if _PAID_LANGUAGE.search(compact) and (
            "≠" in marked or _UNQUALIFIED_AMOUNT.search(compact)
            or ("other" in kinds and re.search(r"金额|币种", compact))
        ):
            return None
        reason = _simple_reason(note, kinds)
        if reason:
            candidates.append((reason, note))
    if corrected_receipt:
        candidates = [pair for pair in candidates if pair[1].event is corrected_receipt[1]]
        settlements = [pair for pair in settlements if pair[1].event is corrected_receipt[1]]
        first_transfers = [pair for pair in first_transfers if pair[1].event is corrected_receipt[1]]
    if recurring:
        if not first_paid or each != {"="} or settlements:
            return None
        vouchers = [candidate for candidate in candidates if candidate[0] == "voucher"]
        return _confirmation(vouchers + first_transfers, pending_at, reason="first_voucher" if vouchers else "first")
    return _confirmation(settlements or candidates, pending_at)


def workflow_payment_evidence(events, *, approval_no, amount, currency, paid_amount=0) -> str | None:
    """Return a human-readable reason for existing review callers."""
    evidence = confirmed_workflow_payment(events, approval_no=approval_no, amount=amount,
                                         currency=currency, paid_amount=paid_amount)
    return evidence.reason if evidence else None


def confirmed_remaining_payment(events, *, approval_no, remaining, currency):
    """Corroborate an explicitly quantified balance payment against the whole workflow."""
    normalized = []
    originals = {}
    target = (_decimal(remaining), CURRENCY_ALIASES.get(str(currency or "").upper()))
    for event in events:
        comment = unicodedata.normalize("NFKC", str(event.get("comment") or "")).strip()
        if comment.startswith("另一笔") and approval_no not in comment:
            continue
        marked = _marked_comment(comment, target)
        # The existing finance workflow uses this wording when the invoice was paid by Yuewei.
        if event.get("trusted_finance") and re.fullmatch(r"发票金额\s*=\s*[,。]\s*悦为支付[。!]?", marked):
            event = {**event, "comment": "已支付" + _MONEY.search(comment)[0]}
        normalized.append(event)
        if set(_money(m) for m in _MONEY.finditer(str(event.get("comment") or ""))) == {target}:
            originals[event.get("event_key")] = True
    confirmation = confirmed_workflow_payment(normalized, approval_no=approval_no, amount=remaining, currency=currency)
    if confirmation and confirmation.event.get("event_key") in originals:
        return confirmation
    return None


def suggested_workflow_payment(events, *, approval_no, amount, currency, remaining, workflow, source):
    """Use a documented payment as an editable draft, including an explicitly reported partial amount."""
    balance = _decimal(remaining)
    if balance is None or balance <= 0:
        return None
    if balance == _decimal(amount):
        confirmation = confirmed_workflow_payment(events, approval_no=approval_no, amount=amount, currency=currency,
                                                  workflow=workflow, source=source)
    else:
        confirmation = confirmed_remaining_payment(events, approval_no=approval_no, remaining=remaining, currency=currency)
    if confirmation and confirmation.event.get("trusted_finance"):
        return balance, confirmation

    # A strictly stated partial amount can populate a form without qualifying for automatic posting.
    currency_code = CURRENCY_ALIASES.get(str(currency or "").upper())
    stated_amounts = set()
    for note in _notes(events):
        if not note.trusted or not note.can_confirm:
            continue
        amounts = list(_MONEY.finditer(note.comment))
        clause = re.sub(r"\s+", "", _marked_comment(note.comment)).rstrip("。!")
        if len(amounts) == 1 and _DONE.fullmatch(clause):
            value, unit = _money(amounts[0])
            if unit == currency_code and 0 < value <= balance and value.as_tuple().exponent >= -2:
                stated_amounts.add(value)
    if len(stated_amounts) != 1:
        return None
    value, = stated_amounts
    confirmation = confirmed_workflow_payment(events, approval_no=approval_no, amount=value, currency=currency)
    if confirmation and confirmation.event.get("trusted_finance"):
        return value, confirmation
    return None


def workflow_payment_evidence_key(event):
    """Keep the payment source stable when a workflow refresh relabels a comment's stage."""
    comment = " ".join(unicodedata.normalize("NFKC", str(event.get("comment") or "")).split())
    facts = [event.get(field) or "" for field in (
        "process_instance_id", "activity_id", "event_type", "operator_id", "event_time",
    )]
    return hashlib.sha256(json.dumps([*facts, comment], ensure_ascii=False).encode()).hexdigest()
