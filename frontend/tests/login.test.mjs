import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createServer } from "vite";

let server, Login, LanguageProvider;
before(async () => {
  server = await createServer({
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  ({ Login } = await server.ssrLoadModule("/frontend/src/Login.tsx"));
  ({ LanguageProvider } = await server.ssrLoadModule("/frontend/src/i18n.tsx"));
});

after(async () => { await server?.close(); });

function renderLogin(authMode, language = "zh", ssoError = null, loggedOut = null) {
  globalThis.window = { localStorage: { getItem: () => language } };
  try {
    return renderToStaticMarkup(createElement(LanguageProvider, null, createElement(Login, {
      authMode, ssoError, loggedOut, configError: "", onLogin() {},
    })));
  } finally {
    delete globalThis.window;
  }
}

test("hybrid login offers DingTalk and password login in Chinese and Spanish", () => {
  for (const [language, label] of [["zh", "使用钉钉登录"], ["es", "Iniciar sesión con DingTalk"]]) {
    const html = renderLogin("hybrid", language);
    assert.match(html, /href="\/api\/auth\/dingtalk\/start"/);
    assert.ok(html.includes(label));
    assert.match(html, /name="cashier-password"/);
    assert.doesNotMatch(html, /EIMS/);
  }
});

test("single-provider modes retain their own sign-in controls", () => {
  const local = renderLogin("local");
  assert.match(local, /name="cashier-password"/);
  assert.doesNotMatch(local, /EIMS|钉钉/);
  const eims = renderLogin("eims");
  assert.match(eims, /使用 EIMS 登录/);
  assert.doesNotMatch(eims, /钉钉|name="cashier-password"/);
});

test("unbound DingTalk accounts see how to get access in either language", () => {
  assert.match(renderLogin("hybrid", "zh", "dingtalk_binding_missing"), /请联系管理员绑定/);
  assert.match(renderLogin("hybrid", "es", "dingtalk_binding_missing"), /administrador.*vincul/);
});

test("after a self-binding change the signed-out administrator sees confirmation and a way to sign in again", () => {
  const zh = renderLogin("hybrid", "zh", null, "binding_changed");
  assert.match(zh, /role="status">钉钉绑定已保存，请重新登录/);
  assert.match(zh, /name="cashier-password"/);
  const es = renderLogin("hybrid", "es", null, "binding_changed");
  assert.match(es, /role="status">Se guardó.*DingTalk.*Vuelva a iniciar sesión/);
});
