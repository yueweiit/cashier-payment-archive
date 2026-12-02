import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import ts from "typescript";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

const appSource = readFileSync(new URL("../src/App.tsx", import.meta.url), "utf8");
const navigationSource = readFileSync(new URL("../src/AppNavigation.tsx", import.meta.url), "utf8");
const styleSource = readFileSync(new URL("../src/styles.css", import.meta.url), "utf8");

test("translated navigation cannot overlap the account controls", () => {
  assert.match(
    appSource,
    /<header className="app-header" data-language=\{language\}>/,
    "the header should expose the active language for responsive layout rules",
  );
  assert.match(
    styleSource,
    /\.app-userbar\s*\{[^}]*flex:\s*0 0 auto;[^}]*min-width:\s*max-content/s,
    "account controls must keep their intrinsic width instead of overlapping navigation",
  );
});

test("translated navigation exposes hidden destinations through an overflow menu", () => {
  assert.match(appSource, /<AppNavigation/);
  assert.match(navigationSource, /ResizeObserver/);
  assert.match(navigationSource, /app-nav-measure/);
  assert.match(navigationSource, /app-nav-more/);
  assert.match(navigationSource, /aria-expanded=\{menuOpen\}/);
  assert.match(navigationSource, /t\("更多", "Más"\)/);
  assert.match(navigationSource, /event\.key === "Escape"/);
  assert.doesNotMatch(styleSource, /\.app-nav\s*\{[^}]*overflow-x:\s*auto/s);
});

test("the navigation shows only destinations for the current workspace", () => {
  const jsx = ts.transpileModule(navigationSource, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020 },
  }).outputText;
  const exports = {};
  const require = createRequire(import.meta.url);
  new Function("require", "exports", jsx)((name) =>
    name === "./i18n" ? { useLanguage: () => ({ t: (zh) => zh }) } : require(name), exports);
  const menu = (workspace, canAdmin) => renderToStaticMarkup(createElement(exports.AppNavigation, {
    workspace, tab: workspace === "china" ? "workspace" : "mexico-tracking", canAdmin, onSelect() {},
  }));
  assert.match(menu("china", false), /每日应付/);
  assert.doesNotMatch(menu("china", false), /墨西哥审批/);
  assert.match(menu("mexico", false), /墨西哥审批/);
  assert.doesNotMatch(menu("mexico", false), /每日应付|成本中心|管理/);
  assert.match(menu("mexico", true), /管理/);
});
