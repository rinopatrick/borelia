#!/usr/bin/env node
const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { chromium } = require('playwright');

const frontend = join(__dirname, '..', 'frontend');

async function testBulkReceipts(page) {
    await page.evaluate(async () => {
        const modal = document.querySelector('#bulkImportModal');
        modal.style.display = 'flex';
        window.batchRequests = [];
        window.wellSelections = [];
        window.app._ensureWellByName = async (name) => {
            window.wellSelections.push(name);
            return { well: { id: 12 }, created: false };
        };
        window.XMLHttpRequest = class {
            upload = {};
            open(method, path) { this.method = method; this.path = path; }
            send(form) {
                const file = form.get('file').name;
                window.batchRequests.push({ file, path: this.path, method: this.method });
                const clean = file === 'clean.las';
                const failed = file === 'failed.las';
                const warnings = clean ? [] : ['Skipped 1 incomplete ~A row'];
                const run = clean ? 43 : 44;
                this.status = failed ? 400 : 200;
                this.responseText = JSON.stringify(failed ? { detail: 'Invalid LAS' } : {
                    num_points: clean ? 2 : 3,
                    warnings,
                    log_run_id: run,
                    import_receipt: {
                        run_id: run,
                        samples_imported: clean ? 2 : 3,
                        depth: { mnemonic: 'DEPT', unit: clean ? 'FT' : 'M' },
                        curves: [{ mnemonic: 'GR', unit: clean ? 'API' : '<unit>', valid: 2, missing: clean ? 0 : 1 }],
                        warnings,
                    },
                });
                this.onload();
            }
        };
        const files = ['clean.las', 'failed.las', 'warned.las']
            .map(name => new File(['WELL. : Shared Well'], name, { type: 'text/plain' }));
        await window.app._startBulkImport(files);
    });

    const list = page.locator('#bulkImportList');
    const clean = list.getByText('Review LAS import (run #43)', { exact: true });
    const warned = list.getByText('Review LAS import (run #44)', { exact: true });
    await warned.waitFor({ timeout: 4000 });
    assert.equal(await list.locator('details').count(), 2);
    assert.equal(await list.getByText('Invalid LAS', { exact: true }).count(), 1);
    const receiptsBeforeOpen = await list.locator('.las-import-receipt').count();
    assert.equal(receiptsBeforeOpen, 0);
    await clean.click();
    await list.getByText('Depth: DEPT (FT)', { exact: true }).waitFor();
    await warned.click();
    await list.getByText('Depth: DEPT (M)', { exact: true }).waitFor();
    assert.equal(await list.getByText('<unit>', { exact: true }).count(), 1);
    await clean.click();
    await clean.click();
    await list.getByText('Run #43 · Accepted samples: 2', { exact: true }).waitFor();
    assert.equal(await list.getByText('Run #44 · Accepted samples: 3', { exact: true }).count(), 1);
    assert.deepEqual(await page.evaluate(() => window.wellSelections), ['Shared Well', 'Shared Well', 'Shared Well']);
    assert.deepEqual(await page.evaluate(() => window.batchRequests), ['clean.las', 'failed.las', 'warned.las'].map(file => ({
        file, path: '/api/wells/12/upload-las', method: 'POST',
    })));
    console.log('Bulk LAS receipts: the same well has two distinct results; opening either adds no uploads');
}

(async () => {
    const browser = await chromium.launch({ executablePath: process.env.BORELIA_CHROMIUM_EXECUTABLE || undefined });
    try {
        const page = await browser.newPage();
        await page.setContent(`
            <button data-action="app.uploadLAS">Upload LAS</button>
            <div id="toastContainer"></div>
            <div id="loadingOverlay"><span id="loadingText"></span></div>
        `);
        const html = readFileSync(join(frontend, 'index.html'), 'utf8');
        await page.evaluate(html => {
            const markup = new DOMParser().parseFromString(html, 'text/html');
            document.body.append(markup.querySelector('#modalOverlay'), markup.querySelector('#bulkImportModal'));
            window.lasUploads = [];
            window.BoreliaApp = class {
                currentWell = { id: 12 };
                getActiveProjectId() { return null; }
                _authHeaders() { return {}; }
                _applyUploadedLASVersion() {}
            };
            window.fetch = async (path, options) => {
                window.lasUploads.push({ path, method: options.method, file: options.body.get('file').name });
                const warnings = ['Skipped 1 incomplete ~A row: expected 3 columns'];
                return Response.json({
                    filename: 'synthetic.las',
                    log_run_id: 42,
                    curves: ['DEPT', 'GR', 'RHOB'],
                    num_points: 3,
                    warnings,
                    import_receipt: {
                        run_id: 42,
                        samples_imported: 3,
                        depth: { mnemonic: 'DEPT', unit: 'M' },
                        curves: [
                            { mnemonic: 'GR', unit: '<custom>', valid: 2, missing: 1 },
                            { mnemonic: 'RHOB', unit: null, valid: 3, missing: 0 },
                        ],
                        warnings,
                    },
                });
            };
        }, html);
        for (const file of ['ui.js', 'actions.js', 'app-data.js']) {
            await page.addScriptTag({ path: join(frontend, 'js', file) });
        }
        await page.evaluate(() => { window.app = new window.BoreliaApp(); });
        const [picker] = await Promise.all([
            page.waitForEvent('filechooser'),
            page.getByRole('button', { name: 'Upload LAS' }).click(),
        ]);
        await picker.setFiles({
            name: 'synthetic.las', mimeType: 'text/plain', buffer: Buffer.from('synthetic UI fixture'),
        });

        const receipt = page.getByRole('dialog', { name: 'LAS import receipt' });
        await receipt.waitFor({ timeout: 4000 });
        assert.equal(await receipt.getByText('synthetic.las', { exact: true }).count(), 1);
        assert.equal(await receipt.getByText('Run #42').count(), 1);
        assert.equal(await receipt.getByText('Accepted samples: 3').count(), 1);
        assert.equal(await receipt.getByText('DEPT (M)').count(), 1);
        assert.equal(await receipt.getByText('Skipped 1 incomplete ~A row: expected 3 columns').count(), 1);
        assert.deepEqual(await receipt.getByRole('row').nth(1).locator('th, td').allTextContents(), ['GR', '<custom>', '2', '1']);
        assert.deepEqual(await receipt.getByRole('row').nth(2).locator('th, td').allTextContents(), ['RHOB', 'Not reported', '3', '0']);

        await receipt.getByRole('button', { name: 'Close', exact: true }).click();
        await receipt.waitFor({ state: 'hidden', timeout: 3000 });
        assert.deepEqual(await page.evaluate(() => window.lasUploads), [
            { path: '/api/wells/12/upload-las', method: 'POST', file: 'synthetic.las' },
        ]);
        console.log('LAS import receipt: visible, correct, and close does not upload again');
        await testBulkReceipts(page);
    } finally {
        await browser.close();
    }
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
