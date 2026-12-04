import pytest

from backend.app.dingtalk_payment_review import confirmed_workflow_payment, workflow_payment_evidence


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
def test_explicit_payment_from_a_workflow_participant_does_not_require_media_or_a_finance_stage(comment):
    def claim(**fields):
        return event(comment, trusted=False, stage=BETWEEN, **fields)

    assert review(claim(attachments=[VOUCHER]))
    assert review(claim())
    assert review(event(comment, trusted=False, stage="部门主管审批"))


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
    assert review(event("已全部支付完毕", trusted=False))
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


def test_combined_transfer_requires_matching_local_scope_and_reconciled_amounts():
    comment = f"{OTHER}萌兴货款7500元 {APPROVAL}萌兴货款5100元 合并支付：12600元 本流程5100元货款支付完结[财务](275014473739954459)"
    def claim(text, **fields):
        return event(text, trusted=False, stage="付款+凭证（抄送或签审批人）后评论", **fields)

    assert review(claim(comment, images=[IMAGE], attachments=[VOUCHER]), amount=5100)
    assert review(claim(comment, images=[IMAGE]), amount=12600) is None
    assert review(claim(comment, images=[IMAGE]), amount=7500) is None
    assert review(claim(comment, images=[IMAGE]), amount=5100, currency="USD") is None
    assert review(claim(comment), amount=5100)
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
    assert review(event("见水单", trusted=False, attachments=[{"fileName": "付款水单填写说明.pdf"}])) is None
    assert review(event("付住房补贴=", images=[IMAGE])) is None


def test_separately_stated_local_settlement_confirms_exact_currency_without_media():
    comment = "本流程5100元货款支付完结"
    assert review(event(comment, trusted=False, images=[IMAGE]), amount=5100)
    assert review(event(comment, trusted=False), amount=5100)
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
    incidental = [event("同意付款"), event("已收到发票", attachments=[INVOICE]), event("请上传附件", trusted=False)]
    assert signature([*incidental, refreshed]) == reference
    assert signature([paid, event("已支付300元", active=0)]) == reference
    assert signature([paid, event("", attachments=[VOUCHER])]) != reference
    assert signature([dict(paid, attachments=[dict(VOUCHER, fileId="another-voucher")])]) != reference
    assert signature([paid, event("已支付300元")]) != reference
    assert signature([paid, event("已支付", trusted=False)]) != reference
    assert signature([paid, event("请付款", trusted=False)]) != reference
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


def confirm(*events, amount=300, currency="CNY", paid_amount=0):
    return confirmed_workflow_payment(
        events, approval_no=APPROVAL, amount=amount, currency=currency, paid_amount=paid_amount,
    )


@pytest.mark.parametrize("comment", [
    "本笔款项已实际付款", "已支付，请查收", "该笔已转账成功", "这笔款已经付清了", "本单已完成付款",
])
def test_unambiguous_participant_comment_provides_the_original_event_and_reason(comment):
    source = event(comment, trusted=False, stage="部门审批后评论", event_key="paid", operator_id="u-12",
                   operator_name="李明", event_time="2026-07-02T12:30:00+08:00")
    result = confirm(source)
    assert result is not None and result.event is source
    assert result.reason == review(source) and "财务" not in result.reason
    assert result.payment_date == "2026-07-02"


def test_real_transfer_event_and_stated_date_win_over_earlier_generic_and_later_invoice_notes():
    summary = event("已经付款", event_key="summary", event_time="2026-06-03T09:00:00+08:00")
    transfer = event("6月1日已付款", trusted=False, stage="流程评论", event_key="transfer",
                     event_time="2026-06-04T08:00:00+08:00")
    invoice = event("补充发票", event_key="invoice", event_time="2026-06-05", attachments=[INVOICE])
    for events in [(summary, transfer, invoice), (invoice, transfer, summary)]:
        result = confirm(*events)
        assert result.event is transfer and result.payment_date == "2026-06-01"


@pytest.mark.parametrize("comment,event_time,expected", [
    ("12月31日已付款", "2026-01-02T11:00:00+08:00", "2025-12-31"),
    ("2025-3-12已付款", "2026-03-20", "2025-03-12"),
    ("6月1日已付款", None, None),
    ("已付款", None, None),
    ("已付款", "unverified", None),
    ("已付款", "2026-06-01T23:30:00Z", "2026-06-02"),
])
def test_payment_date_uses_the_comment_or_its_source_time_with_no_current_day_default(comment, event_time, expected):
    assert confirm(event(comment, event_time=event_time)).payment_date == expected


@pytest.mark.parametrize("change", [
    {"result": "DISAGREE"}, {"result": "拒绝"}, {"event_type": "WITHDRAW_PROCESS_INSTANCE"},
    {"event_type": "PROCESS_CANCEL"}, {"comment": "更正：这笔实际上还没有打款"},
    {"comment": "这笔申请已驳回"}, {"comment": "已付过的那笔是另一张审批"},
    {"comment": "第一期已支付100元"}, {"comment": "本单已先付了100元"}, {"comment": "已付款100"},
    {"comment": "实际已支付了300美元"}, {"comment": "另一张审批已支付300元"},
    {"comment": "已支付，金额：500"}, {"comment": "已支付，币种：USD"}, {"comment": "这笔没有实际付款"},
    {"comment": "只打款一半"}, {"comment": "款项尚未汇款"}, {"comment": "银行拒付"},
    {"comment": "这笔分两笔支付，第一笔已经付了"}, {"comment": "实际是上一笔的付款"},
])
def test_other_comments_cannot_hide_a_conflict_rejection_or_withdrawal(change):
    paid = event("本单已付款", trusted=False, stage="评论", event_time="2026-05-01")
    later = dict(event("", event_time="2026-05-02"), **change)
    assert confirm(paid, later) is None and confirm(later, paid) is None
    assert confirm(dict(later, active=False), paid).event is paid


def test_expense_image_or_named_receipt_alone_cannot_confirm_payment():
    screenshot = dict(IMAGE, fileName="费用明细截图.png")
    assert confirm(event("费用截图", images=[screenshot]), event("", attachments=[VOUCHER])) is None
    assert confirm(event("付住房补贴300元", images=[screenshot])) is None
    assert confirm(event("本笔已支付", paid_by="cashier"), paid_amount=150) is None


def test_combined_and_first_instalment_identify_the_actual_transfer_event():
    group = event(f"{OTHER}货款7500元 {APPROVAL}货款5100元 合并支付12600元 本流程5100元货款支付完结",
                  trusted=False, event_key="combined", event_time="2026-08-04")
    assert confirm(event("已付款"), group, amount=5100).event is group
    plan = event("按季度分4次支付，每次2820元，共11280元", event_key="contract")
    transfer = event("5月9日已付款", attachments=[VOUCHER], event_key="transfer", event_time="2026-05-12")
    first = event("第一期支付2820元，付款后已开票", event_key="invoice", event_time="2026-07-01")
    result = confirm(plan, transfer, first, amount=2820)
    assert result.event is transfer and result.payment_date == "2026-05-09"
    assert confirm(plan, transfer, first, amount=11280) is None


def test_first_instalment_with_an_explicit_paid_amount_confirms_only_its_own_period():
    plan = event("共分4次支付，每期300元")
    first = event("第一期已支付300元", trusted=False, stage="流程评论", event_key="first", event_time="2026-06-03")
    assert confirm(plan, first).event is first
    assert confirm(plan, first, amount=1200) is None
    assert confirm(plan, first, event("第二期已支付300元")) is None


def test_conflicting_stated_payment_days_do_not_generate_a_single_undocumented_transfer():
    assert confirm(event("5月9日已付款，5月10日已付款", event_time="2026-06-01")) is None
    first = event("5月9日已付款", event_time="2026-06-01")
    assert confirm(first, event("5月10日已付款", event_time="2026-06-01")) is None
    assert confirm(first, dict(first, event_key="verified")).event["event_key"] == "verified"


@pytest.mark.parametrize("comment", ["5月9日可以支付", f"月结付款流程：{OTHER}", "按合同30%/40%/30%分批支付"])
def test_workflow_authorization_reference_or_payment_schedule_has_no_disbursement(comment):
    assert confirm(event(comment, trusted=False, images=[IMAGE], event_time="2026-05-10")) is None


@pytest.mark.parametrize("comment", ["这笔尚未付款", "请财务安排付款"])
def test_dated_pending_status_is_only_resolved_by_a_subsequent_payment(comment):
    pending = event(comment, event_time="2026-05-08T12:00:00+08:00")
    receipt = event("5月9日已付款", event_key="paid", event_time="2026-05-11T12:00:00+08:00")
    assert confirm(receipt, pending).event is receipt
    assert confirm(pending, receipt).event is receipt
    assert confirm(receipt, dict(pending, event_time="2026-05-12")) is None
    assert confirm(receipt, dict(pending, event_time="2026-05-10")) is None
    assert confirm(receipt, dict(pending, event_time=None)) is None


def test_replaced_receipt_points_at_the_corrected_confirmation():
    from backend.app.dingtalk_payment_review import confirmed_workflow_payment
    first = {**event("已支付1800元"), "event_key": "wrong-receipt", "event_time": "2026-12-03T14:00:00+08:00"}
    update = {**first, "event_key": "correct-receipt", "event_time": "2026-12-03T15:00:00+08:00",
              "comment": "已支付1800.00元，上面那个回单是越为智能的。", "images": [{"fileId":"correct-file"}]}
    def confirm(e):
        return confirmed_workflow_payment([first, e], approval_no=APPROVAL, amount=1800, currency="CNY")
    assert confirm(update).event is update
    assert confirm({**update, "images": [], "attachments":[]}) is None
    assert confirm({**update, "comment":"上面那个回单是越为智能的。", "images":[]}) is None


@pytest.mark.parametrize("correction", [
    "更正：实际支付了50元", "本单实付50元", "实付50美元", "银行撤单，请不要付款",
    "更正：实际付款金额为50元，请确认", "更正：本笔实付金额：100美元", "支付了50元",
    "更正：付款金额为50元", "请不要付款",
])
def test_actual_amount_or_bank_cancellation_overrides_generic_payment(correction):
    paid = event("已付款", event_time="2026-07-01")
    updated = event(correction, trusted=False, event_time="2026-07-02")
    assert confirm(paid, updated, amount=100) is None
    assert confirm(updated, paid, amount=100) is None
    assert confirm(paid, dict(updated, active=False), amount=100).event is paid


def test_reimbursement_waits_for_a_company_disbursement_after_the_employee_outlay():
    paid_at_merchant = event("我已付款", trusted=False, event_time="2026-07-01")
    expense = event("申请人已先行垫付100元，待公司报销", trusted=False, event_time="2026-07-02")
    assert confirm(paid_at_merchant, expense, amount=100) is None
    assert confirm(expense, event("已报销"), amount=100) is None
    reimbursement = event("本笔报销款已支付", event_time="2026-07-03")
    assert confirm(paid_at_merchant, expense, reimbursement, amount=100).event is reimbursement


def test_cashier_reimbursement_subject_and_accounting_payment_instruction_are_not_proof():
    assert confirm(event("付款后报销交通费100元", images=[IMAGE]), amount=100) is None
    assert confirm(event("付款时请核对报销费用100元", images=[IMAGE]), amount=100) is None
    assert confirm(event("星铭公户支付周雅慧13元", stage="会计审批"), amount=13) is None
    assert confirm(event("付交通费报销100元", images=[IMAGE]), amount=100)


def test_receipt_replacement_cannot_erase_a_correction_to_the_current_disbursed_amount():
    paid = event("已付款", event_time="2026-07-01")
    correction = event("已付款，上面那个回单是另一笔的但本单实付50元。", images=[IMAGE], event_time="2026-07-02")
    assert confirm(paid, correction, amount=100) is None
