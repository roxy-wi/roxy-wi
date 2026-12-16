/* Group-scoped connection profiles; credential values are never read back. */
(() => {
    'use strict';
    const form = document.getElementById('connection-profile-form');
    const table = document.querySelector('#connection-profile-table tbody');
    const status = document.getElementById('connection-profile-status');
    const t = JSON.parse(document.getElementById('connection-profile-translations').textContent);
    const secretFields = ['password', 'token', 'ca_pem', 'client_cert_pem', 'client_key_pem'];
    const fields = ['purpose', 'name', 'group_id', 'transport', 'host', 'port', 'url', 'timeout', 'framing', 'auth', 'username', 'header_name'];
    const endpoint = '/admin/connection-profiles';
    const transportLabels = {tcp_tls: 'TCP + TLS', tcp: 'TCP', udp: 'UDP', https: 'HTTPS'};
    const providers = JSON.parse(document.getElementById('connection-profile-providers').textContent);
    function configure(preset) {
        const f = form.elements;
        const spec = providers[f.purpose.value];
        if (preset) {
            f.transport.value = spec?.transport || 'tcp_tls';
            f.auth.value = 'none';
            f.username.value = '';
            f.host.value = '';
            if (!f.id.value) f.group_id.value = form.dataset.groupId;
            f.port.value = spec?.port || 6514;
            f.url.value = spec?.url || '';
            if (spec?.system && !f.id.value) f.group_id.value = '0';
        }
        f.group_id.disabled = Boolean(f.id.value || spec?.system);
        for (const key of ['auth', 'header_name', 'framing']) f[key].closest('label').hidden = Boolean(spec);
        form.querySelector('fieldset').hidden = Boolean(spec && !spec.secret && !spec.tls);
        f.transport.disabled = Boolean(spec);
        f.url.readOnly = Boolean(spec?.url);
        f.host.closest('label').hidden = f.port.closest('label').hidden = spec?.transport === 'https';
        f.url.closest('label').hidden = Boolean(spec && spec.transport !== 'https');
        f.username.closest('label').hidden = Boolean(spec && !spec.username);
        for (const field of secretFields) {
            const show = !spec || field === spec.secret || (spec.tls && field.endsWith('_pem'));
            f[field].closest('.connection-profile-secret').hidden = !show;
            if (!show) {
                f[field].value = '';
                f['clear_' + field].checked = false;
            }
        }
        refreshWidgets();
    }
    $(form.elements.purpose).on('change selectmenuchange', () => configure(true));
    function transportDefaults() {
        if ([6514, 514, 443].includes(Number(form.elements.port.value))) {
            form.elements.port.value = {tcp_tls: 6514, tcp: 514, udp: 514, https: 443}[form.elements.transport.value];
        }
    }
    form.elements.transport.addEventListener('change', transportDefaults);
    $(form.elements.transport).on('selectmenuchange', transportDefaults);
    function feedback(code) {
        const text = t.messages[code];
        return typeof text === 'string' ? text : t.failed;
    }
    function request(method, url, data) {
        return new Promise((resolve, reject) => $.ajax({
            type: method, url, contentType: 'application/json',
            data: data === undefined ? undefined : JSON.stringify(data),
            success: resolve,
            error: xhr => reject(new Error(feedback(xhr.responseJSON?.code || (xhr.status === 403 ? 'forbidden' : null))))
        }));
    }
    function message(text) { status.textContent = text; }
    function refreshWidgets() {
        form.querySelectorAll('select').forEach(node => {
            if ($(node).data('ui-selectmenu')) {
                $(node).selectmenu('option', 'disabled', node.disabled).selectmenu('refresh');
            }
        });
        form.querySelectorAll('[type="checkbox"]').forEach(node => {
            if ($(node).data('ui-checkboxradio')) $(node).checkboxradio('refresh');
        });
    }
    function reset() {
        form.reset();
        form.elements.id.value = '';
        form.elements.revision.value = '';
        form.elements.group_id.disabled = false;
        form.querySelectorAll('[data-configured]').forEach(node => { node.textContent = ''; });
        refreshWidgets();
        form.hidden = true;
    }
    function edit(profile) {
        reset();
        if (profile) {
            form.elements.id.value = profile.id;
            form.elements.revision.value = profile.revision;
            const values = {...profile.settings, name: profile.name, group_id: profile.group_id};
            fields.forEach(key => { form.elements[key].value = values[key] ?? ''; });
            form.elements.group_id.disabled = true;
            form.elements.enabled.checked = profile.enabled;
            secretFields.forEach(key => {
                form.querySelector(`[data-configured="${key}"]`).textContent = profile.configured[key] ? t.configured : '';
            });
        }
        document.getElementById('connection-profile-form-title').textContent = profile ? t.edit : t.new;
        form.hidden = false;
        form.elements.purpose.disabled = Boolean(profile);
        configure(false);
        refreshWidgets();
        form.elements.name.focus();
    }
    function action(cell, label, run) {
        const button = document.createElement('button');
        button.type = 'button'; button.textContent = label;
        button.addEventListener('click', async () => {
            button.disabled = true;
            $(button).button('refresh');
            try { await run(); } catch (error) { message(error.message); }
            finally { button.disabled = false; $(button).button('refresh'); }
        });
        cell.append(button);
        $(button).button();
    }
    async function assignments(profiles) {
        const panel = document.getElementById('profile-integrations');
        const tableBody = panel.querySelector('tbody');
        tableBody.replaceChildren();
        if (!Object.keys(providers).length) return;
        const result = await request('GET', endpoint + '/bindings');
        panel.hidden = !result.bindings.length;
        for (const item of result.bindings) {
            const row = tableBody.insertRow();
            const select = document.createElement('select');
            const title = providers[item.provider].label;
            row.insertCell().textContent = title;
            row.insertCell().textContent = item.label;
            select.setAttribute('aria-label', title + ' · ' + item.label);
            select.append(new Option(t.local_settings, ''));
            for (const p of profiles) {
                if (item.orphan || !p.enabled || p.settings.purpose !== item.provider) continue;
                if (p.group_id === 0 && Number(form.dataset.role) !== 1) continue;
                select.append(new Option(p.name + ' · v' + p.revision, p.id + '/' + p.revision));
            }
            if (item.current) {
                const pin = item.current.profile_id + '/' + item.current.revision;
                if (![...select.options].some(o => o.value === pin)) {
                    const old = new Option(t.missing_revision + ' (' + pin + ')', 'missing');
                    old.disabled = true;
                    select.append(old);
                    select.value = 'missing';
                } else select.value = pin;
            }
            select.className = 'form-control';
            row.insertCell().append(select);
            action(row.insertCell(), t.save, async () => {
                if (select.value === 'missing') throw new Error(t.missing_revision);
                const [profile_id, revision] = select.value.split('/').map(Number);
                await request('PUT', endpoint + '/bindings', {
                    provider: item.provider, owner: item.owner, owner_identity: item.owner_identity, current: item.current,
                    profile: profile_id ? {profile_id, revision} : null
                });
                await reload();
                message(t.saved);
            });
        }
    }
    async function reload() {
        const data = await request('GET', endpoint);
        table.replaceChildren();
        for (const profile of data.profiles) {
            const row = document.createElement('tr');
            [profile.name, transportLabels[profile.settings.transport], profile.group_id === 0 ? t.shared : t.current_group,
             profile.enabled ? t.yes : t.no].forEach(value => {
                const cell = document.createElement('td'); cell.textContent = value; row.append(cell);
            });
            const cell = document.createElement('td');
            const canManage = Number(form.dataset.role) === 1 || profile.group_id !== 0;
            if (canManage && (!profile.settings.purpose || providers[profile.settings.purpose])) {
                action(cell, t.edit, () => edit(profile));
                if (!profile.settings.purpose) action(cell, t.test, async () => {
                    message(t.checking);
                    const result = await request('POST', `${endpoint}/${profile.id}/test`, {});
                    const suffix = Number.isInteger(result.http_status) ? ' (HTTP ' + result.http_status + ')' : '';
                    message(feedback(result.code) + suffix);
                });
                action(cell, t.remove, async () => {
                    if (!window.confirm(t.confirm_remove)) return;
                    await request('DELETE', `${endpoint}/${profile.id}`, {revision: profile.revision});
                    reset(); await reload(); message(t.removed);
                });
            }
            row.append(cell); table.append(row);
        }
        await assignments(data.profiles);
    }
    form.addEventListener('submit', async event => {
        event.preventDefault();
        const data = {enabled: form.elements.enabled.checked, secrets: {}, clear_secrets: []};
        fields.forEach(key => { data[key] = form.elements[key].value; });
        ['group_id', 'port', 'timeout'].forEach(key => { data[key] = Number(data[key]); });
        const id = form.elements.id.value;
        if (id) data.revision = Number(form.elements.revision.value);
        secretFields.forEach(key => {
            if (form.elements[key].value) data.secrets[key] = form.elements[key].value;
            if (form.elements['clear_' + key].checked) data.clear_secrets.push(key);
        });
        const button = form.querySelector('[type="submit"]'); button.disabled = true;
        try {
            await request(id ? 'PUT' : 'POST', id ? `${endpoint}/${id}` : endpoint, data);
            reset(); await reload(); message(t.saved);
        } catch (error) { message(error.message); }
        finally { button.disabled = false; }
    });
    document.getElementById('connection-profile-new').addEventListener('click', () => edit());
    document.getElementById('connection-profile-cancel').addEventListener('click', reset);
    reload().catch(error => message(error.message));
})();
