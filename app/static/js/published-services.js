document.addEventListener('DOMContentLoaded', () => {
    const root = document.getElementById('published-services');
    if (!root) return;
    const service = root.dataset.service;
    const el = id => document.getElementById('map-' + id);
    const text = JSON.parse(el('translations').textContent);
    const node = (tag, text) => {
        const value = document.createElement(tag);
        if (text !== undefined) value.textContent = text;
        return value;
    };
    const endpoint = value => (value.host.includes(':') ? '[' + value.host + ']' : value.host) + ':' + value.port;
    const dialog = jQuery(el('confirm-dialog')).removeClass('ui-helper-hidden').dialog({
        autoOpen: false, modal: true, title: 'Confirm publication relationship',
        width: Math.min(640, window.innerWidth - 32), maxHeight: window.innerHeight - 32,
        classes: {'ui-dialog': 'rw-dialog-responsive'}
    });
    let selected, timer, generation = 0, discoveryPending = false;
    let readinessSelection, readinessTimer, readinessGeneration = 0;
    const readinessJobs = new Map();
    const readinessDialog = service === 'haproxy' ? jQuery(el('readiness-dialog')).removeClass('ui-helper-hidden').dialog({
        autoOpen: false, modal: true, title: 'HA service readiness',
        width: Math.min(640, window.innerWidth - 32), maxHeight: window.innerHeight - 32,
        classes: {'ui-dialog': 'rw-dialog-responsive'},
        close: () => { clearTimeout(readinessTimer); readinessGeneration++; }
    }) : null;
    function message(text, error = false, busy = false) {
        el('message').classList.toggle('rw-error-state', error);
        window.RoxywiUI.operationStatus(el('message'), null, text, busy);
    }
    function disabled(button, value) {
        if (!button) return;
        button.disabled = value;
        if (jQuery(button).button('instance')) jQuery(button).button('refresh');
    }
    function discoveryButton() {
        disabled(el('discover'), discoveryPending || !el('server').value);
    }
    async function api(path = '', data, method) {
        try {
            return await jQuery.ajax({url: root.dataset.api + path,
                method: method || (data === undefined ? 'GET' : 'POST'),
                contentType: 'application/json', global: false,
                data: data === undefined ? undefined : JSON.stringify(data)});
        } catch (error) {
            throw new Error(error.responseJSON?.error || 'Service map request failed');
        }
    }
    function select(input, values, first) {
        const old = input.value;
        input.replaceChildren(...(first ? [new Option(first, '')] : []), ...values.map(v => new Option(v.name, v.id)));
        if (values.some(v => String(v.id) === old)) input.value = old;
        if (jQuery(input).selectmenu('instance')) jQuery(input).selectmenu('refresh');
        else jQuery(input).selectmenu();
    }
    function action(container, label, icon, run, danger = false) {
        const button = node(typeof run === 'string' ? 'a' : 'button');
        button.className = 'rw-icon-button' + (danger ? ' map-action-danger' : '');
        button.title = label;
        button.setAttribute('aria-label', label);
        const glyph = node('span');
        glyph.className = 'fas fa-' + icon;
        glyph.setAttribute('aria-hidden', 'true');
        button.append(glyph);
        if (typeof run === 'string') button.href = run;
        else {
            button.type = 'button';
            button.addEventListener('click', run);
        }
        container.append(button);
    }
    const readinessFields = ['cluster', 'listener', 'backend'];
    function validReadinessSelection() {
        return readinessFields.every(id => {
            const input = el('readiness-' + id);
            return input.selectedIndex >= 0 && !input.options[input.selectedIndex].disabled && input.value !== '';
        });
    }
    function refreshReadinessMenus() {
        readinessFields.forEach(id => {
            const menu = jQuery(el('readiness-' + id));
            if (menu.selectmenu('instance')) menu.selectmenu('refresh');
            else menu.selectmenu();
        });
    }
    function readinessBusy(busy) {
        disabled(el('readiness-run'), busy || !validReadinessSelection());
        readinessFields.forEach(id => {
            const input = el('readiness-' + id);
            const unavailable = !Array.from(input.options).some(option => !option.disabled);
            input.disabled = busy || unavailable;
            const menu = jQuery(input);
            if (menu.selectmenu('instance')) menu.selectmenu('option', 'disabled', input.disabled);
        });
    }
    function readinessKey(item) {
        return item.assessment_id + ':' + item.frontend_id;
    }
    function selectReadinessOptions(id, options, previous) {
        const input = el('readiness-' + id);
        input.replaceChildren(...options);
        const available = options.filter(option => !option.disabled);
        input.value = available.some(option => option.value === previous) ? previous : (available[0]?.value || '');
    }
    function openReadiness(item) {
        readinessGeneration++;
        clearTimeout(readinessTimer);
        readinessSelection = item;
        el('readiness-publication').textContent = (item.domain || item.frontend) + ' · ' + item.frontend;
        const key = readinessKey(item);
        let saved = readinessJobs.get(key);
        const clusters = item.ha.filter(c => c.members.length > 1 && c.registration_key).map(c => {
            const option = new Option(c.provider + ': ' + c.name + (c.members.length > 16 ? ' (maximum 16 members)' : ''), JSON.stringify(c));
            option.disabled = c.members.length > 16;
            return option;
        });
        const listeners = item.listeners.map((v, i) => {
            const option = new Option(endpoint(v) + (i >= 128 ? ' (maximum 128 listeners)' : ''), String(i));
            option.disabled = i >= 128;
            return option;
        });
        selectReadinessOptions('cluster', clusters, saved?.cluster);
        selectReadinessOptions('listener', listeners, saved?.listener);
        selectReadinessOptions('backend', item.backend_names.map(v => new Option(v, v)), saved?.backend);
        if (saved && (el('readiness-cluster').value !== saved.cluster || el('readiness-listener').value !== saved.listener
                      || el('readiness-backend').value !== saved.backend)) {
            readinessJobs.delete(key);
            saved = undefined;
        }
        el('readiness-message').textContent = '';
        el('readiness-report').replaceChildren();
        el('readiness-limits').hidden = !clusters.some(option => option.disabled) && !listeners.some(option => option.disabled);
        readinessDialog.dialog('open');
        refreshReadinessMenus();
        readinessBusy(!!saved?.pending);
        if (saved?.id) pollReadiness(saved.id, readinessGeneration, key);
    }
    function currentReadiness(id, current, key) {
        return current === readinessGeneration && readinessJobs.get(key)?.id === id;
    }
    async function pollReadiness(id, current, key) {
        try {
            const result = await api('/readiness/' + id);
            if (!currentReadiness(id, current, key)) return;
            const data = result.data;
            el('readiness-message').textContent = data.error || (data.status + ' · assessment #' + id);
            if (['created', 'published', 'running'].includes(data.status)) {
                readinessTimer = setTimeout(() => pollReadiness(id, current, key), 2000);
                return;
            }
            readinessJobs.get(key).pending = false;
            readinessBusy(false);
            if (data.report) {
                el('readiness-message').textContent = data.report.summary;
                el('readiness-report').replaceChildren(...data.report.nodes.map(member => {
                    const li = node('li');
                    const title = node('strong', member.name + ' · #' + member.server_id + ': ' + member.state);
                    li.append(title, node('p', member.reason),
                        node('p', 'Frontend: ' + member.frontend_state + ' · Listener: ' + member.listener_state
                            + ' · Backend: ' + member.backend_state + ' · Checked healthy: ' + member.healthy_members),
                        node('p', new Date(member.observed_at).toLocaleString()));
                    return li;
                }));
            }
        } catch (error) {
            if (!currentReadiness(id, current, key)) return;
            el('readiness-message').textContent = error.message;
            // Do not display evidence if its authorization/identity was lost.
            el('readiness-report').replaceChildren();
            readinessJobs.get(key).pending = false;
            readinessBusy(false);
        }
    }
    if (readinessDialog) el('readiness-form').addEventListener('submit', async event => {
        event.preventDefault();
        const selected = readinessSelection, key = readinessKey(selected);
        if (readinessJobs.get(key)?.pending || !validReadinessSelection()) return;
        ++readinessGeneration;
        clearTimeout(readinessTimer);
        const clusterValue = el('readiness-cluster').value, cluster = JSON.parse(clusterValue);
        const listener = el('readiness-listener').value, backend = el('readiness-backend').value;
        const job = {pending: true, cluster: clusterValue, listener, backend};
        readinessJobs.set(key, job);
        readinessBusy(true);
        el('readiness-report').replaceChildren();
        el('readiness-message').textContent = 'Queueing service readiness assessment…';
        try {
            const result = await api('/readiness', {assessment_id: selected.assessment_id, frontend_id: selected.frontend_id,
                provider: cluster.provider, cluster_id: cluster.id, registration_key: cluster.registration_key,
                listener_index: Number(listener), backend});
            if (readinessJobs.get(key) !== job) return;
            job.id = result.id;
            if (readinessSelection && readinessKey(readinessSelection) === key && readinessDialog.dialog('isOpen'))
                pollReadiness(result.id, readinessGeneration, key);
        } catch (error) {
            if (readinessJobs.get(key) !== job) return;
            readinessJobs.delete(key);
            if (readinessSelection && readinessKey(readinessSelection) === key && readinessDialog.dialog('isOpen')) {
                el('readiness-message').textContent = error.message;
                readinessBusy(false);
            }
        }
    });
    if (readinessDialog) readinessFields.forEach(id => {
        jQuery(el('readiness-' + id)).on('change selectmenuchange', () => {
            const key = readinessKey(readinessSelection);
            if (readinessJobs.get(key)?.pending) return;
            readinessJobs.delete(key);
            readinessGeneration++;
            clearTimeout(readinessTimer);
            el('readiness-report').replaceChildren();
            el('readiness-message').textContent = '';
            refreshReadinessMenus();
            readinessBusy(false);
        });
    });
    function render(item) {
        const row = node('tr'), domain = node('td'), proxy = node('td'), details = node('td'), actions = node('td');
        domain.append(node('strong', item.domain || 'Domain unknown'));
        const relationship = node('span', item.relationship);
        relationship.className = 'rw-status-badge ' + (item.confirmation ? 'rw-status-running' : 'rw-status-stale');
        const evidence = node('p'); evidence.append(relationship); domain.append(evidence);
        domain.append(node('p', 'Domain: ' + item.domain_origin));
        if (item.confirmation) domain.append(node('p', item.confirmation.note));
        proxy.append(node('strong', item.server + ' · ' + item.service), node('p', item.frontend),
            node('p', new Date(item.observed_at).toLocaleString()));
        for (const [visible, text] of [[!item.identity_current, 'STALE: server/runtime identity changed'], [item.partial, 'Partial configuration inventory']]) {
            if (visible) {
                const status = node('p', text); status.className = 'rw-status-badge rw-status-unavailable'; proxy.append(status);
            }
        }
        details.append(node('p', item.ha.map(c => c.provider + ': ' + c.name).join(', ') || 'No registered HA dependency visible'),
            node('p', item.certificate), node('p', item.impact.map(i => 'Node #' + i.server_id + ': ' + i.reason).join('; ')));
        const more = node('details');
        more.append(node('summary', 'Snapshot scope'), node('p', item.freshness), node('p', 'Host addresses: ' + item.addresses.join(', ')));
        details.append(more);
        const wrapper = node('div');
        wrapper.className = 'map-row-actions';
        wrapper.setAttribute('role', 'group');
        wrapper.setAttribute('aria-label', text.actions_for + ' ' + (item.domain || item.frontend) + ' · ' + item.server);
        action(wrapper, text.diagnose, 'stethoscope', '/insights/diagnostics?' +
            new URLSearchParams({service: item.service, server_id: String(item.server_id)}));
        if (service === 'haproxy' && root.dataset.write === '1' && item.identity_current &&
            item.listeners.length && item.backend_names?.length && item.ha.some(c => c.members.length > 1 && c.registration_key)) {
            action(wrapper, 'HA service readiness', 'heartbeat', () => openReadiness(item));
        }
        if (root.dataset.write === '1' && item.identity_current) action(wrapper, text.confirm, 'check', () => {
            selected = item; el('domain').value = item.domain; el('note').value = ''; el('confirm-message').textContent = '';
            dialog.dialog('open');
        });
        if (root.dataset.write === '1' && item.confirmation) action(wrapper, text.retract, 'undo', async () => {
            try { await api('/confirm/' + item.confirmation.id, undefined, 'DELETE'); await refresh(); }
            catch (error) { message(error.message, true); }
        }, true);
        actions.className = 'map-actions-cell'; actions.append(wrapper);
        row.append(domain, node('td', item.listeners.map(endpoint).join(', ') || 'Unknown'), proxy,
            node('td', item.backends.map(endpoint).join(', ') || 'None discovered'), details, actions);
        for (const cell of row.children) {
            if (cell.childNodes.length > 1) {
                const content = node('div'); content.append(...cell.childNodes); cell.append(content);
            }
        }
        return row;
    }
    async function refresh() {
        const current = ++generation;
        root.setAttribute('aria-busy', 'true'); disabled(el('refresh'), true); message('Loading service map…', false, true);
        try {
            const query = new URLSearchParams({service});
            if (el('impact').value) query.set('impact_node', el('impact').value);
            const result = await api('?' + query);
            if (current !== generation) return;
            el('rows').replaceChildren(...result.data.map(render)); el('results').hidden = false;
            if (window.FontAwesome?.dom) window.FontAwesome.dom.i2svg({node: el('rows')});
            message(result.summary + (result.omitted ? ' Some snapshots are no longer accessible.' : ''));
        } catch (error) {
            if (current === generation) message(error.message + (el('results').hidden ? '' : ' The displayed map is from the last successful refresh.'), true);
        } finally {
            if (current === generation) { root.setAttribute('aria-busy', 'false'); disabled(el('refresh'), false); }
        }
    }
    async function poll(id) {
        try {
            const value = await jQuery.ajax({url: root.dataset.assessments.replace(/\/0$/, '/' + id), global: false});
            if (['created', 'published', 'running'].includes(value.data.status)) {
                timer = setTimeout(() => poll(id), 2000); return;
            }
            discoveryPending = false; discoveryButton(); await refresh();
            if (value.data.error) message(value.data.error, true);
        } catch (error) {
            discoveryPending = false; discoveryButton(); message(error.responseJSON?.error || 'Discovery status failed', true);
        }
    }
    el('form').addEventListener('submit', async event => {
        event.preventDefault(); if (!el('server').value || discoveryPending) return;
        clearTimeout(timer); discoveryPending = true; discoveryButton();
        try {
            const result = await api('/discover', {service, server_id: Number(el('server').value)});
            message('Discovery queued in Operations.', false, true); poll(result.id);
        } catch (error) { discoveryPending = false; discoveryButton(); message(error.message, true); }
    });
    el('confirm-form').addEventListener('submit', async event => {
        event.preventDefault(); const submit = event.submitter; disabled(submit, true);
        try {
            await api('/confirm', {assessment_id: selected.assessment_id, frontend_id: selected.frontend_id,
                domain: el('domain').value, note: el('note').value});
            dialog.dialog('close'); await refresh();
        } catch (error) { el('confirm-message').textContent = error.message; }
        finally { disabled(submit, false); }
    });
    el('cancel').addEventListener('click', () => dialog.dialog('close'));
    el('refresh').addEventListener('click', refresh);
    jQuery(el('impact')).selectmenu({change: refresh}); el('impact').addEventListener('change', refresh);
    jQuery(el('server')).selectmenu({change: discoveryButton}); el('server').addEventListener('change', discoveryButton);
    discoveryButton();
    jQuery.ajax({url: root.dataset.choices, global: false}).then(data => {
        const servers = data.servers.filter(s => s.services.includes(service));
        select(el('server'), servers.map(s => ({id: s.id, name: s.name + ' (' + s.ip + ')'})), 'Select proxy');
        discoveryButton();
        select(el('impact'), data.nodes.map(s => ({id: s.id, name: s.name + ' (#' + s.id + ')'})), 'All discovered services'); refresh();
    }).catch(() => message('Could not load registered proxy choices', true));
    window.addEventListener('pagehide', () => { clearTimeout(timer); clearTimeout(readinessTimer); readinessGeneration++; generation++; });
});
