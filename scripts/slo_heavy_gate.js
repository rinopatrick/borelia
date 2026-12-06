#!/usr/bin/env node
/** Heavy-endpoint SLO gate: wedge-model latency, prospect-maps valid +
 *  oversize-reject latency. Seeds a synthetic 11x11 SEG-Y volume via API
 *  so valid (121x500 <= 2M) returns 200 and oversize (121x20000 > 2M) rejects with 400.
 *  Requires backend running; playwright NOT needed (pure API). */

const AUTH_HEADERS = process.env.BORELIA_AUTH_TOKEN
  ? { Authorization: `Bearer ${process.env.BORELIA_AUTH_TOKEN}` }
  : { 'X-User-Role': 'admin' };

const SLO = {
  wedgeP95Ms: Number(process.env.SLO_WEDGE_P95_MS || 15000),
  mapsValidP95Ms: Number(process.env.SLO_MAPS_P95_MS || 15000),
  oversizeRejectMs: Number(process.env.SLO_OVERSIZE_REJECT_MS || 10000),
};

function segyVolume(nInlines = 11, nCrosslines = 11) {
  const textual = Buffer.alloc(3200, 0x20);
  const binary = Buffer.alloc(400);
  const ns = 12;
  binary.writeUInt16BE(2000, 16);
  binary.writeUInt16BE(ns, 20);
  binary.writeUInt16BE(5, 24);
  let seed = 41;
  const random = () => { seed = (seed * 1664525 + 1013904223) >>> 0; return seed / 0xffffffff; };
  const traces = [];
  for (let inline = 0; inline < nInlines; inline += 1) {
    for (let crossline = 0; crossline < nCrosslines; crossline += 1) {
      const header = Buffer.alloc(240);
      header.writeUInt16BE(ns, 114);
      header.writeUInt32BE(100 + inline, 188);
      header.writeUInt32BE(200 + crossline, 192);
      const data = Buffer.alloc(ns * 4);
      for (let s = 0; s < ns; s += 1) data.writeFloatBE((random() - 0.5) * 0.02, s * 4);
      traces.push(Buffer.concat([header, data]));
    }
  }
  return Buffer.concat([textual, binary, ...traces]);
}

async function api(base, path, opts = {}) {
  const t0 = Date.now();
  const res = await fetch(base + path, {
    signal: AbortSignal.timeout(30000),
    ...opts,
    headers: { 'Content-Type': 'application/json', ...AUTH_HEADERS, ...(opts.headers || {}) },
  });
  const ms = Date.now() - t0;
  const text = await res.text();
  let body = null;
  try { body = JSON.parse(text); } catch (_) { /* non-JSON */ }
  return { status: res.status, ms, body, text: text.slice(0, 200) };
}

async function apiUpload(base, path, fileBuffer, fields) {
  const t0 = Date.now();
  const form = new FormData();
  form.append('file', new Blob([fileBuffer], { type: 'application/octet-stream' }), 'slo.sgy');
  for (const [k, v] of Object.entries(fields)) form.append(k, v);
  const res = await fetch(base + path, {
    method: 'POST',
    signal: AbortSignal.timeout(30000),
    headers: { ...AUTH_HEADERS },
    body: form,
  });
  const ms = Date.now() - t0;
  const body = await res.json().catch(() => null);
  return { status: res.status, ms, body };
}

function pct(values, p) {
  if (!values.length) return 0;
  const s = [...values].sort((a, b) => a - b);
  return s[Math.min(s.length - 1, Math.floor((p / 100) * s.length))];
}

(async () => {
  const base = (process.env.BORELIA_BASE_URL || process.env.BASE_URL || 'http://127.0.0.1:8000').replace(/\/+$/, '');
  const out = { checks: {} };
  let pid = null;
  let lineId = null;

  try {
    const createdProj = await api(base, '/api/projects/', {
      method: 'POST',
      body: JSON.stringify({ name: `SLO Heavy ${Date.now()}` }),
    });
    if (createdProj.status !== 201 || !createdProj.body?.id) {
      throw new Error('project create: ' + createdProj.status + ' ' + createdProj.text);
    }
    pid = createdProj.body.id;

    const up = await apiUpload(base, `/api/projects/${pid}/seismic`, segyVolume(11, 11), { name: 'SLO Volume 11x11' });
    if (up.status !== 201 || !up.body?.id) throw new Error('upload: ' + up.status + ' ' + JSON.stringify(up.body));
    lineId = up.body.id;

    for (let il = 0; il < 11; il += 1) {
      const picks = Array.from({ length: 11 }, (_, xl) => ({ trace: xl, sample: 2 + ((il + xl) % 4) }));
      const hz = await api(base, `/api/seismic/${lineId}/horizons`, {
        method: 'POST',
        body: JSON.stringify({
          name: 'SLO Top',
          mode: 'inline',
          section_value: 100 + il,
          picks,
        }),
      });
      if (hz.status !== 201) throw new Error('horizon: ' + hz.status + ' ' + hz.text);
    }

    const surf = await api(base, `/api/seismic/${lineId}/surfaces`, {
      method: 'POST',
      body: JSON.stringify({
        name: 'SLO Surface 11x11',
        horizon_name: 'SLO Top',
        max_grid: 64,
        inline_spacing_m: 25,
        crossline_spacing_m: 25,
      }),
    });
    if (surf.status !== 201 || !surf.body?.id) throw new Error('surface: ' + surf.status + ' ' + surf.text);

    const model = await api(base, `/api/projects/${pid}/velocity-models`, {
      method: 'POST',
      body: JSON.stringify({ name: 'SLO 2000', kind: 'constant', velocity_m_s: 2000 }),
    });
    if (model.status !== 201 || !model.body?.id) throw new Error('velocity-model: ' + model.status + ' ' + model.text);

    const conv = await api(base, `/api/seismic/${lineId}/surfaces/${surf.body.id}/depth`, {
      method: 'POST',
      body: JSON.stringify({ velocity_model_id: model.body.id }),
    });
    if (conv.status !== 200 || !conv.body?.id) throw new Error('depth: ' + conv.status + ' ' + conv.text);
    const surface = conv.body;

    // Wedge-model latency (5 runs, stateless).
    const wedgeMs = [];
    for (let i = 0; i < 5; i += 1) {
      const r = await api(base, '/api/seismic/wedge-model', {
        method: 'POST',
        body: JSON.stringify({
          ai_top: 13800000,
          ai_reservoir: 20800000,
          ai_base: 13800000,
          velocity_m_s: 3000,
          freqs_hz: [20, 30, 40],
          thickness_m: Array.from({ length: 31 }, (_, k) => k * 2),
        }),
      });
      if (r.status !== 200) throw new Error('wedge-model: ' + r.status + ' ' + r.text);
      wedgeMs.push(r.ms);
    }

    // Valid prospect-maps latency (3 runs, 11x11 x 500 = 60,500 <= 2M).
    const mapsMs = [];
    for (let i = 0; i < 3; i += 1) {
      const r = await api(base, `/api/projects/${pid}/prospect-maps`, {
        method: 'POST',
        body: JSON.stringify({
          surface_id: surface.id,
          contact_depth_m: 1000,
          porosity: 0.2,
          water_saturation: 0.3,
          net_to_gross: 0.8,
          iterations: 500,
          seed: 7,
        }),
      });
      if (r.status !== 200) throw new Error('prospect-maps valid: ' + r.status + ' ' + r.text);
      mapsMs.push(r.ms);
    }

    // Oversize reject path: 11x11 = 121 cells x 20000 iterations = 2,420,000 > 2,000,000 -> 400.
    const big = await api(base, `/api/projects/${pid}/prospect-maps`, {
      method: 'POST',
      body: JSON.stringify({
        surface_id: surface.id,
        contact_depth_m: 1000,
        iterations: 20000,
        seed: 7,
      }),
    });

    out.checks = {
      wedge_p95_ms: pct(wedgeMs, 95),
      maps_valid_p95_ms: pct(mapsMs, 95),
      oversize_status: big.status,
      oversize_ms: big.ms,
    };
    const okWedge = out.checks.wedge_p95_ms <= SLO.wedgeP95Ms;
    const okMaps = out.checks.maps_valid_p95_ms <= SLO.mapsValidP95Ms;
    const okOversize = big.status === 400 && big.ms <= SLO.oversizeRejectMs;
    out.ok = okWedge && okMaps && okOversize;
    out.thresholds = SLO;
    if (!out.ok) out.reason = JSON.stringify({ okWedge, okMaps, okOversize });
  } catch (e) {
    out.ok = false;
    out.reason = e.message;
  } finally {
    if (lineId !== null) {
      await api(base, `/api/seismic/${lineId}`, { method: 'DELETE' }).catch(() => null);
    }
    if (pid !== null) {
      await api(base, `/api/projects/${pid}`, { method: 'DELETE' }).catch(() => null);
    }
  }

  console.log(JSON.stringify(out, null, 2));
  process.exit(out.ok ? 0 : 1);
})();
