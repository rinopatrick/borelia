#!/usr/bin/env node
const { chromium } = require('playwright');

(async () => {
  const base = (process.env.BORELIA_BASE_URL || process.env.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
  const browser = await chromium.launch({ headless: true });
  let out;
  const errors = [];
  const httpErrors = [];

  try {
    const page = await browser.newPage();
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', m => { if (m.type() === 'error') errors.push(m.text()); });
    page.on('response', res => {
      if (res.status() >= 400) httpErrors.push(`${res.status()} ${res.url()}`);
    });

    await page.goto(base, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(
      () => typeof app !== 'undefined' && typeof app.switchView === 'function' && Boolean(app.currentWell?.id),
      { timeout: 20000 },
    );
    await page.waitForTimeout(300);

    const defaultRole = await page.evaluate(() => app.currentRole);

    const dedupeResult = await page.evaluate(async () => {
      const origFetch = window.fetch.bind(window);
      let fetchCalls = 0;
      const w1 = app.wells?.[0]?.id || 1;
      const w2 = app.wells?.[1]?.id || w1;
      const path = `/correlation-profile?well_a_id=${w1}&well_b_id=${w2}`;
      window.fetch = (...args) => {
        if (String(args[0] || '').includes('/correlation-profile')) {
          fetchCalls += 1;
        }
        return origFetch(...args);
      };
      try {
        const [a, b] = await Promise.all([app._api(path), app._api(path)]);
        return {
          ok: fetchCalls === 1 && JSON.stringify(a) === JSON.stringify(b),
          fetchCalls,
        };
      } catch (e) {
        return { ok: false, fetchCalls, error: e.message };
      } finally {
        window.fetch = origFetch;
      }
    });

    const actionOk = await page.evaluate(() => {
      let called = 0;
      app._e2eAction = () => { called += 1; };
      const button = document.createElement('button');
      button.dataset.action = 'app._e2eAction';
      document.body.appendChild(button);
      button.click();
      button.remove();
      delete app._e2eAction;
      return called === 1;
    });

    const views = await page.evaluate(() => {
      const seen = [];
      for (const el of document.querySelectorAll('.nav-btn[data-view]')) {
        const v = el.dataset.view;
        if (v && !seen.includes(v)) seen.push(v);
      }
      return seen;
    });

    let switched = 0;
    const failedViews = [];
    for (const v of views) {
      const visible = await page.evaluate((viewName) => {
        try {
          app.switchView(viewName);
          const panelId = viewName === 'reportbuilder' ? 'reportBuilderPanel' : `${viewName}Panel`;
          const el = document.getElementById(panelId);
          return Boolean(el) && getComputedStyle(el).display !== 'none';
        } catch (_) {
          return false;
        }
      }, v);
      if (visible) {
        switched += 1;
      } else {
        failedViews.push(v);
      }
      await page.waitForTimeout(60);
    }

    const allPanelsInMain = await page.evaluate(() => {
      const main = document.querySelector('main.main');
      if (!main) return false;
      const panels = Array.from(document.querySelectorAll('.panel'));
      return panels.length >= 46 && panels.every(el => main.contains(el));
    });

    out = {
      ok: (
        views.length === 46
        && switched === views.length
        && errors.length === 0
        && httpErrors.length === 0
        && dedupeResult.ok
        && actionOk
        && defaultRole === 'viewer'
        && allPanelsInMain
      ),
      default_role: defaultRole,
      views: views.length,
      switched,
      failed_views: failedViews,
      all_panels_in_main: allPanelsInMain,
      dedupe_ok: dedupeResult.ok,
      dedupe_fetch_calls: dedupeResult.fetchCalls,
      action_ok: actionOk,
      http_errors: httpErrors.length,
      js_errors: errors.length,
      errors,
      httpErrors,
    };
  } catch (err) {
    out = { ok: false, reason: err.message, errors, httpErrors };
  } finally {
    await browser.close();
  }

  console.log(JSON.stringify(out, null, 2));
  process.exit(out?.ok ? 0 : 1);
})();
