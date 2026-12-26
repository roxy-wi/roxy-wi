/* Connection profiles only expose whether a credential has been configured. */
$(function () {
    'use strict';
    const page = document.querySelector('.connection-profiles-page');
    const table = document.querySelector('#connection-profile-table tbody');
    const renderRows = initConnectionList(page, table);
    const rowTemplate = document.getElementById('connection-profile-row');
    const status = document.getElementById('connection-profile-status');
    const t = JSON.parse(document.getElementById('connection-profile-translations').textContent);
    const endpoint = '/admin/connection-profiles';
    const providers = JSON.parse(document.getElementById('connection-profile-providers').textContent);
    const form = document.getElementById('connection-profile-editor').content.firstElementChild;
    const fields = form.elements;
    const selectedProvider = () => providers[fields.purpose.value];
    const connection = createConnectionEditor(form, selectedProvider);
    const error = form.querySelector('[role="alert"]');
    const save = form.querySelector('[type="submit"]');
    const transportLabels = new Map(Array.from(fields.transport.options, option => [option.value, option.text]));
    let editing;

    function feedback(code) {
        const text = t.messages[code];
        return typeof text === 'string' ? text : t.failed;
    }

    function request(method, url, data) {
        return new Promise((resolve, reject) => $.ajax({
            type: method, url, contentType: 'application/json', suppressGlobalError: true,
            data: data === undefined ? undefined : JSON.stringify(data),
            success: resolve,
            error: xhr => reject(new Error(feedback(xhr.responseJSON?.code || (xhr.status === 403 ? 'forbidden' : null))))
        }));
    }

    function message(text, failed = false) {
        status.textContent = text;
        status.classList.toggle('profile-error', failed);
    }

    const dialog = $(form).appendTo(document.body).dialog({
        autoOpen: false, modal: true, resizable: false, draggable: false, width: 680,
        classes: {'ui-dialog': 'rw-dialog-responsive profile-dialog'},
        beforeClose: () => !save.disabled,
        close() {
            form.reset();
            error.textContent = '';
            editing = null;
        }
    });

    function edit(profile) {
        editing = profile;
        fields.purpose.value = profile?.settings.purpose || '';
        fields.purpose.disabled = !!profile;
        fields.group_id.disabled = !!profile || Boolean(selectedProvider()?.system);
        if (profile) {
            fields.name.value = profile.name;
            fields.group_id.value = profile.group_id;
            fields.enabled.checked = profile.enabled;
        }
        connection.load(profile?.settings, profile?.configured);
        dialog.dialog('option', 'title', profile ? t.edit + ' · ' + profile.name : t.new);
        dialog.dialog('open');
        form.querySelector('.profile-editor-body').scrollTop = 0;
        fields.name.focus();
    }

    fields.purpose.addEventListener('change', () => {
        // Purpose is immutable on saved profiles. Do not retain typed credentials
        // when changing the destination type on a new profile.
        const spec = selectedProvider();
        fields.group_id.value = spec?.system ? '0' : page.dataset.groupId;
        fields.group_id.disabled = Boolean(spec?.system);
        form.querySelectorAll('[data-secret] input, [data-secret] textarea').forEach(input => {
            if (input.type === 'checkbox') input.checked = false;
            else input.value = '';
        });
        fields.clear_unused.checked = false;
        connection.load({transport: spec?.transport || 'tcp_tls', auth: 'none',
            username: '', host: '', port: spec?.port || 6514, url: spec?.url || ''}, {});
    });

    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (save.disabled) return;
        error.textContent = '';
        save.disabled = true;
        try {
            const data = {
                name: fields.name.value, group_id: Number(fields.group_id.value),
                enabled: fields.enabled.checked, ...connection.payload()
            };
            if (fields.purpose.value) data.purpose = fields.purpose.value;
            if (editing) data.revision = editing.revision;
            await request(editing ? 'PUT' : 'POST', editing ? endpoint + '/' + editing.id : endpoint, data);
        } catch (failure) {
            error.textContent = failure.message;
            return;
        } finally {
            save.disabled = false;
        }
        dialog.dialog('close');
        await reload(t.saved);
    });

    async function runAction(action, profile) {
        const url = endpoint + '/' + profile.id;
        if (action === 'test') {
            message(t.checking);
            const result = await request('POST', url + '/test', {});
            const suffix = Number.isInteger(result.http_status) ? ' (HTTP ' + result.http_status + ')' : '';
            message(feedback(result.code) + suffix, result.status === 'failed');
        } else if (action === 'delete') {
            const confirmed = await RoxywiUI.confirm({
                title: t.remove + ' · ' + profile.name, message: t.confirm_remove,
                confirmText: t.remove, cancelText: t.cancel
            });
            if (!confirmed) return;
            await request('DELETE', url, {revision: profile.revision});
            await reload(t.removed);
        }
    }

    function profileRow(profile) {
        const row = rowTemplate.content.firstElementChild.cloneNode(true);
        row.querySelector('.profile-name').textContent = profile.name;
        row.querySelector('.profile-transport').textContent = transportLabels.get(profile.settings.transport);
        row.querySelector('.profile-scope').textContent = profile.group_id === 0 ? t.shared : t.current_group;
        const badge = row.querySelector('.rw-status-badge');
        badge.classList.add(profile.enabled ? 'rw-status-running' : 'rw-status-stale');
        badge.textContent = profile.enabled ? t.enabled : t.disabled;
        if ((Number(page.dataset.role) !== 1 && profile.group_id === 0) ||
                (profile.settings.purpose && !providers[profile.settings.purpose])) {
            row.querySelector('.admin-actions').remove();
            return row;
        }
        const toggle = row.querySelector('.admin-actions-toggle');
        toggle.setAttribute('aria-label', toggle.title + ' · ' + profile.name);
        const test = row.querySelector('[data-action="test"]');
        if (profile.settings.purpose) test.remove();
        else test.disabled = !profile.enabled;
        row.querySelectorAll('[data-action]').forEach(button => {
            button.addEventListener('click', async () => {
                toggle.focus();
                if (button.dataset.action === 'edit') {
                    edit(profile);
                    return;
                }
                // Keep the item enabled until the shared menu's click handler closes it.
                toggle.disabled = true;
                try {
                    await runAction(button.dataset.action, profile);
                } catch (failure) {
                    message(failure.message, true);
                } finally {
                    toggle.disabled = false;
                }
            });
        });
        return row;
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
                if (p.group_id === 0 && Number(page.dataset.role) !== 1) continue;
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
            row.insertCell().append(select);
            const button = document.createElement('button');
            button.type = 'button';
            button.className = 'rw-button';
            button.textContent = t.save;
            button.addEventListener('click', async () => {
                button.disabled = true;
                try {
                    if (select.value === 'missing') throw new Error(t.missing_revision);
                    const [profile_id, revision] = select.value.split('/').map(Number);
                    await request('PUT', endpoint + '/bindings', {
                        provider: item.provider, owner: item.owner, owner_identity: item.owner_identity,
                        current: item.current, profile: profile_id ? {profile_id, revision} : null
                    });
                    await reload(t.saved);
                } catch (failure) {
                    message(failure.message, true);
                } finally {
                    button.disabled = false;
                }
            });
            row.insertCell().append(button);
        }
    }

    async function reload(notice = '') {
        try {
            const data = await request('GET', endpoint);
            renderRows(data.profiles.map(profileRow));
            await assignments(data.profiles);
            message(notice);
        } catch (failure) {
            message(failure.message, true);
        }
    }

    document.getElementById('connection-profile-new').addEventListener('click', () => edit());
    document.getElementById('connection-profile-cancel').addEventListener('click', () => dialog.dialog('close'));
    reload();
});
