/* A receiver uses either a pinned profile revision or its own connection. */
$(function () {
    'use strict';
    const page = document.querySelector('.audit-receivers-page');
    const form = document.getElementById('audit-receiver-editor').content.firstElementChild;
    const fields = form.elements;
    const connection = createConnectionEditor(form);
    const manual = form.querySelector('#audit-manual-connection');
    const profileDetails = form.querySelector('#audit-profile-details');
    const endpointPreview = form.querySelector('#audit-profile-endpoint');
    const eventFilter = form.querySelector('#audit-event-filter');
    const eventOptions = Array.from(eventFilter.querySelectorAll('[name="event_type"]'));
    const error = form.querySelector('[role="alert"]');
    const save = form.querySelector('[type="submit"]');
    const table = page.querySelector('#audit-receiver-table tbody');
    const rowTemplate = document.getElementById('audit-receiver-row');
    const add = page.querySelector('#audit-receiver-new');
    const queue = page.querySelector('#audit-receiver-queue');
    const status = page.querySelector('#audit-receiver-status');
    const t = JSON.parse(document.getElementById('audit-receiver-translations').textContent);
    const transports = new Map(Array.from(fields.transport.options, option => [option.value, option.text]));
    const endpoint = '/admin/audit-receivers';
    const profileKey = (id, revision) => id + ':' + revision;
    let profiles = [];
    let profilesAvailable = false;
    let editing;
    let refreshId = 0;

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

    function profileLabel(id, revision) {
        const profile = profiles.find(item => item.id === id);
        return (profile ? profile.name : '#' + id) + ' (r' + revision + ')';
    }

    function refreshSource() {
        const useProfile = fields.source.value === 'profile';
        manual.hidden = manual.disabled = useProfile;
        profileDetails.hidden = fields.profile_id.disabled = !useProfile;
        endpointPreview.textContent = '';
        if (!useProfile || !fields.profile_id.value) return;

        // A pinned receiver can still refer to a previous version of this profile.
        const key = fields.profile_id.value;
        const pinned = editing?.profile_id && profileKey(editing.profile_id, editing.profile_revision) === key;
        const settings = pinned ? editing.connection :
            profiles.find(item => profileKey(item.id, item.revision) === key)?.endpoint;
        if (!settings) return;
        const address = settings.transport === 'https' ? settings.url : settings.host + ':' + settings.port;
        endpointPreview.textContent = transports.get(settings.transport) + ' · ' + address;
    }

    function profileChoices(selected) {
        const scope = Number(fields.group_id.value);
        const selector = fields.profile_id;
        selector.replaceChildren(new Option(t.choose_profile, ''));
        let pinned = '';
        if (editing?.profile_id) {
            pinned = profileKey(editing.profile_id, editing.profile_revision);
            selector.add(new Option(profileLabel(editing.profile_id, editing.profile_revision), pinned));
        }
        for (const profile of profiles) {
            if (!profile.enabled || (profile.group_id !== 0 && profile.group_id !== scope)) continue;
            const key = profileKey(profile.id, profile.revision);
            if (key !== pinned) selector.add(new Option(profileLabel(profile.id, profile.revision), key));
        }
        selector.value = selected;
        if (selector.selectedIndex < 0) selector.value = '';
        selector.options[0].text = selector.options.length === 1 ? t.no_profiles : t.choose_profile;
        refreshSource();
    }

    function refreshEvents() {
        eventFilter.hidden = eventFilter.disabled = fields.all_events.checked;
    }

    const dialog = $(form).appendTo(document.body).dialog({
        autoOpen: false, modal: true, resizable: false, draggable: false, width: 720,
        classes: {'ui-dialog': 'rw-dialog-responsive profile-dialog'},
        beforeClose: () => !save.disabled,
        close() {
            form.reset();
            fields.group_id.querySelector('[data-other-group]')?.remove();
            fields.profile_id.replaceChildren();
            endpointPreview.textContent = '';
            error.textContent = '';
            editing = null;
        }
    });

    function edit(receiver) {
        message('');
        editing = receiver;
        fields.group_id.disabled = !!receiver;
        if (receiver) {
            fields.name.value = receiver.name;
            fields.enabled.checked = receiver.enabled;
            if (receiver.group_id !== 0 && receiver.group_id !== Number(page.dataset.groupId)) {
                const option = new Option(String(receiver.group_id), String(receiver.group_id));
                option.dataset.otherGroup = '';
                fields.group_id.add(option);
            }
            fields.group_id.value = receiver.group_id;
            const events = new Set(receiver.events);
            fields.all_events.checked = events.delete('*');
            for (const option of eventOptions) option.checked = events.delete(option.value);
            fields.events.value = [...events].join(', ');
        }
        refreshEvents();
        const pinned = receiver?.profile_id;
        form.querySelector('#audit-profile-select').hidden = !profilesAvailable && !pinned;
        fields.source.value = pinned ? 'profile' : 'manual';
        // Never reuse a profile's credential flags when switching to manual settings.
        if (pinned) connection.load();
        else connection.load(receiver?.connection, receiver?.configured);
        profileChoices(pinned ? profileKey(pinned, receiver.profile_revision) : '');
        dialog.dialog('option', 'title', receiver ? t.edit + ' · ' + receiver.name : t.new);
        dialog.dialog('open');
        form.querySelector('.profile-editor-body').scrollTop = 0;
        fields.name.focus();
    }

    form.addEventListener('change', event => {
        if (event.target === fields.group_id) profileChoices(fields.profile_id.value);
        if (event.target.name === 'source' || event.target === fields.profile_id) refreshSource();
        if (event.target === fields.all_events) refreshEvents();
    });

    function selectedEvents() {
        if (fields.all_events.checked) return ['*'];
        const types = eventOptions.filter(option => option.checked).map(option => option.value);
        const additional = fields.events.value.split(',').map(item => item.trim()).filter(Boolean);
        return [...new Set([...types, ...additional])];
    }

    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (save.disabled) return;
        const events = selectedEvents();
        if (!fields.all_events.checked && (!events.length || events.includes('*'))) {
            error.textContent = t.select_events;
            fields.events.focus();
            return;
        }
        const data = {
            name: fields.name.value, group_id: Number(fields.group_id.value),
            enabled: fields.enabled.checked, events
        };
        if (editing) data.revision = editing.revision;
        if (fields.source.value === 'profile') {
            [data.profile_id, data.profile_revision] = fields.profile_id.value.split(':').map(Number);
        } else {
            data.connection = connection.payload();
        }
        error.textContent = '';
        save.disabled = true;
        try {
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

    async function runAction(action, receiver) {
        const url = endpoint + '/' + receiver.id;
        if (action === 'test') {
            message(t.checking);
            const result = await request('POST', url + '/test', {});
            const code = result.http_status ? ' (' + result.http_status + ')' : '';
            message((result.detail || result.status) + code, result.status === 'failed');
            return;
        }
        const retry = action === 'retry';
        const label = retry ? t.retry : t.remove;
        const confirmed = await RoxywiUI.confirm({
            title: label + ' · ' + receiver.name, message: retry ? t.confirm_retry : t.confirm_remove,
            confirmText: label, cancelText: t.cancel
        });
        if (!confirmed) return;
        if (retry) {
            const result = await request('POST', url + '/retry', {revision: receiver.revision, include_pending: true});
            await reload(t.retried + ': ' + result.retried);
        } else {
            await request('DELETE', url, {revision: receiver.revision});
            await reload(t.removed);
        }
    }

    function receiverRow(receiver) {
        const row = rowTemplate.content.firstElementChild.cloneNode(true);
        row.querySelector('.profile-name span').textContent = receiver.name;
        if (receiver.profile_id) {
            row.querySelector('.profile-name small').textContent = profileLabel(receiver.profile_id, receiver.profile_revision);
        }
        row.querySelector('.profile-transport').textContent = transports.get(receiver.connection.transport);
        row.querySelector('.profile-scope').textContent = receiver.group_id === 0 ? t.shared :
            receiver.group_id === Number(page.dataset.groupId) ? t.current_group : String(receiver.group_id);
        const badge = row.querySelector('.rw-status-badge');
        badge.classList.add(receiver.enabled ? 'rw-status-running' : 'rw-status-stale');
        badge.textContent = receiver.enabled ? t.enabled : t.disabled;
        if (Number(page.dataset.role) !== 1 && receiver.group_id !== Number(page.dataset.groupId)) {
            row.querySelector('.admin-actions').remove();
            return row;
        }
        if (receiver.enabled) row.querySelector('[data-action="delete"]').remove();
        const toggle = row.querySelector('.admin-actions-toggle');
        toggle.setAttribute('aria-label', toggle.title + ' · ' + receiver.name);
        row.querySelectorAll('[data-action]').forEach(button => {
            button.addEventListener('click', async () => {
                toggle.focus();
                if (button.dataset.action === 'edit') {
                    edit(receiver);
                    return;
                }
                toggle.disabled = true;
                try {
                    await runAction(button.dataset.action, receiver);
                } catch (failure) {
                    message(failure.message, true);
                } finally {
                    toggle.disabled = false;
                }
            });
        });
        return row;
    }

    async function refreshQueue(id) {
        try {
            const result = await request('GET', '/admin/audit-status');
            if (id !== refreshId) return;
            queue.replaceChildren();
            for (const [state, count] of Object.entries(result.counts)) {
                const item = document.createElement('span');
                const value = document.createElement('strong');
                value.textContent = count;
                if (state === 'failed' && count) item.className = 'audit-failed';
                item.append(t.states[state] || state, value);
                queue.append(item);
            }
            if (!queue.childElementCount) queue.textContent = t.empty_queue;
        } catch (failure) {
            if (id === refreshId) queue.textContent = failure.message;
        }
    }

    async function reload(notice = '') {
        const id = ++refreshId;
        table.inert = true;
        refreshQueue(id);
        try {
            const data = await request('GET', endpoint);
            if (id !== refreshId) return;
            profilesAvailable = data.profiles_available;
            profiles = data.profiles;
            table.replaceChildren(...data.receivers.map(receiverRow));
            if (!data.receivers.length) {
                const cell = table.insertRow().insertCell();
                cell.colSpan = 5;
                cell.className = 'profile-empty';
                cell.textContent = t.empty;
            }
            if (window.FontAwesome) window.FontAwesome.dom.i2svg({node: table});
            $(add).button('enable');
            message(notice);
        } catch (failure) {
            if (id === refreshId) message([notice, failure.message].filter(Boolean).join(' '), true);
        } finally {
            if (id === refreshId) table.inert = false;
        }
    }

    add.addEventListener('click', () => edit());
    document.getElementById('audit-receiver-cancel').addEventListener('click', () => dialog.dialog('close'));
    reload();
});
