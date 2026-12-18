const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const frontend = join(__dirname, '..', 'frontend', 'js');

function fixture({ approve = false, deleteFailure, pendingDelete } = {}) {
    const rows = [
        { id: 31, component_type: 'casing', depth_top: 123, depth_base: 456, size: '7 in' },
        { id: 34, component_type: 'packer', depth_top: 560, depth_base: 570 },
    ];
    const calls = [];
    const confirmations = [];
    const errors = [];
    const rendererUpdates = [];
    const list = { innerHTML: '' };

    class BoreliaApp {
        currentWell = { id: 7 };
        completionData = rows;
        renderer = { setCompletionData: entries => rendererUpdates.push(entries) };
        async _api(path, options) {
            calls.push({ path, method: options?.method ?? 'GET' });
            if (options?.method === 'DELETE') {
                if (deleteFailure) throw deleteFailure;
                if (pendingDelete) await pendingDelete;
                return { status: 'ok' };
            }
            return [rows[1]];
        }
    }
    const context = {
        BoreliaApp,
        document: { getElementById: id => id === 'completionList' ? list : null },
        window: {},
    };
    runInNewContext(readFileSync(join(frontend, 'ui.js'), 'utf8'), context, { filename: 'ui.js' });
    runInNewContext(`GeoToast.error = (text) => window.captureError(text);`, context);
    context.window.captureError = text => errors.push(text);
    context.window.confirm = message => {
        confirmations.push(message);
        return approve;
    };
    runInNewContext(readFileSync(join(frontend, 'app-data.js'), 'utf8'), context, { filename: 'app-data.js' });
    const app = new BoreliaApp();
    app._renderCompletionList();
    return { app, calls, confirmations, errors, rendererUpdates, list, rows };
}

test('cancel names the intended completion component and sends no requests', async () => {
    const { app, confirmations, calls, list } = fixture();
    await app.deleteCompletionComponent(31);
    assert.equal(confirmations.length, 1);
    assert.match(confirmations[0], /casing.*123\.0.*456\.0/i);
    assert.match(confirmations[0], /permanent|cannot be undone/i);
    assert.match(list.innerHTML, /aria-label="Delete casing completion component"/);
    assert.deepEqual(calls, []);
});

test('confirmed removal deletes just the intended ID once and refreshes completion data', async () => {
    let complete;
    const pendingDelete = new Promise(resolve => { complete = resolve; });
    const { app, calls, confirmations, errors, rendererUpdates, rows, list } = fixture({ approve: true, pendingDelete });
    const first = app.deleteCompletionComponent(31);
    const duplicate = app.deleteCompletionComponent(31);
    complete();
    await Promise.all([first, duplicate]);
    assert.equal(confirmations.length, 1);
    assert.deepEqual(calls, [
        { path: '/completion/31', method: 'DELETE' },
        { path: '/wells/7/completion', method: 'GET' },
    ]);
    assert.deepEqual(rendererUpdates, [[rows[1]]]);
    assert.doesNotMatch(list.innerHTML, /CASING/);
    assert.match(list.innerHTML, /PACKER/);
    assert.deepEqual(errors, []);
});

test('a refused deletion leaves the previous list intact and shows the error', async () => {
    const { app, calls, errors, rendererUpdates, list, rows } = fixture({ approve: true, deleteFailure: new Error('unavailable') });
    const previous = list.innerHTML;
    await app.deleteCompletionComponent(31);
    assert.deepEqual(calls, [{ path: '/completion/31', method: 'DELETE' }]);
    assert.equal(list.innerHTML, previous);
    assert.deepEqual(app.completionData, rows);
    assert.deepEqual(rendererUpdates, []);
    assert.match(errors[0], /Could not delete.*try again/i);
});

test('an ID absent from the current list cannot be confirmed or deleted', async () => {
    const { app, confirmations, calls } = fixture({ approve: true });
    await app.deleteCompletionComponent(99);
    assert.deepEqual(confirmations, []);
    assert.deepEqual(calls, []);
});
