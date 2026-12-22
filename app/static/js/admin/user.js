$(function () {
    const table = document.getElementById('ajax-users');
    if (!table) return;
    const labels = JSON.parse(document.getElementById('admin-user-strings').textContent);
    const search = document.getElementById('user-filter');
    const editor = $('#user-add-table');
    const passwords = $('#user-password-form');
    const roles = $('#user-role-form');
    const groups = $('#user-groups-form');
    const services = $('#change-user-service-dialog');
    const deletion = $('#user-delete-form');
    const ldap = $('#search_ldap_user');
    const lookupLabel = ldap.text();

    function filterUsers() {
        const query = search.value.trim().toLowerCase();
        const rows = table.tBodies[0].rows;
        let found = false;
        for (const row of rows) {
            row.hidden = !Array.from(row.querySelectorAll('.user-login, .user-email, .user-memberships, .user-directory'))
                .some(field => field.textContent.toLowerCase().includes(query));
            if (!row.hidden) found = true;
        }
        $('#users-empty').prop('hidden', found).text(rows.length ? labels.no_results : labels.empty);
    }

    $('.user-form').dialog({
        autoOpen: false, resizable: false, modal: true, width: 560,
        classes: {'ui-dialog': 'rw-dialog-responsive admin-editor-dialog'},
        beforeClose() { return !this.inert; },
        close() {
            const form = $(this);
            this.reset();
            form.removeData('row').removeData('lookup');
            form.find('.admin-error, .admin-target, #change-user-service-form, .user-access tbody').empty();
        }
    });
    initAdminEditorSelects(editor);
    initAdminEditorSelects(roles);

    function showForm(form, row, title, action = save_word) {
        form.data('row', row);
        if (row) form.find('.admin-target').text(row.querySelector('.user-login').textContent);
        form.dialog('option', {
            title,
            width: form.is(groups) || form.is(services) ? 760 : 560,
            buttons: [
                {text: action, click() { this.requestSubmit(); }},
                {text: cancel_word, click() { form.dialog('close'); }}
            ]
        }).dialog('open');
        form.scrollTop(0);
    }

    function showError(form, message) {
        form.find('.admin-error').text(message).attr('tabindex', -1).trigger('focus');
    }

    function setBusy(form, busy) {
        form[0].inert = busy;
        form.dialog('widget').find('.ui-dialog-buttonpane button').button(busy ? 'disable' : 'enable');
    }

    function save(form, url, method, payload, onSuccess) {
        if (form[0].inert || form.data('loaded') === false) return;
        form.find('.admin-error').empty();
        setBusy(form, true);
        $.ajax({
            url, type: method, data: JSON.stringify(payload), contentType: 'application/json; charset=utf-8',
            suppressGlobalError: true
        }).always(() => setBusy(form, false)).done((result, status, xhr) => {
            const ok = form.is(deletion) ? xhr.status === 204
                : form.is(groups) ? result === 'ok'
                : result?.status === (form.is(services) ? 'updated' : 'Ok');
            if (!ok || (url === '/user' && !result.data)) {
                showError(form, labels.failed);
                return;
            }
            if (onSuccess) onSuccess(result);
            form.dialog('close');
            filterUsers();
            toastr.success(labels.saved);
        }).fail(() => showError(form, labels.failed));
    }

    function setDirectoryMode(lookup) {
        const directory = Boolean(lookup);
        editor.data('lookup', lookup);
        $('#new-username, #new-email').prop('readOnly', directory);
        $('#new-password').val('').prop('disabled', directory).closest('label').prop('hidden', directory);
        ldap.text(directory ? labels.local : lookupLabel);
    }

    function editUser(row) {
        editor[0].reset();
        setDirectoryMode(null);
        editor.find('.user-create-only').prop('hidden', Boolean(row));
        $('#new-password').prop('disabled', Boolean(row));
        if (row) {
            $('#new-username').val(row.querySelector('.user-login').textContent);
            $('#new-email').val(row.querySelector('.user-email').textContent);
            $('#new-username, #new-email').prop('readOnly', row.dataset.ldap === '1');
            $('#activeuser').prop('checked', row.dataset.enabled === '1');
        }
        editor.find('input:checkbox').checkboxradio('refresh');
        editor.find('select').selectmenu('refresh');
        showForm(editor, row, row ? labels.edit : labels.add, row ? save_word : add_word);
    }

    ldap.on('click', () => {
        editor.find('.admin-error').empty();
        if (editor.data('lookup')) {
            setDirectoryMode(null);
            $('#new-username, #new-email').val('');
            $('#new-username').trigger('focus');
            return;
        }
        const login = document.getElementById('new-username');
        if (!login.reportValidity()) return;
        const name = login.value.trim();
        setBusy(editor, true);
        $.ajax({
            url: '/user/ldap/' + encodeURIComponent(name), dataType: 'json', suppressGlobalError: true
        }).always(() => setBusy(editor, false)).done(data => {
            if (data.status !== 'ldap') return showError(editor, labels.ldap_error);
            let record;
            try {
                record = JSON.parse(data.user);
            } catch {
                return showError(editor, labels.ldap_error);
            }
            if (!Array.isArray(record) || !record[0] || (!name.includes('@') && !record[1])) {
                return showError(editor, labels.ldap_error);
            }
            $('#new-username').val(name.includes('@') ? name : name + '@' + record[1]);
            $('#new-email').val(record[0]);
            setDirectoryMode(name);
            $('#new-role-button').trigger('focus');
        }).fail(() => showError(editor, labels.ldap_error));
    });

    editor.on('submit', function (event) {
        event.preventDefault();
        const row = editor.data('row');
        const fields = {
            username: $('#new-username').val().trim(),
            email: $('#new-email').val().trim(),
            enabled: Number($('#activeuser').is(':checked'))
        };
        if (row) {
            save(editor, '/user/' + row.dataset.id, 'PUT', fields, () => {
                row.querySelector('.user-login').textContent = fields.username;
                row.querySelector('.user-email').textContent = fields.email;
                row.dataset.enabled = fields.enabled;
                const badge = row.querySelector('.rw-status-badge');
                badge.classList.toggle('rw-status-running', Boolean(fields.enabled));
                badge.classList.toggle('rw-status-stale', !fields.enabled);
                badge.textContent = fields.enabled ? table.dataset.active : table.dataset.inactive;
            });
            return;
        }
        fields.group_id = $('#new-group').val() || table.dataset.group;
        fields.role_id = $('#new-role').val();
        if (!fields.role_id) {
            showError(editor, labels.select_role);
            $('#new-role-button').trigger('focus');
            return;
        }
        const lookup = editor.data('lookup');
        if (lookup) fields.ldap_login = lookup;
        else fields.password = $('#new-password').val();
        save(editor, '/user', 'POST', fields, data => {
            $(table.tBodies[0]).append(data.data);
            renderIcons(document.getElementById('user-' + data.id));
            search.value = '';
        });
    });

    passwords.on('submit', function (event) {
        event.preventDefault();
        const password = $('#user-password').val();
        if (password !== $('#user-password-confirm').val()) {
            showError(passwords, passwords.find('.admin-error').data('mismatch'));
            return;
        }
        save(passwords, '/user/password/' + passwords.data('row').dataset.id, 'POST', {pass: password});
    });

    deletion.on('submit', function (event) {
        event.preventDefault();
        const row = deletion.data('row');
        save(deletion, '/user/' + row.dataset.id, 'DELETE', undefined, () => row.remove());
    });

    roles.on('submit', function (event) {
        event.preventDefault();
        const row = roles.data('row');
        const role = $('#user-role option:selected');
        save(roles, '/user/' + row.dataset.id + '/groups/' + table.dataset.group, 'PUT',
            {role_id: role.val()}, () => {
                const cell = row.querySelector('.user-memberships');
                cell.textContent = role.text();
                cell.dataset.role = role.val();
            });
    });

    function loadAccess(form, row, title, url, render) {
        showForm(form, row, title);
        const submit = form.dialog('widget').find('.ui-dialog-buttonpane button').first().button('disable');
        form.attr('tabindex', -1).trigger('focus');
        form.data('loaded', false);
        const request = $.ajax({url, suppressGlobalError: true});
        form.one('dialogclose', () => request.abort());
        request.done(data => {
            if (!render(data)) {
                showError(form, labels.load_failed);
                return;
            }
            form.data('loaded', true);
            submit.button('enable');
            form.dialog('option', 'position', {my: 'center', at: 'center', of: window});
        }).fail((xhr, status) => {
            if (status !== 'abort') showError(form, labels.load_failed);
        });
    }

    function showGroups(row) {
        loadAccess(groups, row, labels.groups, '/user/' + row.dataset.id + '/groups', data => {
            const available = Array.from(document.getElementById('new-group').options);
            if (!Array.isArray(data) || data.some(entry =>
                !available.some(option => option.value === String(entry.user_group_id)) ||
                !$('#new-role option').toArray().some(option => option.value === String(entry.user_role_id)))) {
                return false;
            }
            for (const option of available) removeGroupFromUser(option.value, option.text);
            for (const entry of data) addGroupToUser(entry.user_group_id, entry.user_role_id);
            return true;
        });
    }

    groups.on('submit', function (event) {
        event.preventDefault();
        const row = groups.data('row');
        const assigned = {};
        const names = [];
        for (const group of this.querySelectorAll('#checked_groups tr')) {
            const select = group.querySelector('select');
            assigned[group.dataset.id] = {role_id: select.value};
            names.push(elem('span', {}, group.dataset.group_name + ' · ' + select.selectedOptions[0].text));
        }
        if (!names.length) return showError(groups, labels.required);
        save(groups, '/user/groups/save', 'POST', {[row.dataset.id]: assigned}, () => {
            row.querySelector('.user-memberships').replaceChildren(...names);
        });
    });

    services.on('submit', function (event) {
        event.preventDefault();
        const row = services.data('row');
        const selected = {};
        for (const tr of this.querySelectorAll('#checked_services tr')) {
            selected[tr.id.split('-')[1]] = {};
        }
        save(services, '/user/services/' + row.dataset.id, 'POST', {
            username: row.querySelector('.user-login').textContent,
            services: {[row.dataset.id]: selected}
        });
    });


    $('#add-user-button').on('click', () => editUser(null));
    $(table).on('click', 'button.user-edit, button.admin-action-item', function () {
        const row = this.closest('tr');
        if (this.classList.contains('user-edit')) editUser(row);
        if (this.classList.contains('user-password')) showForm(passwords, row, labels.password);
        if (this.classList.contains('user-delete')) showForm(deletion, row, labels.remove, delete_word);
        if (this.classList.contains('user-roles')) {
            if (groups.length) showGroups(row);
            else {
                $('#user-role').val(row.querySelector('.user-memberships').dataset.role).selectmenu('refresh');
                showForm(roles, row, labels.role);
            }
        }
        if (this.classList.contains('user-services')) {
            loadAccess(services, row, this.textContent.trim(), '/user/services/' + row.dataset.id, data => {
                if (typeof data !== 'string') return false;
                const content = $('#change-user-service-form').html($.parseHTML(data));
                content.find('.user-access-toggle').on('click', function () {
                    const [action, id] = this.closest('tr').id.split('-');
                    if (action === 'add_service') addServiceToUser(id);
                    else removeServiceFromUser(id);
                });
                return content.find('#checked_services, #all_services').length === 2;
            });
        }
    });
    search.addEventListener('input', filterUsers);
    filterUsers();
});

function userAccessButton(selected, name, onClick) {
    return elem('button', {
        type: 'button', class: 'rw-icon-button user-access-toggle',
        'aria-label': (selected ? delete_word : add_word) + ' ' + name, onclick: onClick
    }, [elem('span', {'aria-hidden': 'true'}, selected ? '−' : '+')]);
}

function moveUserService(id, selected) {
    const source = document.getElementById((selected ? 'add_service-' : 'remove_service-') + id);
    const name = source.dataset.service_name;
    const target = document.querySelector(selected ? '#checked_services tbody' : '#all_services tbody');
    const button = userAccessButton(selected, name, () => moveUserService(id, !selected));
    source.id = (selected ? 'remove_service-' : 'add_service-') + id;
    source.replaceChildren(elem('td', {}, name), elem('td', {}, [button]));
    target.appendChild(source);
    button.focus({preventScroll: true});
}

function addServiceToUser(id) {
    moveUserService(id, true);
}

function removeServiceFromUser(id) {
    moveUserService(id, false);
}

function addGroupToUser(groupId, roleId) {
    const row = document.getElementById('add_group-' + groupId);
    const name = row.dataset.group_name;
    const select = elem('select', {id: 'add_role-' + groupId, 'aria-label': name});
    for (const option of document.getElementById('new-role').options) {
        if (option.value) select.add(new Option(option.text, option.value));
    }
    // A newly assigned group starts at the least privileged role.
    select.value = String(roleId || 4);
    row.id = 'remove_group-' + groupId;
    row.replaceChildren(
        elem('td', {}, name),
        elem('td', {}, [elem('div', {class: 'admin-fields'}, [select])]),
        elem('td', {}, [userAccessButton(true, name, () => {
            removeGroupFromUser(groupId);
            row.querySelector('button').focus({preventScroll: true});
        })])
    );
    document.querySelector('#checked_groups tbody').appendChild(row);
    if (row.closest('#user-groups-form')) initAdminEditorSelects($('#user-groups-form'));
}

function removeGroupFromUser(groupId, name) {
    const row = document.getElementById('remove_group-' + groupId) ||
        elem('tr', {'data-id': groupId, 'data-group_name': name});
    const groupName = row.dataset.group_name;
    $(row).empty();
    row.id = 'add_group-' + groupId;
    row.replaceChildren(
        elem('td', {}, groupName),
        elem('td', {}, [userAccessButton(false, groupName, () => {
            addGroupToUser(groupId);
            row.querySelector('button').focus({preventScroll: true});
        })])
    );
    document.querySelector('#all_groups tbody').appendChild(row);
}
