// Keep this standalone from correlation overlays, which use target picks for other workflows.
(() => {
    const $ = id => document.getElementById(id);
    const dialog = $('crosswellPreview');
    const file = $('crosswellInputFile');
    const confirm = $('crosswellConfirm');
    const run = $('crosswellRun');
    const status = $('crosswellStatus');
    const results = $('crosswellResults');
    const emptyGuidance = results.textContent;
    let generation = 0;
    let session;
    let request;
    let controller;
    const context = () => JSON.stringify([window.app?.getActiveProjectId?.(), window.app?.authUser, window.app?.currentRole]);
    const current = key => dialog.open && generation === key && session === context();

    function reset() {
        generation++;
        controller?.abort();
        controller = null;
        request = null;
        confirm.disabled = true;
        confirm.checked = false;
        run.disabled = true;
        $('crosswellInputSummary').textContent = '';
        status.textContent = '';
        results.dataset.empty = 'true';
        results.textContent = emptyGuidance;
    }

    function fields(obj, allowed) {
        return obj && typeof obj === 'object' && !Array.isArray(obj) && Object.keys(obj).every(key => allowed.includes(key));
    }
    function validID(value) {
        return Number.isInteger(value) && value > 0 && value <= 2147483647;
    }
    function validText(value) {
        return typeof value === 'string' && value.trim().length > 0 && value.length <= 128;
    }
    function pair(value) {
        return Array.isArray(value) && value.length === 2 && value.every(Number.isFinite);
    }
    function validWell(w) {
        if (!fields(w, ['well_id','log_run_id','md_mnemonic','survey']) || !validID(w.well_id) || !validID(w.log_run_id)) return false;
        const s = w.survey;
        return (w.md_mnemonic === undefined || ['MD','DEPT','DEPTH'].includes(w.md_mnemonic)) &&
            fields(s, ['survey_id','vertical_datum_id','md_unit','md_registration_verified','stations']) &&
            validText(s.survey_id) && validText(s.vertical_datum_id) && ['m','ft'].includes(s.md_unit) &&
            s.md_registration_verified === true && Array.isArray(s.stations) && s.stations.length >= 2 &&
            s.stations.length <= 4096 && s.stations.every(pair);
    }
    function readRequest(raw) {
        const p = JSON.parse(raw);
        if (!fields(p, ['source','target','source_tops','target_search_tvdss_m']) || !validWell(p.source) || !validWell(p.target))
            throw Error('Choose a projection request with explicit well/run IDs, registered stations, and survey identifiers. Target picks and extra fields are not accepted.');
        if (p.source.well_id === p.target.well_id) throw Error('Choose two different wells.');
        if (p.source.survey.vertical_datum_id !== p.target.survey.vertical_datum_id) throw Error('The surveys do not identify the same vertical datum.');
        if (!pair(p.target_search_tvdss_m) || p.target_search_tvdss_m[0] >= p.target_search_tvdss_m[1])
            throw Error('Supply an increasing target search interval in metres TVDSS.');
        if (!Array.isArray(p.source_tops) || !p.source_tops.length || p.source_tops.length > 64 ||
            !p.source_tops.every(m => fields(m, ['source_md','marker_id']) && validText(m.marker_id) && Number.isFinite(m.source_md)))
            throw Error('Supply 1–64 named source markers and their measured depths.');
        return p;
    }

    function display(w) {
        const name = window.app?.wells?.find(v => Number(v.id) === w.well_id)?.name;
        return (name ? name + ' ' : '') + '(well #' + w.well_id + ', run #' + w.log_run_id + ', survey ' +
            w.survey.survey_id + ', MD ' + w.survey.md_unit + ', ' + w.survey.stations.length + ' stations)';
    }
    function cell(row, kind, text) {
        const el = document.createElement(kind);
        el.textContent = text;
        if (kind === 'th') el.scope = 'col';
        row.append(el);
    }
    function render(data, p) {
        if (data?.preview_only !== true || data.survey_provenance !== 'caller_supplied' ||
            data.source_log_run_id !== p.source.log_run_id || data.target_log_run_id !== p.target.log_run_id ||
            !Array.isArray(data.projection?.markers)) throw Error('Unexpected preview response. No results shown.');
        const { projection } = data;
        const table = document.createElement('table');
        const head = table.createTHead().insertRow();
        for (const label of ['Source marker', 'Result', 'Target TVDSS (m)', 'Target measured depth', 'GR similarity']) cell(head, 'th', label);
        const body = table.createTBody();
        for (const marker of projection.markers) {
            const row = body.insertRow();
            const ok = marker.status === 'candidate';
            cell(row, 'td', marker.marker_id);
            cell(row, 'td', String(marker.status).replaceAll('_',' '));
            cell(row, 'td', ok && Number.isFinite(marker.target_tvdss_m) ? String(marker.target_tvdss_m) : '—');
            cell(row, 'td', ok && Number.isFinite(marker.target_md) ? marker.target_md + ' ' + marker.target_md_unit : '—');
            cell(row, 'td', ok && Number.isFinite(marker.similarity) ? marker.similarity.toFixed(3) : '—');
        }
        const n = projection.markers.filter(m => m.status === 'candidate').length;
        status.textContent = n + ' of ' + projection.markers.length + ' projected. Caller-supplied surveys; similarity is not probability. Nothing saved.';
        results.dataset.empty = 'false';
        results.replaceChildren(table);
    }

    $('openCrosswellPreview').addEventListener('click', () => {
        reset();
        file.value = '';
        session = context();
        dialog.showModal();
        file.focus();
    });
    dialog.addEventListener('close', () => { if (!dialog.open) { reset(); file.value = ''; } });
    file.addEventListener('change', async () => {
        reset();
        const key = generation;
        const input = file.files?.[0];
        if (!input) return;
        try {
            if (input.size > 1048576) throw Error('Request exceeds the 1 MiB limit.');
            const raw = await input.text();
            if (!current(key)) return;
            const p = readRequest(raw);
            request = p;
            $('crosswellInputSummary').textContent = 'From ' + display(p.source) + ' to ' + display(p.target) +
                '. Datum: ' + p.source.survey.vertical_datum_id + '. Source markers: ' + p.source_tops.length +
                '. Search: ' + p.target_search_tvdss_m.join(' to ') + ' m TVDSS.';
            confirm.disabled = false;
            status.textContent = 'Reviewed locally. The station and marker data are not sent until you confirm and preview.';
        } catch (err) { if (current(key)) status.textContent = 'Cannot read request: ' + err.message; }
    });
    confirm.addEventListener('change', () => { run.disabled = !confirm.checked || !request; });
    run.addEventListener('click', async () => {
        if (!request || !confirm.checked || controller) return;
        if (!current(generation)) { reset(); status.textContent = 'Session changed. Close and reopen this preview.'; return; }
        const key = generation, p = request;
        controller = new AbortController();
        run.disabled = true;
        confirm.disabled = true;
        results.replaceChildren();
        status.textContent = 'Comparing the selected runs…';
        try {
            const data = await window.app._api('/correlation/project-tops-preview',
                {method: 'POST', body: JSON.stringify(p), signal: controller.signal});
            if (current(key)) render(data, p);
        } catch (err) { if (current(key)) status.textContent = 'Preview not available: ' + err.message; }
        finally {
            if (generation === key) {
                controller = null;
                if (current(key)) { confirm.disabled = false; run.disabled = !confirm.checked; }
                else { reset(); file.value = ''; status.textContent = 'Session changed. Close and reopen this preview.'; }
            }
        }
    });
})();
