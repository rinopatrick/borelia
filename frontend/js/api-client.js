/**
 * HTTP client for BoreliaApp. Extracted from the app class so the request
 * lifecycle (single-flight, timeout, abort, error toasts) is testable on its own.
 */
const AUTH_NO_REFRESH = new Set(['/users/token', '/users/refresh', '/users/revoke']);

const GeoAPI = {
    _cleanPath(path) {
        return String(path || '').split('?')[0];
    },

    async _refreshAccessToken(app) {
        if (!app || !app.refreshToken) return false;
        if (app._refreshPromise) return app._refreshPromise;
        app._refreshPromise = (async () => {
            try {
                const resp = await fetch('/api/users/refresh', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ refresh_token: app.refreshToken }),
                });
                if (!resp.ok) {
                    app.clearAuthSession?.();
                    window.GeoToast?.warn('Session expired — please sign in again');
                    return false;
                }
                const data = await resp.json().catch(() => null);
                if (!data?.access_token) {
                    app.clearAuthSession?.();
                    return false;
                }
                app.setAuthToken?.(data.access_token);
                app.setRefreshToken?.(data.refresh_token || '');
                if (data.username && app.setAuthUser) app.setAuthUser(data.username);
                if (data.role && app.setActiveRole) app.setActiveRole(data.role, { silent: true });
                app._updateAuthUI?.();
                return true;
            } catch {
                app.clearAuthSession?.();
                return false;
            } finally {
                app._refreshPromise = null;
            }
        })();
        return app._refreshPromise;
    },

    _buildHeaders(app, opts, forceJsonContentType = true) {
        const optHeaders = { ...(opts.headers || {}) };
        if (opts._authRetried) {
            delete optHeaders.Authorization;
            delete optHeaders.authorization;
        }
        const auth = app ? app._authHeaders() : (window.boreliaAuthHeaders ? window.boreliaAuthHeaders() : {});
        if (opts.body instanceof FormData || !forceJsonContentType) {
            return { ...auth, ...optHeaders };
        }
        return { 'Content-Type': 'application/json', ...auth, ...optHeaders };
    },

    async fetch(app, url, opts = {}) {
        const targetApp = app || window.app;
        const clean = GeoAPI._cleanPath(String(url || '').replace(/^\/api/, ''));
        const { headers: _h, timeoutMs: _t, dedupe: _d, _authRetried, ...fetchOpts } = opts;
        const hasBody = fetchOpts.body !== undefined && !(fetchOpts.body instanceof FormData);
        const headers = GeoAPI._buildHeaders(targetApp, opts, hasBody);
        let resp = await fetch(url, { ...fetchOpts, headers });
        if (resp.status === 401 && !_authRetried && !AUTH_NO_REFRESH.has(clean) && targetApp?.refreshToken) {
            const refreshed = await GeoAPI._refreshAccessToken(targetApp);
            if (refreshed) {
                const retryOpts = { ...opts, _authRetried: true };
                const retryHeaders = GeoAPI._buildHeaders(targetApp, retryOpts, hasBody);
                resp = await fetch(url, { ...fetchOpts, headers: retryHeaders });
            }
        }
        return resp;
    },

    async _api(app, path, opts = {}) {
        const method = String(opts.method || 'GET').toUpperCase();
        const isSafe = method === 'GET' || method === 'HEAD';
        const dedupe = !opts.signal && (opts.dedupe === true || (isSafe && opts.dedupe !== false));
        const key = `${method}:${path}`;
        if (dedupe) {
            const pending = app._apiPendingRequests.get(key);
            if (pending) return pending;
        }
        const promise = GeoAPI._apiExecute(app, path, opts);
        if (dedupe) {
            app._apiPendingRequests.set(key, promise);
            promise.finally(() => {
                if (app._apiPendingRequests.get(key) === promise) {
                    app._apiPendingRequests.delete(key);
                }
            }).catch(() => {});
        }
        return promise;
    }
,

    async _apiExecute(app, path, opts = {}) {
        const timeoutMs = Number.isFinite(opts.timeoutMs) ? opts.timeoutMs : app.apiTimeoutMs;
        const externalSignal = opts.signal;
        const controller = new AbortController();
        let timeoutId = null;
        let externalAbortListener = null;
        let timedOut = false;

        if (externalSignal) {
            if (externalSignal.aborted) controller.abort();
            else {
                externalAbortListener = () => controller.abort();
                externalSignal.addEventListener('abort', externalAbortListener, { once: true });
            }
        }

        if (timeoutMs > 0) {
            timeoutId = setTimeout(() => {
                timedOut = true;
                controller.abort();
            }, timeoutMs);
        }

        try {
            const { headers: _h, timeoutMs: _t, dedupe: _d, _authRetried, ...fetchOpts } = opts;
            const headers = GeoAPI._buildHeaders(app, opts, true);
            const resp = await fetch('/api' + path, {
                ...fetchOpts,
                headers,
                signal: controller.signal,
            });
            if (resp.status === 401 && !_authRetried && !AUTH_NO_REFRESH.has(GeoAPI._cleanPath(path)) && app?.refreshToken) {
                const refreshed = await GeoAPI._refreshAccessToken(app);
                if (refreshed) {
                    if (timeoutId) clearTimeout(timeoutId);
                    if (externalSignal && externalAbortListener) {
                        externalSignal.removeEventListener('abort', externalAbortListener);
                    }
                    return await GeoAPI._apiExecute(app, path, { ...opts, _authRetried: true });
                }
            }
            if (!resp.ok) {
                let detail = `API error: ${resp.status}`;
                try {
                    const j = await resp.json();
                    detail = j?.detail || j?.message || j?.error || detail;
                } catch {}
                throw new Error(detail);
            }
            if (resp.status === 204) return null;
            try {
                return await resp.json();
            } catch {
                throw new Error('Invalid JSON response from server');
            }
        } catch (e) {
            if (e.name === 'AbortError') {
                if (externalSignal?.aborted && !timedOut) {
                    throw e;
                }
                const msg = timedOut && timeoutMs > 0
                    ? `Request timed out after ${Math.round(timeoutMs / 1000)}s`
                    : 'Request was cancelled';
                GeoToast.error(msg);
                throw new Error(msg, { cause: e });
            }
            if (!navigator.onLine) {
                GeoToast.error('You appear to be offline. Check your network connection.');
            } else if (e.message !== 'Failed to fetch') {
                GeoToast.error(e.message || 'Network error');
            } else {
                GeoToast.error('Cannot reach server — is it running?');
            }
            throw e;
        } finally {
            if (timeoutId) clearTimeout(timeoutId);
            if (externalSignal && externalAbortListener) {
                externalSignal.removeEventListener('abort', externalAbortListener);
            }
        }
    }
,

    async _apiBlob(app, path, opts = {}) {
        const timeoutMs = Number.isFinite(opts.timeoutMs) ? opts.timeoutMs : Math.max(app?.apiTimeoutMs || 30000, 60000);
        const controller = new AbortController();
        const timeoutId = timeoutMs > 0 ? setTimeout(() => controller.abort(), timeoutMs) : null;
        try {
            const { headers: _h, timeoutMs: _t, dedupe: _d, _authRetried, ...fetchOpts } = opts;
            const forceJson = typeof fetchOpts.body === 'string' && fetchOpts.body.length > 0;
            const headers = GeoAPI._buildHeaders(app, opts, forceJson);
            const resp = await fetch('/api' + path, {
                ...fetchOpts,
                headers,
                signal: fetchOpts.signal || controller.signal,
            });
            if (resp.status === 401 && !_authRetried && !AUTH_NO_REFRESH.has(GeoAPI._cleanPath(path)) && app?.refreshToken) {
                const refreshed = await GeoAPI._refreshAccessToken(app);
                if (refreshed) {
                    if (timeoutId) clearTimeout(timeoutId);
                    return await GeoAPI._apiBlob(app, path, { ...opts, _authRetried: true });
                }
            }
            if (!resp.ok) {
                let detail = `Export error: ${resp.status}`;
                try {
                    const j = await resp.json();
                    detail = j?.detail || j?.message || detail;
                } catch {}
                throw new Error(detail);
            }
            return await resp.blob();
        } finally {
            if (timeoutId) clearTimeout(timeoutId);
        }
    }
,
};
window.GeoAPI = GeoAPI;
window.boreliaFetch = function (url, opts = {}) {
    return GeoAPI.fetch(window.app, url, opts);
};
