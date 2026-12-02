import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import ts from "typescript";
import { renderToStaticMarkup } from "react-dom/server";
import { createElement } from "react";
import { createServer } from "vite";

const appSource = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const navigationSource = readFileSync(new URL("../src/AppNavigation.tsx", import.meta.url), "utf8");
const apiSource = readFileSync(new URL("../src/api.ts", import.meta.url), "utf8");
const i18nSource = readFileSync(new URL("../src/i18n.tsx", import.meta.url), "utf8");
const helperSource = readFileSync(new URL("../src/mexicoTracking.ts", import.meta.url), "utf8");
const pageSource = readFileSync(new URL("../src/MexicoTrackingPage.tsx", import.meta.url), "utf8");
const permissionSource = readFileSync(new URL("../src/WorkspaceAccessFields.tsx", import.meta.url), "utf8");
const styleSource = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");

test("original form links open the desktop app or mobile AppLink without opening the local detail", () => {
  const ast = ts.createSourceFile("MexicoTrackingPage.tsx", pageSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const component = ast.statements.find((statement) => ts.isFunctionDeclaration(statement) && statement.name?.text === "MexicoOriginalLink");
  assert.ok(component, "missing shared original form link");
  const compiled = ts.transpileModule(`import { ExternalLink } from "lucide-react";\n${component.getText(ast)}\nexport { MexicoOriginalLink };`, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  });
  function linkFor(navigator) {
    const exports = {};
    new Function("require", "exports", "navigator", compiled.outputText)(createRequire(import.meta.url), exports, navigator);
    return exports.MexicoOriginalLink;
  }
  const original = "https://applink.dingtalk.com/page/link?url=" + encodeURIComponent("https://aflow.dingtalk.com/dingtalk/mobile/homepage.htm?procInstId=test#approval");
  const desktopUrl = "dingtalk://dingtalkclient/page/link?url=" + encodeURIComponent("https://aflow.dingtalk.com/dingtalk/pc/query/pchomepage.htm?procInstId=test#/approval");
  for (const [device, native] of [
    [{ userAgent: "Chrome on macOS", platform: "MacIntel", maxTouchPoints: 0 }, true],
    [{ userAgent: "Chrome on Android Mobile" }, false],
    [{ userAgent: "Safari", platform: "MacIntel", maxTouchPoints: 5 }, false],
  ]) {
    const MexicoOriginalLink = linkFor(device);
    assert.equal(MexicoOriginalLink({ workflowUrl: null, label: "原单" }), null);
    for (const label of ["原单", "Original", "在钉钉中查看流程"]) {
      const link = MexicoOriginalLink({ workflowUrl: original, desktopUrl, label });
      assert.equal(link.type, "a");
      assert.equal(link.props.href, native ? desktopUrl : original);
      assert.equal(link.props.target, native ? undefined : "_blank");
      assert.match(link.props.rel, /noopener/);
      assert.match(renderToStaticMarkup(link), new RegExp(label));
      let stopped = false;
      link.props.onClick({ stopPropagation: () => { stopped = true; } });
      assert.equal(stopped, true);
    }
  }
  assert.equal((pageSource.match(/<MexicoOriginalLink\b/g) || []).length, 3, "desktop, mobile and detail all use the client link");
  assert.equal((pageSource.match(/label=\{t\("原单", "Original"\)\}/g) || []).length, 2);
});

test("Mexico approval tracking has a stable navigation destination", () => {
  assert.match(navigationSource, /type AppTab =[\s\S]*"mexico-tracking"/);
  assert.match(navigationSource, /data-page=\{item\.tab === "mexico-tracking"/);
  assert.match(appSource, /<MexicoTrackingPage/);
  assert.match(appSource, /tab !== "mexico-tracking" && \(\s*<header className="topbar">/);
});

test("Mexico tracking API exposes list, detail, sync, settings and resolution operations", () => {
  for (const method of [
    "mexicoTrackingList",
    "mexicoTrackingDetail",
    "mexicoTrackingSummary",
    "mexicoTrackingApproverStats",
    "mexicoTrackingFilterOptions",
    "startMexicoTrackingSync",
    "mexicoTrackingSyncRun",
    "mexicoTrackingSettings",
    "updateMexicoTrackingSettings",
    "resolveMexicoTrackingRegion",
  ]) {
    assert.match(apiSource, new RegExp(`${method}:`), `missing ${method}`);
  }
});

test("reminder copy supports secure clipboard and HTTP fallback", () => {
  assert.match(helperSource, /navigator\.clipboard\.writeText/);
  assert.match(helperSource, /document\.execCommand\("copy"\)/);
});

test("tracking page is lightweight, filterable and task-aware", () => {
  assert.match(pageSource, /mexicoTrackingList/);
  assert.match(pageSource, /startMexicoTrackingSync/);
  assert.match(pageSource, /syncing_attachments/);
  assert.match(pageSource, /mexico-tracking-card/);
  assert.match(pageSource, /syncPollInFlight/);
  assert.match(pageSource, /selectView\("history"\)/);
  assert.match(pageSource, /selectView\("review"\)/);
});

test("only the active view, Sheet, page and filters can display their list and amounts", () => {
  assert.ok(/listResult\?\.params === listParams \? listResult/.test(pageSource), "Render only the visible query");
  assert.ok(/params, items: response\.items/.test(pageSource), "Keep the exact query with its results");
  assert.match(pageSource, /amountTotals: response\.amount_totals, unverified: response\.unverified_amount_count/);
  assert.ok(/params === currentListParams\.current/.test(pageSource), "Ignore delayed replies for an older query");
  assert.ok(/item=\{detail\?\.id === selectedId \? detail : null\}/.test(pageSource), "Keep approval details with the selected row");
  assert.ok(/detailSelection\.current === id && sequence === detailRequestSequence\.current/.test(pageSource), "Ignore delayed details from a closed drawer");
});

test("history shows the workflow outcome without pending tasks", () => {
  const ast = ts.createSourceFile("MexicoTrackingPage.tsx", pageSource, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const names = ["workflowStatus", "workflowStatusLabel", "CurrentNodes", "CurrentApprovers"];
  const functions = ast.statements.filter((statement) =>
    ts.isFunctionDeclaration(statement) && names.includes(statement.name?.text));
  const refusalSet = ast.statements.find((statement) => ts.isVariableStatement(statement)
    && statement.declarationList.declarations.some((declaration) => declaration.name.getText(ast) === "refusalResults"));
  assert.ok(refusalSet);
  const compiled = ts.transpileModule(`
    const useLanguage = () => ({ t: (zh) => zh });
    ${refusalSet.getText(ast)}
    ${functions.map((fn) => fn.getText(ast)).join("\n")}
    export { workflowStatusLabel, CurrentNodes, CurrentApprovers };
  `, { compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } });
  const exports = {};
  new Function("require", "exports", compiled.outputText)(createRequire(import.meta.url), exports);
  const { workflowStatusLabel, CurrentNodes, CurrentApprovers } = exports;
  for (const [status, result, zh, es] of [
    ["COMPLETED", "agree", "已完成", "Completada"],
    ["COMPLETED", "refuse", "已拒绝", "Rechazada"],
    ["COMPLETED", "reject", "已拒绝", "Rechazada"],
    [" RUNNING ", " DISAGREED ", "已拒绝", "Rechazada"],
    ["TERMINATED", "agree", "已终止", "Terminada"],
    ["DELETED", "refuse", "钉钉已删除", "Eliminada en DingTalk"],
  ]) {
    const item = {
      workflow_status: status, workflow_result: result,
      current_nodes: ["Stale node"], current_approvers: ["Stale approver"],
    };
    assert.equal(workflowStatusLabel(item, "zh"), zh);
    assert.equal(workflowStatusLabel(item, "es"), es);
    assert.equal(CurrentNodes({ item }), null);
    assert.equal(CurrentApprovers({ item }), null);
  }
  const running = { workflow_status: "RUNNING", workflow_result: "agree" };
  assert.equal(workflowStatusLabel(running, "zh"), "审批中");
  assert.match(renderToStaticMarkup(CurrentNodes({ item: running })), /待审批节点/);
  assert.match(renderToStaticMarkup(CurrentApprovers({ item: running })), /待识别待办人/);
  assert.ok(/running && event\.is_current && <span>/.test(pageSource));
});

test("tracking refreshes once when approval state commits before attachments finish", () => {
  assert.match(apiSource, /state_committed_at\?: string \| null/);
  assert.match(pageSource, /lastRefreshedStateCommit/);
  assert.match(pageSource, /response\.run\.state_committed_at/);
  assert.match(pageSource, /await refreshAll\(\)/);
  assert.match(pageSource, /审批状态已更新/);
  assert.match(pageSource, /附件正在后台处理/);
});

test("tracking renders every current approver and supports one-row attachments", () => {
  assert.match(apiSource, /export type MexicoCurrentTask/);
  assert.match(apiSource, /current_tasks: MexicoCurrentTask\[\]/);
  assert.match(apiSource, /current_approvers: string\[\]/);
  assert.match(apiSource, /attachment_status: MexicoAttachmentStatus/);
  assert.match(apiSource, /syncMexicoTrackingAttachments:/);
  assert.match(pageSource, /mexico-approver-list/);
  assert.match(pageSource, /current_approvers\.map/);
  assert.match(pageSource, /加载此单附件/);
  assert.match(pageSource, /attachmentRun/);
});

test("Mexico approval desktop table keeps readable columns and visible overflow", () => {
  assert.match(styleSource, /\.mexico-table-wrap\s*\{[^}]*overflow-x:\s*auto/s);
  assert.match(styleSource, /\.mexico-tracking-table\s*\{[^}]*min-width:\s*1400px/s);
  assert.doesNotMatch(styleSource, /\.mexico-table-wrap\s*\{[^}]*overflow:\s*hidden/s);
  assert.match(pageSource, /mexico-request-cell/);
  assert.match(pageSource, /mexico-current-task-cell/);
  assert.match(pageSource, /className="mexico-company-clamp" title=/);
  assert.match(pageSource, /className="mexico-summary-clamp" title=/);
  assert.match(styleSource, /\.mexico-company-clamp[\s\S]*-webkit-line-clamp:\s*2/);
  assert.match(styleSource, /\.mexico-summary-clamp[\s\S]*-webkit-line-clamp:\s*2/);
  assert.match(styleSource, /\.mexico-approver-list/);
  assert.doesNotMatch(styleSource, /\.mexico-tracking-table tr\.warning-red\s*\{[^}]*background:/s);
});

test("Mexico tracking switches between the approval list and approver statistics", () => {
  assert.match(pageSource, /type MexicoPageMode = "list" \| "approvers"/);
  assert.match(pageSource, /mexico-view-tabs/);
  assert.match(pageSource, /mexico-approver-stats/);
  assert.match(pageSource, /api\.mexicoTrackingApproverStats\(company_sheet_id\)/);
  assert.match(pageSource, /function applyApproverStat/);
  assert.match(pageSource, /setMode\("list"\)/);
  assert.match(pageSource, /\.\.\.appliedFilters,\s*approver:\s*approverName/);
  assert.doesNotMatch(
    pageSource,
    /function applyApproverStat[\s\S]*?nextFilters:\s*Filters\s*=\s*\{\s*\.\.\.emptyFilters,\s*approver:/,
  );
});

test("Mexico tracking navigation and actions include Spanish translations", () => {
  assert.match(i18nSource, /"墨西哥审批跟进":\s*"Seguimiento de aprobaciones de México"/);
  assert.match(i18nSource, /"复制双语提醒":\s*"Copiar recordatorio bilingüe"/);
});

test("user administration exposes Mexico-specific scope and DingTalk identity", () => {
  assert.match(apiSource, /export type MexicoAccessScope = "all" \| "participant" \| "none"/);
  assert.match(appSource, /<WorkspaceAccessFields/);
  assert.match(permissionSource, /钉钉审批姓名/);
  const compiled = ts.transpileModule(permissionSource, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  });
  const helpers = {};
  const require = createRequire(import.meta.url);
  new Function("require", "exports", compiled.outputText)((name) => name === "./i18n" ? {} : require(name), helpers);
  const dual = {
    ...helpers.workspaceAccessDraft(), mexico: true, mexicoName: " Ana ", mexicoSheets: [7],
  };
  assert.deepEqual(helpers.workspaceAccessPayload(dual), {
    china_access: true, mexico_access_scope: "participant", mexico_identity_name: "Ana",
    mexico_sheet_ids: [7], mexico_sheet_manage: false,
  });
  assert.equal(helpers.validateWorkspaceAccess(dual, "business"), null);
  assert.ok(helpers.validateWorkspaceAccess({ ...dual, mexicoName: "" }, "business"));
  assert.ok(helpers.validateWorkspaceAccess({ ...dual, mexicoSheets: [] }, "business"));
  assert.ok(helpers.validateWorkspaceAccess({ ...dual, china: false, mexico: false }, "business"));
});

test("original amounts keep their currency, including zero and unknown amounts", () => {
  const compiled = ts.transpileModule(helperSource, { compilerOptions: { module: ts.ModuleKind.CommonJS } });
  const helpers = {};
  new Function("require", "exports", compiled.outputText)(createRequire(import.meta.url), helpers);
  for (const lang of ["zh", "es"]) {
    assert.equal(helpers.formatOriginalMoney(0, "MXN", lang), "MXN 0.00");
    assert.match(helpers.formatOriginalMoney(25, null, lang), lang === "es" ? /25.00.*Moneda por verificar/ : /25.00.*币种待核对/);
    assert.match(helpers.formatOriginalMoney(null, "MXN", lang), lang === "es" ? /Importe por verificar/ : /金额待核对/);
    assert.equal(helpers.formatOriginalMoney(5, "USD", lang), "USD 5.00");
  }
});

test("a zero subtotal remains visible, separate from other currencies and unverified rows", async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false, watch: null } });
  try {
    const { MexicoAmountSummary } = await server.ssrLoadModule("/frontend/src/MexicoCompanySheets.tsx");
    const { LanguageProvider } = await server.ssrLoadModule("/frontend/src/i18n.tsx");
    for (const language of ["zh", "es"]) {
      globalThis.window = { localStorage: { getItem: () => language } };
      const html = renderToStaticMarkup(createElement(LanguageProvider, null, createElement(MexicoAmountSummary, {
        totals: [{ currency: "MXN", amount: 0 }, { currency: "USD", amount: 13.8 }], unverified: 2,
      })));
      assert.match(html, /MXN 0.00/);
      assert.match(html, /USD 13.80/);
      assert.match(html, language === "zh" ? /2 笔金额或币种待核对/ : /2 solicitudes sin importe o moneda confirmados/);
    }
  } finally {
    delete globalThis.window;
    await server.close();
  }
});

test("the move dialog offers the reserved group and excludes a shared current destination", async () => {
  const server = await createServer({ server: { middlewareMode: true, hmr: false, watch: null } });
  try {
    const { MexicoMoveDialog } = await server.ssrLoadModule("/frontend/src/MexicoCompanySheets.tsx");
    const { LanguageProvider } = await server.ssrLoadModule("/frontend/src/i18n.tsx");
    globalThis.window = { localStorage: { getItem: () => "es" } };
    const sheets = ["待归组", "Norte", "Sur"].map((name, id) => ({ id, name, version: 1, pending: 1, history: 0 }));
    const rows = ["MX-1", "MX-2"].map((approval_no, id) => ({ id, approval_no, version: 1, company_sheet_id: 1 }));
    const html = renderToStaticMarkup(createElement(LanguageProvider, null,
      createElement(MexicoMoveDialog, { rows, sheets, preview: false })));
    assert.match(html, /<option value="0">Sin asignar<\/option>/);
    assert.match(html, /<option value="2">Sur<\/option>/);
    assert.doesNotMatch(html, /Norte/);
    assert.match(html, /2 aprobaciones seleccionadas/);
  } finally {
    delete globalThis.window;
    await server.close();
  }
});
