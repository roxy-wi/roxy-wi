/* Keep each issued token in the one-time view only. */
$(function () {
    'use strict';
    const table = document.getElementById('personal-token-table');
    const body = table.tBodies[0];
    const headings = table.tHead.rows[0].cells;
    const rowTemplate = document.getElementById('personal-token-row');
    const status = document.getElementById('personal-token-status');
    const groups = JSON.parse(document.getElementById('personal-token-groups').textContent);
    const t = JSON.parse(document.getElementById('personal-token-translations').textContent);
    const endpoint = '/user/personal-tokens';
    let refreshId = 0;

    function request(method, url, data) {
        return new Promise((resolve, reject) => $.ajax({
            type: method, url, contentType: 'application/json', suppressGlobalError: true,
            data: data === undefined ? undefined : JSON.stringify(data), success: resolve,
            error: xhr => reject(new Error(xhr.responseJSON?.error || t.failed))
        }));
    }

    function time(value) {
        return value ? new Date(value).toISOString().slice(0, 19).replace('T', ' ') : t.never;
    }

    async function revoke(token, button) {
        button.disabled = true;
        try {
            const accepted = await RoxywiUI.confirm({
                title: t.revoke + ' · ' + token.name, message: t.confirm_revoke,
                confirmText: t.revoke, cancelText: document.getElementById('translate').dataset.cancel
            });
            if (!accepted) return;
            await request('DELETE', endpoint + '/' + encodeURIComponent(token.id));
            status.textContent = t.revoked;
            await reload();
        } catch (failure) {
            status.textContent = failure.message;
        } finally {
            button.disabled = false;
        }
    }

    function tokenRow(token) {
        const row = rowTemplate.content.firstElementChild.cloneNode(true);
        for (const cell of row.cells) cell.dataset.label = headings[cell.cellIndex].textContent;
        row.querySelector('.token-name span').textContent = token.name;
        row.querySelector('.token-group').textContent = groups[token.group_id] || '#' + token.group_id;
        const scopes = row.querySelector('.token-scopes');
        for (const name of token.scopes) {
            const tag = document.createElement('code');
            tag.textContent = name;
            tag.title = t.scope_labels[name] || name;
            scopes.append(tag);
        }
        row.querySelector('.token-expiry').textContent = time(token.expires_at);
        row.querySelector('.token-used').textContent = time(token.last_used_at);
        const expired = Date.parse(token.expires_at) <= Date.now();
        const badge = row.querySelector('.rw-status-badge');
        badge.textContent = token.revoked_at ? t.revoked : expired ? t.expired : !token.available ? t.unavailable : t.active;
        badge.classList.add(token.revoked_at || expired || !token.available ? 'rw-status-stale' : 'rw-status-running');
        const details = row.querySelector('.token-disclosure');
        details.setAttribute('aria-label', t.details + ' · ' + token.name);
        details.addEventListener('click', () => {
            details.setAttribute('aria-expanded', String(row.classList.toggle('token-expanded')));
        });
        const button = row.querySelector('.token-actions button');
        if (token.revoked_at || expired) button.remove();
        else button.addEventListener('click', () => revoke(token, button));
        return row;
    }

    async function reload() {
        const id = ++refreshId;
        try {
            const data = await request('GET', endpoint);
            if (id !== refreshId) return;
            body.replaceChildren(...data.tokens.map(tokenRow));
            if (!data.tokens.length) {
                const cell = body.insertRow().insertCell();
                cell.colSpan = headings.length;
                cell.className = 'token-empty';
                cell.textContent = t.empty;
            }
            if (window.FontAwesome) window.FontAwesome.dom.i2svg({node: body});
        } catch (failure) {
            if (id === refreshId) status.textContent = [status.textContent, failure.message].filter(Boolean).join(' ');
        }
    }

    reload();
    const editor = document.getElementById('personal-token-editor')?.content.firstElementChild;
    if (!editor) return;
    const form = editor.querySelector('form');
    const created = editor.querySelector('#personal-token-created');
    const value = editor.querySelector('#personal-token-value');
    const copyStatus = created.querySelector('[role="status"]');
    const error = form.querySelector('[role="alert"]');
    const submit = form.querySelector('[type="submit"]');
    let generation = 0;

    function clear() {
        generation++;
        form.reset();
        form.hidden = false;
        created.hidden = true;
        value.value = '';
        copyStatus.textContent = '';
        error.textContent = '';
        submit.disabled = false;
    }

    const dialog = $(editor).appendTo(document.body).dialog({
        autoOpen: false, modal: true, resizable: false, draggable: false, width: 660,
        classes: {'ui-dialog': 'rw-dialog-responsive token-dialog'},
        beforeClose: () => !submit.disabled,
        close() {
            if (!created.hidden) status.textContent = t.hidden;
            clear();
        }
    });

    document.getElementById('personal-token-new').addEventListener('click', () => {
        dialog.dialog('option', 'title', t.create).dialog('open');
        form.querySelector('.token-editor-body').scrollTop = 0;
        form.elements.name.focus();
    });
    editor.querySelector('#personal-token-cancel').addEventListener('click', () => dialog.dialog('close'));
    editor.querySelector('#personal-token-hide').addEventListener('click', () => dialog.dialog('close'));
    editor.querySelector('#personal-token-copy').addEventListener('click', async () => {
        const current = generation;
        if (!value.value) return;
        try {
            await navigator.clipboard.writeText(value.value);
            if (current === generation) copyStatus.textContent = t.copied;
        } catch {
            if (current !== generation) return;
            value.select();
            copyStatus.textContent = t.copy_failed;
        }
    });
    window.addEventListener('pagehide', () => {
        clear();
        dialog.dialog('close');
    });

    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (submit.disabled) return;
        const scopes = [...form.querySelectorAll('[name="scope"]:checked')].map(node => node.value);
        if (!scopes.length) {
            error.textContent = t.select_scope;
            form.querySelector('[name="scope"]').focus();
            return;
        }
        const current = generation;
        const data = {
            name: form.elements.name.value.trim(), group_id: Number(form.dataset.group),
            expires_days: Number(form.elements.expires_days.value), scopes
        };
        submit.disabled = true;
        error.textContent = '';
        try {
            if (form.elements.password) {
                data.password = form.elements.password.value;
                form.elements.password.value = '';
            } else {
                data.reauth_token = await window.roxywiReauthenticate('personal_token.create');
            }
            if (current !== generation) return;
            const result = await request('POST', endpoint, data);
            if (current !== generation) return;
            form.hidden = true;
            created.hidden = false;
            dialog.dialog('option', 'title', t.once);
            value.value = result.access_token;
            value.focus();
            value.select();
            status.textContent = t.created;
            reload();
        } catch (failure) {
            if (current === generation && failure.code !== 'auth_cancelled') {
                error.textContent = failure.message || t.failed;
            }
        } finally {
            delete data.password;
            delete data.reauth_token;
            if (current === generation) submit.disabled = false;
        }
    });
});
