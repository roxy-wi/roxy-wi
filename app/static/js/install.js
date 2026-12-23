let nice_names = {
	'haproxy': 'HAProxy',
	'nginx': 'NGINX',
	'apache': 'Apache',
	'node': 'Node',
	'keepalived': 'Keepalived',
    'ha_cluster': 'Corosync / Pacemaker'
};
$( function() {
	$('#haproxyaddserv, #haproxy_container_engine').on('change selectmenuchange', loadHaproxyChoices);
	$('#hapver').on('change selectmenuchange', updateHaproxySource);
	$('#haproxy_apt_repository').on('change', updateHaproxyInstallButton);
	$('#haproxy_reload_choices').on('click', loadHaproxyChoices);
	loadHaproxyChoices();
	$('#install').click(function () {
		installService('haproxy')
	});
	$('#nginx_install').click(function () {
		installService('nginx');
	});
	$('#apache_install').click(function () {
		installService('apache');
	});
	$('#grafana_install').click(function () {
		$("#ajaxmon").html('');
		$("#ajaxmon").html(wait_mess);
		$.ajax({
			url: "/install/grafana",
			success: function (data) {
				data = data.replace(/\s+/g, ' ');
				$("#ajaxmon").html('');
				if (data.indexOf('FAILED') != '-1' || data.indexOf('UNREACHABLE') != '-1' || data.indexOf('ERROR') != '-1') {
					toastr.clear();
					let p_err = show_pretty_ansible_error(data);
					toastr.error(p_err);
				} else if (data.indexOf('success') != '-1') {
					toastr.clear();
					toastr.success(data);
				} else if (data.indexOf('Info') != '-1') {
					toastr.clear();
					toastr.info(data);
				} else {
					toastr.clear();
					toastr.info(data);
				}
			}
		});
	});
	$('#haproxy_exp_install').click(function () {
		installExporter('haproxy');
	});
	$('#nginx_exp_install').click(function () {
		installExporter('nginx');
	});
	$('#apache_exp_install').click(function () {
		installExporter('apache');
	});
	$('#keepalived_exp_install').click(function () {
		installExporter('keepalived');
	});
    $('#ha_cluster_exp_install').click(function () {installExporter('ha_cluster');});
    $('#ha_cluster_exp_addserv').on('selectmenuchange', function () {
        $('#ha_cluster_exp_listen').val($(this).val());
        $('#ha_cluster_exp_status').prop('hidden',true);
        showExporterVersion('ha_cluster');
    });
    $('#ha_cluster_exp_check').on('click',function () {
        const server=$('#ha_cluster_exp_addserv').val();
        if (!server) {toastr.error('Select a registered cluster node');return;}
        $.getJSON('/install/exporter/ha_cluster/status/'+encodeURIComponent(server)).done(function (result) {
            const data=result.data; let text='HA Cluster Exporter has not been installed';
            if (data.installed) {
                const target=['0.0.0.0','::'].includes(data.listen_address)?server:data.listen_address;
                const host=target.includes(':')?'['+target+']':target;
                text=`${data.version}\nService: ${data.active?'running':'stopped'} · Metrics: ${data.metrics_available?'available':'unavailable'} · Samples: ${data.samples}\nPacemaker: ${data.pacemaker_available?'metrics available':'no metrics'} · Corosync: ${data.corosync_available?'metrics available':'no metrics'}\nEndpoint: http://${host}:${data.port}/metrics\n\nPrometheus scrape configuration:\nscrape_configs:\n  - job_name: ha_cluster\n    static_configs:\n      - targets: ['${host}:${data.port}']\n\nMetric families:\n${data.metrics.join('\n')}`;
                $('#ha_cluster_exp_listen').val(data.listen_address);$('#ha_cluster_exp_port').val(data.port);
            }
            $('#ha_cluster_exp_status').text(text).prop('hidden',false);
        }).fail(function (response) {toastr.error(response.responseJSON?.error||'Cannot read exporter metrics');});
    });
	$('#node_exp_install').click(function () {
		installExporter('node');
	});
	$("#haproxyaddserv").on('change selectmenuchange', function () {
		showServiceVersion('haproxy');
	});
	$("#nginxaddserv").on('change selectmenuchange', function () {
		showServiceVersion('nginx');
	});
	$("#apacheaddserv").on('change selectmenuchange', function () {
		showServiceVersion('apache');
	});
	$("#haproxy_exp_addserv").on('selectmenuchange', function () {
		showExporterVersion('haproxy');
	});
	$("#nginx_exp_addserv").on('selectmenuchange', function () {
		showExporterVersion('nginx');
	});
	$("#apache_exp_addserv").on('selectmenuchange', function () {
		showExporterVersion('apache');
	});
	$("#keepalived_exp_addserv").on('selectmenuchange', function () {
		showExporterVersion('keepalived');
	});
	$("#node_exp_addserv").on('selectmenuchange', function () {
		showExporterVersion('node');
	});
	$("#geoipserv").on('selectmenuchange', function () {
		if ($('#geoip_service option:selected').val() != '------') {
			checkGeoipInstallation();
		}
	});
	$("#geoip_service").on('selectmenuchange', function () {
		if ($('#geoipserv option:selected').val() != '------') {
			checkGeoipInstallation();
		}
	});
	$("#geoip_install").click(function () {
		let updating_geoip = 0;
		if ($('#updating_geoip').is(':checked')) {
			updating_geoip = '1';
		}
		$("#ajax-geoip").html(wait_mess);
		let service = $('#geoip_service option:selected').val();
		let jsonData = {
			"server_ip": $('#geoipserv option:selected').val(),
			"service": service,
			"update": updating_geoip
		}
		$.ajax({
			url: "/install/geoip",
			data: JSON.stringify(jsonData),
			contentType: "application/json; charset=utf-8",
			type: "POST",
			success: function (data) {
				$("#ajax-geoip").html('');
				if (data.status === 'failed') {
					toastr.error(data.error);
				} else {
					runInstallationTaskCheck(data.tasks_ids);
				}
			}
		});
	});
});
function checkGeoipInstallation() {
	$.ajax({
		url: "/install/geoip/" + $('#geoip_service option:selected').val() + "/" + $('#geoipserv option:selected').val(),
		success: function (data) {
			data = data.replace(/^\s+|\s+$/g, '');
			if (data.indexOf('No such file or directory') != '-1' || data.indexOf('cannot access') != '-1') {
				$('#cur_geoip').html('<b style="color: var(--red-color)">GeoIPLite is not installed</b>');
				$('#geoip_install').show();
			} else {
				$('#cur_geoip').html('<b style="color: var(--green-color)">GeoIPLite is installed<b>');
				$('#geoip_install').hide();
			}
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
	const repo = $('#haproxy_apt_repository').prop('checked', false);
	if (repo.checkboxradio('instance')) repo.checkboxradio('refresh');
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
	const button = $('#install').prop('disabled', disabled);
	if (button.button('instance')) button.button('option', 'disabled', disabled);
}

function loadHaproxyChoices() {
	if (!$('#hapver').length) return;
	const latest = ++haproxyChoiceRequest;
	const host = $('#haproxyaddserv option:selected').attr('data-id');
	const engine = $('#haproxy_container_engine').val() || 'native';
	const select = $('#hapver').empty().prop('disabled', true);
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
		select.append(new Option('', '', true, true));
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
	let syn_flood = 0;
	let docker = 0;
	let select_id = '#' + service + 'addserv';
	if ($('#' + service + '_syn_flood').is(':checked')) {
		syn_flood = '1';
	}
	const engine = $('#' + service + '_container_engine').val() || 'native';
	docker = engine === 'native' ? 0 : 1;
	if ($(select_id).val() === '------' || $(select_id).val() === null) {
		let select_server = translate_div.attr('data-select_server');
		toastr.warning(select_server);
		return false
	}
	let jsonData = {};
	let server = {
        "master": '0',
        "id": $(select_id + ' option:selected').attr('data-id'),
	}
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
	jsonData['servers'] = {}
	jsonData['services'] = {};
	jsonData['services'][service] = {};
	jsonData['syn_flood'] = syn_flood;
	jsonData['servers'] = [];
	jsonData['servers'].push(server);
	jsonData['services'][service]['enabled'] = 1;
	jsonData['services'][service]['docker'] = docker;
	jsonData['services'][service]['container_engine'] = engine;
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
	let ext_prom = 0;
	let nice_exporter_name = nice_names[exporter] + ' exporter';
	if ($('#' + exporter + '_ext_prom').is(':checked')) {
		ext_prom = '1';
	}
	let jsonData = {
		"server_ip": $(exporter_id).val(),
		"exporter_v": $('#' + exporter + 'expver').val(),
		"ext_prom": ext_prom,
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
	let install_div = service === 'haproxy' ? $('#install') : $('#' + service + '_install');
	let ver_div = $('#cur_' + service + '_ver');
	const server = $('#' + service + 'addserv').val();
	const request = (serviceVersionRequests[service] || 0) + 1;
	serviceVersionRequests[service] = request;
	const current = () => serviceVersionRequests[service] === request
		&& $('#' + service + 'addserv').val() === server;
	ver_div.text('').css('font-weight', '').attr('aria-busy', 'false');
	install_div.text('Install').attr('title', 'Install');
	if (!server || server === '------') return;
	ver_div.attr('aria-busy', 'true');
	$.ajax({
		url: "/service/" + service + "/" + $('#' + service + 'addserv option:selected').val() + "/status",
		statusCode: {
			404: function () {
				if (!current()) return;
				ver_div.text(service + ' has not installed');
				install_div.text('Install');
				install_div.attr('title', 'Install');
			}
		},
		complete: function () {
			if (current()) ver_div.attr('aria-busy', 'false');
		},
		success: function (data) {
			if (!current()) return;
			if (data.status === 'failed' || !data.Version) {
				ver_div.text(service + ' has not installed');
				install_div.text('Install');
				install_div.attr('title', 'Install');
			} else {
				ver_div.text(data.Version);
				ver_div.css('font-weight', 'bold');
				install_div.text('Update');
				install_div.attr('title', 'Update');
			}
		}
	});
}
function showErrorStatus(service_name, server) {
	let something_wrong = translate_div.attr('data-something_wrong');
	toastr.error(something_wrong + ' ' + service_name + ' ' + server);
}
function parseAnsibleJsonOutput(output, service_name, select_id) {
	let was_installed = translate_div.attr('data-was_installed');
	let server_name = '';
	for (let k in output['ok']) {
		if (select_id) {
			server_name = $(select_id + ' option[value="'+k+'"]').text();
		}
		toastr.success(service_name + ' ' + was_installed +' ' + server_name);
	}
	for (let k in output['failures']) {
		if (select_id) {
			server_name = $(select_id + ' option[value="'+k+'"]').text();
		}
		showErrorStatus(service_name, server_name);
	}
	for (let k in output['dark']) {
		if (select_id) {
			server_name = $(select_id + ' option[value="'+k+'"]').text();
		}
		showErrorStatus(service_name, server_name);
	}
}
