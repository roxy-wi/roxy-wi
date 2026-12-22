$(function () {
    const table = document.getElementById('ssh_enable_table');
    if (!table) return;
    const labels = JSON.parse(document.getElementById('admin-ssh-strings').textContent);
    const editor = $('#ssh-add-table');
    const keyForm = $('#ssh-key-form');
    const deleteForm = $('#ssh-delete-form');
    const search = document.getElementById('ssh-filter');

    function filterRows() {
        const query = search.value.toLowerCase().trim();
        const rows = table.tBodies[0].rows;
        let found = false;
        for (const row of rows) {
            row.hidden = !Array.from(row.querySelectorAll('.ssh-name, .ssh-username, .ssh-group'))
                .some(field => field.textContent.toLowerCase().includes(query));
            if (!row.hidden) found = true;
        }
        $('#ssh-empty').prop('hidden', found).text(rows.length ? labels.no_results : labels.empty);
    }

    $('.ssh-form').dialog({
        autoOpen: false, resizable: false, modal: true, width: 550,
        classes: {'ui-dialog': 'rw-dialog-responsive admin-editor-dialog admin-ssh-dialog'},
        beforeClose() { return !this.inert; },
        close() {
            this.reset();
            $(this).removeData('row').find('.ssh-error, .ssh-target').empty();
        }
    });
    initAdminEditorSelects(editor);

    function showForm(form, row, title, action) {
        form.data('row', row);
        if (row) {
            const target = Array.from(row.querySelectorAll('.ssh-name, .ssh-username, .ssh-group'))
                .map(field => field.textContent.trim()).join(' · ');
            form.find('.ssh-target').text(target);
        }
        form.dialog('option', {
            title,
            buttons: [
                {text: action, click() { this.requestSubmit(); }},
                {text: cancel_word, click() { form.dialog('close'); }}
            ]
        }).dialog('open');
        form.scrollTop(0);
    }

    function updateMethod() {
        const password = $('#new-ssh_enable').val() === '0';
        const row = editor.data('row');
        $('#ssh-password-field').prop('hidden', !password);
        $('#ssh-password-note').prop('hidden', !row);
        $('#ssh_pass').prop('disabled', !password).prop('required', password && !row);
        $('#ssh-key-hint').prop('hidden', password || row?.dataset.key === '1');
    }

    function editCredentials(row) {
        editor[0].reset();
        editor.data('row', row);
        if (row) {
            $('#new-ssh-add').val(row.querySelector('.ssh-name').textContent);
            $('#ssh_user').val(row.querySelector('.ssh-username').textContent);
            $('#new-sshgroup').filter('select').val(row.dataset.group);
            $('#new-ssh_enable').val(row.dataset.key);
            $('#new-ssh_shared').prop('checked', row.dataset.shared === '1');
        }
        editor.find('input:checkbox').checkboxradio('refresh');
        editor.find('select').selectmenu('refresh');
        updateMethod();
        showForm(editor, row, row ? labels.edit : labels.add, row ? save_word : add_word);
    }

    function submit(form, method, payload, onSuccess) {
        const row = form.data('row');
        const buttons = form.dialog('widget').find('.ui-dialog-buttonpane button');
        if (form[0].inert) return;
        const error = form.find('.ssh-error').empty();
        function showError(message) {
            // Disabling the submit button drops focus outside the dialog.
            error.text(message).attr('tabindex', -1).trigger('focus');
        }
        form[0].inert = true;
        buttons.button('disable');
        $.ajax({
            url: '/server/cred' + (row ? '/' + row.dataset.id : ''),
            type: method, contentType: 'application/json; charset=utf-8', dataType: 'json',
            data: JSON.stringify(payload), suppressGlobalError: true
        }).always(() => {
            form[0].inert = false;
            buttons.button('enable');
        }).done((data, status, xhr) => {
            if (xhr.status !== 204 && data?.status !== 'Ok') {
                showError(labels.failed);
                return;
            }
            onSuccess(data);
            form.dialog('close');
        }).fail(xhr => {
            if (method === 'DELETE' && xhr.status === 404) {
                onSuccess();
                form.dialog('close');
                return;
            }
            showError(method === 'DELETE' && xhr.status === 409 ? labels.in_use : labels.failed);
        });
    }

    editor.on('submit', function (event) {
        event.preventDefault();
        const row = editor.data('row');
        const fields = {
            name: $('#new-ssh-add').val().trim(),
            username: $('#ssh_user').val().trim(),
            group_id: $('#new-sshgroup').val(),
            shared: Number($('#new-ssh_shared').is(':checked')),
            key_enabled: Number($('#new-ssh_enable').val())
        };
        if (!fields.group_id) {
            editor.find('.ssh-error').text(labels.failed);
            return;
        }
        if (!fields.key_enabled && $('#ssh_pass').val()) fields.password = $('#ssh_pass').val();
        submit(editor, row ? 'PUT' : 'POST', fields, data => {
            if (row) $(row).replaceWith(data.data);
            else $(table.tBodies[0]).append(data.data);
            renderIcons(document.getElementById('ssh-table-' + data.id));
            syncCredentialOptions(data.id, fields);
            if (!row) search.value = '';
            filterRows();
            toastr.success(labels.saved);
        });
    });

    keyForm.on('submit', function (event) {
        event.preventDefault();
        const key = $('#ssh_cert').val();
        if (!key.trim()) {
            keyForm.find('.ssh-error').text(labels.failed);
            $('#ssh_cert').trigger('focus');
            return;
        }
        submit(keyForm, 'PATCH', {private_key: key, passphrase: $('#ssh-key-pass').val()}, () => {
            toastr.success(labels.uploaded);
        });
    });

    deleteForm.on('submit', function (event) {
        event.preventDefault();
        const row = deleteForm.data('row');
        submit(deleteForm, 'DELETE', undefined, () => {
            syncCredentialOptions(row.dataset.id, null);
            row.remove();
            filterRows();
        });
    });

    $('#new-ssh_enable').on('change selectmenuchange', updateMethod);
    $('#add-ssh-button').on('click', () => editCredentials(null));
    $(table).on('click', '.ssh-edit, .ssh-upload, .ssh-delete', function () {
        const row = this.closest('tr');
        if (this.classList.contains('ssh-edit')) editCredentials(row);
        else if (this.classList.contains('ssh-upload')) {
            $('#ssh-password-mode').prop('hidden', row.dataset.key === '1');
            showForm(keyForm, row, labels.upload, labels.upload);
        } else {
            showForm(deleteForm, row, labels.remove, delete_word);
        }
    });
    search.addEventListener('input', filterRows);
    filterRows();
});

function syncCredentialOptions(id, fields) {
    const credentials = $('#credentials');
    let option = $('#credentials option[value=' + id + ']');
    if (!fields) {
        option.remove();
    } else {
        if (!option.length) {
            option = $('<option>').val(id);
            credentials.append(option);
        }
        option.text(fields.name).attr('data-group', fields.group_id).attr('data-shared', fields.shared);
    }
    credentials.selectmenu('refresh');
}

function checkSshConnect(ip, serverId) {
	requestWithSshConfirmation({
		url: '/server/' + serverId + '/ssh-host-key',
		type: 'POST', data: '{}', contentType: 'application/json; charset=utf-8',
		success: function () { checkTrustedSshConnect(ip); }
	}, '#server-' + serverId);
}
function checkTrustedSshConnect(ip) {
	$.ajax({
		url: "/server/check/ssh/" + ip,
		success: function (data) {
			if (data.indexOf('error:') != '-1') {
				toastr.error(data)
			} else if (data.indexOf('failed') != '-1') {
				toastr.error(data)
			} else if (data.indexOf('Errno') != '-1') {
				toastr.error(data)
			} else {
				toastr.clear();
				toastr.success('Connect is accepted');
			}
		}
	});
}
