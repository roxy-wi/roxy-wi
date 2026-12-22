const backupLabels = JSON.parse(document.getElementById('backup-strings').textContent);

function filterBackupJobs() {
    const query = document.getElementById('backup-filter').value.trim().toLowerCase();
    for (const section of document.querySelectorAll('#backup-content .backup-section')) {
        const rows = section.querySelectorAll('.admin-row');
        let found = false;
        for (const row of rows) {
            row.hidden = !Array.from(row.querySelectorAll('td:not(.admin-actions-cell)'))
                .some(cell => cell.textContent.toLowerCase().includes(query));
            if (!row.hidden) found = true;
        }
        const empty = section.querySelector('.admin-list-empty');
        empty.hidden = found;
        empty.textContent = rows.length ? backupLabels.no_results : backupLabels.empty;
    }
}

function loadBackup() {
    const refresh = $('#backup-refresh');
    if (!refresh.length || refresh.prop('disabled')) return;
    const content = $('#backup-content');
    const status = $('#backup-status');
    const active = $('#backup_tabs').length ? $('#backup_tabs').tabs('option', 'active') : 0;
    refresh.button({disabled: true});
    content.attr('aria-busy', 'true').prop('inert', true);
    status.removeClass('admin-error').text(backupLabels.loading);

    function failed() {
        status.addClass('admin-error').text(backupLabels.load_failed);
    }

    $.ajax({
        url: '/server/backup', suppressGlobalError: true,
        success(html) {
            const tabs = $($.parseHTML(html)).filter('#backup_tabs');
            if (!tabs.length) {
                failed();
                return;
            }
            content.empty().append(tabs);
            tabs.tabs({active});
            filterBackupJobs();
            renderIcons(content[0]);
            status.empty();
        },
        error: failed,
        complete() {
            content.removeAttr('aria-busy').prop('inert', false);
            refresh.button('enable');
        }
    });
}

$(function () {
    const backup = $('#backup');
    if (!backup.length) return;
    const refresh = $('#backup-refresh');
    const editors = {fs: 'backup-add-table', s3: 's3-backup-add-table', git: 'git-add-table'};
    $('#backup-filter').on('input', filterBackupJobs);
    refresh.on('click', loadBackup);

    function fillEditor(form, row, kind, edit) {
        const fields = form.elements;
        if (edit) {
            fields.server_id.value = row.dataset.server;
            fields.server_id.disabled = true;
        }
        fields.time.value = row.dataset.time;
        fields.description.value = row.querySelector('.backup-description').textContent;
        const host = row.querySelector('.backup-host').textContent;
        if (kind === 'fs') {
            fields.rserver.value = host;
            fields.rpath.value = row.querySelector('.backup-path').textContent;
            fields.type.value = row.dataset.type;
            fields.cred_id.value = row.dataset.cred;
        } else {
            fields.s3_server.value = host;
            fields.bucket.value = row.querySelector('.backup-bucket').textContent;
            form.querySelector('.backup-key-note').hidden = false;
        }
    }

    function deletePayload(row, kind) {
        const data = {server_id: row.dataset.server};
        if (kind === 's3') data.bucket = row.querySelector('.backup-bucket').textContent;
        else data.cred_id = row.dataset.cred;
        if (kind === 'git') data.service_id = row.dataset.service;
        return data;
    }

    function openEditor(section, row, action) {
        const kind = section.dataset.kind;
        const deleting = action === 'delete';
        const editing = action === 'edit';
        const id = deleting ? 'backup-delete-form' : editors[kind];
        const template = document.getElementById('backup-editors');
        const form = $(document.importNode(template.content.getElementById(id), true));
        const title = backupLabels.kinds[kind];
        if (deleting) {
            const target = row.querySelector('.backup-name').textContent;
            const destination = row.querySelector('.backup-host').textContent;
            const detail = row.querySelector('.backup-service, .backup-bucket, .backup-path')?.textContent;
            form.find('.admin-target').text([title, target, destination, detail].filter(Boolean).join(' · '));
        } else if (row) {
            fillEditor(form[0], row, kind, editing);
        }

        form.dialog({
            autoOpen: false, resizable: false, modal: true, width: deleting ? 420 : 560,
            classes: {'ui-dialog': 'rw-dialog-responsive admin-editor-dialog admin-backup-dialog'},
            title: deleting ? backupLabels.remove : (editing ? edit_word : add_word) + ' · ' + title,
            buttons: [
                {text: deleting ? delete_word : editing ? save_word : add_word, click() { this.requestSubmit(); }},
                {text: cancel_word, click() { form.dialog('close'); }}
            ],
            beforeClose() { return !this.inert; },
            close() {
                this.reset();
                form.dialog('destroy').remove();
            }
        });
        if (!deleting) {
            initAdminEditorSelects(form);
            if (kind === 'git') {
                form.find('#git-init').checkboxradio().on('change', function () {
                    form.find('.backup-repo').prop('hidden', !this.checked);
                    form.find('#git-repo').prop('disabled', !this.checked);
                }).trigger('change');
            }
        }
        form.on('submit', function (event) {
            event.preventDefault();
            if (this.inert) return;
            const error = form.find('.admin-error').empty();
            if (!deleting) {
                const invalid = this.querySelector(':invalid');
                if (invalid) {
                    error.text(backupLabels.required);
                    if (invalid.tagName === 'SELECT') $(invalid).selectmenu('widget').trigger('focus');
                    else invalid.reportValidity();
                    return;
                }
            }

            const method = deleting ? 'DELETE' : editing ? 'PUT' : 'POST';
            const url = method === 'POST' ? '/server/backup' + (kind === 'fs' ? '' : '/' + kind)
                : api_prefix + '/server/backup/' + kind + '/' + row.dataset.id;
            const data = deleting ? deletePayload(row, kind) : Object.fromEntries(new FormData(this));
            if (editing) data.server_id = row.dataset.server;
            if (kind === 'git' && !deleting) data.init = this.elements.init.checked;

            const buttons = form.dialog('widget').find('.ui-dialog-buttonpane button');
            this.inert = true;
            buttons.button('disable');
            refresh.button('disable');
            function failed(xhr) {
                error.text(xhr.status === 409 ? backupLabels.conflict : backupLabels.failed).trigger('focus');
            }
            $.ajax({
                type: method, url, data: JSON.stringify(data), contentType: 'application/json; charset=utf-8',
                dataType: 'json', suppressGlobalError: true
            }).always(() => {
                this.inert = false;
                buttons.button('enable');
                refresh.button('enable');
            }).done((result, status, xhr) => {
                if (result?.status !== 'accepted' && !(deleting && xhr.status === 204)) {
                    failed(xhr);
                    return;
                }
                form.dialog('close');
                if (deleting) {
                    row.remove();
                    filterBackupJobs();
                } else if (editing || !result.data) {
                    // A schedule change can also reset the retry time and last run.
                    loadBackup();
                } else {
                    const body = section.querySelector('tbody');
                    $(body).append(result.data);
                    renderIcons(body);
                    $('#backup-filter').val('').trigger('input');
                }
                if (kind === 'git' && result?.tasks_ids?.length) {
                    runInstallationTaskCheck(result.tasks_ids, backupLabels.queued);
                } else {
                    // Storage schedules are saved synchronously. Their task IDs are completed receipts.
                    toastr.success(deleting ? backupLabels.deleted : backupLabels.saved);
                }
            }).fail(failed);
        });
        form.dialog('open');
    }

    backup.on('click', '.backup-add, .backup-edit, .backup-clone, .backup-delete', function () {
        const row = this.closest('tr');
        const action = this.classList.contains('backup-delete') ? 'delete'
            : this.classList.contains('backup-edit') ? 'edit' : 'add';
        openEditor(this.closest('.backup-section'), row, action);
    });
});
