import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";
import ts from "typescript";

const helperUrl = new URL("../src/paymentStatus.ts", import.meta.url);
const helpers = existsSync(helperUrl)
  ? await import(`data:text/javascript;base64,${Buffer.from(ts.transpileModule(readFileSync(helperUrl, "utf8"), {
    compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
  }).outputText).toString("base64")}`)
  : null;

const refused = { payment_status: "拒绝付款", finance_review: "未付款", amount: 100, paid_amount: 0, pending_amount: 100 };
const held = {
  finance_review: "部分付款", payment_status: "部分付款", currency: "USD", fx_rate_cny_per_unit: 7,
  amount: 100, paid_amount: 20, pending_amount: 80, dingtalk_review_pending: true,
  dingtalk_payment_review_reason: "评论金额与当前待付款金额不一致", dingtalk_payment_review_key: "current-evidence",
};

test("recent ledger updates distinguish partial and full payment by Shanghai calendar day", () => {
  const now = new Date("2026-12-10T16:00:00Z");
  const evidence = { last_payment_registered_at: "2026-12-05T09:30:00", actual_payment_date: "2026-11-15" };
  assert.equal(helpers.recentPaymentKind({ ...evidence, finance_review: "部分付款" }, now), "partial");
  assert.equal(helpers.recentPaymentKind({ ...evidence, finance_review: "已付款" }, now), "paid");
  assert.equal(helpers.recentPaymentKind({ ...evidence, finance_review: "未付款" }, now), null);
  assert.equal(helpers.recentPaymentKind({ ...evidence, finance_review: "已付款", last_payment_registered_at: "2026-12-04T23:59:59" }, now), null);
  assert.equal(helpers.recentPaymentKind({ ...evidence, finance_review: "已付款", last_payment_registered_at: "2026-12-12T09:00:00" }, now), null);
});

test("recent payment filter and colors leave confirmed payments out of the reminder", () => {
  const paid = {finance_review: "已付款", last_payment_registered_at: "2026-12-10T09:00:00", recent_payment_review_pending: true};
  const confirmed = {...paid, recent_payment_review_pending: false};
  assert.equal(helpers.matchesPaymentStatusFilter(paid, "近期付款"), true);
  assert.equal(helpers.matchesPaymentStatusFilter(confirmed, "近期付款"), false);
  assert.equal(helpers.recentPaymentKind(confirmed, new Date("2026-12-11T05:00:00Z")), null);
  assert.equal(helpers.matchesPaymentStatusFilter(confirmed, "已付款"), true);
});

test("a refused request is complete while its financial facts remain unpaid", () => {
  assert.ok(helpers, "payment status helpers should exist");
  assert.equal(helpers.requestPaymentStatus(refused), "拒绝付款");
  assert.equal(helpers.requestIsCompleted(refused), true);
  assert.equal(helpers.requestOutstandingAmount(refused), 0);
  assert.equal(refused.paid_amount, 0);
  assert.equal(refused.pending_amount, 100);
});

test("refused requests have their own filter and do not enter payable or pending-approval filters", () => {
  assert.ok(helpers, "payment status helpers should exist");
  for (const filter of ["未付款", "部分付款", "已付款"]) {
    assert.equal(helpers.matchesPaymentStatusFilter(refused, filter), false);
  }
  assert.equal(helpers.matchesPaymentStatusFilter(refused, "拒绝付款"), true);
  assert.equal(helpers.matchesPaymentStatusFilter(refused, "已完成"), true);
  assert.equal(helpers.matchesPaymentStatusFilter(refused, ""), true);
  assert.equal(helpers.requestCanAddPayment(refused), false);
  assert.equal(helpers.requestIsCompleted({ ...refused, finance_review: "部分付款", paid_amount: 50 }), true);
});

test("completion counts include paid and refused requests without counting refusal as paid", () => {
  assert.ok(helpers, "payment status helpers should exist");
  const rows = [refused,
    { finance_review: "已付款", amount: 200, paid_amount: 200, pending_amount: 0 },
    { finance_review: "部分付款", amount: 100, paid_amount: 20, pending_amount: 80 },
    { finance_review: "未付款", amount: 100, pending_amount: 100 },
  ];
  assert.deepEqual(helpers.paymentStatusCounts(rows), { paid: 1, partial: 1, unpaid: 1, review: 0, refused: 1, completed: 2, total: 4 });
  assert.equal(helpers.requestOutstandingAmount(rows[2]), 80);
  assert.equal(helpers.requestCanAddPayment(rows[2]), true);
  assert.equal(helpers.matchesPaymentStatusFilter(rows[2], "已完成"), false);
});

const appSource = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const appAst = ts.createSourceFile("App.tsx", appSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
const names = ["rowMatchesFilters", "requestAmountCny", "requestFxRate", "currencyCode", "roundMoney", "optionalNumber", "currencySubtotals", "cellDisplayValue"];
const extracted = appAst.statements.filter((node) => ts.isFunctionDeclaration(node) && names.includes(node.name?.text))
  .map((node) => node.getText(appAst)).join("\n");
const fixtureCode = `${readFileSync(helperUrl, "utf8")}\nconst ALL_SHEET = "__all__";\nconst GENERAL_MANAGER_EMPTY_FILTER = "__empty_general_manager_approval__";\n${extracted}\nexport { rowMatchesFilters, currencySubtotals, requestAmountCny, cellDisplayValue };`;
const workbench = await import(`data:text/javascript;base64,${Buffer.from(ts.transpileModule(fixtureCode, {
  compilerOptions: { module: ts.ModuleKind.ES2022, target: ts.ScriptTarget.ES2022 },
}).outputText).toString("base64")}`);

test("workbench filters show refusal as completed and exclude it from unpaid and pending approval", () => {
  const filters = { q: "", payment_account: "", invoice_status: "", pending_amount_min: "", pending_amount_max: "", finance_review: "", general_manager_approval: "", execution_region: "" };
  assert.equal(workbench.rowMatchesFilters(refused, { ...filters, finance_review: "未付款" }, "__all__"), false);
  assert.equal(workbench.rowMatchesFilters(refused, { ...filters, finance_review: "已完成" }, "__all__"), true);
  assert.equal(workbench.rowMatchesFilters(refused, { ...filters, finance_review: "拒绝付款" }, "__all__"), true);
  assert.equal(workbench.rowMatchesFilters(refused, { ...filters, general_manager_approval: "__empty_general_manager_approval__" }, "__all__"), false);
  assert.equal(workbench.rowMatchesFilters(refused, filters, "__all__"), true);
});

test("workbench currency subtotals exclude refused outstanding amounts but retain financial facts", () => {
  const row = { ...refused, currency: "USD", fx_rate_cny_per_unit: 7, base_amount_cny: 700, paid_amount: 20 };
  assert.equal(workbench.requestAmountCny(row, "pending_amount"), 0);
  assert.equal(workbench.requestAmountCny(row, "paid_amount"), 140);
  assert.deepEqual(workbench.currencySubtotals([row]), [{ currency: "USD", amount: 100, paid_amount: 20, pending_amount: 0 }]);
});

test("a payment review remains visible and distinct while finance can still register the ledger balance", () => {
  const ordinary = { finance_review: "未付款", pending_amount: 30, dingtalk_review_pending: true };
  assert.equal(helpers.requestPaymentStatus(ordinary), "未付款");
  assert.equal(helpers.requestPaymentStatus(held), "付款待核对");
  assert.equal(helpers.requestIsCompleted(held), false);
  assert.equal(helpers.requestOutstandingAmount(held), 80);
  assert.equal(helpers.requestCanAddPayment(held), true);
  assert.equal(helpers.requestPaymentStatus({ ...held, payment_status: "拒绝付款" }), "拒绝付款");
  assert.deepEqual(helpers.paymentStatusCounts([ordinary, held, refused]), {
    paid: 0, partial: 0, unpaid: 1, review: 1, refused: 1, completed: 1, total: 3,
  });
});

test("workbench filters and CNY and original-currency totals hold only the unverified balance", () => {
  const filters = { q: "", payment_account: "", invoice_status: "", pending_amount_min: "", pending_amount_max: "", finance_review: "", general_manager_approval: "", execution_region: "" };
  const matches = (extra) => workbench.rowMatchesFilters(held, { ...filters, ...extra }, "__all__");
  assert.equal(matches({}), true);
  assert.equal(matches({ finance_review: "付款待核对" }), true);
  for (const status of ["未付款", "部分付款", "已付款", "拒绝付款", "已完成"]) {
    assert.equal(matches({ finance_review: status }), false);
  }
  assert.equal(matches({ pending_amount_min: "1" }), false);
  assert.equal(matches({ general_manager_approval: "__empty_general_manager_approval__" }), true);
  assert.equal(workbench.requestAmountCny(held, "pending_amount"), 0);
  assert.equal(workbench.cellDisplayValue(held, { key: "pending_amount" }), "0");
  assert.equal(workbench.requestAmountCny(held, "paid_amount"), 140);
  const clear = { ...held, dingtalk_payment_review_reason: null, dingtalk_review_pending: false };
  assert.equal(helpers.requestPaymentStatus(clear), "部分付款");
  assert.equal(workbench.requestAmountCny(clear, "pending_amount"), 560);
  assert.deepEqual(workbench.currencySubtotals([held, clear]), [{ currency: "USD", amount: 200, paid_amount: 40, pending_amount: 80 }]);
});

test("a review refresh preserves typed drawer edits and updates concurrent ledger changes", () => {
  assert.equal(typeof helpers.withReviewedPaymentFields, "function");
  const original = { ...held, summary: "original", amount: 100, paid_amount: 0, pending_amount: 100, payment_count: 0, finance_review: "未付款" };
  const draft = { ...original, summary: "unsaved", amount: 120, pending_amount: 120 };
  const cleared = { ...original, dingtalk_payment_review_reason: null, dingtalk_payment_review_key: null, dingtalk_review_pending: false };
  const release = helpers.withReviewedPaymentFields(draft, cleared, original);
  assert.equal(release.summary, "unsaved");
  assert.equal(release.pending_amount, 120);
  assert.equal(helpers.requestPaymentStatus(release), "未付款");
  assert.equal(helpers.withReviewedPaymentFields({ ...draft, version: 1 }, { ...cleared, version: 1 }).pending_amount, 120);
  const fresh = { ...cleared, finance_review: "已付款", paid_amount: 100, pending_amount: 0, payment_count: 1 };
  const concurrent = helpers.withReviewedPaymentFields(draft, fresh, original);
  assert.equal(concurrent.summary, "unsaved");
  assert.equal(concurrent.amount, 120);
  assert.equal(concurrent.paid_amount, 100);
  assert.equal(concurrent.payment_count, 1);
  assert.equal(helpers.requestPaymentStatus(concurrent), "已付款");
  assert.equal(helpers.requestCanAddPayment(concurrent), false);
});
