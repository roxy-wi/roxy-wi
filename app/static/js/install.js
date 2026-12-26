const nice_names = {
	'haproxy': 'HAProxy',
	'nginx': 'NGINX',
	'apache': 'Apache',
	'node': 'Node',
	'keepalived': 'Keepalived',
    'ha_cluster': 'Corosync / Pacemaker'
};
$(function () {
    const installer = $('.installer');
    if (!installer.length) return;

    initAdminEditorSelects(installer.find('.install-fields'));
    $('#geoip_select').select2({width: '100%', dropdownParent: $('#geolite2')});
    for (const service of ['haproxy', 'nginx', 'apache']) {
        const button = service === 'haproxy' ? $('#install') : $('#' + service + '_install');
        button.on('click', () => installService(service));
        $('#' + service + 'addserv').on('change selectmenuchange', function () {
            if (service === 'haproxy') loadHaproxyChoices();
            else button.prop('disabled', !this.value);
            showServiceVersion(service);
        });
        $('#' + service + '_container_engine').on('change selectmenuchange', function () {
            const engine = this.value;
            $(this).closest('.install-section').find('[data-engine]').each(function () {
                this.hidden = this.dataset.engine !== engine;
            });
            if (service === 'haproxy') loadHaproxyChoices();
        });
    }
    $('#hapver').on('change selectmenuchange', updateHaproxySource);
    $('#haproxy_apt_repository').on('change', updateHaproxyInstallButton);
    $('#haproxy_reload_choices').on('click', loadHaproxyChoices);
    loadHaproxyChoices();

    for (const exporter of Object.keys(nice_names)) {
        const button = $('#' + exporter + '_exp_install');
        button.on('click', () => installExporter(exporter));
        $('#' + exporter + '_exp_addserv').on('change selectmenuchange', function () {
            button.prop('disabled', !this.value);
            if (exporter === 'ha_cluster') {
                $('#ha_cluster_exp_listen').val(this.value);
                $('#ha_cluster_exp_check').prop('disabled', !this.value);
                $('#ha_cluster_exp_status').prop('hidden', true);
            }
            showExporterVersion(exporter);
        });
    }
    $('#ha_cluster_exp_check').on('click', checkClusterMetrics);
    $('#geoipserv, #geoip_service').on('change selectmenuchange', checkGeoipInstallation);
    $('#geoip_install').on('click', installGeoip);
});

function checkClusterMetrics() {
    const node = $('#ha_cluster_exp_addserv');
    const server = node.val();
    if (!server) return;
    const button = $('#ha_cluster_exp_check').prop('disabled', true);
    $.getJSON('/install/exporter/ha_cluster/status/' + encodeURIComponent(server)).done(function (result) {
        if (node.val() !== server) return;
        const data = result.data;
        let text = JSON.parse($('#exporter-check-messages').text()).not_installed;
        if (data.installed) {
            const target = ['0.0.0.0', '::'].includes(data.listen_address) ? server : data.listen_address;
            const host = target.includes(':') ? '[' + target + ']' : target;
            const labels = document.getElementById('ha_cluster_exp_status').dataset;
            const yesNo = value => value ? labels.yes : labels.no;
            text = [
                data.version,
                labels.active + ': ' + yesNo(data.active),
                labels.metrics + ': ' + yesNo(data.metrics_available) + ' · ' + labels.samples + ': ' + data.samples,
                'Pacemaker: ' + yesNo(data.pacemaker_available) + ' · Corosync: ' + yesNo(data.corosync_available),
                labels.endpoint + ': http://' + host + ':' + data.port + '/metrics',
                '',
                labels.config + ':',
                'scrape_configs:',
                '  - job_name: ha_cluster',
                '    static_configs:',
                "      - targets: ['" + host + ':' + data.port + "']",
                '',
                labels.families + ':',
                ...data.metrics
            ].join('\n');
            $('#ha_cluster_exp_listen').val(data.listen_address);
            $('#ha_cluster_exp_port').val(data.port);
        }
        $('#ha_cluster_exp_status').text(text).prop('hidden', false);
    }).fail(function (response) {
        if (node.val() === server) toastr.error(response.responseJSON?.error || $('.installer').data('failed'));
    }).always(function () {
        if (node.val() === server) button.prop('disabled', false);
    });
}

let geoipCheck = 0;
function checkGeoipInstallation() {
    const request = ++geoipCheck;
    const server = $('#geoipserv').val();
    const service = $('#geoip_service').val();
    const button = $('#geoip_install').prop('disabled', true);
    const status = $('#cur_geoip').text('');
    if (!server || !service) return;
    const messages = $('.installer').data();
    status.text(messages.checking);
    $.get('/install/geoip/' + service + '/' + encodeURIComponent(server)).done(function (data) {
        if (request !== geoipCheck) return;
        const missing = data.includes('No such file or directory') || data.includes('cannot access');
        status.text(missing ? 'GeoLite2 ' + messages.missing : messages.installed);
        button.prop('disabled', !missing);
    }).fail(function () {
        if (request === geoipCheck) status.text(messages.failed);
    });
}

function installGeoip() {
    const request = geoipCheck;
    const button = $('#geoip_install').prop('disabled', true);
    $.ajax({
        url: '/install/geoip',
        type: 'POST',
        contentType: 'application/json; charset=utf-8',
        data: JSON.stringify({
            server_ip: $('#geoipserv').val(),
            service: $('#geoip_service').val(),
            update: $('#updating_geoip').is(':checked') ? '1' : 0
        }),
        success(data) {
            if (data.status === 'failed') toastr.error(data.error);
            else runInstallationTaskCheck(data.tasks_ids);
        },
        complete() {
            if (request === geoipCheck) button.prop('disabled', false);
        }
    });
}

let haproxyChoiceRequest = 0;
const haproxySubmitting = new Set();
const haproxyActiveTasks = new Map();

function haproxyInstallPending(host) {
    return haproxySubmitting.has(host) || (haproxyActiveTasks.get(host)?.size || 0) > 0;
}

function trackHaproxyInstallation(host, taskIds) {
    const tasks = haproxyActiveTasks.get(host) || new Set();
    for (const id of taskIds || []) tasks.add(String(id));
    if (tasks.size) haproxyActiveTasks.set(host, tasks);
    updateHaproxyInstallButton();
}

document.addEventListener('roxywi:installation-finished', event => {
    const finished = String(event.detail?.task_id);
    for (const [host, tasks] of haproxyActiveTasks) {
        tasks.delete(finished);
        if (!tasks.size) haproxyActiveTasks.delete(host);
    }
    updateHaproxyInstallButton();
});
let haproxyChoices = [];
let haproxySelectionTarget = null;

function updateHaproxySource() {
	$('#haproxy_apt_repository').prop('checked', false);
	const choice = haproxyChoices.find(({version}) => version === $('#hapver').val());
	const allowed = choice?.availability === 'optional_source';
	$('#haproxy-source-help').prop('hidden', !allowed);
	$('#haproxy_source_description').text(allowed ? choice.source : '');
	updateHaproxyInstallButton();
}

function updateHaproxyInstallButton() {
	const choice = haproxyChoices.find(({version}) => version === $('#hapver').val());
	const disabled = haproxyInstallPending($('#haproxyaddserv option:selected').attr('data-id')) || !choice || choice.availability === 'unavailable'
		|| (choice.availability === 'optional_source' && (!choice.consent || !$('#haproxy_apt_repository').is(':checked')));
	$('#install').prop('disabled', disabled);
}

function loadHaproxyChoices() {
	if (!$('#hapver').length) return;
	const latest = ++haproxyChoiceRequest;
	const host = $('#haproxyaddserv option:selected').attr('data-id');
	const engine = $('#haproxy_container_engine').val() || 'native';
	const select = $('#hapver').prop('disabled', true);
	select.find('option:not(:first)').remove();
	select.val('');
	if (select.selectmenu('instance')) select.selectmenu('disable').selectmenu('refresh');
	haproxyChoices = [];
	haproxySelectionTarget = null;
	updateHaproxySource();
	const status = $('#haproxy_release_status');
	if (!host) {
		status.text('').attr('aria-busy', 'false');
		return;
	}
	status.text(status.attr('data-loading')).attr('aria-busy', 'true');
	$.getJSON('/install/haproxy/releases/' + encodeURIComponent(host), {engine}).done(function (result) {
		if (latest !== haproxyChoiceRequest) return;
		haproxyChoices = result.choices || [];
		haproxySelectionTarget = {host, engine};
        if (result.active_tasks?.length) {
            trackHaproxyInstallation(host, result.active_tasks);
            for (const id of result.active_tasks) {
                if (!getInstallationTasksFromSessionStorage().includes(id)) addItemToSessionStorageInstallTask(id);
            }
            clearInterval(checkInstallationTaskInterval);
            checkInstallationTaskInterval = setInterval(checkInstallationTask, 3000);
        }
		for (const item of haproxyChoices) {
			const label = item.version === 'system' ? status.attr('data-system')
				: item.image_version ? item.version + ' (' + item.image_version + ')' : item.version;
			if (item.availability === 'unavailable') continue;
			const option = new Option(label, item.version);
			select.append(option);
		}
		const enabled = haproxyChoices.some(({availability}) => availability !== 'unavailable');
		select.prop('disabled', !enabled);
		if (select.selectmenu('instance')) select.selectmenu(enabled ? 'enable' : 'disable').selectmenu('refresh');
		status.text(enabled ? '' : status.attr('data-unknown')).attr('aria-busy', 'false');
		updateHaproxySource();
	}).fail(function () {
		if (latest !== haproxyChoiceRequest) return;
		status.text(status.attr('data-unknown')).attr('aria-busy', 'false');
	});
}

function installService(service) {
	const select_id = '#' + service + 'addserv';
	const syn_flood = $('#' + service + '_syn_flood').is(':checked') ? '1' : 0;
	const engine = $('#' + service + '_container_engine').val() || 'native';
	const docker = engine === 'native' ? 0 : 1;
	if (!$(select_id).val()) {
		let select_server = translate_div.attr('data-select_server');
		toastr.warning(select_server);
		return false
	}
	const server = {master: '0', id: $(select_id + ' option:selected').attr('data-id')};
	if (service === 'haproxy') {
		const choice = haproxyChoices.find(({version}) => version === $('#hapver').val());
		if (haproxySelectionTarget?.host !== server.id || haproxySelectionTarget?.engine !== engine
			|| haproxyInstallPending(server.id) || $('#install').prop('disabled') || !choice || choice.availability === 'unavailable') return false;
		server.version = choice.version;
		if (engine === 'native' && choice.availability === 'optional_source') {
			if (!choice.consent || !$('#haproxy_apt_repository').is(':checked')) return false;
			server.configure_haproxy_apt = true;
			server.haproxy_apt_consent = choice.consent;
		}
	}
	const jsonData = {
		servers: [server],
		services: {[service]: {enabled: 1, docker, container_engine: engine}},
		syn_flood
	};
	if (service === 'haproxy') {
		haproxySubmitting.add(server.id);
		updateHaproxyInstallButton();
	}
	$.ajax({
		url: "/install/" + service + "/" + $(select_id).val(),
		500: function () {
			showErrorStatus(nice_names[service], $(select_id + ' option:selected').text());
		},
		504: function () {
			showErrorStatus(nice_names[service], $(select_id + ' option:selected').text());
		},
        error: function (response) {
            // Another controller or tab may have accepted the job first.
            if (service === 'haproxy' && response.status === 409
                    && $('#haproxyaddserv option:selected').attr('data-id') === server.id) {
                loadHaproxyChoices();
            }
        },
		complete: function () {
			if (service === 'haproxy') {
				haproxySubmitting.delete(server.id);
				updateHaproxyInstallButton();
			}
		},
		data: JSON.stringify(jsonData),
		contentType: "application/json; charset=utf-8",
		type: "POST",
		success: function (data) {
			if (data.status === 'failed') {
				toastr.error(data.error);
			} else {
                if (service === 'haproxy') trackHaproxyInstallation(server.id, data.tasks_ids);
				runInstallationTaskCheck(data.tasks_ids);
			}
		}
	});
}
function installExporter(exporter) {
	let exporter_id = '#' + exporter + '_exp_addserv';
	let nice_exporter_name = nice_names[exporter] + ' exporter';
	let jsonData = {
		"server_ip": $(exporter_id).val(),
		"exporter_v": $('#' + exporter + 'expver').val(),
		"ext_prom": 0,
	}
    if (exporter==='ha_cluster') {
        if (!jsonData.server_ip) {toastr.error('Select a registered cluster node');return;}
        jsonData.listen_address=$('#ha_cluster_exp_listen').val();
        jsonData.port=Number($('#ha_cluster_exp_port').val());
    }
	$.ajax({
		url: "/install/exporter/" + exporter,
        error: function (response) {toastr.error(response.responseJSON?.error||'Exporter installation request failed');},
		500: function () {
			showErrorStatus(nice_exporter_name, $(exporter_id + ' option:selected').text());
		},
		504: function () {
			showErrorStatus(nice_exporter_name, $(exporter_id + ' option:selected').text());
		},
		data: JSON.stringify(jsonData),
		contentType: "application/json; charset=utf-8",
		type: "POST",
		success: function (data) {
			if (data.status === 'failed') {
				toastr.error(data.error);
			} else {
				runInstallationTaskCheck(data.tasks_ids);
			}
		}
	});
}
const exporterVersionRequests = {};
function showExporterVersion(exporter) {
    const messages = JSON.parse($('#exporter-check-messages').text());
    const server = $('#' + exporter + '_exp_addserv').val();
    const result = $('#cur_' + exporter + '_exp_ver');
    const button = $('#' + exporter + '_exp_install');
    button.text($('.installer').attr('data-install'));
    const previous = exporterVersionRequests[exporter];
    // Invalidate callbacks before aborting: abort invokes the error callback too.
    const current = {};
    exporterVersionRequests[exporter] = current;
    if (previous?.request) previous.request.abort();
    result.removeAttr('title').attr({'role': 'status', 'aria-live': 'polite', 'aria-busy': 'false'});
    if (!server || server === '------') {
        result.text(messages.select_server);
        return;
    }
    result.text(messages.checking).attr('aria-busy', 'true');
    current.request = $.ajax({
        url: '/install/exporter/' + exporter + '/version/' + encodeURIComponent(server),
        dataType: 'text',
        suppressGlobalError: true,
        timeout: 30000,
        success: function (data) {
            if (exporterVersionRequests[exporter] !== current) return;
            const version = data.trim();
            let message = messages.failed;
            if (version === 'no') {
                message = messages.not_installed;
            } else if (/^v?\d+\.\d+\.\d+(?:[-+][0-9A-Za-z.-]+)?$/.test(version)) {
                message = messages.installed.replace('{version}', version);
                button.text($('.installer').attr('data-update'));
            }
            result.text(message).attr('aria-busy', 'false');
        },
        error: function (response) {
            if (exporterVersionRequests[exporter] !== current) return;
            const message = response.status === 401 ? messages.session_expired
                : response.status === 403 ? messages.forbidden : messages.failed;
            result.text(message).attr('aria-busy', 'false');
        }
    });
}
const serviceVersionRequests = {};
function showServiceVersion(service) {
    const messages = $('.installer').data();
    const button = service === 'haproxy' ? $('#install') : $('#' + service + '_install');
    const status = $('#cur_' + service + '_ver');
    const server = $('#' + service + 'addserv').val();
    const request = (serviceVersionRequests[service] || 0) + 1;
    serviceVersionRequests[service] = request;
    const current = () => serviceVersionRequests[service] === request
        && $('#' + service + 'addserv').val() === server;
    const missing = nice_names[service] + ' ' + messages.missing;
    status.text('').attr('aria-busy', 'false');
    button.text(messages.install);
    if (!server) return;
    status.attr('aria-busy', 'true');
    $.ajax({
        url: '/service/' + service + '/' + encodeURIComponent(server) + '/status',
        error(response) {
            if (current()) status.text(response.status === 404 ? missing : messages.failed);
        },
        complete() {
            if (current()) status.attr('aria-busy', 'false');
        },
        success(data) {
            if (!current()) return;
            const installed = data.status !== 'failed' && data.Version;
            status.text(installed ? data.Version : missing);
            button.text(installed ? messages.update : messages.install);
        }
    });
}
function showErrorStatus(service_name, server) {
	let something_wrong = translate_div.attr('data-something_wrong');
	toastr.error(something_wrong + ' ' + service_name + ' ' + server);
}
