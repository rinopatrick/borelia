const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const frontend = join(__dirname, '..', 'frontend', 'js');

function makePanel(projectId = 7) {
    const panel = { innerHTML: '' };
    const requests = [];
    class Workbench {
        projectId = projectId;
        getActiveProjectId() { return this.projectId; }
        _api(path) {
            return new Promise((resolve, reject) => { requests.push({ path, resolve, reject }); });
        }
    }
    const context = {
        BoreliaApp: Workbench,
        document: { getElementById: id => id === 'auditPanelContent' ? panel : null },
        window: {},
    };
    for (const path of ['ui.js', 'app-reports.js']) {
        runInNewContext(readFileSync(join(frontend, path), 'utf8'), context, { filename: path });
    }
    return { app: new Workbench(), panel, requests };
}

const entry = details => ({ action: 'upload', details, created_at: '2026-12-18T00:00:00Z' });

test('a missing project needs selection, not an empty audit result', async () => {
    const { app, panel, requests } = makePanel(null);
    await app._renderAuditPanel();
    assert.match(panel.innerHTML, /Select a project/);
    assert.equal(requests.length, 0);
});

test('only a successful empty response says there is no activity', async () => {
    const { app, panel, requests } = makePanel();
    const load = app._renderAuditPanel();
    assert.match(panel.innerHTML, /Loading audit activity/);
    assert.equal(requests[0].path, '/audit-log?project_id=7&limit=50');
    requests[0].resolve([]);
    await load;
    assert.match(panel.innerHTML, /No Activity Yet/);
});

test('a failed load offers refresh and a later refresh can show activity', async () => {
    const { app, panel, requests } = makePanel();
    const load = app._renderAuditPanel();
    requests[0].reject(new Error('Service unavailable'));
    await load;
    assert.match(panel.innerHTML, /Could not load audit activity/);
    assert.match(panel.innerHTML, /Refresh/);
    assert.doesNotMatch(panel.innerHTML, /No Activity Yet/);

    const retry = app._renderAuditPanel();
    requests[1].resolve([entry('Receipt for well <QA>')]);
    await retry;
    assert.match(panel.innerHTML, /Receipt for well &lt;QA&gt;/);
    assert.doesNotMatch(panel.innerHTML, /Could not load audit activity/);
});

test('a response for a previous project cannot overwrite the current audit trail', async () => {
    const { app, panel, requests } = makePanel();
    const previous = app._renderAuditPanel();
    app.projectId = 8;
    const current = app._renderAuditPanel();
    assert.equal(requests[1].path, '/audit-log?project_id=8&limit=50');
    requests[1].resolve([entry('Current project activity')]);
    await current;
    requests[0].resolve([entry('Previous project activity')]);
    await previous;
    assert.match(panel.innerHTML, /Current project activity/);
    assert.doesNotMatch(panel.innerHTML, /Previous project activity/);
});

test('a superseded refresh cannot replace newer results with an error', async () => {
    const { app, panel, requests } = makePanel();
    const earlier = app._renderAuditPanel();
    const latest = app._renderAuditPanel();
    requests[1].resolve([entry('Latest activity')]);
    await latest;
    requests[0].reject(new Error('Earlier request failed'));
    await earlier;
    assert.match(panel.innerHTML, /Latest activity/);
    assert.doesNotMatch(panel.innerHTML, /Could not load audit activity/);
});
