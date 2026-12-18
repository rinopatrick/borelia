const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const { runInNewContext } = require('node:vm');

const source = readFileSync(join(__dirname, '..', 'frontend', 'js', 'app-data.js'), 'utf8');

function workbench(...answers) {
    const requests = [];
    const notices = [];
    const dialogs = [];
    const surveyStatus = { textContent: '' };
    class BoreliaApp {
        currentWell = { id: 7 };
        async _api(path, { method, body }) {
            requests.push({ path, method, points: JSON.parse(body).points });
            return { points: 2, tvd_range: [0, 100] };
        }
    }

    runInNewContext(source, {
        BoreliaApp,
        document: { getElementById: () => surveyStatus },
        GeoModal: { show: async args => {
            dialogs.push(args);
            const answer = answers.shift();
            return typeof answer === 'function' ? answer() : answer ?? null;
        } },
        GeoToast: {
            warn: msg => notices.push(msg),
            error: msg => notices.push(msg),
            success: () => {},
        },
        GeoLoading: { show: () => {}, hide: () => {} },
    });

    return { app: new BoreliaApp(), requests, notices, dialogs };
}

for (const [label, row] of [
    ['silently discarded MD', 'not a depth,0,0'],
    ['trailing junk after a number', '100m,5,10'],
    ['missing angle', '100,,10'],
    ['nonfinite angle', '100,5,Infinity'],
    ['exponent overflow', '100,5,1e999'],
    ['extra column', '100,5,10,20'],
]) {
    test(`an invalid row (${label}) does not replace the survey`, async () => {
        const pasted = `MD,INC,AZI\r\n\r\n0,0,0\r\n${row}\r\n200,10,30`;
        const { app, requests, notices, dialogs } = workbench({ data: pasted }, null);
        await app.openTrajectoryEditor();
        assert.deepEqual(requests, []);
        assert.match(notices[0], /Line 4:/);
        assert.equal(dialogs[1].fields[0].value, pasted);
    });
}

test('valid signed decimal and scientific formats preserve all rows in a single request', async () => {
    const pasted = '\r\n md , inc , azi \r\n\r\n +0 , .5 , 0. \r\n 1e2, 2.5, +1.5E+2 \r\n 2e2, 5e-1, -5 \r\n';
    const { app, requests, notices } = workbench({ data: pasted });
    await app.openTrajectoryEditor();
    assert.deepEqual(notices, []);
    assert.deepEqual(requests, [{ path: '/wells/7/trajectory', method: 'POST', points: [
        { md: 0, inc: 0.5, azi: 0 },
        { md: 100, inc: 2.5, azi: 150 },
        { md: 200, inc: 0.5, azi: -5 },
    ] }]);
});

test('a corrected submission uses both rows and only writes after correction', async () => {
    const { app, requests, notices } = workbench({ data: '0,0,0\n100,5 degrees,10' }, { data: '0,0,0\n100,5,10' });
    await app.openTrajectoryEditor();
    assert.match(notices[0], /Line 2:/);
    assert.deepEqual(requests, [{ path: '/wells/7/trajectory', method: 'POST', points: [
        { md: 0, inc: 0, azi: 0 },
        { md: 100, inc: 5, azi: 10 },
    ] }]);
});

test('a single valid row still does not replace the survey', async () => {
    const { app, requests, notices } = workbench({ data: '0,0,0' }, null);
    await app.openTrajectoryEditor();
    assert.deepEqual(requests, []);
    assert.match(notices[0], /at least 2 survey points/);
});

test('switching the selected well while editing cannot redirect the replacement', async () => {
    const fixture = workbench(() => {
        fixture.app.currentWell = { id: 8 };
        return { data: '0,0,0\n100,5,10' };
    });
    await fixture.app.openTrajectoryEditor();
    assert.deepEqual(fixture.requests, []);
    assert.match(fixture.notices[0], /selected well changed/);
});
