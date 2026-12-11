import assert from "node:assert/strict";
import { before, after, test } from "node:test";
import { createServer } from "vite";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
let server, helpers, api, LanguageProvider, importIssueReasons, workbench;
before(async () => {
  server = await createServer({
    plugins: [{
      name: "test-workbench-views",
      enforce: "pre",
      transform(code, id) {
        if (id.endsWith("/frontend/src/App.tsx")) return code + "\nexport { EditablePaymentGrid, MobileRequestCardList };";
      },
    }],
    optimizeDeps: { noDiscovery: true, include: [] },
    server: { middlewareMode: true, hmr: false, watch: null },
  });
  helpers = await server.ssrLoadModule("/frontend/src/DingTalkAutoImport.tsx");
  workbench = await server.ssrLoadModule("/frontend/src/App.tsx");
  ({ api } = await server.ssrLoadModule("/frontend/src/api.ts"));
  ({ LanguageProvider, importIssueReasons } = await server.ssrLoadModule("/frontend/src/i18n.tsx"));
});
after(async () => server?.close());

function renderInLanguage(language, component, props) {
  const previous = globalThis.window;
  globalThis.window = { localStorage: { getItem: () => language } };
  try {
    return renderToStaticMarkup(createElement(LanguageProvider, null, createElement(component, props)));
  } finally {
    if (previous === undefined) delete globalThis.window; else globalThis.window = previous;
  }
}

test("the automatic import panel shows only current open issues and hides empty actions", () => {
  const batch = { id: 7, name: "当前批次", status: "draft" };
  const summary = { target_batch_id: 7, target_batch_name: batch.name, latest_import_day: null, open_issue_count: 2,
    latest_run: { run_day: "2026-12-04", status: "succeeded", imported_count: 0, issue_count: 44 } };
  const panel = (language, open) => renderInLanguage(language, helpers.DingtalkAutoImportPanel, {
    batch, data: { summary: { ...summary, open_issue_count: open } }, filter: "all", pendingCount: 0,
  });
  for (const language of ["zh", "es"]) {
    const withIssues = panel(language, 2);
    assert.doesNotMatch(withIssues, /44|当前批次/);
    assert.match(withIssues, language === "zh" ? /导入异常\s*2/ : /Incidencias\s*2/);
    assert.doesNotMatch(panel(language, 0), /导入异常|待财务核对|Incidencias|Pendientes de revisión/);
  }
  const waiting = renderInLanguage("es", helpers.DingtalkAutoImportPanel, {
    batch, data: { summary: { ...summary, latest_run: { ...summary.latest_run, status: "waiting", message: "等待钉钉中间表完成更新（运营支出、采购支出）" } } },
    filter: "all", pendingCount: 0,
  });
  assert.doesNotMatch(waiting, /等待|运营支出|采购支出/);
  assert.match(waiting, /Gastos operativos, Gastos de compras/);
});

test("separate issue reasons preserve punctuation within a single validation message", () => {
  const reference = "审批已拒绝、作废或终止，默认不导入";
  assert.deepEqual(importIssueReasons(reference + "、缺少钉钉单号"), [reference, "缺少钉钉单号"]);
});

test("desktop and mobile show the ledger status and reserve the hold reason for details", () => {
  const rows = [
    { finance_review: "已付款", payment_count: 1, paid_amount: 100 },
    { finance_review: "部分付款", payment_count: 1, paid_amount: 40 },
    { finance_review: "未付款", dingtalk_payment_review_reason: "评论金额与当前待付款金额不一致" },
    { finance_review: "未付款", payment_status: "拒绝付款" },
  ].map((row, i) => ({ ...row, id: i + 1, __localId: i + 1, summary: "测试", currency: "CNY", amount: 100 }));
  for (const language of ["zh", "es"]) {
    const props = { headerLanguage: language, rows, attachmentCounts: {}, selectedRows: [], columns: [],
      user: { role: "finance" }, dirtyCells: new Set(), deletedLocalIds: new Set(), canEditField: () => false };
    for (const view of [workbench.EditablePaymentGrid, workbench.MobileRequestCardList]) {
      const html = renderInLanguage(language, view, props);
      assert.doesNotMatch(html, /评论金额与当前待付款金额不一致<\/span>/);
      for (const status of language === "zh" ? ["已付款", "部分付款", "付款待核对", "拒绝付款"]
        : ["Pagado", "Pago parcial", "Pago pendiente de revisión", "Pago rechazado"]) {
        assert.match(html, new RegExp(`>${status}</button>`));
      }
    }
  }
});

test("the open issue list uses the batch shown on the workbench", async (context) => {
  let url;
  context.mock.method(globalThis, "fetch", async (input) => {
    url = new URL(input, "http://localhost");
    return new Response(JSON.stringify({ issues: [] }));
  });
  await api.dingtalkImportIssues(7);
  assert.equal(url.pathname, "/api/dingtalk-auto-import/issues");
  assert.equal(url.searchParams.get("batch_id"), "7");
});

test("unassigned approvals and explicit designation remain visible for an inferred draft", async (context) => {
  const batch = { id: 7, name: "本期", status: "draft", start_date: "2020-01-01", end_date: "2100-01-01" };
  const summary = { target_batch_id: 7, designated_batch_id: null, unassigned_count: 3, open_issue_count: 0 };
  for (const language of ["zh", "es"]) {
    const html = renderInLanguage(language, helpers.DingtalkAutoImportPanel, {
      batch, data: { summary }, filter: "all", pendingCount: 0,
    });
    assert.match(html, language === "zh" ? /待归批 3/ : /Sin lote 3/);
    assert.match(html, language === "zh" ? /设本批次为目标/ : /Usar este lote como destino/);
  }
  const urls = [];
  context.mock.method(globalThis, "fetch", async (input) => {
    urls.push(new URL(input, "http://localhost"));
    return new Response(JSON.stringify({ requests: [] }));
  });
  await api.dingtalkImportSummary(null);
  await api.dingtalkUnassignedRequests("202612071416000355458");
  assert.equal(urls[0].pathname, "/api/dingtalk-auto-import");
  assert.equal(urls[1].pathname, "/api/dingtalk-auto-import/unassigned");
  assert.equal(urls[1].searchParams.get("approval_no"), "202612071416000355458");
});

test("latest automatic additions exclude carryovers, manual additions and other dates", () => {
  assert.equal(typeof helpers.matchesDingtalkImportFilter, "function");
  const day = "2026-11-30";
  const matches = row => helpers.matchesDingtalkImportFilter(row, "latest", { latest_import_day: day });
  assert.equal(matches({ dingtalk_auto_import_day: day }), true);
  assert.equal(matches({ dingtalk_auto_import_day: day, copied_from_request_id: 43 }), false);
  assert.equal(matches({ dingtalk_auto_import_day: "2026-11-29" }), false);
  assert.equal(matches({ dingtalk_auto_import_day: null, dingtalk_review_pending: true }), false);
  assert.equal(helpers.matchesDingtalkImportFilter({}, "latest", null), false);
});

test("latest additions use each source application date within the active import period", () => {
  const day = "2026-12-04";
  const matches = (date, periodEnd = day) => helpers.matchesDingtalkImportFilter({
    dingtalk_auto_import_day: day, raw_extra: { external_source: { application_date: date } },
  }, "latest", { latest_import_day: day, period_start: "2026-12-03", period_end: periodEnd });
  assert.equal(matches("2026-12-03"), true);
  assert.equal(matches("2026-12-04"), true);
  for (const date of ["2026-12-02", "2026-12-05", undefined]) assert.equal(matches(date), false);
  assert.equal(matches("2026-12-05", "2026-12-06"), false);
});

test("pending uses shared finance review independently of payment, rollover and import method", () => {
  assert.equal(typeof helpers.matchesDingtalkImportFilter, "function");
  const matches = row => helpers.matchesDingtalkImportFilter(row, "pending", null);
  assert.equal(matches({ payment_status: "已付款", copied_from_request_id: 8, dingtalk_review_pending: true }), true);
  assert.equal(matches({ dingtalk_auto_import_day: null, dingtalk_review_pending: true }), true);
  assert.equal(matches({ payment_status: "未付款", dingtalk_reviewed_at: "2026-12-01", dingtalk_review_pending: false }), false);
  assert.equal(matches({}), false);
});

test("the drawer explains the current payment hold even after an earlier import review", (context) => {
  const previousWindow = globalThis.window;
  globalThis.window = { localStorage: { getItem: () => "zh" } };
  context.after(() => { if (previousWindow === undefined) delete globalThis.window; else globalThis.window = previousWindow; });
  const record = {
    id: 5, dingtalk_review_pending: true, dingtalk_reviewed_at: "2026-12-01", dingtalk_payment_review_key: "evidence",
    dingtalk_payment_review_reason: "评论金额与当前待付款金额不一致",
  };
  const render = (row, status = "draft", options = {}) => renderToStaticMarkup(createElement(LanguageProvider, null,
    createElement(helpers.DingtalkReviewControl, { batch: { id: 1, status }, record: row, async onReviewChanged() {}, ...options })));
  assert.match(render(record), /评论金额与当前待付款金额不一致/);
  assert.match(render(record), />恢复待付款<\/button>/);
  assert.doesNotMatch(render(record), /已核对 ·/);
  assert.doesNotMatch(render(record, "archived"), /<button/);
  assert.match(render({ id: 6, dingtalk_review_pending: true }), /标为已核对/);
  const originalAction = createElement("a", { href: "https://applink.dingtalk.com/" }, "打开查看钉钉流程");
  assert.match(render(record, "draft", { originalAction }), /恢复待付款.*打开查看钉钉流程/);
  const originalOnly = render(record, "draft", { originalAction, showReview: false });
  assert.match(originalOnly, /打开查看钉钉流程/);
  assert.doesNotMatch(originalOnly, /财务核对|恢复待付款/);
  assert.match(render({ id: 6 }, "draft", { originalAction }), /打开查看钉钉流程/);
  assert.match(renderInLanguage("es", helpers.DingtalkReviewControl, {
    batch: { id: 1, status: "draft" }, record: { ...record, dingtalk_payment_review_reason: "钉钉审批评论确认本笔已付款，请核对银行流水" },
  }), /El comentario de DingTalk confirma el pago/);
});

test("only an explicit payment review sends the observed evidence key", async (context) => {
  const calls = [];
  context.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push({ url: new URL(url, "http://localhost"), method: options.method });
    return new Response(JSON.stringify({ reviewed_at: "2026-12-04" }));
  });
  await api.reviewDingtalkRequest(1, 5);
  await api.reviewDingtalkRequest(1, 6, "current&key+1");
  assert.equal(calls[0].url.search, "");
  assert.equal(calls[1].method, "POST");
  assert.equal(calls[1].url.pathname, "/api/batches/1/requests/6/dingtalk-review");
  assert.deepEqual([...calls[1].url.searchParams.entries()], [["payment_review_key", "current&key+1"]]);
});
