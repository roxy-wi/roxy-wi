/* Connection profiles only expose whether a credential has been configured. */
$(function () {
    'use strict';
    const page = document.querySelector('.connection-profiles-page');
    const table = document.querySelector('#connection-profile-table tbody');
    const rowTemplate = document.getElementById('connection-profile-row');
    const status = document.getElementById('connection-profile-status');
    const t = JSON.parse(document.getElementById('connection-profile-translations').textContent);
    const endpoint = '/admin/connection-profiles';
    const form = document.getElementById('connection-profile-editor').content.firstElementChild;
    const fields = form.elements;
    const connection = createConnectionEditor(form);
    const error = form.querySelector('[role="alert"]');
    const save = form.querySelector('[type="submit"]');
    const transportLabels = new Map(Array.from(fields.transport.options, option => [option.value, option.text]));
    let editing;

    function request(method, url, data) {
        return new Promise((resolve, reject) => $.ajax({
            type: method, url, contentType: 'application/json', suppressGlobalError: true,
            data: data === undefined ? undefined : JSON.stringify(data),
            success: resolve,
            error: xhr => reject(new Error(xhr.responseJSON?.error || t.failed))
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
        fields.group_id.disabled = !!profile;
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
            const code = result.http_status ? ' (' + result.http_status + ')' : '';
            message((result.detail || result.status) + code, result.status === 'failed');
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
        if (Number(page.dataset.role) !== 1 && profile.group_id === 0) {
            row.querySelector('.admin-actions').remove();
            return row;
        }
        const toggle = row.querySelector('.admin-actions-toggle');
        toggle.setAttribute('aria-label', toggle.title + ' · ' + profile.name);
        row.querySelector('[data-action="test"]').disabled = !profile.enabled;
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

    async function reload(notice = '') {
        try {
            const data = await request('GET', endpoint);
            table.replaceChildren(...data.profiles.map(profileRow));
            if (!data.profiles.length) {
                const cell = table.insertRow().insertCell();
                cell.colSpan = 5;
                cell.className = 'profile-empty';
                cell.textContent = t.empty;
            }
            if (window.FontAwesome) window.FontAwesome.dom.i2svg({node: table});
            message(notice);
        } catch (failure) {
            message(failure.message, true);
        }
    }

    document.getElementById('connection-profile-new').addEventListener('click', () => edit());
    document.getElementById('connection-profile-cancel').addEventListener('click', () => dialog.dialog('close'));
    reload();
});
