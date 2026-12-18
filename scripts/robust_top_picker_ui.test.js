const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const frontend = join(__dirname, '..', 'frontend');

function fixture(api) {
    const elements = {
        autoPickMethod: { value: 'legacy' },
        autoPickLegacySettings: { hidden: false },
        autoPickRobustHelp: { hidden: true },
        autoPickCurve: { value: 'GR' },
        autoPickThreshold: { value: '2.0' },
        autoPickGap: { value: '50' },
        autoPickResults: { innerHTML: '', dataset: {} },
    };
    const calls = [];
    const errors = [];
    class Workbench {
        currentWell = { id: 12 };
        currentLogRun = { id: 34 };
        refreshes = 0;
        async _api(path, options) {
            calls.push({ path, method: options.method, body: JSON.parse(options.body) });
            return api(path);
        }
        async _loadFormationTops() { this.refreshes += 1; }
    }
    const context = { BoreliaApp: Workbench, document: { getElementById: id => elements[id] }, window: {} };
    for (const file of ['ui.js', 'app-data.js']) {
        runInNewContext(readFileSync(join(frontend, 'js', file), 'utf8'), context, { filename: file });
    }
    context.window.GeoToast.error = message => errors.push(message);
    context.window.GeoToast.success = () => {};
    return { app: new Workbench(), elements, calls, errors };
}

test('the supplied interpretation card defaults to legacy and exposes GR preview-only', () => {
    const index = readFileSync(join(frontend, 'index.html'), 'utf8');
    assert.match(index, /id="autoPickMethod"[\s\S]*?<option value="legacy">[^<]+<\/option>\s*<option value="robust_step">Robust GR candidates \(preview only\)/);
});

test('legacy remains default and can save only after its existing preview', async () => {
    const { app, elements, calls } = fixture(path => path.endsWith('save-picks')
        ? { saved: 1 }
        : { picks: [{ depth: 1100, formation_name: 'Auto_Top_1', z_score: 2.4 }] });
    await app._saveAutoPicks();
    assert.deepEqual(calls, []);
    await app.runAutoPickTops();
    assert.deepEqual(calls[0], {
        path: '/wells/12/auto-pick-tops', method: 'POST', body: { log_run_id: 34, curve: 'GR', threshold: 2, min_gap: 50 },
    });
    assert.match(elements.autoPickResults.innerHTML, /Auto_Top_1 at 1100 ft/);
    assert.match(elements.autoPickResults.innerHTML, /Save All Picks/);
    await app._saveAutoPicks();
    assert.equal(calls[1].path, '/wells/12/save-picks');
    assert.equal(calls[1].body.picks.length, 1);
    assert.equal(app.refreshes, 1);
});

test('opt-in robust is GR-only, anonymous, shows native metres, and never saves', async () => {
    const { app, elements, calls } = fixture(() => ({
        method: 'robust_step', depth_unit: 'M',
        picks: [{ depth: 100.152, score: 7.2, formation_name: 'Auto_Top_1' }],
    }));
    elements.autoPickMethod.value = 'robust_step';
    elements.autoPickCurve.value = 'RT';
    app._syncAutoPickMethod();
    assert.equal(elements.autoPickLegacySettings.hidden, true);
    assert.equal(elements.autoPickRobustHelp.hidden, false);
    await app.runAutoPickTops();
    assert.deepEqual(calls, [{
        path: '/wells/12/auto-pick-tops', method: 'POST',
        body: { log_run_id: 34, method: 'robust_step', curve: 'GR', window_ft: 5, min_gap_ft: 20, min_snr: 3 },
    }]);
    assert.match(elements.autoPickResults.innerHTML, /Candidate 1 at 100\.152 M/);
    assert.doesNotMatch(elements.autoPickResults.innerHTML, /Save All Picks|Auto_Top_1/);
    await app._saveAutoPicks();
    assert.equal(calls.length, 1);
});

test('a switched method invalidates a previous async preview', async () => {
    let respond;
    const { app, elements, calls } = fixture(() => new Promise(resolve => { respond = resolve; }));
    const request = app.runAutoPickTops();
    elements.autoPickMethod.value = 'robust_step';
    app._syncAutoPickMethod();
    respond({ picks: [{ depth: 44, formation_name: 'Old pick', z_score: 2.8 }] });
    await request;
    assert.match(elements.autoPickResults.innerHTML, /Run Auto-Pick/);
    assert.doesNotMatch(elements.autoPickResults.innerHTML, /Old pick|Save All Picks/);
    await app._saveAutoPicks();
    assert.equal(calls.length, 1);
});

test('a changed log run cannot persist older legacy picks', async () => {
    const { app, calls } = fixture(() => ({ picks: [{ depth: 1100, formation_name: 'Auto_Top_1', z_score: 2.2 }] }));
    await app.runAutoPickTops();
    app.currentLogRun = { id: 35 };
    await app._saveAutoPicks();
    assert.equal(calls.length, 1);
});

test('a robust API error produces no available save action', async () => {
    const { app, elements, calls, errors } = fixture(() => { throw new Error('GR curve not found'); });
    elements.autoPickMethod.value = 'robust_step';
    await app.runAutoPickTops();
    assert.match(elements.autoPickResults.innerHTML, /Auto-Pick failed/);
    assert.match(errors[0], /GR curve not found/);
    await app._saveAutoPicks();
    assert.equal(calls.length, 1);
});
