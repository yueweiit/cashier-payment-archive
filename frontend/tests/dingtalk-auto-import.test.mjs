import assert from "node:assert/strict";
import { before, after, test } from "node:test";
import { createServer } from "vite";
let server, helpers;
before(async () => {
  server = await createServer({ server: { middlewareMode: true, hmr: false, watch: null } });
  helpers = await server.ssrLoadModule("/frontend/src/DingTalkAutoImport.tsx");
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
