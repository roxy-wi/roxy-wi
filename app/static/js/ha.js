$(function () {
    const wizard = $('.ha-wizard');
    wizard.on('change', '.ha-service input[type=checkbox]', function () {
        $(this).closest('.ha-service').find('.admin-field').prop('hidden', !this.checked);
    });
    $('#ha-cluster-master').on('change selectmenuchange', function () {
        updateHaMembers();
        get_keepalived_ver($('#cur_master_ver'), this.value);
    });
    // Both the wizard and the VIP editor load their member fields on demand.
    $('#create-ha-cluster-step-1, #add-vip').on('focusin', '#ha-cluster-master-interface, .slave_int input, .master_int input', function () {
        const input = $(this);
        if (!input.autocomplete('instance')) get_interface(input);
    });
});

function updateHaMembers() {
    const master = $('#ha-cluster-master');
    const masterId = master.find('option:selected').attr('data-id');
    $('#all-checks .ha-member').each(function () {
        this.hidden = this.id === 'add_check-' + masterId;
    });
    if (master.length && !master.prop('disabled')) {
        master.find('option[data-id]').each(function () {
            this.disabled = !!document.getElementById('remove_check-' + this.dataset.id);
        });
        master.selectmenu('refresh');
    }
}

function openHaWizard() {
    $('.ui-widget-overlay').last().addClass('ha-cluster-overlay');
    const content = $(this);
    initAdminEditorSelects(content, content.dialog('widget'));
    content.scrollTop(0);
}

function haDialogTitle(edited) {
    return $('#create-ha-cluster-step-1').attr(edited ? 'data-edit' : 'data-create');
}

async function confirmDeleteCluster(clusterId) {
    const name = $('#cluster-' + clusterId).attr('data-ha-name');
    if (!await RoxywiUI.confirm({title: delete_word + ' ' + name + '?', confirmText: delete_word})) return;
    $.ajax({
        url: api_prefix + '/ha/cluster/' + clusterId,
        type: 'DELETE',
        success(data) {
            if (data?.status === 'failed') RoxywiUI.toastError(data.error);
            else RoxywiHAClusters.refresh();
        },
        statusCode: {404: () => RoxywiHAClusters.refresh()}
    });
}

function createHaClusterStep1(edited=false, cluster_id=0, clean=true) {
    const dialog = $('#create-ha-cluster-step-1');
    const master = $('#ha-cluster-master');
    if (clean) {
        clearClusterDialog();
        $.ajax({
            url: '/ha/cluster/masters',
            async: false,
            success(data) {
                if (data.status === 'failed') {
                    toastr.error(data.error);
                    return;
                }
                for (const server of data) {
                    master.append($('<option>').val(server.ip).attr('data-id', server.server_id).text(server.hostname));
                }
                master.selectmenu('refresh');
            }
        });
        if (edited) {
            const masterIp = $('#master-ip-' + cluster_id).text();
            $('#ha-cluster-master option').prop('disabled', true);
            master.append($('<option>').val(masterIp).prop('selected', true)
                .attr('data-id', $('#master-id-' + cluster_id).text())
                .text($('#master-server-' + cluster_id).text())).selectmenu('refresh');
            master.selectmenu('disable');
            get_keepalived_ver($('#cur_master_ver'), masterIp);
            $.ajax({
                url: api_prefix + '/ha/cluster/' + cluster_id,
                async: false,
                success(cluster) {
                    $('#ha-cluster-name').val(cluster.name);
                    $('#ha-cluster-desc').val(cluster.description);
                    $('#ha-cluster-master-interface').val(cluster.eth);
                    $('#vrrp-ip').val(cluster.vip);
                    $('#ha-cluster-vrid').val(cluster.vrid ?? '');
                    for (const service of ['haproxy', 'nginx', 'apache']) {
                        const settings = cluster.services[service];
                        const engine = settings.container_engine || (settings.docker ? 'docker' : 'native');
                        $('#' + service + '_cluster_engine').val(engine).selectmenu('refresh');
                        $(service === 'haproxy' ? '#hap' : '#' + service).prop('checked', !!settings.enabled).trigger('change');
                    }
                    for (const flag of ['return_master', 'syn_flood', 'virt_server', 'use_src']) {
                        $('#' + flag).prop('checked', !!cluster[flag]);
                    }
                }
            });
        }
        $.ajax({
            url: '/ha/cluster/slaves/servers/' + cluster_id,
            async: false,
            success(data) {
                if (data.includes('error:')) {
                    toastr.error(data);
                    return;
                }
                $('#ha-members').html(data);
                updateHaMembers();
            }
        });
    }

    function next() {
        const name = $('#ha-cluster-name')[0];
        if (!name.reportValidity()) return;
        if (!master.val()) {
            toastr.error(master.find('option:first').text());
            master.selectmenu('widget').trigger('focus');
            return;
        }
        const network = $('#ha-cluster-master-interface');
        if (!/^[a-zA-Z0-9_-]+$/.test(network.val())) {
            toastr.error(dialog.attr('data-interface-error'));
            network.trigger('focus');
            return;
        }
        if (!ValidateIPaddress($('#vrrp-ip').val())) {
            toastr.error(dialog.attr('data-vip-error'));
            $('#vrrp-ip').trigger('focus');
            return;
        }
        if (readHaVrid('#ha-cluster-vrid') === undefined) return;
        const cluster = createJsonCluster();
        if (!validateSlaves(cluster)) return;
        dialog.dialog('close');
        createHaClusterStep2(edited, cluster_id, cluster);
        toastr.clear();
    }

    dialog.dialog({
        classes: {'ui-dialog': 'admin-editor-dialog ha-cluster-dialog ha-setup-dialog'},
        open: openHaWizard,
        resizable: false,
        draggable: false,
        width: 760,
        modal: true,
        title: haDialogTitle(edited),
        buttons: [
            {text: translate_div.attr('data-next'), class: 'rw-button rw-button-primary', click: next},
            {text: cancel_word, class: 'rw-button rw-button-secondary', click() { dialog.dialog('close'); }}
        ]
    }).dialog('open');
}
function createHaClusterStep2(edited=false, cluster_id=0, jsonData='') {
	let apply_word = translate_div.attr('data-apply');
	let pending = false;
	function submit(reconfigure) {
		if (pending) return;
		const dialog = $('#create-ha-cluster-step-2');
		const widget = dialog.dialog('widget');
		pending = true;
		widget.find('.ui-dialog-buttonpane button, .ui-dialog-titlebar-close').button('disable');
		dialog.attr('aria-busy', 'true');
		dialog.find('#ha-cluster-options').prop('inert', true);
		dialog.find('#ha-cluster-save-progress').text(wait_mess_word).prop('hidden', false);
		function finish(success) {
			pending = false;
			dialog.attr('aria-busy', 'false');
			dialog.find('#ha-cluster-options').prop('inert', false);
			dialog.find('#ha-cluster-save-progress').prop('hidden', true);
			widget.find('.ui-dialog-buttonpane button, .ui-dialog-titlebar-close').button('enable');
			if (success) dialog.dialog('close');
		}
		if (!saveCluster(jsonData, cluster_id, edited, reconfigure, finish)) finish(false);
	}
	let dialog_div = $("#create-ha-cluster-step-2").dialog({
		autoOpen: false,
		beforeClose: function () { return !pending; },
		classes: {'ui-dialog': 'admin-editor-dialog ha-cluster-dialog ha-setup-dialog'},
		open: openHaWizard,
		resizable: false,
		draggable: false,
		width: 760,
		modal: true,
		title: haDialogTitle(edited),
		buttons: [{
			text: save_word, class: 'rw-button rw-button-primary',
			click: function () {
				submit(0);
			}
		}, {
			text: apply_word, class: 'rw-button rw-button-secondary',
			click: function () {
				submit(1);
			}
		}, {
			text: back_word, class: 'rw-button rw-button-secondary',
			click: function () {
				$(this).dialog("close");
				createHaClusterStep1(edited, cluster_id, false);
			}
		}, {
			text: cancel_word, class: 'rw-button rw-button-secondary',
			click: function () {
				$(this).dialog("close");
				clearClusterDialog();
			}
		}]
	});
	dialog_div.dialog('open');
}
function readHaVrid(selector) {
	const input = document.querySelector(selector);
	const raw = input.value.trim();
	const value = raw === '' ? null : Number(raw);
	if (!input.checkValidity() || (value !== null && (!Number.isInteger(value) || value < 1 || value > 255))) {
		toastr.error(input.dataset.vridError);
		input.focus();
		return undefined;
	}
	return value;
}
function saveCluster(jsonData, cluster_id=0, edited=0, reconfigure=0, finish) {
	const vrid = readHaVrid('#ha-cluster-vrid');
	if (vrid === undefined) return false;
	jsonData.vrid = vrid;
	let saved = false;
	let virt_server = 0;
	let return_master = 0;
	let syn_flood = 0;
	let use_src = 0;
	let hap = 0;
	let hap_docker = 0;
	let nginx = 0;
	let nginx_docker = 0;
	let apache = 0;
	let req_method = 'POST';
	let url = api_prefix + '/ha/cluster';
	if ($('#virt_server').is(':checked')) {
		virt_server = 1;
	}
	if ($('#return_master').is(':checked')) {
		return_master = '1';
	}
	if ($('#syn_flood').is(':checked')) {
		syn_flood = '1';
	}
	if ($('#use_src').is(':checked')) {
		use_src = '1';
	}
	if ($('#hap').is(':checked')) {
		hap = '1';
	}
	hap_docker = $('#haproxy_cluster_engine').val() === 'native' ? 0 : 1;
	if ($('#nginx').is(':checked')) {
		nginx = '1';
	}
	nginx_docker = $('#nginx_cluster_engine').val() === 'native' ? 0 : 1;
	if ($('#apache').is(':checked')) {
		apache = '1';
	}
	if (edited) {
		req_method = 'PUT';
		url = api_prefix + '/ha/cluster/' + cluster_id;
	}
	jsonData['name'] = $('#ha-cluster-name').val();
	jsonData['description'] = $('#ha-cluster-desc').val();
	jsonData['vip'] = $('#vrrp-ip').val();
	jsonData['virt_server'] = virt_server;
	jsonData['return_master'] = return_master;
	jsonData['syn_flood'] = syn_flood;
	jsonData['use_src'] = use_src;
	jsonData['services'] = {'haproxy': {'enabled': hap, 'docker': hap_docker, 'container_engine': $('#haproxy_cluster_engine').val()}};
	jsonData['services']['nginx'] = {'enabled': nginx, 'docker': nginx_docker, 'container_engine': $('#nginx_cluster_engine').val()};
	jsonData['services']['apache'] = {'enabled': apache, 'docker': $('#apache_cluster_engine').val() === 'native' ? 0 : 1, 'container_engine': $('#apache_cluster_engine').val()};
	jsonData['router_id'] = $('#router_id-' + cluster_id).val();
	jsonData.reconfigure = Boolean(reconfigure);
	$.ajax({
		url: url,
		type: req_method,
		complete: function () { finish(saved); },
		data: JSON.stringify(jsonData),
		contentType: "application/json; charset=utf-8",
		success: function (data) {
			if (data.status === 'failed') {
				toastr.error(data.error);
			} else {
				if (reconfigure && data.tasks_ids?.length) runInstallationTaskCheck(data.tasks_ids);
				saved = true;
				RoxywiHAClusters.refresh(edited ? 'cluster-' + cluster_id : null);
			}
		}
	});
	return true;
}
async function openVipEditor(clusterId, clusterName, vipId, address) {
    const dialog = $('#add-vip');
    const suffix = vipId ? '/' + vipId : '';
    const url = api_prefix + '/ha/cluster/' + clusterId + '/vip' + suffix;
    const servers = $('#vip_servers').empty();
    const error = $('#vip-error').text('');
    const ip = $('#vrrp-ip-add').val(address || '');
    const vrid = $('#vrrp-ip-add-vrid').val('');
    const settings = {return_master: false, virt_server: true, use_src: true};
    let closed = false, pending = false, ready = false;
    function setOptions(values) {
        for (const key of Object.keys(settings)) {
            $('#vrrp-ip-add-' + key).prop('checked', Boolean(values[key]));
        }
    }
    function updateControls() {
        dialog.attr('aria-busy', pending || (!ready && !error.text()));
        dialog.find('input').prop('disabled', pending || !ready);
        dialog.dialog('widget').find('.ui-dialog-buttonpane .rw-button-primary, .ui-dialog-buttonpane .rw-button-danger')
            .button('option', 'disabled', pending || !ready);
    }
    function submit(method, payload) {
        if (!ready || pending || closed) return;
        pending = true;
        updateControls();
        $.ajax({
            url, method, contentType: 'application/json',
            data: payload && JSON.stringify(payload),
            complete() {
                pending = false;
                updateControls();
            },
            success(data) {
                if (data?.status === 'failed') {
                    RoxywiUI.toastError(data.error);
                    return;
                }
                pending = false;
                dialog.dialog('close');
                RoxywiHAClusters.refresh('cluster-' + clusterId);
            },
            statusCode: {404() {
                error.text(dialog.attr('data-error'));
                ready = false;
                RoxywiHAClusters.refresh();
            }}
        });
    }
    function save() {
        if (!ValidateIPaddress(ip.val())) {
            toastr.error($('#create-ha-cluster-step-1').attr('data-vip-error'));
            ip.trigger('focus');
            return;
        }
        const value = readHaVrid('#vrrp-ip-add-vrid');
        if (value === undefined) return;
        const payload = {vip: ip.val(), vrid: value, servers: []};
        servers.find('[data-server]').each(function () {
            payload.servers.push({id: this.dataset.server, eth: this.querySelector('input').value,
                master: this.classList.contains('master_int') ? 1 : 0});
        });
        if (!validateSlaves(payload)) return;
        for (const key of Object.keys(settings)) {
            payload[key] = $('#vrrp-ip-add-' + key).prop('checked');
        }
        submit(vipId ? 'PUT' : 'POST', payload);
    }
    const buttons = [{text: translate_div.attr('data-save'), class: 'rw-button rw-button-primary', click: save}];
    if (vipId && address.split('/')[0] !== $('#cluster-' + clusterId).attr('data-ha-vip')) {
        buttons.push({text: delete_word, class: 'rw-button rw-button-danger', async click() {
            if (await RoxywiUI.confirm({title: delete_word + ' VIP ' + address + '?', confirmText: delete_word})) {
                submit('DELETE');
            }
        }});
    }
    buttons.push({text: cancel_word, class: 'rw-button rw-button-secondary', click() { dialog.dialog('close'); }});
    setOptions(settings);
    dialog.dialog({
        classes: {'ui-dialog': 'admin-editor-dialog ha-cluster-dialog ha-setup-dialog'},
        open: openHaWizard, modal: true, resizable: false, draggable: false, width: 680,
        title: dialog.attr(vipId ? 'data-edit' : 'data-create') + ' · ' + clusterName,
        beforeClose() { return !pending; },
        close() { closed = true; servers.empty(); },
        buttons
    }).dialog('open');
    updateControls();

    // Closing a slow editor must not overwrite the next VIP's settings.
    try {
        const [html, vip] = await Promise.all([
            $.get('/ha/cluster/slaves/' + clusterId + suffix),
            vipId ? $.getJSON(url) : null
        ]);
        if (closed) return;
        servers.html(html);
        if (!servers.find('[data-server]').length) {
            error.text(dialog.attr('data-error'));
            updateControls();
            return;
        }
        if (vip) {
            ip.val(vip.vip);
            vrid.val(vip.vrid ?? '');
            setOptions(vip);
        }
        ready = true;
        updateControls();
    } catch (request) {
        if (!closed) {
            error.text(request.responseJSON?.error || dialog.attr('data-error'));
            updateControls();
        }
    }
}

function get_interface(input) {
    input.autocomplete({
        appendTo: input.closest('.ui-dialog'),
        source(request, response) {
            const server = input.is('#ha-cluster-master-interface')
                ? $('#ha-cluster-master').val() : input.parent().attr('data-ip');
            if (!server) return response([]);
            $.get('/server/show/if/' + encodeURIComponent(server)).done(function (data) {
                if (data.includes('error:') || data.includes('Failed')) {
                    toastr.error(data);
                    response([]);
                } else {
                    response($.ui.autocomplete.filter(data.trim().split(/\s+/), request.term));
                }
            }).fail(() => response([]));
        },
        minLength: 1
    });
}

function get_keepalived_ver(status, server) {
    const dialog = $('#create-ha-cluster-step-1');
    const missing = dialog.attr('data-missing');
    status.text('');
    if (!server) return;
    $.ajax({
        url: api_prefix + '/service/keepalived/' + encodeURIComponent(server) + '/status',
        success(data) {
            if ($('#ha-cluster-master').val() === server) {
                status.text(data.Version ? 'Keepalived ' + data.Version : missing);
            }
        },
        error(response) {
            if ($('#ha-cluster-master').val() === server) {
                status.text(response.status === 404 ? missing : dialog.attr('data-error'));
            }
        }
    });
}

function addCheckToStatus(server_id, server_ip) {
    const available = $('#add_check-' + server_id);
    const hostname = available.attr('data-name');
    const label = $('#create-ha-cluster-step-1').attr('data-interface');
    const row = elem('div', {class: 'ha-member', id: 'remove_check-' + server_id, 'data-name': hostname}, [
        elem('div', {class: 'check-name'}, [
            elem('div', null, hostname),
            elem('span', {class: 'slave_int', id: 'slave_int_div-' + server_id, 'data-ip': server_ip}, [
                elem('input', {id: 'slave_int-' + server_id, placeholder: 'eth0', autocomplete: 'off',
                    required: 'required', 'aria-label': label + ' ' + hostname})
            ])
        ]),
        elem('button', {type: 'button', class: 'rw-icon-button check-button', 'aria-label': delete_word + ' ' + hostname,
            onclick: () => removeCheckFromStatus(server_id, server_ip)}, '−')
    ]);
    available.remove();
    $('#enabled-check').append(row);
    updateHaMembers();
    $('#slave_int-' + server_id).trigger('focus');
}

function removeCheckFromStatus(server_id, server_ip) {
    const selected = $('#remove_check-' + server_id);
    const hostname = selected.attr('data-name');
    const row = elem('div', {class: 'ha-member', id: 'add_check-' + server_id, 'data-name': hostname}, [
        elem('div', {class: 'check-name'}, hostname),
        elem('button', {type: 'button', class: 'rw-icon-button check-button',
            'aria-label': translate_div.attr('data-add') + ' ' + hostname,
            onclick: () => addCheckToStatus(server_id, server_ip)}, '+')
    ]);
    selected.remove();
    $('#all-checks').append(row);
    updateHaMembers();
}

function createJsonCluster() {
    const servers = [{
        id: $('#ha-cluster-master option:selected').attr('data-id'),
        eth: $('#ha-cluster-master-interface').val(),
        master: 1
    }];
    $('#enabled-check .slave_int input').each(function () {
        servers.push({id: this.id.split('-')[1], eth: this.value, master: 0});
    });
    return {servers};
}
function validateSlaves(cluster) {
    const dialog = $('#create-ha-cluster-step-1');
    if (cluster.servers.length < 2) {
        toastr.error(dialog.attr('data-backup-error'));
        return false;
    }
    if (cluster.servers.some(server => !server.eth?.trim())) {
        toastr.error(dialog.attr('data-interface-error'));
        $('#enabled-check input:invalid, #vip_servers input:invalid').first().trigger('focus');
        return false;
    }
    return true;
}

function clearClusterDialog() {
    $('#ha-cluster-name, #ha-cluster-desc, #ha-cluster-master-interface, #vrrp-ip, #ha-cluster-vrid').val('');
    $('#cur_master_ver, #ha-members').empty();
    $('#virt_server, #return_master').prop('checked', true);
    $('#syn_flood, #use_src, #hap, #nginx, #apache').prop('checked', false).trigger('change');
    $('.ha-service select').val('native').selectmenu('refresh');
    $('#ha-cluster-master option[data-id]').remove();
    $('#ha-cluster-master').val('').selectmenu('enable').selectmenu('refresh');
}
