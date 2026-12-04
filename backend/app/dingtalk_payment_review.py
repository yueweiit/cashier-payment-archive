from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from .dingtalk_status import DINGTALK_EXPLICIT_REFUSAL_RESULTS
from .external_expenses import APPROVAL_REFERENCE_RE, DISALLOWED_APPROVAL_RESULT_RE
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
_DONE = re.compile(
    rf"(?:{_DATE}:?)?(?:上述|该笔(?:款项)?|本(?:流程|单|笔|次)|这笔)?(?:财务|出纳|我司)?"
    r"(?:已(?:经)?(?:全部|全额)?(?:支付|付款|付清|付|打款|转账|汇款|转(?:至|入|到)?工资卡)"
    r"(?:[=≠])?(?:完毕|完结|完成|成功)?|(?:付款|支付|打款)完成|款(?:项)?已付(?:清)?)"
)
_CASHIER_OUTLAY = re.compile(r"付(?![^,。;!?=≠]*(?:申请|审批|预计|计划|预算))[^,。;!?=≠]{0,36}(?:报销|费用?|补贴|货款|房租|租金):?[=≠]")
_PROOF_NOTE = re.compile(
    r"(?:(?:可(?:以)?|请)?(?:查看|核对|查收|参见|详见|见)|附上?|补充|补传)?"
    r"(?:付款|支付|转账|银行|汇款)?(?:截图|水单|凭证|回单|附件|图)(?:如[上下图]|见附件|已上传)?"
)
_PAYMENT_STAGE = re.compile(r"出纳(?:付款|支付)|付款\s*(?:\+|及上传|节点|后评论)|^(?:付款|支付)$|cajero\s+paga|pago\s*\+\s*comprobante", re.I)
_VOUCHER = re.compile(r"(?:付款|支付|转账|汇款|银行|电子)(?:电子)?(?:水单|回单|凭证|回执)|银行转账记录")
_CONTRADICTION = re.compile(
    r"(?:未|没(?:有)?)(?:完成)?(?:付款|支付|付清|付|转账|打款|到账|成功)|待(?:付款|支付|付清)|"
    r"部分(?:已)?(?:付款|支付)|一部分|尚欠|欠付|剩余|余款|尾款|首款|首付|预付[款金]|定金|订金|(?:仅|只)(?:已)?(?:付|支付)|"
    r"退(?:款|汇|回|还|票|账)|冲正|冲销|撤销|撤回|作废|失败|付错|错付|误付|重复付|"
    r"(?:客户|买方|对方).{0,12}(?:已(?:经|全部)?(?:付|支|转)|付款|支付|代付|垫付)"
)
_UNCERTAIN = re.compile(r"[?？]|是否|尚未确认|假如|如(?:果|已|本|该)|若|(?:计划|预计|准备|拟|将要|将于|申请|同意).{0,10}(?:付|支付)|(?:请|待)确认(?:.*已)?")
_COMBINED = re.compile(r"合并|合付|并付|一(?:并|起)(?:付|支付)")
_LOCAL_CLOSE = re.compile(r"本(?:流程|单|审批单)([=≠])(?:货款|款项|费用)?(?:已)?(?:支付|付款)(?:完结|完成|完毕|结清)")
_INSTALMENT = re.compile(
    r"分期|分[一二三四五六七八九十\d]+次|每(?:次|期)|第[一二三四五六七八九十\d]+期|"
    r"(?:每|按)(?:个?月|年|季(?:度)?)(?:分|付|支)|(?:月|季)付"
)
_EACH = re.compile(r"每(?:次|期)(?:支付|付款)?([=≠])")
_ORDINAL = re.compile(r"第([一二三四五六七八九十\d]+)期")
_FIRST_PAID = re.compile(r"第(?:一|1)期(?:(?:已(?:经)?(?:支付|付款)([=≠]))|(?:支付|付款)([=≠])[,;。]?付款后已开票)")
_REASONS = {
    "combined": "钉钉合并付款注明本单款项已付清，请核对合并付款回单",
    "local": "钉钉注明本单款项已付清并附凭证，请核对银行流水",
    "outlay": "钉钉出纳付款备注与本单金额一致并附凭证，请核对银行流水",
    "voucher": "钉钉付款评论附有付款水单，请核对银行流水",
    "finance": "钉钉财务已确认付款，请核对银行流水",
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
        if field == "images" and (not has_image or (re.search(r"发票|合同", name) and not _VOUCHER.search(name))):
            continue
        # URL-only images have no stable identity. Preserve their count across signed URL refreshes.
        keys.append((file_id if "://" not in file_id else "", name if "://" not in name else ""))
    return tuple(sorted(keys))


@dataclass(frozen=True)
class _Note:
    comment: str
    time: str
    trusted: bool
    payment_stage: bool
    can_confirm: bool
    vouchers: tuple
    images: tuple


def _notes(events):
    for event in events:
        if event.get("active", True) not in (True, 1, "1"):
            continue
        comment = _MENTION.sub("", unicodedata.normalize("NFKC", str(event.get("comment") or ""))).strip()
        stage = unicodedata.normalize("NFKC", str(event.get("stage_name") or ""))
        result = str(event.get("result") or "").lower()
        kind = str(event.get("event_type") or "").upper()
        can_confirm = (kind in {"", "ADD_REMARK", "EXECUTE_TASK_NORMAL"} and not _UNCERTAIN.search(comment)
                       and result not in DINGTALK_EXPLICIT_REFUSAL_RESULTS and not DISALLOWED_APPROVAL_RESULT_RE.search(result))
        yield _Note(comment, str(event.get("event_time") or ""), event.get("trusted_finance") == 1,
                    bool(_PAYMENT_STAGE.search(stage)), can_confirm,
                    _proof_media(event, "attachments"), _proof_media(event, "images"))


def _marked_comment(comment, target=None):
    text = comment.replace("=", ":").replace("≠", "不等于")
    return _MONEY.sub(lambda m: "=" if target is None or _money(m) == target else "≠", text)


def _statement_types(marked):
    kinds = set()
    for part in re.split(r"[,。;!\n]", APPROVAL_REFERENCE_RE.sub("", marked)):
        clause = re.sub(r"\s+", "", part)
        if not clause:
            continue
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
    if "paid" in kinds and (note.trusted or (note.payment_stage and note.vouchers)):
        return "voucher" if note.vouchers else "finance"
    if "outlay" in kinds and note.trusted and note.payment_stage and (note.vouchers or note.images):
        return "outlay"
    return None


def payment_review_event_signature(events):
    """Return JSON-serializable evidence for a finance decision, stable across routine workflow refreshes."""
    items = []
    for note in _notes(events):
        marked = _marked_comment(note.comment)
        kinds = _statement_types(marked)
        specific = bool(_LOCAL_CLOSE.search(re.sub(r"\s+", "", marked)) or _COMBINED.search(note.comment))
        financial = bool(_CONTRADICTION.search(note.comment) or _INSTALMENT.search(note.comment)
                         or (note.can_confirm and (specific or _simple_reason(note, kinds))))
        if financial or note.vouchers:
            items.append((note.time, note.comment if financial else "", note.trusted, note.payment_stage,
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


def workflow_payment_evidence(events, *, approval_no, amount, currency, paid_amount=0) -> str | None:
    """Return a finance-review reason for an unpaid request with explicit workflow payment evidence."""
    target = (_decimal(amount), CURRENCY_ALIASES.get(str(currency or "").strip().upper()))
    approval_no = str(approval_no or "").strip()
    if not approval_no or target[0] is None or target[0] <= 0 or not target[1] or _decimal(paid_amount) != 0:
        return None

    reasons = set()
    recurring = first_paid = transfer_voucher = False
    each = set()
    for note in _notes(events):
        comment = note.comment
        if not comment:
            continue
        if _CONTRADICTION.search(comment):
            return None
        if any(ordinal not in {"1", "一"} for ordinal in _ORDINAL.findall(comment)):
            return None
        recurring |= bool(_INSTALMENT.search(comment))
        if not note.can_confirm:
            continue
        marked = _marked_comment(comment, target)
        compact = re.sub(r"\s+", "", marked)

        if _COMBINED.search(comment) or _LOCAL_CLOSE.search(compact):
            if not (note.payment_stage and (note.vouchers or note.images)
                    and _combined_matches(comment, compact, target, approval_no)):
                return None
            reasons.add("combined" if _COMBINED.search(comment) else "local")
            continue
        if set(APPROVAL_REFERENCE_RE.findall(comment)) - {approval_no}:
            return None
        if _INSTALMENT.search(comment):
            each.update(_EACH.findall(compact))
            paid_markers = [a or b for a, b in _FIRST_PAID.findall(compact)]
            if "≠" in paid_markers:
                return None
            if "=" in paid_markers:
                first_paid = True
            continue

        kinds = _statement_types(marked)
        if kinds & {"paid", "outlay"} and "≠" in marked:
            return None
        reason = _simple_reason(note, kinds)
        if reason:
            reasons.add(reason)
            transfer_voucher |= reason == "voucher"
    if recurring:
        if first_paid and each == {"="} and transfer_voucher:
            return "钉钉第一期付款与本单金额一致并有付款水单，请核对该期银行流水"
        return None
    return next((_REASONS[key] for key in _REASONS if key in reasons), None)
