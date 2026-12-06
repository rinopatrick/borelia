/**
 * Borelia — Oil & Gas Well Log Viewer Application
 */

// ─── UI Utilities ────────────────────────────────────────────
function escapeHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, c => ({
        '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    }[c]));
}
window.escapeHtml = escapeHtml;

function safeColor(value, fallback = '#8b949e') {
    const raw = String(value ?? '').trim();
    if (!raw) return fallback;
    if (/^#[0-9a-fA-F]{3,8}$/.test(raw)) return raw;
    if (/^rgba?\(\s*\d{1,3}(?:\s*,\s*\d{1,3}){2}(?:\s*,\s*(?:0|1|0?\.\d+|1\.0+))?\s*\)$/.test(raw)) return raw;
    if (/^var\(--[a-zA-Z0-9-]+\)$/.test(raw)) return raw;
    if (/^[a-z]{3,20}$/.test(raw)) return raw;
    return fallback;
}
window.safeColor = safeColor;

function safeJsonParse(raw, fallback = null) {
    if (raw == null || raw === '') return fallback;
    try {
        return JSON.parse(raw);
    } catch {
        return fallback;
    }
}
window.safeJsonParse = safeJsonParse;

function arrayMinMax(arr, mapFn = null) {
    let min = Infinity;
    let max = -Infinity;
    if (arr && typeof arr.length === 'number') {
        for (let i = 0; i < arr.length; i++) {
            const v = mapFn ? mapFn(arr[i], i) : arr[i];
            if (typeof v === 'number' && Number.isFinite(v)) {
                if (v < min) min = v;
                if (v > max) max = v;
            }
        }
    }
    return [min, max];
}
window.arrayMinMax = arrayMinMax;
window.arrayMin = function (arr, fallback = Infinity, mapFn = null) {
    const [min] = arrayMinMax(arr, mapFn);
    return Number.isFinite(min) ? min : fallback;
};
window.arrayMax = function (arr, fallback = -Infinity, mapFn = null) {
    const [, max] = arrayMinMax(arr, mapFn);
    return Number.isFinite(max) ? max : fallback;
};

window.downloadBlob = function (blob, filename) {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
};

const GeoFocusTrap = {
    _stack: [],
    _bound: false,
    _focusables(container) {
        if (!container) return [];
        const sel = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
        return Array.from(container.querySelectorAll(sel)).filter(el => {
            if (el.offsetParent !== null) return true;
            return el.getClientRects().length > 0;
        });
    },
    _ensureBound() {
        if (this._bound) return;
        this._bound = true;
        document.addEventListener('keydown', (e) => {
            if (e.key !== 'Tab' || !this._stack.length) return;
            const top = this._stack[this._stack.length - 1];
            const el = top?.el;
            if (!el) return;
            const items = this._focusables(el);
            if (!items.length) {
                e.preventDefault();
                el.focus();
                return;
            }
            const first = items[0];
            const last = items[items.length - 1];
            const active = document.activeElement;
            if (e.shiftKey) {
                if (active === first || !el.contains(active)) {
                    e.preventDefault();
                    last.focus();
                }
            } else if (active === last || !el.contains(active)) {
                e.preventDefault();
                first.focus();
            }
        }, true);
    },
    activate(dialogEl, focusSelector = null) {
        if (!dialogEl) return;
        this._ensureBound();
        const prev = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        this._stack = this._stack.filter(item => item.el !== dialogEl);
        this._stack.push({ el: dialogEl, prev });
        if (!dialogEl.hasAttribute('tabindex')) dialogEl.setAttribute('tabindex', '-1');
        setTimeout(() => {
            if (this._stack[this._stack.length - 1]?.el !== dialogEl) return;
            let target = focusSelector ? dialogEl.querySelector(focusSelector) : null;
            if (!target) {
                const items = this._focusables(dialogEl);
                target = items[0] || dialogEl;
            }
            target?.focus?.();
        }, 20);
    },
    deactivate(dialogEl) {
        const idx = dialogEl
            ? this._stack.findIndex(item => item.el === dialogEl)
            : this._stack.length - 1;
        if (idx < 0) return;
        const [removed] = this._stack.splice(idx, 1);
        const prev = removed?.prev;
        if (prev && document.contains(prev)) {
            setTimeout(() => { try { prev.focus(); } catch {} }, 0);
        }
    }
};
window.GeoFocusTrap = GeoFocusTrap;

// Shared by the standalone modules (qc.js, templates.js, units.js, ...).
// They load before app.js, so call this at request time, not at load time.
window.boreliaAuthHeaders = function () {
    const headers = { 'X-User-Role': (window.app?.currentRole || 'viewer') };
    const token = window.app?.authToken || localStorage.getItem('borelia_auth_token') || '';
    if (token) headers['Authorization'] = `Bearer ${token}`;
    return headers;
};
const GeoModal = {
    _resolve: null,
    _confirmed: false,
    _backdropBound: false,
    _bindBackdrop() {
        if (this._backdropBound) return;
        const overlay = document.getElementById('modalOverlay');
        if (!overlay) return;
        this._backdropBound = true;
        overlay.addEventListener('click', (e) => {
            if (e.target === overlay) this.close();
        });
    },
    _dialogEl() {
        return document.querySelector('#modalOverlay .modal-dialog');
    },
    showHtml({ title = 'Dialog', html = '', footerHtml = null } = {}) {
        this._bindBackdrop();
        if (this._resolve) {
            const prevResolve = this._resolve;
            this._resolve = null;
            prevResolve(null);
        }
        this._confirmed = false;
        const titleEl = document.getElementById('modalTitle');
        if (titleEl) titleEl.textContent = title;
        const body = document.getElementById('modalBody');
        if (body) body.innerHTML = html;
        const footer = document.getElementById('modalFooter');
        if (footer) {
            footer.innerHTML = footerHtml === null
                ? '<button type="button" class="btn-primary" data-action="GeoModal.close">Close</button>'
                : footerHtml;
        }
        const overlay = document.getElementById('modalOverlay');
        if (overlay) overlay.style.display = 'flex';
        GeoFocusTrap.activate(this._dialogEl(), 'input, select, textarea, button');
    },
    show(opts) {
        if (typeof opts === 'string') {
            this.showHtml({ title: 'Details', html: opts });
            return Promise.resolve(null);
        }
        if (opts && opts.html !== undefined && !Array.isArray(opts.fields)) {
            this.showHtml(opts);
            return Promise.resolve(null);
        }
        const { title = '', fields = [], onConfirm } = opts || {};
        this._bindBackdrop();
        return new Promise(resolve => {
            if (this._resolve) {
                const prevResolve = this._resolve;
                this._resolve = null;
                prevResolve(null);
            }
            this._resolve = resolve;
            this._confirmed = false;
            document.getElementById('modalTitle').textContent = title;
            const body = document.getElementById('modalBody');
            body.innerHTML = fields.map(f => {
                const fid = escapeHtml(f.id);
                const flabel = escapeHtml(f.label);
                if (f.type === 'select') {
                    const optsHtml = (f.options || []).map(o => `<option value="${escapeHtml(o.value)}" ${String(o.value) === String(f.value) ? 'selected' : ''}>${escapeHtml(o.label)}</option>`).join('');
                    return `<label for="m_${fid}">${flabel}</label><select id="m_${fid}">${optsHtml}</select>`;
                }
                if (f.type === 'textarea') {
                    const rows = Number.isFinite(Number(f.rows)) ? Number(f.rows) : 6;
                    return `<label for="m_${fid}">${flabel}</label><textarea id="m_${fid}" rows="${rows}" placeholder="${escapeHtml(f.placeholder || '')}" style="width:100%;background:var(--bg-primary);color:var(--text-primary);border:1px solid var(--border);border-radius:5px;padding:6px">${escapeHtml(f.value ?? '')}</textarea>`;
                }
                if (f.type === 'checkbox') {
                    return `<label style="display:flex;align-items:center;gap:8px"><input id="m_${fid}" type="checkbox" ${f.value ? 'checked' : ''}> ${flabel}</label>`;
                }
                const ftype = escapeHtml(f.type || 'text');
                const stepAttr = f.step != null ? ` step="${escapeHtml(f.step)}"` : '';
                const styleAttr = f.type === 'color' ? ' style="height:36px;padding:2px 4px"' : '';
                return `<label for="m_${fid}">${flabel}</label><input id="m_${fid}" type="${ftype}" value="${escapeHtml(f.value ?? '')}" placeholder="${escapeHtml(f.placeholder || '')}"${stepAttr}${styleAttr}>`;
            }).join('');
            const footer = document.getElementById('modalFooter');
            footer.innerHTML = `<button type="button" data-action="GeoModal.close">Cancel</button><button type="button" class="btn-primary" id="modalConfirm">OK</button>`;
            document.getElementById('modalConfirm').onclick = () => {
                const result = {};
                fields.forEach(f => {
                    const el = document.getElementById(`m_${f.id}`);
                    if (!el) return;
                    result[f.id] = f.type === 'checkbox' ? el.checked : el.value;
                });
                this._confirmed = true;
                this._hide();
                if (onConfirm) onConfirm(result);
                resolve(result);
            };
            document.getElementById('modalOverlay').style.display = 'flex';
            GeoFocusTrap.activate(this._dialogEl(), 'input, select, textarea');
        });
    },
    _hide() {
        const overlay = document.getElementById('modalOverlay');
        if (overlay) overlay.style.display = 'none';
        GeoFocusTrap.deactivate(this._dialogEl());
        this._resolve = null;
    },
    close() {
        if (this._resolve) { const r = this._resolve; this._resolve = null; r(null); }
        this._hide();
    }
};

const GeoToast = {
    show(message, type = 'info', duration = 3000) {
        const container = document.getElementById('toastContainer');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        const icons = { success: '✓', error: '✕', info: 'ℹ', warn: '⚠' };
        const icon = document.createElement('span');
        icon.textContent = icons[type] || '';
        const text = document.createElement('span');
        text.textContent = message;
        toast.appendChild(icon);
        toast.appendChild(text);
        container.appendChild(toast);
        setTimeout(() => { toast.classList.add('fade-out'); setTimeout(() => toast.remove(), 300); }, duration);
    },
    showAction(message, actionLabel, onAction, type = 'info', duration = 7000) {
        const container = document.getElementById('toastContainer');
        if (!container) return;
        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        const icons = { success: '✓', error: '✕', info: 'ℹ', warn: '⚠' };
        const icon = document.createElement('span');
        icon.textContent = icons[type] || '';
        const text = document.createElement('span');
        text.textContent = message;
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = 'btn-sm';
        btn.style.marginLeft = '8px';
        btn.textContent = actionLabel;
        btn.onclick = () => {
            try { onAction?.(); } catch {}
            toast.classList.add('fade-out');
            setTimeout(() => toast.remove(), 300);
        };
        toast.appendChild(icon);
        toast.appendChild(text);
        toast.appendChild(btn);
        container.appendChild(toast);
        setTimeout(() => { toast.classList.add('fade-out'); setTimeout(() => toast.remove(), 300); }, duration);
    },
    success(msg, duration = 3000) { this.show(msg, 'success', duration); },
    error(msg, duration = 5000) { this.show(msg, 'error', duration); },
    info(msg, duration = 3000) { this.show(msg, 'info', duration); },
    warn(msg, duration = 4000) { this.show(msg, 'warn', duration); },
    warning(msg, duration = 4000) { this.warn(msg, duration); }
};

const GeoLoading = {
    show(text = 'Loading...') {
        document.getElementById('loadingText').textContent = text;
        document.getElementById('loadingOverlay').style.display = 'flex';
    },
    hide() {
        document.getElementById('loadingOverlay').style.display = 'none';
    }
};

// Expose the shared UI singletons to later scripts and delegated actions.
window.GeoModal = GeoModal;
window.GeoToast = GeoToast;
window.GeoLoading = GeoLoading;
