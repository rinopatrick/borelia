// Invoked by tests/test_crosswell_preview_browser.py against a throwaway DB.
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {chromium} = require('playwright');
const [base, path] = process.argv.slice(2);
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(base || '')) throw Error('Expected loopback synthetic test server');
const fixtures = JSON.parse(readFileSync(path));
(async () => {
    const browser = await chromium.launch({executablePath: process.env.BORELIA_CHROMIUM_EXECUTABLE || undefined});
    try {
        const page = await browser.newPage();
        page.setDefaultTimeout(6000);
        await page.route('**/*', route => route.request().url().startsWith(base + '/') ? route.continue() : route.abort());
        await page.goto(base);
        await page.waitForFunction(() => window.app?.wells?.length > 0 && window.app?.getActiveProjectId?.());
        await page.locator('summary').filter({hasText: 'Interpretation'}).click();
        await page.getByRole('button', {name: 'Project tops (preview)',exact:true}).click();
        const popup = page.getByRole('dialog', {name:'Cross-well projection preview'});
        const file = popup.locator('input[type=file]');
        const confirm = popup.getByRole('checkbox');
        const run = popup.getByRole('button', {name:'Preview candidates'});
        const status = popup.getByRole('status');
        await popup.getByText('Choose a request file and preview its candidates', {exact:false}).waitFor();
        const requests = [];
        page.on('request', req => {
            const url = new URL(req.url());
            if (url.pathname === '/api/correlation/project-tops-preview' || url.pathname.endsWith('/tops'))
                requests.push({path:url.pathname, method:req.method(), data:req.postDataJSON(), role:req.headers()['x-user-role']});
        });
        async function openFile(body) {
            await file.setInputFiles({name:'survey-input.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(body))});
        }
        async function submit(body) {
            await openFile(body);
            await popup.getByText('Reviewed locally.',{exact:false}).waitFor();
            await confirm.check();
            await run.click();
        }
        await openFile({...fixtures.valid,target:{...fixtures.valid.target, picks:[]}});
        await popup.getByText('Target picks and extra fields',{exact:false}).waitFor();
        assert.equal(await run.isDisabled(), true);
        assert.equal(requests.length, 0);
        await openFile(fixtures.valid);
        await popup.getByText('Datum: SYNTHETIC:MSL:v1.', {exact:false}).waitFor();
        assert.equal(requests.length, 0);
        assert.equal(await run.isDisabled(), true);
        await confirm.check();
        await run.click();
        await popup.getByText('1 of 1 projected.',{exact:false}).waitFor();
        const values = await popup.locator('tbody tr').first().locator('td').allTextContents();
        assert.equal(values[0], 'source-1');
        assert.equal(values[1], 'candidate');
        assert.equal(Number(values[2]),133);
        assert.match(values[3],/ ft$/);
        assert.equal(requests.length, 1);
        assert.deepEqual(requests[0], {path:'/api/correlation/project-tops-preview', method:'POST', data:fixtures.valid, role:'viewer'});
        await openFile({...fixtures.valid, target_search_tvdss_m: [200,100]});
        await popup.getByText('increasing target search interval', {exact:false}).waitFor();
        assert.equal(await popup.locator('tbody tr').count(),0);
        assert.equal(await run.isDisabled(),true);
        assert.equal(requests.length,1);
        await submit({...fixtures.valid,target_search_tvdss_m:[95,135]});
        await popup.getByText('target coverage gap',{exact:true}).waitFor();
        assert.equal(await popup.locator('tbody td').nth(2).innerText(),'—');
        assert.equal(await popup.locator('tbody td').nth(3).innerText(),'—');
        await submit(fixtures.forbidden);
        await status.getByText('well membership required', {exact:false}).waitFor();
        assert.equal(await popup.locator('tbody tr').count(),0);
        await popup.getByRole('button',{name:'Close projection preview'}).click();
        assert.equal(await popup.isVisible(), false);
        await page.waitForFunction(() => !document.querySelector('#crosswellInputFile').value, null, {timeout:2000});
        assert.equal(requests.length,3);
        assert.equal(requests.every(x=>x.path==='/api/correlation/project-tops-preview'),true);
        console.log('Read-only real API: fresh viewer confirmed supplied surveys, ft candidate, abstention, 403, zero writes.');
    } finally { await browser.close(); }
})().catch(err => {console.error(err);process.exitCode=1;});
