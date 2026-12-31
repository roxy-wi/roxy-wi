// Shared by Add proxy and the Config Viewer section editor.
const HapSection = (() => {
    const rowFields = {
        binds: {ip: 'ip', port: 'port'},
        backend_servers: {servers: 'server', server_port: 'port', port_check: 'port_check',
            server_maxconn: 'maxconn', send_proxy: 'send_proxy', backup: 'backup'},
        acls: {acl_if: 'acl_if', acl_value: 'acl_value', acl_then: 'acl_then', acl_then_value: 'acl_then_value'},
        headers: {headers_res: 'path', headers_method: 'method', header_name: 'name', header_value: 'value'},
        peers: {servers_name: 'name', servers: 'ip', server_port: 'port'},
        userlist_users: {'userlist-user': 'user', 'userlist-password': 'password', 'userlist-user-group': 'group'},
        userlist_groups: {'userlist-group': 'group'}
    };
    const flags = ['compression', 'cache', 'ssl_offloading', 'forward_for', 'redispatch', 'slow_attack',
        'ddos', 'waf', 'antibot'];
    const cookieFlags = ['prefix', 'nocache', 'postonly', 'dynamic'];
    const checkHints = {
        'tcp-check': 'TCP · SYN/ACK',
        'ssl-hello-chk': 'TLS · ServerHello',
        httpchk: 'GET · HTTP/1.1 · 2xx / 3xx',
        'ldap-check': 'LDAP · anonymous bind · resultCode = 0',
        'mysql-check': 'MySQL · authentication',
        'pgsql-check': 'PostgreSQL · authentication',
        'redis-check': 'Redis · +PONG',
        smtpchk: 'SMTP · 2xx'
    };
    const tags = ['acl', 'hdr(host)', 'hdr_beg(host)', 'hdr_dom(host)', 'http-request', 'http-response',
        'set-uri', 'set-url', 'set-header', 'add-header', 'del-header', 'replace-header', 'path_beg',
        'url_beg()', 'urlp_sub()', 'set cookie', 'dynamic-cookie-key', 'mysql-check', 'tcpka', 'tcplog',
        'forwardfor', 'option'];
    const field = (root, name) => root.querySelector('[name="' + name + '"]');
    const value = (root, name) => field(root, name)?.value ?? '';
    const checked = (root, name) => !!field(root, name)?.checked;
    let sequence = 0;

    function assign(root, values) {
        for (const [name, val] of Object.entries(values)) {
            const input = field(root, name);
            if (!input || val == null) continue;
            if (input.type === 'checkbox') {
                input.checked = !!val;
            } else {
                if (input.tagName === 'SELECT' && !Array.from(input.options).some(o => o.value === String(val))) {
                    // Preserve existing API values outside the choices offered for new sections.
                    input.add(new Option(val, val));
                }
                input.value = val;
            }
        }
    }

    function enhance(root) {
        for (const input of root.querySelectorAll('input, select, textarea')) {
            if (!input.id) input.id = 'proxy-field-' + (++sequence);
            const label = input.previousElementSibling;
            if (label?.tagName === 'LABEL') label.htmlFor = input.id;
        }
        const fields = $(root).find('.admin-field').not('[data-target]');
        initAdminEditorSelects(fields);
        fields.find('select').each(function () {
            const label = this.previousElementSibling;
            if (label?.tagName !== 'LABEL') return;
            // Selectmenu changes the label target to a span, which is not a labelable element.
            label.htmlFor = this.id;
            label.id = this.id + '-label';
            $(this).selectmenu('widget').attr('aria-labelledby', label.id + ' ' + this.id + '-button');
        });
    }

    function addRow(group, item = {}) {
        const key = group.dataset.rows;
        const row = group.querySelector('template').content.firstElementChild.cloneNode(true);
        group.insertBefore(row, group.querySelector('[data-add]'));
        for (const [name, property] of Object.entries(rowFields[key])) {
            assign(row, {[name]: item[property]});
        }
        if (key === 'backend_servers') {
            // Stats may override the section's checks and give the server a stable name.
            $(row).data('identity', {name: item.name ?? null, check_enabled: item.check_enabled ?? null});
            if (!item.port) {
                const form = group.closest('form');
                const port = value(group.querySelector('.proxy-row'), 'server_port') || form.dataset.serverPort || value(form, 'port');
                assign(row, {server_port: port, port_check: port});
            }
        }
        enhance(row);
        return row;
    }

    function sync(form) {
        const http = value(form, 'mode') === 'http';
        const hint = form.querySelector('[data-check-help]');
        if (hint) {
            hint.textContent = checkHints[value(form, 'health_check')] || '';
            hint.hidden = !hint.textContent;
        }
        for (const block of form.querySelectorAll('[data-http]')) block.hidden = !http;
        for (const block of form.querySelectorAll('[data-when], [data-unless]')) {
            const {when, unless, value: expected} = block.dataset;
            const on = expected ? value(form, when) === expected : checked(form, when || unless);
            block.hidden = unless ? on : !on;
        }
        for (const group of form.querySelectorAll('[data-rows]')) {
            const key = group.dataset.rows;
            const rows = group.querySelectorAll('.proxy-row');
            const counter = form.querySelector('[data-count="' + key + '"]');
            if (counter) counter.textContent = rows.length && !group.closest('[hidden]') ? rows.length : '';
            for (const row of rows) {
                row.querySelector('[data-remove]').hidden = rows.length <= Number(group.dataset.min);
                if (key === 'acls') {
                    const action = value(row, 'acl_then');
                    const param = field(row, 'acl_then_value');
                    param.disabled = ['3', '4'].includes(action);
                    param.required = ['2', '5', '7'].includes(action);
                }
                if (key === 'headers') field(row, 'header_value').disabled = value(row, 'headers_method') === 'del-header';
            }
        }
        if (field(form, 'prefix')) field(form, 'prefix').disabled = ['insert', 'rewrite'].includes(value(form, 'rewrite'));
        const cache = field(form, 'cache');
        const compression = field(form, 'compression');
        if (cache && compression) {
            // Let users clear either flag in an existing section with both enabled.
            cache.disabled = !cache.checked && (compression.checked || cache.dataset.supported === 'false');
            compression.disabled = !compression.checked && cache.checked;
            cache.setCustomValidity(cache.checked && cache.dataset.supported === 'false' ? 'HAProxy ≥ 1.8' : '');
        }
    }

    function bindCacheSupport(form) {
        const cache = field(form, 'cache');
        const server = field(form, 'server');
        if (!cache || !server) return;
        const panel = cache.closest('details');
        let requested;
        function refresh() {
            const id = $(server).val();
            if (id === requested) return;
            delete cache.dataset.supported;
            cache.closest('label').removeAttribute('title');
            sync(form);
            if (!id || !panel.open) {
                requested = null;
                return;
            }
            requested = id;
            $.getJSON('/service/haproxy/' + encodeURIComponent(id) + '/status').done(data => {
                if (requested !== id) return;
                const version = /(\d+)\.(\d+)/.exec(data.Version);
                if (!version) return;
                const supported = Number(version[1]) > 1 || (Number(version[1]) === 1 && Number(version[2]) >= 8);
                cache.dataset.supported = String(supported);
                if (!supported) cache.closest('label').title = 'HAProxy ≥ 1.8';
                sync(form);
            }).fail(() => {
                if (requested === id) requested = null;
            });
        }
        panel.addEventListener('toggle', refresh);
        $(server).on('change selectmenuchange', refresh);
    }

    function load(form, config) {
        const ssl = config.ssl || {};
        const cookie = config.cookie || {};
        const health = config.health_check || {};
        const checks = config.servers_check || {};
        const circuit = config.circuit_breaking || {};
        const template = config.servers_template || {};
        if (config.balance == null && field(form, 'balance')) {
            field(form, 'balance').prepend(new Option('—', '', true, true));
        }
        assign(form, {
            name: config.name, mode: config.mode, maxconn: config.maxconn, balance: config.balance,
            backends: config.backends, option: config.option,
            ssl: !!ssl.cert, cert: ssl.cert, http2: config.http2,
            backend_tls: !!config.ssl && ssl.backend_tls !== false, 'ssl-check': !ssl.ssl_check_backend,
            whitelist_checkbox: !!config.whitelist, whitelist: config.whitelist,
            blacklist_checkbox: !!config.blacklist, blacklist: config.blacklist,
            cookie: !!config.cookie, cookie_name: cookie.name, cookie_domain: cookie.domain,
            rewrite: cookie.rewrite === 'None' ? '' : cookie.rewrite, 'dynamic-cookie-key': cookie.dynamic_key,
            health_check: health.check, checks_http_domain: health.domain, checks_http_path: health.path || '/',
            'check-servers': !!checks.check_enabled, inter: checks.inter, rise: checks.rise, fall: checks.fall,
            circuit_breaking: !!config.circuit_breaking, circuit_breaking_observe: circuit.observe,
            circuit_breaking_error_limit: circuit.error_limit, circuit_breaking_on_error: circuit.on_error,
            template: !!config.servers_template, 'template-prefix': template.prefix,
            'template-number': template.count, 'template-host': template.servers, 'template-port': template.port
        });
        for (const key of flags) assign(form, {[key]: config[key]});
        for (const key of cookieFlags) assign(form, {[key]: cookie[key] === key});
        field(form, 'name').readOnly = true;
        $(form).data('config', config);
    }

    function init(form, config = null, server = null) {
        if (config) load(form, config);
        else bindCacheSupport(form);
        enhance(form);
        for (const group of form.querySelectorAll('[data-rows]')) {
            const key = group.dataset.rows;
            const items = Array.isArray(config?.[key]) ? config[key] : [];
            for (const item of items) addRow(group, key === 'userlist_groups' ? {group: item} : item);
            if (!items.length && Number(group.dataset.min)) addRow(group);
        }
        sync(form);
        if (config) {
            for (const block of form.querySelectorAll('details')) {
                if (block.querySelector('input:checked, .proxy-row') ||
                    block.querySelector('textarea')?.value || block.querySelector('[name=health_check]')?.value) {
                    block.open = true;
                }
            }
        }
        $(form).on('click', '[data-add]', function () {
            const row = addRow(this.closest('[data-rows]'));
            sync(form);
            row.querySelector('input, .ui-selectmenu-button')?.focus();
        }).on('click', '[data-remove]', function () {
            $(this).closest('.proxy-row').remove();
            sync(form);
        }).on('change selectmenuchange', () => sync(form))
            .on('input', '[name=port], [name=server_port]', function () {
                if (this.name === 'server_port') {
                    const target = field(this.closest('.proxy-row'), 'port_check');
                    if (target && (!target.value || target.value === this.dataset.previous)) target.value = this.value;
                } else if (this === field(form, 'port')) {
                    for (const input of form.querySelectorAll('[name=server_port], [name=port_check], [name=template-port]')) {
                        if (!input.value || input.value === this.dataset.previous) input.value = this.value;
                    }
                }
                this.dataset.previous = this.value;
            }).on('focusin', 'input', function () {
                this.dataset.previous = this.value;
                autocomplete(this, form, server);
            }).on('submit', event => {
                event.preventDefault();
                if (!config) addProxy(form.id);
            }).on('click', '[data-generate]', () => addProxy(form.id, true));
    }

    function readRows(form, key) {
        const results = [];
        for (const row of form.querySelectorAll('[data-rows="' + key + '"] .proxy-row')) {
            const item = {};
            for (const [name, property] of Object.entries(rowFields[key])) {
                const input = field(row, name);
                item[property] = input.type === 'checkbox' ? input.checked : input.disabled ? '' : input.value;
            }
            if (key === 'backend_servers') {
                if (!item.server) continue;
                if (!item.port_check) item.port_check = item.port;
                Object.assign(item, $(row).data('identity'));
            }
            if (key === 'peers' && !item.name && !item.ip && !item.port) continue;
            results.push(key === 'userlist_groups' ? item.group : item);
        }
        return results;
    }

    function serialize(form) {
        const type = form.dataset.kind;
        const data = {type, name: value(form, 'name')};
        if (type === 'peers') return {...data, peers: readRows(form, 'peers')};
        if (type === 'userlist') return {...data, userlist_groups: readRows(form, 'userlist_groups'),
            userlist_users: readRows(form, 'userlist_users')};

        const saved = $(form).data('config');
        data.mode = value(form, 'mode');
        const http = data.mode === 'http';
        data.option = value(form, 'option').replace(/\r?\n/g, '\r\n');
        data.acls = readRows(form, 'acls');
        data.headers = http ? readRows(form, 'headers') : [];
        if (type !== 'backend') {
            data.maxconn = value(form, 'maxconn') || 2000;
            data.binds = readRows(form, 'binds');
            for (const key of ['whitelist', 'blacklist']) {
                if (checked(form, key + '_checkbox')) data[key] = value(form, key);
            }
        } else if (saved?.maxconn != null) data.maxconn = saved.maxconn;
        const incoming = http && checked(form, 'ssl');
        const outgoing = http && checked(form, 'backend_tls');
        if (incoming || outgoing) {
            data.ssl = {cert: incoming ? value(form, 'cert') : '', backend_tls: outgoing,
                ssl_check_backend: !checked(form, 'ssl-check')};
        }
        data.http2 = incoming && checked(form, 'http2');
        for (const name of flags) {
            if (checked(form, name) && !field(form, name).closest('[hidden]')) data[name] = true;
        }
        if (type === 'frontend') {
            data.backends = value(form, 'backends');
            return data;
        }
        data.balance = value(form, 'balance') || null;
        if (checked(form, 'template')) {
            data.servers_template = {prefix: value(form, 'template-prefix'), count: value(form, 'template-number'),
                servers: value(form, 'template-host'), port: value(form, 'template-port')};
        } else data.backend_servers = readRows(form, 'backend_servers');
        const check = value(form, 'health_check');
        if (check) data.health_check = {check, path: value(form, 'checks_http_path'), domain: value(form, 'checks_http_domain')};
        data.servers_check = {check_enabled: checked(form, 'check-servers')};
        for (const name of ['inter', 'rise', 'fall']) {
            if (value(form, name)) data.servers_check[name] = value(form, name);
        }
        if (checked(form, 'circuit_breaking')) {
            data.circuit_breaking = {observe: value(form, 'circuit_breaking_observe'),
                error_limit: value(form, 'circuit_breaking_error_limit'), on_error: value(form, 'circuit_breaking_on_error')};
        }
        if (http && checked(form, 'cookie')) {
            const cookie = {name: value(form, 'cookie_name'), domain: value(form, 'cookie_domain'),
                rewrite: value(form, 'rewrite'), dynamic_key: checked(form, 'dynamic') ? value(form, 'dynamic-cookie-key') : ''};
            for (const key of cookieFlags) cookie[key] = checked(form, key) && !field(form, key).disabled ? key : '';
            data.cookie = cookie;
        }
        return data;
    }

    function validate(form, generate = false) {
        sync(form);
        for (const input of form.querySelectorAll('input, textarea')) {
            if (input.closest('[hidden]') || input.validity.valid) continue;
            if (generate && input.closest('[data-rows=peers]') && !readRows(form, 'peers').length) continue;
            const row = input.closest('[data-rows=backend_servers] .proxy-row');
            if (row && !value(row, 'servers') && !value(row, 'server_port') &&
                ($(form).data('config')?.backend_servers?.length === 0 || value(form, 'option').trim())) continue;
            const details = input.closest('details');
            if (details) details.open = true;
            input.reportValidity();
            return false;
        }
        return true;
    }

    function savedItems(url) {
        return (request, response) => $.getJSON(url, request)
            .done(items => response(Object.values(items)))
            .fail(() => response([]));
    }

    function autocomplete(input, form, server) {
        const name = input.name;
        if ($(input).autocomplete('instance')) return;
        const group = form.dataset.group;
        const options = {autoFocus: true, minLength: 0};
        if (name === 'directives' || name === 'saved-options') {
            options.source = name === 'directives' ? tags : savedItems('/add/option/get/' + group);
            options.minLength = name === 'directives' ? 0 : 1;
            options.select = (event, item) => {
                const text = field(form, 'option');
                text.value += item.item.value + (name === 'directives' ? ' ' : '\n');
                input.value = '';
                return false;
            };
        } else if (['servers', 'template-host'].includes(name)) {
            options.source = savedItems('/add/server/get/' + group);
            options.minLength = 1;
            options.select = () => field(input.closest('.proxy-row') || form, name === 'servers' ? 'server_port' : 'template-port')?.focus();
        } else if (['ip', 'backends', 'acl_then_value', 'blacklist', 'whitelist', 'cert'].includes(name)) {
            options.source = (request, response) => {
                const selected = server || value(form, 'server');
                if (name === 'acl_then_value' && value(input.closest('.proxy-row'), 'acl_then') !== '5') return response([]);
                const list = name === 'blacklist' || name === 'whitelist';
                if (!list && !server && !checkIsServerFiled(field(form, 'server'))) return response([]);
                const id = encodeURIComponent(selected);
                const url = list ? '/add/haproxy/bwlists/' + name.replace('list', '') + '/' + group
                    : name === 'ip' ? '/server/' + id + '/ip'
                    : name === 'cert' ? '/add/certs/' + id + '?cert_type=pem'
                    : '/runtimeapi/backends/' + id;
                $.get(url).done(data => {
                    if (!server && value(form, 'server') !== selected) return response([]);
                    response(Array.isArray(data) ? data : data.split(/<br>|\s+/).filter(Boolean));
                }).fail(() => response([]));
            };
            if (name === 'ip') options.select = () => field(input.closest('.proxy-row'), 'port').focus();
        } else return;
        const widget = $(input).autocomplete(options).autocomplete('instance');
        if (name === 'servers' || name === 'template-host') {
            widget._renderItem = (ul, item) => $('<li>').append($('<div>').text(item.value)
                .append('<br>', document.createTextNode(item.desc || ''))).appendTo(ul);
        }
    }

    function preset(form, key) {
        const pass = key === 'https';
        const tls = key === 'ssl';
        const port = pass ? '443' : '80';
        form.dataset.serverPort = port;
        assign(form, {mode: pass ? 'tcp' : 'http', ssl: tls, backend_tls: false, port: tls ? '443' : port,
            'template-port': port});
        for (const input of form.querySelectorAll('[name=server_port], [name=port_check]')) input.value = port;
        $(field(form, 'mode')).selectmenu('refresh');
        sync(form);
        if (tls && field(form, 'cert')) field(form, 'cert').closest('details').open = true;
    }

    function reset(form) {
        const server = value(form, 'server');
        const target = value(form, 'config_target');
        form.reset();
        delete form.dataset.serverPort;
        $(form).find('.proxy-row').remove();
        for (const group of form.querySelectorAll('[data-rows]')) {
            if (Number(group.dataset.min)) addRow(group);
        }
        assign(form, {server, config_target: target});
        $(form).find('select').not('[name=config_target]').selectmenu('refresh');
        $(form).find('[name=config_target]').trigger('change');
        sync(form);
    }

    return {init, serialize, validate, preset, reset, tags};
})();

$(function () {
    $('.proxy-tabs .proxy-form').each(function () { HapSection.init(this); });
    $('.proxy-tabs').on('click', '[data-section]', function (event) {
        event.preventDefault();
        const kind = this.dataset.section;
        const form = document.getElementById('add-' + kind);
        if (form && this.dataset.preset) HapSection.preset(form, this.dataset.preset);
        const tab = $('#tabs > ul > li > a[href="#' + kind + '"]');
        $('#tabs').tabs('option', 'active', tab.parent().index());
        if (form?.classList.contains('proxy-form') && !$(form).find('[name=server]').val()) $(form).find('[name=server]').selectmenu('open');
    }).on('tabsactivate', function (event, ui) {
        const id = ui.newPanel.attr('id');
        if (location.hash !== '#' + id) history.replaceState(null, '', '#' + id);
        $('.menu li ul li').each(function () { activeSubMenu($(this), id); });
    });
    if ($('#serv-map').length) initAdminEditorSelects($('#maps .admin-fields').first());
    $('#new-option').autocomplete({source: HapSection.tags, autoFocus: true, minLength: 0});
    $('#option_table').on('change', 'input', function () { updateOptions(this.id.split('-')[2]); });
	$('#add-option-new').click(function () {
		$.ajax({
			url: "/add/option/save",
			data: {
				option: $('#new-option').val()
			},
			type: "POST",
			success: function (data) {
				if (data.indexOf('error:') != '-1') {
					toastr.error(data);
				} else {
					$("#option_table tbody").append(data);
					$("#new-option").val("");
					setTimeout(function () {
						$(".newoption").removeClass("update");
					}, 2500);
				}
			}
		});
	});
});
function confirmDeleteOption(id) {
	$("#dialog-confirm").dialog({
		resizable: false,
		height: "auto",
		width: Math.min(400, window.innerWidth - 24),
		modal: true,
		title: delete_word + " " + $('#option-body-' + id).val() + "?",
		buttons: [{
			text: delete_word,
			click: function () {
				$(this).dialog("close");
				removeOption(id);
			}
		}, {
			text: cancel_word,
			click: function () {
				$(this).dialog("close");
			}
		}]
	});
}
function removeOption(id) {
	$("#option-"+id).css("background-color", "#f2dede");
	$.ajax( {
		url: "/add/option/delete/" + id,
		type: "DELETE",
		success: function( data ) {
			data = data.replace(/\s+/g,' ');
			if (data.indexOf('error:') != '-1') {
				toastr.error(data);
			} else {
				$("#option-"+id).remove();
			}
		}
	} );
}
function updateOptions(id) {
	toastr.clear();
	$.ajax({
		url: "/add/option/update",
		data: {
			option: $('#option-body-' + id).val(),
			id: id,
		},
		type: "POST",
		success: function (data) {
			data = data.replace(/\s+/g, ' ');
			if (data.indexOf('error:') != '-1') {
				toastr.error(data);
			} else {
				$("#option-" + id).addClass("update");
				setTimeout(function () {
					$("#option-" + id).removeClass("update");
				}, 2500);
			}
		}
	});
}
function createMap() {
	let map_name = $('#new_map_name').val()
	map_name = escapeHtml(map_name);
	$.ajax( {
		url: "/add/map",
		dataType: "text",
		data: {
			map_name: map_name
		},
		type: "POST",
		success: function( data ) {
			if (data.indexOf('error:') != '-1' || data.indexOf('Failed') != '-1' || data.indexOf('Errno') != '-1') {
				toastr.error(escapeHtml(data));
			} else if (data.indexOf('Info') != '-1' ){
				toastr.clear();
				toastr.info(escapeHtml(data));
			} else if (data.indexOf('success') != '-1' ) {
				toastr.clear();
				toastr.success('A map has been created');
				setTimeout(function () {
					location.reload();
				}, 2500);
			}
		}
	} );
}
function editMap(map) {
	$.ajax({
		url: "/add/map",
		dataType: "text",
		data: {
			map_name: map,
		},
		type: "GET",
		suppressGlobalError: true,
		error: function (xhr) {
			RoxywiUI.error(xhr.responseJSON || xhr.responseText);
		},
		success: function (data) {
			$('#edit_map').val(data);
			$("#dialog-confirm-map-edit").dialog({
				resizable: false,
				height: "auto",
				width: Math.min(650, window.innerWidth - 24),
				maxHeight: window.innerHeight - 24,
				classes: {'ui-dialog': 'admin-editor-dialog'},
				modal: true,
				title: edit_word + " " + map,
				buttons: [{
					text: delete_word,
					click: function () {
						$(this).dialog("close");
						confirmDeleting('map', map, $(this));
					}
				}, {
					text: just_save_word,
					click: function () {
						$(this).dialog("close");
						saveMap('save', map);
					}
				}, {
					text: upload_and_reload,
					click: function () {
						$(this).dialog("close");
						saveMap('reload', map);
					}
				}, {
					text: upload_and_restart,
					click: function () {
						$(this).dialog("close");
						saveMap('restart', map);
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
function saveMap(action, map) {
	let serv = $( "#serv-map option:selected" ).val();
	if(!checkIsServerFiled($("#serv-map"))) return false;
	$.ajax({
		url: "/add/map",
		dataType: "text",
		data: {
			map_name: map,
			serv: serv,
			content: $('#edit_map').val(),
			map_restart: action
		},
		type: "PUT",
		success: function (data) {
			data = data.split(" , ");
			for (let i = 0; i < data.length; i++) {
				if (data[i]) {
					if (data[i].indexOf('error: ') != '-1' || data[i].indexOf('Errno') != '-1') {
						toastr.error(escapeHtml(data[i]));
					} else {
						if (data[i] != '\n') {
							toastr.success(escapeHtml(data[i]));
						}
					}
				}
			}
		}
	});
}
function deleteMap(map) {
	let serv = $( "#serv-map option:selected" ).val();
	if(!checkIsServerFiled($("#serv-map"))) return false;
	$.ajax({
		url: "/add/map",
		dataType: "text",
		data: {
			map_name: map,
			serv: serv,
		},
		type: "DELETE",
		success: function (data) {
			if (data.indexOf('error:') != '-1' || data.indexOf('Failed') != '-1' || data.indexOf('Errno') != '-1') {
				toastr.error(escapeHtml(data));
			} else if (data.indexOf('Info') != '-1' ){
				toastr.clear();
				toastr.info(escapeHtml(data));
			} else if (data.indexOf('success') != '-1' ) {
				toastr.clear();
				toastr.success('The map has been deleted');
				setTimeout(function () {location.reload();}, 2500);
			}
		}
	});
}
function confirmDeleting(deleting_thing, id, dialog_id, color) {
	$( "#dialog-confirm" ).dialog({
		resizable: false,
		height: "auto",
		width: Math.min(400, window.innerWidth - 24),
		modal: true,
		title: delete_word + " " + deleting_thing + " " +id + "?",
		buttons: [{
			text: delete_word,
			click: function () {
				if (deleting_thing == "SSL cert") {
					deleteSsl(id);
					$(dialog_id).dialog("close");

				} else if (deleting_thing == "map") {
					deleteMap(id);
					$(dialog_id).dialog("close");
				}
				$(this).dialog("close");
			}
		}, {
			text: cancel_word,
			click: function() {
				$( this ).dialog( "close" );
				$(dialog_id).dialog( "open" );
			}
		}]
	});
}
