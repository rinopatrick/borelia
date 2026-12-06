/**
 * Delegated event actions.
 *
 * Inline event attributes are blocked by a strict CSP and mix markup with
 * behavior. Markup now carries data-action plus optional data-args; this file
 * resolves the dotted name at click/change/input time.
 */
(function () {
    function callAction(name, args, element, event) {
        const parts = String(name || '').split('.').filter(Boolean);
        if (!parts.length) return undefined;
        let owner = window;
        let fn = window;
        for (const part of parts) {
            owner = fn;
            fn = fn == null ? undefined : fn[part];
        }
        if (typeof fn !== 'function') {
            console.warn('GeoActions: unknown action', name);
            return undefined;
        }
        return fn.apply(owner, args);
    }

    function parseArgs(raw) {
        if (!raw) return [];
        try {
            const parsed = JSON.parse(raw);
            return Array.isArray(parsed) ? parsed : [parsed];
        } catch (_) {
            console.warn('GeoActions: invalid data-args', raw);
            return [];
        }
    }

    const ACTION_SELECTOR = [
        '[data-action]',
        '[data-sort-curve]',
        '[data-ann-id]',
        '[data-template-index]',
        '[data-template-preview]',
        '[data-template-apply]',
        '[data-clear]',
        '[data-toggle-parent]',
        '[data-toggle-self]',
        '[data-toggle-class]',
        '[data-click]',
        '[data-hide]',
        '[data-toggle-display]',
        '[data-set-text]',
        '[data-stop-propagation]',
        '[data-hide-self-if-target]',
    ].join(',');

    function defaultEventFor(element) {
        if (element.dataset.on) return element.dataset.on;
        const tag = element.tagName;
        if (tag === 'SELECT') return 'change';
        if (tag === 'TEXTAREA') return 'input';
        if (tag === 'INPUT') {
            const type = String(element.type || 'text').toLowerCase();
            if (type === 'checkbox' || type === 'radio' || type === 'file') return 'change';
            if (type === 'range' || type === 'text' || type === 'search' || type === 'number') return 'input';
        }
        return 'click';
    }

    function run(element, event) {
        if (element.disabled || element.getAttribute('aria-disabled') === 'true') return;
        if (element.dataset.stopPropagation !== undefined && !element.dataset.action) {
            event.stopPropagation();
            return;
        }
        if (window.app && typeof window.app.isRoleAllowed === 'function' && !window.app.isRoleAllowed(element)) {
            window.GeoToast?.warn('Insufficient role permissions for this action');
            return;
        }

        const action = element.dataset.action;
        if (action) {
            const args = parseArgs(element.dataset.args);
            if (element.dataset.passEvent === 'true') args.push(event);
            if (element.dataset.argsValue === 'true') args.push(element.value);
            if (element.dataset.argsChecked === 'true') args.push(element.checked);
            callAction(action, args, element, event);
        }

        if (element.dataset.sortCurve) {
            window.app?._sortDataTable(element.dataset.sortCurve);
        }
        if (element.dataset.annId) {
            window.app?.deleteAnnotation(Number(element.dataset.annId));
        }
        if (element.dataset.templatePreview) {
            window._tmplPanel?._previewTemplate(element.dataset.templatePreview);
        }
        if (element.dataset.templateApply) {
            window._tmplPanel?._applyTemplate(element.dataset.templateApply);
        }
        if (element.dataset.clear) {
            const target = document.getElementById(element.dataset.clear);
            if (target) target.innerHTML = '';
        }
        if (element.dataset.templateIndex) {
            const index = Number(element.dataset.templateIndex);
            const template = window.app?.workflowTemplates?.[index];
            if (template) window.app.applyWorkflowTemplate(template.name);
        }

        if (element.dataset.toggleParent) {
            const parent = element.parentElement;
            const cls = element.dataset.toggleParent;
            if (parent) {
                const willOpen = !parent.classList.contains(cls);
                if (willOpen && parent.classList.contains('btn-group-dropdown')) {
                    document.querySelectorAll('.btn-group-dropdown.' + cls).forEach(d => {
                        if (d !== parent) d.classList.remove(cls);
                    });
                }
                parent.classList.toggle(cls);
            }
        }
        if (element.dataset.toggleSelf) {
            element.classList.toggle(element.dataset.toggleSelf);
        }
        if (element.dataset.toggleClass) {
            const [id, cls] = element.dataset.toggleClass.split(':');
            document.getElementById(id)?.classList.toggle(cls);
        }
        if (element.dataset.click) {
            document.getElementById(element.dataset.click)?.click();
        }
        if (element.dataset.hide) {
            const target = document.getElementById(element.dataset.hide);
            if (target) target.style.display = 'none';
            if (window.GeoFocusTrap && target) window.GeoFocusTrap.deactivate(target.querySelector('[role="dialog"]') || target);
        }
        if (element.dataset.toggleDisplay) {
            const [id, onValue, offValue] = element.dataset.toggleDisplay.split(':');
            const target = document.getElementById(id);
            if (target) target.style.display = target.style.display === 'none' ? onValue : offValue;
        }
        if (element.dataset.setText) {
            const target = document.getElementById(element.dataset.setText);
            if (target) target.textContent = element.value;
        }
        if (element.dataset.stopPropagation !== undefined) {
            event.stopPropagation();
        }
        if (element.dataset.hideSelfIfTarget !== undefined && event.target === element) {
            element.style.display = 'none';
            if (window.GeoFocusTrap) window.GeoFocusTrap.deactivate(element.querySelector('[role="dialog"]') || element);
        }
    }

    ['click', 'change', 'input'].forEach(type => {
        document.addEventListener(type, event => {
            const element = event.target.closest?.(ACTION_SELECTOR);
            if (!element) return;
            const handlerType = defaultEventFor(element);
            if (handlerType !== type) return;
            run(element, event);
        });
    });

    document.addEventListener('keydown', event => {
        if (event.key !== 'Enter' && event.key !== ' ') return;
        const target = event.target;
        if (!target || typeof target.closest !== 'function') return;
        const tag = target.tagName;
        if (tag === 'BUTTON' || tag === 'A' || tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') return;
        const interactive = target.closest('[role="button"][tabindex], th[data-sort-curve][tabindex], [role="menuitem"][tabindex]');
        if (!interactive) return;
        event.preventDefault();
        run(interactive, event);
    });

    window.GeoActions = { run, callAction };
})();
