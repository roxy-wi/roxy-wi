function openSection(section, context = {}) {
	const server = context.server || $('#serv').val();
	context = {...context, server};
	const parts = section.trim().split(/\s+/);
	let section_type = parts[0];
	let section_name = parts[1];
	const textUrl = context.textUrl || '/config/section/haproxy/' + encodeURIComponent(server) + '/' + encodeURIComponent(section);
	if (!['global', 'defaults', 'listen', 'frontend', 'backend', 'userlist', 'peers'].includes(section_type)) {
		window.location.assign(textUrl);
		return;
	}
	let url = '/add/haproxy/' + encodeURIComponent(server) + '/section/' + encodeURIComponent(section_type) + '/' + encodeURIComponent(section_name);
	if (!clearEditSection()) return;
	if (section === 'global' || section === 'defaults') {
		url = '/add/haproxy/' + encodeURIComponent(server) + '/section/' + section_type;
		section_type = section;
		section_name = section;
	}
	if (context.filePath) url += '?file_path=' + encodeURIComponent(context.filePath);
	$.ajax({
		url: url,
		contentType: "application/json; charset=utf-8",
		statusCode: {
			404: function (xhr) {
				window.location.assign(textUrl);
			}
		},
		async: false,
		suppressGlobalError: true,
		error: function (xhr) {
			if (xhr.status !== 404) toastr.error((xhr.responseJSON && xhr.responseJSON.error) || context.errorMessage || translate_div.attr('data-something_wrong'));
		},
		success: function (data) {
			const sectionForm = document.getElementById('add-' + section_type);
			$('#edit-' + section_type).show();
			if (sectionForm.classList.contains('proxy-form')) {
				HapSection.init(sectionForm, data.config, data.server_id);
			} else {
				const form = $(sectionForm);
				for (const [key, value] of Object.entries(data.config)) {
					const input = form.find('[name="' + key + '"]');
					if (input.is(':checkbox')) input.prop('checked', !!value);
					else input.val(Array.isArray(value) ? value.join('\n') : value);
				}
				for (const [key, value] of Object.entries(data.config.timeout || {})) {
					form.find('input[name="' + key + '"]').val(value);
				}
				form.find('input:checkbox').checkboxradio();
				form.find('select[name=server], input[name=name]').closest('tr').hide();
				form.find('select[name=server]').prop('disabled', true);
			}
			let buttons = [{
					text: edit_word,
					click: function () {
						editProxy('add-' + section_type, $(this), false, context);
					}
				}, {
					text: delete_word,
					click: function () {
						confirmDeleteSection(section_type, section_name, server, $(this), 'haproxy', context);
					}
				}, {
					text: cancel_word,
					click: function () {
						$(this).dialog("close");
						$('#edit-' + section_type).hide();
					}
				}]
			if (section_type === 'defaults' || section_type === 'global') {
				buttons = [{
					text: edit_word,
					click: function () {
						editProxy('add-' + section_type, $(this), false, context);
					}
				}, {
					text: cancel_word,
					click: function () {
						$(this).dialog("close");
						$('#edit-' + section_type).hide();
					}
				}]
			}
			$("#edit-section").dialog({
				resizable: false,
				height: "auto",
				width: Math.min(1100, window.innerWidth - 24),
				maxHeight: window.innerHeight - 24,
				classes: {'ui-dialog': 'admin-editor-dialog'},
				modal: true,
				title: edit_word,
				close: function () {
					$('#edit-' + section_type).hide();
				},
				buttons: buttons
			});
		}
	});
}
function delete_section(section_type, section_name, server_id, service, context = {}) {
	$.ajax({
		url: '/add/' + service + '/' + server_id + '/section/' + section_type + '/' + encodeURIComponent(section_name) + (context.filePath ? '?file_path=' + encodeURIComponent(context.filePath) : ''),
		contentType: "application/json; charset=utf-8",
		method: "DELETE",
		statusCode: {
			204: function (xhr) {
				if (service === 'nginx') {
					window.open('/config/' + service + '/' + $('#serv').val() + '/show-files', '_self')
				} else {
					showConfig(context.filePath || null);
				}
			},
			404: function (xhr) {
				if (service === 'nginx') {
					window.open('/config/' + service + '/' + $('#serv').val() + '/show-files', '_self')
				} else {
					showConfig(context.filePath || null);
				}
			}
		},
		success: function (data) {
			if (data) {
				if (data.status === "failed") {
					toastr.error(data.error);
				}
			}
		}
	})
}
function clearEditSection() {
	const editor = $('#edit-section').empty();
	$.ajax({
		url: '/add/haproxy/get_section_html',
		method: 'GET',
		async: false,
		success: data => editor.html(data)
	});
	return editor.children().length > 0;
}
function addProxy(form_name, generate=false) {
	let frm = $('#'+form_name);
	const serv = frm.find('[name=server]');
	if (frm.data('busy') || !checkIsServerFiled(serv) || !HapSection.validate(frm[0], generate)) return false;
	let json_data = getFormData(frm, form_name);
	let section_type = form_name.split('-')[1]
	let q_generate = '';
	if (generate) {
		q_generate = '?generate=1';
	}
	const targetFile = frm.find('[name="config_target"]').val();
	if (!generate && !targetFile) {
		const messages = JSON.parse(document.getElementById('haproxy-file-messages').textContent);
		toastr.error(messages.failed);
		return false;
	}
	if (targetFile) q_generate += (q_generate ? '&' : '?') + 'file_path=' + encodeURIComponent(targetFile);
	const server = serv.val();
	const payload = JSON.stringify(json_data);
	frm.data('busy', true).find('button[type=submit], [data-generate]').prop('disabled', true);
	$.ajax({
		url: '/add/haproxy/' + encodeURIComponent(server) + '/section/' + section_type + q_generate,
		data: payload,
		complete: function () {
			frm.data('busy', false).find('button[type=submit], [data-generate]').prop('disabled', false);
		},
		type: frm.attr('method'),
		contentType: "application/json; charset=utf-8",
		success: function( data ) {
			if (data.status === 'failed') {
				toastr.error(data.error)
			} else if (data === '') {
				toastr.clear();
				toastr.error('error: Something went wrong. Check configuration');
			} else {
				if (generate) {
					RoxywiUI.showGeneratedConfig(data.data);
				} else {
					toastr.clear();
					data.data = data.data.replace(/\n/g, "<br>");
					if (returnNiceCheckingConfig(data.data) === 0) {
						toastr.info('Section has been added. Do not forget to restart the server');
						if (serv.val() === server && frm.find('[name=config_target]').val() === targetFile &&
								JSON.stringify(getFormData(frm, form_name)) === payload) HapSection.reset(frm[0]);
					}
				}
			}
		}
	});
}
function editProxy(form_name, dialog_id, generate=false, context = {}) {
	const server = context.server || $('#serv').val();
	let frm = $('#'+form_name);
	let name_id = '#' +form_name + ' input[name="name"]';
	if(!checkIsServerFiled(name_id, 'The name cannot be empty')) return false;
	if (frm.data('busy') || (frm.is('.proxy-form') && !HapSection.validate(frm[0]))) return false;
	let json_data = getFormData(frm, form_name);
	let section_type = form_name.split('-')[1]
	let url = '/add/haproxy/' + encodeURIComponent(server) + '/section/' + section_type + '/' + encodeURIComponent($(name_id).val());
	if (section_type === 'defaults' || section_type === 'global') {
		url = '/add/haproxy/' + encodeURIComponent(server) + '/section/' + section_type;
	}
	if (context.filePath) url += '?file_path=' + encodeURIComponent(context.filePath);
	frm.data('busy', true);
	$.ajax({
		complete: () => frm.data('busy', false),
		url: url,
		data: JSON.stringify(json_data),
		type: 'PUT',
		contentType: "application/json; charset=utf-8",
		success: function( data ) {
			if (data.status === 'failed') {
				toastr.error(data.error)
			} else if (data === '') {
				toastr.clear();
				toastr.error('error: Something went wrong. Check configuration');
			} else {
				toastr.clear();
				data.data = data.data.replace(/\n/g, "<br>");
				if (returnNiceCheckingConfig(data.data) === 0) {
					toastr.info('Section has been updated. Do not forget to restart the server');
					$(dialog_id).dialog('close');
					showConfig(context.filePath || null);
				}
			}
		}
	});
}
function getFormData($form, form_name) {
	const form = $form.is('form') ? $form : $form.find('form');
	if (form.is('.proxy-form')) return HapSection.serialize(form[0]);

	// The separate global/defaults editors use scalar fields and grouped timeouts.
	const data = {type: form_name.split('-')[1]};
	for (const {name, value} of form.serializeArray()) {
		if (data.type === 'global' && ['log', 'socket'].includes(name)) {
			data[name] = value.split(/\r?\n/).filter(Boolean);
		} else {
			data[name] = value;
		}
	}
	if (data.type === 'global') data.daemon = form.find('[name=daemon]').is(':checked');
	if (data.type === 'defaults') {
		data.timeout = {};
		form.find('input[id^=defaults-timeout]').each(function () {
			data.timeout[this.name] = this.value;
			delete data[this.name];
		});
	}
	return data;
}
function confirmDeleteSection(section_type, section_name, serv_val, dialog_id, service='haproxy', context = {}) {
	$("#dialog-confirm").dialog({
		resizable: false,
		height: "auto",
		width: 400,
		modal: true,
		title: delete_word + " " + section_name + "?",
		buttons: [{
			text: delete_word,
			click: function () {
				$(this).dialog("close");
				delete_section(section_type, section_name, serv_val, service, context);
				dialog_id.dialog("close");
			}
		}, {
			text: cancel_word,
			click: function () {
				$(this).dialog("close");
			}
		}]
	});
}
function openNginxSection(section, context = {}) {
	const server = context.server || $('#serv').val();
	const textUrl = context.textUrl || '/config/nginx/' + encodeURIComponent(server) + '/edit/' + encodeURIComponent($('#config_file_name').val());
	let parts = section.split('_');
	let section_type = parts[0];
	let section_name = parts.slice(1).join('_');
	if (section_type === 'proxy-pass') {
		section_type = 'proxy_pass';
	}
	let url = '/add/nginx/' + encodeURIComponent(server) + '/section/' + encodeURIComponent(section_type) + '/' + encodeURIComponent(section_name);
	clearEditNginxSection();
	$.ajax({
		url: url,
		contentType: "application/json; charset=utf-8",
		statusCode: {
			404: function (xhr) {
				window.location.assign(textUrl);
			}
		},
		async: false,
		success: function (data) {
			$('.advance-show-button').click(function () {
				$('.advance').fadeIn();
				$('.advance-show-button').css('display', 'none');
				$('.advance-hide-button').css('display', 'block');
				return false;
			});
			$('.advance-hide-button').click(function () {
				$('.advance').fadeOut();
				$('.advance-show-button').css('display', 'block');
				$('.advance-hide-button').css('display', 'none');
				return false;
			});
			let section_id = '#add-' + section_type;
			$.getScript(awesome);
			$('#edit-' + section_type).show();
			$('#edit-' + section_type + ' caption').hide();
			$('#' + section_type + '-add-buttons').hide();
			let i = 0;
			Object.keys(data.config).forEach(function (key) {
				if ($(section_id + ' *[name="' + key + '"]').prop("tagName") === 'SELECT') {
					$(section_id + ' select[name="' + key + '"]').val(data.config[key]).change();
				} else if ($(section_id + ' *[name="' + key + '"]').prop("tagName") === 'TEXTAREA') {
					$(section_id + ' select[name="' + key + '"]').val(data.config['option']).change();
				} else {
					if ($(section_id + ' *[name="' + key + '"]').prop('type') === 'checkbox') {
						if (data.config[key]) {
							$(section_id + ' input[name="' + key + '"]').prop("checked", true);
						}
					} else {
						$(section_id + ' input[name="' + key + '"]').val(data.config[key]);
					}
				}
			});
			if (section_type === 'upstream') {
				if (data.config.backend_servers) {
					if (data.config.backend_servers.length > 3) {
						for (let i = 2; i < data.config.backend_servers.length; i++) {
							$("[name=add_servers]").append(add_server_nginx_var);
						}
					}
					i = 0;
					if (data.config.backend_servers.length > 0) {
						for (let bind of data.config.backend_servers) {
							$(section_id + ' input[name="servers"]').get(i).value = bind.server;
							$(section_id + ' input[name="server_port"]').get(i).value = bind.port;
							$(section_id + ' input[name="max_fails"]').get(i).value = bind.max_fails;
							$(section_id + ' input[name="fail_timeout"]').get(i).value = bind.fail_timeout;
							i++;
						}
					}
				}
			}
			if (section_type === 'proxy_pass') {
				if (data.name_aliases) {
					if (data.name_aliases.length > 0) {
						i = 0;
						$("#add_name_alias").on("click", function () {
							$("#name_alias_div").show();
							$("#add_name_alias").show();
							$("#show_alias").hide();
						});
						$('#add_name_alias').trigger('click');
						for (let alias of data.name_aliases) {
							console.log(alias)
							make_actions_for_adding_alias('#name_alias_div')
							$(section_id + ' input[name="name_alias"]').get(i).value = alias;
							i++;
						}
					}
				}
				for (let location of data.locations) {
					if (location.headers) {
						if (location.length > 0) {
							i = 0;
							$("#add_header").on("click", function () {
								$("#header_div").show();
								$("#add_header").show();
								$("#add_header").hide();
							});
							$('#add_header').trigger('click');
							for (let header of data.config.headers) {
								make_actions_for_adding_header('#header_div')
								let headers_res_id = $(section_id + ' select[name="headers_res"]').get(i).id;
								$('#' + headers_res_id).val(header.path).change();
								$(section_id + ' input[name="header_name"]').get(i).value = header.name;
								$(section_id + ' input[name="header_value"]').get(i).value = header.value;
								i++;
							}
						}
					}
					$('#location').val(location.location);
					$('#proxy_connect_timeout').val(location.proxy_connect_timeout);
					$('#proxy_read_timeout').val(location.proxy_read_timeout);
					$('#proxy_send_timeout').val(location.proxy_send_timeout);
					$('#proxy_pass-upstream').val(location.upstream);
					if (location.websocket) {
						$('#websocket').prop("checked", true);
					}
					if (location.cache && location.cache.enabled) {
						$('#cache').prop("checked", true);
						$('#enabled-cache').show();
						$('#cache-name').val(location.cache.name);
						$('#cache-path').val(location.cache.path);
						$('#cache-size').val(location.cache.size);
						$('#cache-inactive').val(location.cache.inactive);
						$('#cache-levels').val(location.cache.levels);
					}
				}
				if (data.compression) {
					$('#compression').prop("checked", true);
					$("#compression-options").show("fast");
					$('#compression_types').val(data.compression_types);
					$('#compression_min_length').val(data.compression_min_length);
					$('#compression_level').val(data.compression_level);
				} else {
					$('#compression').prop("checked", false);
					$("#compression-options").hide("fast");
				}
				if (data.scheme === 'https') {
					$('#scheme').val('https');
					$('#hide-scheme').show();
					$("#scheme").selectmenu();
					$("#scheme").selectmenu('refresh');
				}
				if (data.security) {
					if (data.security.hide_server_tokens) {
						$('#hide_server_tokens').prop("checked", true);
					} else {
						$('#hide_server_tokens').prop("checked", false);
					}
					if (data.security.security_headers) {
						$('#security_headers').prop("checked", true);
					} else {
						$('#security_headers').prop("checked", false);
					}
					if (data.security.hide_backend_headers) {
						$('#hide_backend_headers').prop("checked", true);
					} else {
						$('#hide_backend_headers').prop("checked", false);
					}
				}
				if (data.hsts) {
					$('#hsts').prop("checked", true);
				} else {
					$('#hsts').prop("checked", false);
				}
			}
			$(section_id + ' select[name="server"]').selectmenu();
			$(section_id + ' select[name="server"]').selectmenu('refresh');
			$("input[type=checkbox]").not(".config-viewer input").checkboxradio();
			$("input[type=checkbox]").not(".config-viewer input").checkboxradio('refresh');
			$(section_id + ' select[name="server"]').val(data.server_id).change();
			$(section_id + ' select[name="server"]').selectmenu('disable').parent().parent().hide();
			$(section_id + ' input[name="name"]').prop("readonly", true).parent().parent().hide();
			let buttons = [{
				text: edit_word,
				click: function () {
					editNginxProxy('add-' + section_type, $(this));
				}
			}, {
				text: delete_word,
				click: function () {
					confirmDeleteSection(section_type, section_name, $('#serv').val(), $(this), 'nginx');
				}
			}, {
				text: cancel_word,
				click: function () {
					$(this).dialog("close");
					$('#edit-' + section_type).hide();
				}
			}]
			$("#edit-section").dialog({
				resizable: false,
				height: "auto",
				width: 1100,
				modal: true,
				title: edit_word,
				close: function () {
					$('#edit-' + section_type).hide();
				},
				buttons: buttons
			});
		}
	});
}
function clearEditNginxSection() {
	$('#edit-section').empty();
	$.ajax({
		url: "/add/nginx/get_section_html",
        method: "GET",
		async: false,
        success: function(data) {
            $('#edit-section').html(data);
			$.getScript('/static/js/add_nginx.js');
        },
	})
}
function editNginxProxy(form_name, dialog_id, generate=false) {
	let frm = $('#'+form_name);
	let name_id = '#' +form_name + ' input[name="name"]';
	if(!checkIsServerFiled(name_id, 'The name cannot be empty')) return false;
	let json_data = getNginxFormData(frm, form_name);
	let section_type = form_name.split('-')[1]
	let url = '/add/nginx/' + $('#serv').val() + '/section/' + section_type + '/' + $(name_id).val();
	$.ajax({
		url: url,
		data: JSON.stringify(json_data),
		type: 'PUT',
		contentType: "application/json; charset=utf-8",
		success: function( data ) {
			if (data.status === 'failed') {
				toastr.error(data.error)
			} else if (data === '') {
				toastr.clear();
				toastr.error('error: Something went wrong. Check configuration');
			} else {
				toastr.clear();
				data.data = data.data.replace(/\n/g, "<br>");
				if (returnNiceCheckingConfig(data.data) === 0) {
					toastr.info('Section has been updated. Do not forget to restart the server');
					showConfig();
					$('#edit-section').remove();
					$(dialog_id).dialog( "close" );
				}
			}
		}
	});
}
