let serverLabels;
let editorRequest;
const pendingServerChecks = new WeakMap();

$(function () {
    if (!document.getElementById('ajax-servers')) return;
    serverLabels = JSON.parse(document.getElementById('admin-server-strings').textContent);
    const editor = $('#server-add-table').dialog({
        autoOpen: false, modal: true, resizable: false, width: 610,
        classes: {'ui-dialog': 'rw-dialog-responsive admin-editor-dialog admin-server-dialog'},
        beforeClose() { return !$(this).data('sshRequestPending'); },
        close() {
            this.reset();
            $(this).removeData('serverId');
            $('#server-editor-error').empty();
        }
    });
    editor.on('submit', function (event) {
        event.preventDefault();
        addServer(this);
    });
    initAdminEditorSelects(editor);
    $('#new-server-group-add').on('selectmenuchange change', refreshServerCredentials);
    $('#add-server-button').on('click', () => openServerEditor());
    $('#server-filter').on('input', filterAdminServers);
    $('#ajax-servers').on('click', '.server-edit, [data-clone], [data-firewall], [data-check-ssh], [data-server-info]', function () {
        const row = this.closest('tr');
        const id = row.dataset.id;
        const ip = row.querySelector('.server-host span').textContent;
        if (this.hasAttribute('data-firewall')) viewFirewallRules(ip);
        else if (this.hasAttribute('data-check-ssh')) checkSshConnect(ip, id);
        else if (this.hasAttribute('data-server-info')) showServerInfo(id, ip);
        else openServerEditor(row, this.hasAttribute('data-clone'));
    });
    $('#ajax-servers tbody tr').each(function () {
        const name = this.querySelector('.server-hostname');
        name.textContent = serverFieldValue(name.textContent);
        showServerGroup(this, this.dataset.group);
    });
    filterAdminServers();

    // Refresh only visible admin tabs. A slow probe must not start another request for the same row.
    function refreshStatuses() {
        if (document.hidden || !$('#servers').is(':visible')) return;
        $('#ajax-servers tbody tr').each(function () { serverIsUp(this.dataset.id); });
    }
    $('#tabs').on('tabsactivate', function () {
        if (editorRequest) editorRequest.abort();
        refreshStatuses();
    });
    document.addEventListener('visibilitychange', refreshStatuses);
    setInterval(refreshStatuses, 18000);
    if (location.hash === '#servers') refreshStatuses();
});

// ServerRequest quotes free-text values for storage. Restore one layer before editing.
function serverFieldValue(value) {
    if (!value) return '';
    return value.startsWith("'") && value.endsWith("'") && value.length > 1
        ? value.slice(1, -1).replaceAll("'\"'\"'", "'") : value;
}

function showServerGroup(row, id) {
    row.dataset.group = id;
    const cell = row.querySelector('.server-group');
    if (!cell) return;
    const group = document.querySelector('#new-server-group-add option[value="' + Number(id) + '"]');
    cell.textContent = group ? group.textContent : '#' + id;
}

function filterAdminServers() {
    const query = $('#server-filter').val().trim().toLowerCase();
    const rows = document.querySelectorAll('#ajax-servers tbody tr');
    let count = 0;
    for (const row of rows) {
        row.hidden = query !== '' && !Array.from(row.querySelectorAll('.server-hostname, .server-host, .server-group'))
            .some(field => field.textContent.toLowerCase().includes(query));
        if (!row.hidden) count++;
    }
    $('#server-list-empty').prop('hidden', count > 0).text(rows.length ? serverLabels.no_results : serverLabels.empty);
}

function focusAdminServer() {
    if (window.location.hash !== '#servers') return;
    const serverId = new URLSearchParams(window.location.search).get('server_id');
    document.querySelectorAll('#ajax-servers .admin-server-target').forEach(row => row.classList.remove('admin-server-target'));
    if (!serverId || !/^\d+$/.test(serverId)) return;
    const row = document.getElementById('server-' + serverId);
    const hostname = document.getElementById('hostname-' + serverId);
    if (!row || !hostname) return;
    if (row.hidden) $('#server-filter').val('').trigger('input');
    row.classList.add('admin-server-target');
    hostname.focus({preventScroll: true});
    row.scrollIntoView({block: 'center', inline: 'nearest'});
}

function selectedServerGroup() {
    const groups = $('#new-server-group-add');
    return groups.length ? groups.val() : $('#new-sshgroup').val();
}

function refreshServerCredentials() {
    const group = selectedServerGroup();
    const credentials = document.getElementById('credentials');
    for (const option of credentials.options) {
        if (!option.value || !option.dataset.group) continue;
        option.disabled = option.dataset.shared !== '1' && option.dataset.group !== group;
    }
    if (credentials.selectedOptions[0]?.disabled || credentials.selectedIndex < 0) credentials.value = '';
    $(credentials).selectmenu('refresh');
}

function openServerEditor(row, copy = false) {
    if (editorRequest) editorRequest.abort();
    if (!row) {
        populateServerEditor();
        return;
    }
    // Read the current record on demand, independent of the reachability probe.
    const request = $.ajax({
        url: '/server/' + row.dataset.id, data: {group_id: row.dataset.group}, dataType: 'json', cache: false,
        suppressGlobalError: true
    });
    editorRequest = request;
    request.done(server => {
        if (!row.isConnected || String(server?.server_id) !== row.dataset.id) {
            toastr.error(serverLabels.load_error);
            return;
        }
        populateServerEditor(server, copy);
    }).fail((xhr, status) => {
        if (status !== 'abort') toastr.error(serverLabels.load_error);
    }).always(() => { editorRequest = null; });
}

function populateServerEditor(server = {}, copy = false) {
    const editor = $('#server-add-table');
    const id = copy ? null : server.server_id;
    editor[0].reset();
    if (id) editor.data('serverId', id);
    $('#new-server-add').val(serverFieldValue(server.hostname));
    $('#new-ip').val(copy ? '' : server.ip || '').prop('readOnly', Boolean(id));
    $('#new-port').val(server.port ?? 22);
    $('#desc').val(serverFieldValue(server.description));
    $('#enable').prop('checked', Boolean(server.enabled ?? true));
    $('#type_ip').prop('checked', Boolean(server.type_ip));
    $('#firewall').prop('checked', Boolean(server.firewall_enable));
    $('#server-protection').prop('hidden', !id);
    $('#protected').prop('checked', Boolean(id && server.protected));
    if (server.group_id) $('#new-server-group-add').val(server.group_id);
    $('#credentials').val(server.cred_id || '');
    refreshServerCredentials();

    const primary = document.getElementById('slavefor');
    primary.replaceChildren(new Option(serverLabels.standalone, '0'));
    for (const row of document.querySelectorAll('#ajax-servers tbody tr')) {
        if (row.dataset.id !== String(id)) {
            primary.add(new Option(row.querySelector('.server-hostname').textContent, row.dataset.id));
        }
    }
    const master = copy && primary.disabled ? 0 : server.master || 0;
    primary.value = String(master);
    if (primary.selectedIndex < 0) primary.add(new Option('#' + master, master, false, true));
    editor.find('input:checkbox').checkboxradio('refresh');
    editor.find('select').selectmenu('refresh');
    editor.dialog('option', {
        title: id ? serverLabels.edit : serverLabels.add,
        buttons: [
            {text: id ? save_word : add_word, click() { this.requestSubmit(); }},
            {text: cancel_word, click() { editor.dialog('close'); }}
        ]
    }).dialog('open');
    editor.scrollTop(0);
    $(copy ? '#new-ip' : '#new-server-add').trigger('focus');
}

function addServer(dialog) {
    const editor = $(dialog);
    const id = editor.data('serverId');
    const group = selectedServerGroup();
    const credential = $('#credentials').val();
    $('#server-editor-error').text('');
    if (!group || !credential) {
        $('#server-editor-error').text(group ? serverLabels.select_credentials : serverLabels.select_group);
        $(group ? '#credentials-button' : '#new-server-group-add-button').trigger('focus');
        return;
    }
    const values = {
        hostname: $('#new-server-add').val().trim(),
        ip: $('#new-ip').val(),
        port: $('#new-port').val(),
        group_id: group,
        cred_id: credential,
        description: $('#desc').val(),
        master: $('#slavefor').val() || 0,
        enabled: $('#enable').is(':checked'),
        type_ip: $('#type_ip').is(':checked'),
        firewall_enable: $('#firewall').is(':checked'),
        protected: $('#protected').is(':checked')
    };
    requestWithSshConfirmation({
        url: id ? '/server/' + id : '/server',
        type: id ? 'PUT' : 'POST',
        data: JSON.stringify(values),
        contentType: 'application/json; charset=utf-8',
        success(data) {
            if (data.status === 'failed') {
                $('#server-editor-error').text(data.error);
                return;
            }
            if (id) {
                editor.dialog('close');
                const row = document.getElementById('server-' + id);
                if (row) {
                    pendingServerChecks.delete(row);
                    updateServerRow(row, values);
                    filterAdminServers();
                    serverIsUp(id);
                }
                toastr.success(serverLabels.saved);
                return;
            }
            common_ajax_action_after_success(dialog, 'newserver', 'ajax-servers tbody', data.data);
            for (const target of ['haproxy_exp_addserv', 'nginx_exp_addserv', 'apache_exp_addserv',
                'node_exp_addserv', 'geoipserv', 'haproxyaddserv', 'nginxaddserv', 'apacheaddserv']) {
                $('select:regex(id, ' + target + ')').append($('<option>').val(values.ip).text(values.hostname)).selectmenu('refresh');
            }
            if (data.data) {
                const row = document.getElementById('server-' + data.id);
                $(row).find('button').button();
                updateServerRow(row, values);
                $('#server-filter').val('').trigger('input');
                serverIsUp(data.id);
            }
        }
    }, dialog);
}

function updateServerRow(row, server) {
    row.querySelector('.server-hostname').textContent = server.hostname;
    row.querySelector('.server-port').textContent = server.port;
    row.querySelector('.server-disabled').hidden = Boolean(server.enabled);
    row.querySelector('.server-protected').hidden = !server.protected;
    row.querySelector('.server-vip').hidden = !server.type_ip;
    showServerGroup(row, server.group_id);
}

function confirmDeleteServer(id) {
	$( "#dialog-confirm" ).dialog({
		resizable: false,
		height: "auto",
		width: Math.min(400, window.innerWidth - 24),
		modal: true,
		title: delete_word + " " + $('#hostname-' + id).text() + "?",
		buttons: [{
			text: delete_word,
			click: function () {
				$(this).dialog("close");
				removeServer(id);
			}
		},{
			text: cancel_word,
			click: function () {
				$(this).dialog("close");
			}
		}]
	});
}
function removeServer(id) {
    $.ajax({
        url: '/server/' + id, type: 'DELETE', contentType: 'application/json',
        statusCode: {204: removed, 404: removed},
        success(data) {
            if (data?.status === 'failed') toastr.error(escapeHtml(data.error));
        }
    });
    function removed() {
        $('#server-' + id).remove();
        filterAdminServers();
    }
}

function viewFirewallRules(ip) {
	$.ajax({
		url: "/server/firewall/" + ip,
		success: function (data) {
			data = data.replace(/\s+/g, ' ');
			if (data.indexOf('danger') != '-1' || data.indexOf('unique') != '-1' || data.indexOf('error: ') != '-1') {
				toastr.error(data);
			} else {
				toastr.clear();
				$("#firewall_rules_body").html(data);
				$("#firewall_rules" ).dialog({
					resizable: false,
					height: "auto",
					width: Math.min(860, window.innerWidth - 24),
					modal: true,
					title: "Firewall rules",
					buttons: {
						Close: function() {
							$( this ).dialog( "close" );
							$("#firewall_rules_body").html('');
						}
					}
				});
			}
		}
	} );
}
function updateServerInfo(ip, id) {
	$.ajax({
		url: "/server/system_info/update/" + ip + "/" + id,
		type: "POST",
		success: function (data) {
			data = data.replace(/\s+/g, ' ');
			if (data.indexOf('error:') != '-1' || data.indexOf('error_code') != '-1') {
				toastr.error(data);
			} else {
				$("#server-info").html(data);
				$('#server-info').show();
				renderIcons(document.getElementById('server-info'));
			}
		}
	});
}
function showServerInfo(id, ip) {
	let server_info = translate_div.attr('data-server_info');
	$.ajax({
		url: "/server/system_info/get/" + ip + "/" +id,
		success: function (data) {
			data = data.replace(/\s+/g, ' ');
			if (data.indexOf('error:') != '-1' || data.indexOf('error_code') != '-1') {
				toastr.error(data);
			} else {
				$("#server-info").html(data);
				$("#dialog-server-info").dialog({
					resizable: false,
					height: "auto",
					width: Math.min(1000, window.innerWidth - 24),
					modal: true,
					title: server_info + " (" + ip + ")",
					buttons: [{
						text: close_word,
						click: function () {
							$(this).dialog("close");
						}
					}]
				});
				renderIcons(document.getElementById('server-info'));
			}
		}
	});
}
function serverIsUp(id) {
    const row = document.getElementById('server-' + id);
    if (!row || pendingServerChecks.has(row)) return;
    const badge = row.querySelector('.rw-status-badge');
    function showStatus(state) {
        const color = state === 'up' ? 'running' : state === 'down' ? 'stopped' : 'stale';
        badge.className = 'rw-status-badge rw-status-' + color;
        badge.textContent = serverLabels[state];
    }
    const check = $.ajax({url: '/server/check/server/' + id, suppressGlobalError: true, timeout: 18000});
    pendingServerChecks.set(row, check);
    check.always(function () {
        if (pendingServerChecks.get(row) !== check || !row.isConnected) return;
        pendingServerChecks.delete(row);
        if (check.status === 404 || check.status === 204) {
            row.remove();
            filterAdminServers();
            return;
        }
        const data = check.responseJSON;
        if (!data || !data.name) {
            showStatus('unknown');
            return;
        }
        showStatus(['up', 'down'].includes(data.status) ? data.status : 'unknown');
        const host = row.querySelector('.server-host span');
        const hostname = serverFieldValue(data.name);
        const changed = host.textContent !== data.ip || row.dataset.group !== String(data.group_id)
            || row.querySelector('.server-hostname').textContent !== hostname;
        if (host.textContent !== data.ip) {
            host.textContent = data.ip;
            host.dataset.copy = data.ip;
            row.querySelector('a.admin-action-item').href = '/history/server/' + encodeURIComponent(data.ip);
        }
        updateServerRow(row, {...data, hostname});
        if (changed) filterAdminServers();
    });
}

function openChangeServerServiceDialog(server_id) {
	let services_word = translate_div.attr('data-services3');
	let hostname = $('#hostname-' + server_id).text();
	$.ajax({
		url: "/server/services/" + server_id,
		success: function (data) {
			$("#server-services-dialog").html(data).dialog({
				close() { $(this).empty(); },
				resizable: false,
				height: "auto",
				width: Math.min(700, window.innerWidth - 24),
				modal: true,
				title: services_word + ' ' + hostname,
				buttons: [{
					text: save_word,
					click: function () {
						changeServerServices(server_id);
						$(this).dialog("close");
					}
				}, {
					text: cancel_word,
					click: function () {
						$(this).dialog("close");
					}
				}]
			});
		}
	});
}
function addServiceToServer(service_id) {
	let service_name = $('#add_service-'+service_id).attr('data-service_name');
	let length_tr = $('#checked_services tbody tr').length;
	let tr_class = 'odd';
	if (length_tr % 2 != 0) {
		tr_class = 'even';
	}
	const row = elem('tr', {class: tr_class, id: 'remove_service-' + service_id, 'data-service_name': service_name}, [
		elem('td', {class: 'padding20', style: 'width: 100%;'}, service_name),
		elem('td', {}, [elem('span', {class: 'add_user_group', title: delete_word + ' ' + service_word,
			onclick: () => removeServiceFromServer(service_id)}, '-')])
	]);
	$('#add_service-'+service_id).remove();
	$("#checked_services tbody").append(row);
}
function removeServiceFromServer(service_id) {
	let service_name = $('#remove_service-'+service_id).attr('data-service_name');
	let length_tr = $('#all_services tbody tr').length;
	let tr_class = 'odd';
	if (length_tr % 2 != 0) {
		tr_class = 'even';
	}
	const row = elem('tr', {class: tr_class, id: 'add_service-' + service_id, 'data-service_name': service_name}, [
		elem('td', {class: 'padding20', style: 'width: 100%;'}, service_name),
		elem('td', {}, [elem('span', {class: 'add_user_group', title: add_word + ' ' + service_word,
			onclick: () => addServiceToServer(service_id)}, '+')])
	]);
	$('#remove_service-'+service_id).remove();
	$("#all_services tbody").append(row);
}
function changeServerServices(server_id) {
	let jsonData = {};
	$('#checked_services tbody tr').each(function () {
		let this_id = $(this).attr('id').split('-')[1];
		jsonData[this_id] = 1
	});
	$('#all_services tbody tr').each(function () {
		let this_id = $(this).attr('id').split('-')[1];
		jsonData[this_id] = 0
	});
	$.ajax({
		url: "/server/services/" + server_id,
		data: {
			jsonDatas: JSON.stringify(jsonData),
			changeServerServicesServer: $('#hostname-' + server_id).text(),
		},
		type: "POST",
		success: function (data) {
			if (data.indexOf('error:') != '-1' || data.indexOf('Failed') != '-1') {
				toastr.error(data);
			} else {
				$("#server-" + server_id).addClass("update", 1000);
				setTimeout(function () {
					$("#server-" + server_id).removeClass("update");
				}, 2500);
			}
		}
	});
}
