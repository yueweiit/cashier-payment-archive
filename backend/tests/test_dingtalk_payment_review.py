import pytest

from backend.app.dingtalk_payment_review import workflow_payment_evidence


APPROVAL = "202607240702000260028"
OTHER = "202607230702000260024"
STAGE = "出纳付款及上传明细Cajero paga y carga detalles"
BETWEEN = "财务审批Aprobación financiera（抄送或签审批人） → 付款+凭证Pago+Comprobante 之间的评论"
IMAGE = {"url": "https://example.invalid/payment.png"}
VOUCHER = {"fileName": "付款水单1.png", "fileId": "file-1"}
INVOICE = {"fileName": "发票.pdf", "fileId": "file-2"}


def event(comment, *, trusted=True, stage=STAGE, **fields):
    return dict(comment=comment, trusted_finance=trusted, stage_name=stage,
                event_type="ADD_REMARK", **fields)


def review(*events, amount=300, currency="CNY", paid_amount=0):
    return workflow_payment_evidence(
        events, approval_no=APPROVAL, amount=amount, currency=currency, paid_amount=paid_amount,
    )


@pytest.mark.parametrize("comment,amount,currency", [
    ("已全部支付完毕", "313876.87", "CNY"),
    ("上述已支付，可查看付款凭证", 70000, "CNY"),
    ("已支付1000美金", 1000, "USD"),
    ("已支付 MXN 1,000.00", 1000, "MXN"),
    ("财务已付300元", 300, "CNY"),
    ("2026-8-7已支付300元[财务](275014473739954459)", 300, "CNY"),
])
def test_trusted_explicit_payment_in_the_requested_currency(comment, amount, currency):
    reason = review({"comment": comment, "trusted_finance": 1}, amount=amount, currency=currency)
    assert reason and "钉钉" in reason and "核对" in reason


@pytest.mark.parametrize("comment,amount", [
    ("付软件使用费报销：692.53元", "692.53"),
    ("付token费用78元", 78),
    ("付住房补贴300元", 300),
])
def test_cashier_disbursement_matches_amount_currency_and_receipt(comment, amount):
    assert review(event(comment, images=[IMAGE]), amount=amount)
    assert review(event(comment, images=[IMAGE]), amount=amount, currency="USD") is None
    assert review(event(comment, images=[IMAGE]), amount=500) is None
    assert review(event(comment, images=[]), amount=amount) is None
    assert review(event(comment, trusted=False, images=[IMAGE]), amount=amount) is None
    assert review(event(comment, stage="财务审批", images=[IMAGE]), amount=amount) is None


@pytest.mark.parametrize("comment", ["6月17日已转工资卡", "6月1日已付款"])
def test_non_finance_claim_requires_payment_stage_and_named_transfer_receipt(comment):
    def claim(**fields):
        return event(comment, trusted=False, stage=BETWEEN, **fields)

    assert review(claim(attachments=[VOUCHER]))
    assert review(claim(attachments=[INVOICE]), claim(images=[IMAGE])) is None
    assert review(claim(), event("", attachments=[VOUCHER])) is None
    assert review(event(comment, trusted=False, stage="部门主管审批", attachments=[VOUCHER])) is None


@pytest.mark.parametrize("comment", [
    "同意付款", "申请付款", "请在已付款后上传凭证", "如果已付款，请上传回单", "是否已支付？",
    "请确认是否已全部支付完毕", "6月1日未付款", "已审批，待财务支付", "计划明日付款",
    "客户已全部支付完毕", "客户已经付款300元", "款项由客户支付", "供应商已收客户货款",
    "已付150元，剩余150元未付", "已部分支付300元", "已支付300元，随后退款",
    "银行已冲正，已付款凭证作废", "已付款但未成功", "尚未确认已支付", "已支付300元？",
    "已支付1000美金", "已支付300美元", "已支付300日元", "已付款299", "已付 1 万元",
    "已支付300元，另已支付200元", "已支付300元，尾款另付", "两张申请合并付款，已支付",
    f"{OTHER} 已支付300元", "第一期预计支付300元，待执行", "付住房补贴申请300元",
    "付款申请费用300元", "已付300港元",
])
def test_incomplete_conflicting_or_unattributable_claims_stay_payable(comment):
    assert review(event(comment, images=[IMAGE], attachments=[VOUCHER])) is None


def test_evidence_needs_an_active_payment_statement_and_an_unpaid_request():
    assert review(event("", attachments=[VOUCHER]), event("同意", images=[IMAGE])) is None
    assert review(event("已全部支付完毕", active=0)) is None
    assert review(event("已全部支付完毕", result="REFUSE")) is None
    assert review(event("已全部支付完毕", trusted="false")) is None
    assert review(event("已全部支付完毕"), paid_amount=50) is None
    assert review(event("已全部支付完毕"), amount=0) is None
    assert review(event("已全部支付完毕"), currency="") is None
    assert review({}) is None


@pytest.mark.parametrize("contradiction", [
    "上笔转账被退回，款项尚未支付", "已支付100元", "剩余100元未付款", "财务更正：该笔并未付款",
])
def test_conflicting_events_cannot_be_masked_by_a_generic_confirmation(contradiction):
    complete = event("上述已支付，可查看付款凭证")
    conflict = event(contradiction)
    assert review(complete, conflict) is None
    assert review(conflict, complete) is None
    assert review(complete, dict(conflict, active=False))


def test_combined_transfer_requires_matching_local_scope_and_its_own_evidence():
    comment = f"{OTHER}萌兴货款7500元 {APPROVAL}萌兴货款5100元 合并支付：12600元 本流程5100元货款支付完结[财务](275014473739954459)"
    def claim(text, **fields):
        return event(text, trusted=False, stage="付款+凭证（抄送或签审批人）后评论", **fields)

    assert review(claim(comment, images=[IMAGE], attachments=[VOUCHER]), amount=5100)
    assert review(claim(comment, images=[IMAGE]), amount=12600) is None
    assert review(claim(comment, images=[IMAGE]), amount=7500) is None
    assert review(claim(comment, images=[IMAGE]), amount=5100, currency="USD") is None
    assert review(claim(comment), amount=5100) is None
    assert review(claim(comment.split("本流程")[0] + "支付完毕", images=[IMAGE]), amount=5100) is None
    assert review(claim(comment.replace("本流程", "另一流程"), images=[IMAGE]), amount=5100) is None
    assert review(claim(comment.replace("5100元货款支付完结", "5100元货款尚未支付完结"), images=[IMAGE]), amount=5100) is None
    assert review(claim(comment.replace(f"{APPROVAL}萌兴货款5100元", f"{APPROVAL}萌兴货款4100元"), images=[IMAGE]), amount=5100) is None
    assert review(claim(comment.replace(APPROVAL, OTHER), images=[IMAGE]), amount=5100) is None


def test_quarterly_rent_identifies_only_the_documented_paid_instalment():
    plan = event("付款备注：租赁费用3个月付一次，按季度分4次支付，每次2820元，共11280元。"
                 "租期是26/5/7-27/5/6，季度初支付本季度的月租费用")
    transfer = event("5月9日已付款", attachments=[VOUCHER])
    first = event("第一期支付2820元，付款后已开票", stage="财务审批后评论", attachments=[INVOICE])
    assert review(plan, transfer, first, amount=2820)
    assert review(first, plan, transfer, amount=2820)
    assert review(plan, transfer, first, amount=11280) is None
    assert review(plan, transfer, first, amount=2820, currency="MXN") is None
    assert review(plan, transfer, first, amount=2820, paid_amount=10) is None
    assert review(plan, transfer, amount=2820) is None
    assert review(plan, first, amount=2820) is None
    assert review(plan, transfer, event("第二期预计支付2820元"), amount=2820) is None
    assert review(plan, transfer, first, event("第二期支付2820元，付款后已开票"), amount=2820) is None
    assert review(plan, transfer, first, event("第一期已支付3000元"), amount=2820) is None
    assert review(plan, transfer, first, event("第二期预计支付2820元"), amount=2820) is None


@pytest.mark.parametrize("comment", [
    "已支付，实际尚欠300元", "已支付，客户代付的", "已支付，金额：500", "已支付，币种：USD",
    "已支付，原路退还", "已支付，系另一流程款项", "已支付，实际只是一部分",
])
def test_a_generic_paid_clause_does_not_override_qualifying_text(comment):
    assert review(event(comment)) is None


def test_recurring_schedule_and_subsequent_bank_return_keep_request_payable():
    assert review(event("合同总额11280元，按季度付款"), event("已付款", attachments=[VOUCHER]), amount=11280) is None
    assert review(event("已付款"), event("银行已退回转账", result="REFUSE")) is None


def test_no_paid_review_from_placeholder_or_unverified_receipt_media():
    assert review(event("付住房补贴300元", images="[]")) is None
    assert review(event("6月1日已付款", trusted=False, attachments=[{"fileName": "付款水单填写说明.pdf"}])) is None
    assert review(event("付住房补贴=", images=[IMAGE])) is None


def test_separately_stated_local_settlement_needs_proof_and_exact_currency():
    comment = "本流程5100元货款支付完结"
    assert review(event(comment, trusted=False, images=[IMAGE]), amount=5100)
    assert review(event(comment, trusted=False), amount=5100) is None
    assert review(event(comment, trusted=False, images=[IMAGE]), amount=5100, currency="MXN") is None


def test_combined_transfer_without_itemized_approvals_still_reconciles_total_and_local_scope():
    close = "本流程5100元货款支付完结"
    def documented(comment):
        return review(event(comment, trusted=False, images=[IMAGE]), amount=5100)

    assert documented(f"两笔合并支付12600元，{close}")
    assert documented(f"两笔合并支付1200元，{close}") is None
    assert documented(f"两笔合并支付12600美元，{close}") is None
    assert documented(f"两笔合并支付12600元，如{close}请告诉我") is None
    assert documented(f"两笔合并支付12600元，{close}是别的流程留言") is None


def test_only_material_payment_evidence_changes_the_finance_decision_signature():
    from backend.app.dingtalk_payment_review import payment_review_event_signature as signature

    paid = event("上述已支付，可查看付款凭证", event_time="2026-06-01T08:30:00+08:00",
                 images=[{"url": "https://example.invalid/temporary?signature=old"}], attachments=[VOUCHER])
    reference = signature([paid])
    assert reference
    refreshed = dict(paid, event_key="different-inferred-stage-key", stage_name="付款+凭证后评论",
                     images=[{"url": "https://example.invalid/another-temporary-url"}],
                     attachments=[dict(VOUCHER, downloadUrl="new-signed-url"), INVOICE])
    incidental = [event("同意付款"), event("已收到发票", attachments=[INVOICE]), event("已支付", trusted=False)]
    assert signature([*incidental, refreshed]) == reference
    assert signature([paid, event("已支付300元", active=0)]) == reference
    assert signature([paid, event("", attachments=[VOUCHER])]) != reference
    assert signature([dict(paid, attachments=[dict(VOUCHER, fileId="another-voucher")])]) != reference
    assert signature([paid, event("已支付300元")]) != reference
    supplementary = event("已支付100元，补充凭证", images=[IMAGE])
    assert review(supplementary, amount=100)
    assert signature([paid, supplementary]) != reference
    assert signature([paid, event("银行已退回转账")]) != reference
    assert signature([paid, event("每期300元，共分4期")]) != reference
    extra = event("已全部支付完毕", images=[IMAGE])
    assert signature([extra, paid]) == signature([paid, extra])


def test_newlines_and_reordered_confirmations_preserve_the_finance_reason():
    plain = event("上述已支付\n可查看付款凭证")
    transfer = event("6月1日已付款", trusted=False, stage=BETWEEN, attachments=[VOUCHER])
    assert review(plain)
    assert review(plain, transfer) == review(transfer, plain)
