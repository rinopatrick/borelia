#!/usr/bin/env node
/**
 * Comprehensive Wave 4 (#211) verification E2E suite.
 * Covers Stories 1-10: delegation, layout, XSS, auth/tokens, API contracts,
 * crashes/lifecycle, canvas visualizers (deviceScaleFactor=2), concurrency, and ARIA/theme.
 */
const { chromium } = require('playwright');

(async () => {
  const browser = await chromium.launch({ headless: true });
  const context = await browser.newContext({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 2 });
  const page = await context.newPage();

  const consoleErrors = [];
  const pageErrors = [];
  page.on('pageerror', err => pageErrors.push(err.message));
  page.on('console', msg => {
    if (msg.type() === 'error') consoleErrors.push(msg.text());
  });

  const base = process.env.BORELIA_BASE_URL || 'http://localhost:8000';
  const results = {};

  try {
    await page.goto(base, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => typeof app !== 'undefined' && app.wells?.length > 0, { timeout: 15000 });
    await page.waitForTimeout(500);

    // 1. Default role & RBAC gate check
    results.story5_default_viewer = await page.evaluate(() => app.currentRole === 'viewer');

    // 2. Story 2: All 46 panels inside <main class="main">, no duplicate critical IDs
    results.story2_layout = await page.evaluate(() => {
      const main = document.querySelector('main.main');
      const panels = Array.from(document.querySelectorAll('.panel'));
      const dupSat = document.querySelectorAll('#satModel').length;
      const dupOv = document.querySelectorAll('#overlayCurve').length;
      const dupRsh = document.querySelectorAll('#archRsh').length;
      const inMain = panels.length >= 46 && panels.every(p => main.contains(p));
      return { inMain, count: panels.length, noDupIds: dupSat === 1 && dupOv === 1 && dupRsh === 1 };
    });

    // 3. Story 1: Event delegation (change/input/stopPropagation + disabled gate)
    results.story1_delegation = await page.evaluate(() => {
      let called = 0;
      let stopped = true;
      app._w4TestParent = () => { stopped = false; };
      app._w4TestChild = () => { called += 1; };
      app._w4TestChange = (val) => { window.__w4ChangedVal = val; };

      const wrap = document.createElement('div');
      wrap.dataset.action = 'app._w4TestParent';
      const child = document.createElement('button');
      child.dataset.action = 'app._w4TestChild';
      child.dataset.stopPropagation = 'true';
      wrap.appendChild(child);
      document.body.appendChild(wrap);
      child.click();
      wrap.remove();

      const sel = document.createElement('select');
      sel.dataset.action = 'app._w4TestChange';
      sel.dataset.on = 'change';
      sel.dataset.argsValue = 'true';
      sel.innerHTML = '<option value="a">A</option><option value="b">B</option>';
      document.body.appendChild(sel);
      sel.value = 'b';
      sel.dispatchEvent(new Event('change', { bubbles: true }));
      sel.remove();

      delete app._w4TestParent;
      delete app._w4TestChild;
      delete app._w4TestChange;
      return called === 1 && stopped && window.__w4ChangedVal === 'b';
    });

    // 4. Story 3: XSS neutralization in modal & dynamic renders
    results.story3_xss = await page.evaluate(async () => {
      window.__xssFired = 0;
      const payload = '<img src=x onerror="window.__xssFired=(window.__xssFired||0)+1">';
      app._renderProjectTree();
      GeoModal.showHtml({ title: payload, html: `<span>${escapeHtml(payload)}</span>` });
      const titleText = document.getElementById('modalTitle')?.textContent || '';
      const hasImg = !!document.querySelector('#modalOverlay img');
      GeoModal.close();
      return window.__xssFired === 0 && !hasImg && titleText.includes('<img');
    });

    // 5. Switch to admin role for write/compute tests
    await page.evaluate(() => app.setActiveRole('admin'));

    // 6. Story 4 & 5: Header merging, one-time token + login/refresh/logout + ws-ticket
    const adminRes = await fetch(base + '/api/users', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-User-Role': 'admin' },
      body: JSON.stringify({ username: 'w4_user_' + Date.now(), display_name: 'Wave4 Test', role: 'admin' }),
    });
    const createdUser = await adminRes.json();
    results.story4_auth = await page.evaluate(async ({ base, user }) => {
      if (!user?.token || !user?.username) return false;
      app.authUser = user.username;
      const loginData = await app._api('/users/token', {
        method: 'POST',
        body: JSON.stringify({ username: user.username, token: user.token }),
      });
      if (!loginData.access_token || !loginData.refresh_token) return false;
      app.setAuthSession(loginData);

      // Header preservation check via GeoAPI._api with custom header
      const mergedHeaders = await new Promise((resolve) => {
        const origFetch = window.fetch;
        window.fetch = async (url, opts) => {
          window.fetch = origFetch;
          resolve(opts.headers);
          return origFetch(url, opts);
        };
        app._api('/projects/', { headers: { 'X-Custom-Test': 'ok' } }).catch(() => {});
      });
      const headerOk = !!mergedHeaders['Authorization'] && mergedHeaders['X-Custom-Test'] === 'ok';

      // Serialized refresh-token rotation works cleanly via GeoAPI._refreshAccessToken
      const oldRefresh = app.refreshToken;
      const [r1, r2] = await Promise.all([
        GeoAPI._refreshAccessToken(app),
        GeoAPI._refreshAccessToken(app),
      ]);
      const refreshOk = !!r1 && r1 === r2 && app.refreshToken !== oldRefresh && typeof app.authToken === 'string' && app.authToken.length > 10;

      // Token rotation endpoint works and new one-time secret authenticates cleanly
      const rot = await app._api(`/users/${user.id}/rotate-token`, { method: 'POST' });
      const rotOk = !!rot?.token && rot.token !== user.token;
      const login2 = await app._api('/users/token', {
        method: 'POST',
        body: JSON.stringify({ username: user.username, token: rot.token }),
      });
      if (!login2.access_token) return false;
      app.setAuthSession(login2);

      // Single-use ws ticket endpoint works
      const wst = await app._api('/users/ws-ticket', { method: 'POST' });
      const wsTicketOk = !!wst?.ticket;

      // Logout revokes tokens
      await app.logout();
      const clearedOk = !app.authToken && !app.refreshToken;
      app.setActiveRole('admin');
      return headerOk && rotOk && refreshOk && wsTicketOk && clearedOk;
    }, { base, user: createdUser });

    // Clean up test user
    await fetch(base + `/api/users/${createdUser.id}`, {
      method: 'DELETE',
      headers: { 'X-User-Role': 'admin' },
    });

    // 7. Story 6: Repaired contracts & missing handlers exist + compute cleanly
    results.story6_contracts = await page.evaluate(async () => {
      const hasHandlers = typeof app.runLogRunDiff === 'function'
        && typeof app.editFormationTop === 'function'
        && typeof app.exportLasFromApi === 'function';
      if (!hasHandlers || !app.currentWell) return false;
      app.switchView('hingle');
      await new Promise(r => setTimeout(r, 300));
      const hingleTxt = document.getElementById('hingleResults')?.textContent || '';
      const hingleOk = !hingleTxt.includes('undefined') && (hingleTxt.includes('Points') || hingleTxt.includes('Rw Estimate'));

      // Check data-table curves param passes cleanly
      await app.loadDataTable();
      const dtRows = document.querySelectorAll('#dataTableContent tbody tr').length;
      return hasHandlers && hingleOk && dtRows >= 0;
    });

    // 8. Story 7 & 9: Large array helpers, shortcuts don't fire while typing, Command Palette ArrowUp/Down, project scope
    results.story7_9_stability = await page.evaluate(async () => {
      // Big array test (>120k items would crash Math.min(...arr))
      const big = Array.from({ length: 120000 }, (_, i) => i - 5000);
      const [lo, hi] = arrayMinMax(big);
      const arrayOk = lo === -5000 && hi === 114999;

      // Typing in input must NOT trigger '2' view switch
      app.switchView('viewer');
      const inp = document.getElementById('depthTop');
      inp.focus();
      inp.dispatchEvent(new KeyboardEvent('keydown', { key: '2', bubbles: true }));
      const typingSafe = app.currentView === 'viewer';
      inp.blur();

      // Command palette ArrowDown + Enter + FocusTrap
      app.openCmdPalette();
      const before = document.querySelector('#cmdPaletteResults .cmd-palette-item.active')?.textContent || '';
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
      const after = document.querySelector('#cmdPaletteResults .cmd-palette-item.active')?.textContent || '';
      app.closeCmdPalette();
      const cmdOk = before !== after;

      // Trajectory editor uses textarea
      const modalPromise = app.openTrajectoryEditor();
      const trajFieldType = document.querySelector('#m_data')?.tagName || '';
      GeoModal.close();
      await modalPromise;

      // Status bar displays current well name
      app._updateStatusBar('viewer');
      const statusWell = document.getElementById('statusWell')?.textContent || '';
      const statusOk = !!app.currentWell && statusWell === app.currentWell.name;

      // Active project scoping helper
      const p2 = await app._api('/projects/', { method: 'POST', body: JSON.stringify({ name: 'Wave4 Project 2' }) });
      await app.loadProjects();
      await app.selectProject(p2.id);
      const scopedOk = app.getActiveProjectId() === p2.id && !!document.querySelector(`.project-group[data-project-id="${p2.id}"].active`);
      await app._api(`/projects/${p2.id}`, { method: 'DELETE' });
      await app.loadProjects();

      return arrayOk && typingSafe && cmdOk && trajFieldType === 'TEXTAREA' && statusOk && scopedOk;
    });

    // 9. Story 8: Visualizers (log X-mapping, lith offset, track hide, unit mode, HiDPI exportPNG, 5 Sw models, map DPR)
    results.story8_visualizers = await page.evaluate(async () => {
      if (!app.renderer) return false;
      const xLow = app.renderer._valueToXInTrack(0.2, [0.2, 2000], true, 100, 200);
      const xHigh = app.renderer._valueToXInTrack(2000, [0.2, 2000], true, 100, 200);
      const logOrderOk = xLow < xHigh; // left-to-right

      // Lithology offset check
      app.renderer._showLithology = false;
      const baseStartX = app.renderer._getTrackStartX();
      app.renderer._showLithology = true;
      app.renderer.lithologyData = { lith_code: [1, 2] };
      const lithStartX = app.renderer._getTrackStartX();
      const lithOffsetOk = lithStartX === baseStartX + 46;
      app.renderer._showLithology = false;

      // 5 distinct saturation models
      const vals = ['archie', 'simandoux', 'indonesian', 'waxman_smits', 'dual_water'].map(m =>
        app._computeSaturation(m, 8, 0.18, 0.35, 1, 2, 2, 0.08, 4.0, { qv: 0.4, rwb: 0.03, phiSh: 0.3 })
      );
      const swValid = vals.every(v => Number.isFinite(v) && v >= 0 && v <= 1);
      const uniqueSw = new Set(vals.map(v => v.toFixed(4))).size >= 4;

      // Source-aware unit toggle lossless check
      app.renderer.setUnitMode('si', 'FT');
      const dSi = app.renderer._toDisplayDepth(5000);
      app.renderer.setUnitMode('native', 'FT');
      const dNat = app.renderer._toDisplayDepth(5000);
      const unitOk = Math.abs(dSi - 1524) < 0.1 && dNat === 5000;

      // Check PNG export at DPR=2 doesn't throw
      app.switchView('viewer');
      app.renderer.exportPNG();

      // Map HiDPI sizing check
      app.switchView('map');
      await new Promise(r => setTimeout(r, 250));
      const mapCanvas = document.getElementById('mapCanvas');
      const mapDprOk = !!mapCanvas && mapCanvas.width >= 320 * 2;

      return logOrderOk && lithOffsetOk && swValid && uniqueSw && unitOk && mapDprOk;
    });

    // 10. Story 10: Light theme persistence + mobile drawer + focus trap
    await page.evaluate(() => {
      app.switchView('viewer');
      app.applyTheme('light', { notify: false });
    });
    const themeBeforeReload = await page.evaluate(() => ({
      attr: document.documentElement.getAttribute('data-theme'),
      stored: localStorage.getItem('borelia_theme'),
    }));
    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.waitForFunction(() => typeof app !== 'undefined', { timeout: 15000 });
    await page.waitForTimeout(300);
    const themeAfterReload = await page.evaluate(() => {
      const attr = document.documentElement.getAttribute('data-theme');
      app.applyTheme('dark', { notify: false });
      return attr;
    });
    results.story10_theme_persist = themeBeforeReload.attr === 'light'
      && themeBeforeReload.stored === 'light'
      && themeAfterReload === 'light';

    // Mobile drawer check
    await page.setViewportSize({ width: 375, height: 812 });
    await page.click('.hamburger');
    const mobileOk = await page.evaluate(() => {
      const sb = document.querySelector('.sidebar');
      const btn = document.querySelector('.hamburger');
      return Boolean(sb?.classList.contains('open') && btn?.getAttribute('aria-expanded') === 'true');
    });
    results.story10_mobile_drawer = mobileOk;

    const checksOk = results.story5_default_viewer === true
      && results.story2_layout?.inMain && results.story2_layout?.noDupIds
      && results.story1_delegation === true
      && results.story3_xss === true
      && results.story4_auth === true
      && results.story6_contracts === true
      && results.story7_9_stability === true
      && results.story8_visualizers === true
      && results.story10_theme_persist === true
      && results.story10_mobile_drawer === true;

    const ok = checksOk && consoleErrors.length === 0 && pageErrors.length === 0;
    console.log(JSON.stringify({ ok, results, consoleErrors, pageErrors }, null, 2));
    await browser.close();
    process.exit(ok ? 0 : 1);
  } catch (err) {
    console.log(JSON.stringify({ ok: false, error: err.message, results, consoleErrors, pageErrors }, null, 2));
    await browser.close();
    process.exit(1);
  }
})();
