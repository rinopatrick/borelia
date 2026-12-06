#!/usr/bin/env node
/**
 * Browser smoke for 3D SEG-Y: upload, volume selectors, inline/crossline
 * sections, 3D fault linkage, surface/depth, compartments, migration, tie, and prospects.
 */
const { chromium } = require('playwright');

function buildVolume() {
  const nInlines = 6;
  const nCrosslines = 48;
  const ns = 40;
  const textual = Buffer.alloc(3200, 0x20);
  const binary = Buffer.alloc(400);
  binary.writeUInt16BE(2000, 16);
  binary.writeUInt16BE(ns, 20);
  binary.writeUInt16BE(5, 24);
  const traces = [];
  let seed = 11;
  const random = () => {
    seed = (seed * 1664525 + 1013904223) >>> 0;
    return seed / 0xffffffff;
  };
  for (let inline = 0; inline < nInlines; inline += 1) {
    for (let crossline = 0; crossline < nCrosslines; crossline += 1) {
      const header = Buffer.alloc(240);
      header.writeUInt16BE(ns, 114);
      header.writeUInt32BE(100 + inline, 188);
      header.writeUInt32BE(200 + crossline, 192);
      const data = Buffer.alloc(ns * 4);
      const center = crossline < 24 ? 10 : 14;
      for (let sample = 0; sample < ns; sample += 1) {
        const offset = sample - center;
        const event = Math.abs(offset) <= 2 ? [0.1, 0.5, 1.0, 0.5, 0.1][offset + 2] : 0;
        data.writeFloatBE((random() - 0.5) * 0.01 + event, sample * 4);
      }
      traces.push(Buffer.concat([header, data]));
    }
  }
  return Buffer.concat([textual, binary, ...traces]);
}

(async () => {
  const base = (process.env.BORELIA_BASE_URL || process.env.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
  const browser = await chromium.launch({ headless: true });
  let out;
  const errors = [];
  const httpErrors = [];

  try {
    const page = await browser.newPage();
    await page.addInitScript(() => localStorage.setItem('borelia_active_role', 'admin'));
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
    page.on('response', res => {
      if (res.status() >= 400) httpErrors.push(`${res.status()} ${res.url()}`);
    });

    await page.goto(base, { waitUntil: 'domcontentloaded' });
    await page.waitForFunction(
      () => typeof app !== 'undefined' && typeof app.loadProjects === 'function' && Boolean(app.currentWell?.id),
      { timeout: 20000 },
    );

    const encoded = buildVolume().toString('base64');
    const result = await page.evaluate(async (base64) => {
      let line = null;
      try {
        const bytes = Uint8Array.from(atob(base64), char => char.charCodeAt(0));
        const file = new File([bytes], 'e2e-volume.sgy', { type: 'application/octet-stream' });
        await app.loadProjects();
        const projectId = app._segyProjectId();
        if (!projectId) return { ok: false, reason: 'no project' };
        const form = new FormData();
        form.append('file', file);
        form.append('name', 'E2E 3D Volume');
        line = await app._api(`/projects/${projectId}/seismic`, { method: 'POST', body: form });
        await app.loadSeismicLines();
        await app.loadSeismicLine(line.id);
        const volumeOk = app._segyVolume?.is_3d === true
          && document.querySelectorAll('#segyInlineSelect option').length === 6
          && document.querySelectorAll('#segyCrosslineSelect option').length === 48;

        await app.loadSeismicVolumeSection('inline', 100);
        const inlineOk = app._segySection?.mode === 'inline' && app._segySection.labels[0] === 200;

        await app.loadSeismicVolumeSection('inline', 100);
        app._segyPicks = [{ trace: 2, sample: 10 }];
        await app.saveSeismicHorizon();
        const horizonOk = (app._segyHorizons || []).some(h => h.mode === 'inline' && h.section_value === 100);

        await app.loadSeismicVolumeSection('inline', 100);
        app._segyPicks = [{ trace: 10, sample: 10 }];
        await app.autoTrackSeismic();
        const autoTrackOk = (app._segyHorizons || []).some(h => h.mode === 'inline' && h.picks.length >= 20);

        await app.loadSeismicVolumeSection('crossline', 247);
        const crosslineOk = app._segySection?.mode === 'crossline' && app._segySection.labels.length === 6;

        document.getElementById('segyInlineSpacing').value = '25';
        document.getElementById('segyCrosslineSpacing').value = '25';
        const geometryVelocity = await app._api(`/projects/${line.project_id}/velocity-models`, {
          method: 'POST',
          body: JSON.stringify({ name: 'E2E Geometry 2500', kind: 'constant', velocity_m_s: 2500 }),
        });
        app._segyVelocityModels = [geometryVelocity];
        app._populateVelocityModels([geometryVelocity]);
        document.getElementById('segyVelocityModel').value = String(geometryVelocity.id);
        await app.linkSeismicFaults3D();
        const geometry = app._segyFaultLinks?.[0]?.geometry || {};
        const geometryOk = geometry.throw_m > 0 && geometry.dip_angle_deg != null;

        for (const inline of [100, 101]) {
          await app._api(`/seismic/${line.id}/horizons`, {
            method: 'POST',
            body: JSON.stringify({
              name: 'E2E Surface',
              mode: 'inline',
              section_value: inline,
              picks: [{ trace: 2, sample: 10 }, { trace: 10, sample: 10 }, { trace: 20, sample: 14 }],
            }),
          });
        }
        document.getElementById('segySurfaceName').value = 'E2E Surface';
        document.getElementById('segySurfaceHorizon').value = 'E2E Surface';
        await app.buildSeismicSurface();
        const surfaceOk = app._segySurface?.grid?.length > 0 && (app._segySurfaces || []).length > 0;

        const velocity = await app._api(`/projects/${line.project_id}/velocity-models`, {
          method: 'POST',
          body: JSON.stringify({ name: 'E2E 2500', kind: 'constant', velocity_m_s: 2500 }),
        });
        await app._api(`/seismic/${line.id}/surfaces/${app._segySurface.id}/depth`, {
          method: 'POST',
          body: JSON.stringify({ velocity_model_id: velocity.id }),
        });
        await app.loadSeismicSurface(app._segySurface.id);
        const depthOk = (app._segySurface?.depth_grid || []).length > 0;

        document.getElementById('segyCompartmentContact').value = '1000';
        await app.buildCompartments();
        const compartmentsOk = (app._segyCompartments || []).length > 0;

        document.getElementById('segyMigrationVelocity').value = '2000';
        document.getElementById('segyMigrationInline').value = '12';
        document.getElementById('segyMigrationCrossline').value = '12';
        await app.run3dMigration();
        const migrationOk = (app._segyMigrationSection?.data || []).length > 0;

        document.getElementById('fenceStart').value = '100,200';
        document.getElementById('fenceEnd').value = '100,247';
        await app.addFenceSegment();
        const fenceOk = (app._segyFences || []).length > 0;

        document.getElementById('mapMode').value = 'seismic';
        await app.renderWellMap();
        const mapOk = (app._projectMap?.lines || []).length > 0;

        if (!app.currentWell && app.projects?.[0]) {
          await app.loadWells(app.projects[0].id);
          if (app.wells?.length) await app.selectWell(app.wells[0].id);
        }

        let tieOk = false;
        let uncertaintyOk = false;
        if (app.currentWell?.id) {
          document.getElementById('segyTieInline').value = '101';
          document.getElementById('segyTieCrossline').value = '201';
          await app.createSeismicTie();
          tieOk = app._segyTie?.correlation != null;

          const uncertainty = await app._api(`/wells/${app.currentWell.id}/petro-uncertainty`, {
            method: 'POST',
            body: JSON.stringify({ iterations: 20, variation_pct: 10, seed: 1 }),
          });
          uncertaintyOk = (uncertainty.depth || []).length > 0;
        }

        document.getElementById('prospectName').value = 'E2E Prospect';
        document.getElementById('prospectContact').value = '1000';
        await app.createProspect();
        const prospectOk = (app._segyProspects || []).length > 0 && app._segyProspects[0].result?.stoiip?.p50_m3 > 0;

        document.getElementById('portfolioName').value = 'E2E Portfolio';
        await app.buildProspectPortfolio();
        const portfolioOk = (app._segyPortfolios || []).length > 0;

        return {
          ok: (
            volumeOk
            && inlineOk
            && crosslineOk
            && horizonOk
            && autoTrackOk
            && geometryOk
            && surfaceOk
            && depthOk
            && migrationOk
            && tieOk
            && uncertaintyOk
            && prospectOk
            && portfolioOk
            && compartmentsOk
            && fenceOk
            && mapOk
            && (app._segyFaultLinks || []).length > 0
          ),
          lineId: line.id,
          volumeOk,
          inlineOk,
          crosslineOk,
          horizonOk,
          autoTrackOk,
          geometryOk,
          surfaceOk,
          depthOk,
          tieOk,
          tieCorrelation: app._segyTie?.correlation ?? null,
          tieShiftMs: app._segyTie?.shift_ms ?? null,
          prospectOk,
          portfolioOk,
          compartmentsOk,
          compartmentCount: (app._segyCompartments || []).length,
          migrationOk,
          migrationDepthSamples: (app._segyMigrationSection?.depths_m || []).length,
          uncertaintyOk,
          fenceOk,
          mapOk,
          portfolioEmv: app._segyPortfolios?.[0]?.result?.portfolio?.total_emv ?? null,
          prospectP50: app._segyProspects?.[0]?.result?.stoiip?.p50_m3 ?? null,
          surfaceName: app._segySurface?.name || '',
          throwMs: geometry.throw_ms,
          throwM: geometry.throw_m,
          dipAngle: geometry.dip_angle_deg,
          polygonPoints: (app._segyFaultLinks?.[0]?.polygon || []).length,
          links: (app._segyFaultLinks || []).length,
          sectionMode: app._segySection?.mode,
          status: document.getElementById('segyStatus')?.textContent || '',
        };
      } catch (error) {
        return { ok: false, reason: error.message };
      } finally {
        if (line?.id) {
          await app._api(`/seismic/${line.id}`, { method: 'DELETE' }).catch(() => null);
        }
      }
    }, encoded);

    out = {
      ...result,
      http_errors: httpErrors.length,
      httpErrors,
      js_errors: errors.length,
      errors,
    };
  } catch (err) {
    out = { ok: false, reason: err.message, httpErrors, errors };
  } finally {
    await browser.close();
  }

  console.log(JSON.stringify(out, null, 2));
  process.exit(out?.ok && errors.length === 0 && httpErrors.length === 0 ? 0 : 1);
})();
