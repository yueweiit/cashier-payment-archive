import assert from "node:assert/strict";
import { before, after, test } from "node:test";
import { createServer } from "vite";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
let server, helpers, api, LanguageProvider;
before(async () => {
  server = await createServer({ optimizeDeps: { noDiscovery: true, include: [] }, server: { middlewareMode: true, hmr: false, watch: null } });
  helpers = await server.ssrLoadModule("/frontend/src/DingTalkAutoImport.tsx");
  ({ api } = await server.ssrLoadModule("/frontend/src/api.ts"));
  ({ LanguageProvider } = await server.ssrLoadModule("/frontend/src/i18n.tsx"));
});
after(async () => server?.close());

test("latest automatic additions exclude carryovers, manual additions and other dates", () => {
  assert.equal(typeof helpers.matchesDingtalkImportFilter, "function");
  const day = "2026-11-30";
  const matches = row => helpers.matchesDingtalkImportFilter(row, "latest", day);
  assert.equal(matches({ dingtalk_auto_import_day: day }), true);
  assert.equal(matches({ dingtalk_auto_import_day: day, copied_from_request_id: 43 }), false);
  assert.equal(matches({ dingtalk_auto_import_day: "2026-11-29" }), false);
  assert.equal(matches({ dingtalk_auto_import_day: null, dingtalk_review_pending: true }), false);
  assert.equal(helpers.matchesDingtalkImportFilter({}, "latest", null), false);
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
  const render = (row, status = "draft") => renderToStaticMarkup(createElement(LanguageProvider, null,
    createElement(helpers.DingtalkReviewControl, { batch: { id: 1, status }, record: row, async onReviewChanged() {} })));
  assert.match(render(record), /评论金额与当前待付款金额不一致/);
  assert.match(render(record), /确认余额仍应付，恢复待付款/);
  assert.doesNotMatch(render(record), /已核对 ·/);
  assert.doesNotMatch(render(record, "archived"), /<button/);
  assert.match(render({ id: 6, dingtalk_review_pending: true }), /标为已核对/);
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
