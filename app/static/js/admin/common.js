function initAdminEditorSelects(editor) {
    editor.find('select').selectmenu({
        appendTo: document.body,
        classes: {'ui-selectmenu-menu': 'admin-select-options'},
        open() {
            // jQuery UI sizes the menu to the longest option and opens it below the field.
            const button = $(this).selectmenu('widget');
            const menu = $(this).selectmenu('menuWidget');
            menu.outerWidth(button.outerWidth());
            menu.parent().position({of: button, my: 'left top', at: 'left bottom+4', collision: 'flipfit'});
        },
        close(event) {
            if (event.originalEvent?.key === 'Escape') event.originalEvent.stopPropagation();
        }
    });
    editor.off('.adminSelects').on('scroll.adminSelects dialogdragstart.adminSelects dialogbeforeclose.adminSelects', () => {
        editor.find('select').selectmenu('close');
    });
}

$( function() {
    $('#tool-filter').on('input', filterTools);
    $('#tools-refresh').on('click', loadServices);
    $('#ajax-services-body').on('click', '.admin-tool-toggle', function () {
        setToolExpanded(this, this.getAttribute('aria-expanded') !== 'true');
    });
    $("#tabs ul li").click(function () {
        let activeTab = $(this).find("a").attr("href");
        let activeTabClass = activeTab.replace('#', '');
        if (activeTab && activeTab.startsWith('#')) {
            window.history.replaceState(null, '', window.location.pathname + window.location.search + activeTab);
        }
        $('.menu li ul li').each(function () {
            activeSubMenu($(this), activeTabClass)
        });
        if (activeTab == '#tools') {
            loadServices();
        } else if (activeTab == '#settings') {
            loadSettings();
        } else if (activeTab == '#backup') {
            loadBackup();
        } else if (activeTab == '#servers') {
            focusAdminServer();
        }
    });
} );

window.onload = function() {
	$('#tabs').tabs();
	focusAdminServer();
	let activeTabIdx = $('#tabs').tabs('option','active')
	if (document.getElementById('admin-tabs')) {
		if (activeTabIdx == 6) {
			loadServices();
		} else if (activeTabIdx == 3) {
			loadSettings();
		} else if (activeTabIdx == 4) {
			loadBackup();
		}
	}
}
function updateService(service, action='update') {
	if (window.RoxywiToolInstall &&
		['roxy-wi-checker', 'roxy-wi-metrics', 'roxy-wi-portscanner', 'roxy-wi-socket', 'roxy-wi-keep_alive'].includes(service)) {
		window.RoxywiToolInstall.open(service.replace('roxy-wi-', ''));
		return;
	}
	$("#ajax-update").html('')
	$("#ajax-update").html(wait_mess);
	$.ajax({
		url: "/admin/tools/update/" + service,
		type: "POST",
		suppressGlobalError: true,
		error: function (xhr) {
			const detail = (xhr.responseJSON && xhr.responseJSON.error) || xhr.responseText || xhr.statusText;
			RoxywiUI.toastError(detail, {action: 'POST /admin/tools/update/' + service});
		},
		complete: function () { $("#ajax-update").empty(); },
		success: function (data) {
			data = data.replace(/\s+/g, ' ');
			if (data.indexOf('Complete!') != '-1' || data.indexOf('Unpacking') != '-1') {
				toastr.clear();
				toastr.success(service + ' has been ' + action + 'ed');
			} else if (data.indexOf('Unauthorized') != '-1' || data.indexOf('Status code: 401') != '-1') {
				toastr.clear();
				toastr.error('It looks like there is no authorization in the Roxy-WI repository. Your subscription may have expired or there is no subscription. How to get the <b><a href="https://roxy-wi.org/pricing" title="Pricing" target="_blank">subscription</a></b>');
			} else if (data.indexOf('but not installed') != '-1') {
				toastr.clear();
				toastr.error('There is setting for Roxy-WI repository, but Roxy-WI is installed without repository. Please reinstall with package manager');
			} else if (data.indexOf('No Match for argument') != '-1' || data.indexOf('Unable to find a match') != '-1') {
				toastr.clear();
				toastr.error('It seems like Roxy-WI repository is not set. Please read docs for <b><a href="https://roxy-wi.org/updates">detail</a></b>');
			} else if (data.indexOf('password for') != '-1') {
				toastr.clear();
				toastr.error('It seems like apache user needs to be add to sudoers. Please read docs for <b><a href="https://roxy-wi.org/installation#ansible">detail</a></b>');
			} else if (data.indexOf('No packages marked for update') != '-1') {
				toastr.clear();
				toastr.info('It seems like the lastest version Roxy-WI is installed');
			} else if (data.indexOf('Connection timed out') != '-1') {
				toastr.clear();
				toastr.error('Cannot connect to Roxy-WI repository. Connection timed out');
			} else if (data.indexOf('--disable') != '-1') {
				toastr.clear();
				toastr.error('It seems like there is a problem with repositories');
			} else if (data.indexOf('Error: Package') != '-1') {
				toastr.clear();
				toastr.error(data);
			} else if (data.indexOf('conflicts with file from') != '-1') {
				toastr.clear();
				toastr.error(data);
			} else if (data.indexOf('error:') != '-1' || data.indexOf('Failed') != '-1') {
				toastr.error(data);
			} else if (data.indexOf('0 upgraded, 0 newly installed') != '-1') {
				toastr.info('There is no a new version of ' + service);
			} else {
				toastr.clear();
				toastr.success(service + ' has been ' + action + 'ed');
			}
			$("#ajax-update").html('');
			loadServices();
			loadVersion();
		}
	});
}
function setToolExpanded(button, expanded) {
    button.setAttribute('aria-expanded', String(expanded));
    document.getElementById(button.getAttribute('aria-controls')).hidden = !expanded;
}

function filterTools() {
    const query = document.getElementById('tool-filter').value.trim().toLowerCase();
    const body = document.getElementById('ajax-services-body');
    let section;
    let matches = 0;
    for (const row of body.rows) {
        if (row.classList.contains('admin-tools-section')) {
            section = row;
            section.hidden = true;
        } else if (row.classList.contains('admin-tool-row')) {
            const button = row.querySelector('.admin-tool-toggle');
            row.hidden = ![row.id, button.textContent, button.dataset.name].some(
                name => name.toLowerCase().includes(query)
            );
            const details = document.getElementById(button.getAttribute('aria-controls'));
            details.hidden = row.hidden || button.getAttribute('aria-expanded') !== 'true';
            if (!row.hidden) {
                if (section) section.hidden = false;
                matches++;
            }
        }
    }
    document.getElementById('tools-empty').hidden = !body.rows.length || matches > 0;
}

let toolsRequestId = 0;
function loadServices() {
    const body = document.getElementById('ajax-services-body');
    if (!body) return;

    // Completing a service action can start a newer refresh before this one returns.
    const requestId = ++toolsRequestId;
    const status = document.getElementById('tools-status');
    const refresh = $('#tools-refresh').button({disabled: true});
    body.setAttribute('aria-busy', 'true');
    status.classList.remove('tools-error');
    status.textContent = status.dataset.loading;

    function showError() {
        if (requestId !== toolsRequestId) return;
        status.classList.add('tools-error');
        status.textContent = status.dataset.error;
    }

    $.ajax({
        url: "/admin/tools",
        suppressGlobalError: true,
        success: function (data) {
            if (requestId !== toolsRequestId) return;
            if (!/^\s*<tr\b/i.test(data)) {
                showError();
                return;
            }
            const expanded = new Set(Array.from(
                body.querySelectorAll('.admin-tool-toggle[aria-expanded="true"]'),
                button => button.getAttribute('aria-controls')
            ));
            $('#ajax-services-body').html(data);
            for (const time of body.querySelectorAll('time[datetime]')) {
                const date = new Date(time.dateTime);
                if (!Number.isNaN(date.getTime())) {
                    time.textContent = date.toLocaleString(document.documentElement.lang || undefined);
                }
            }
            for (const button of body.querySelectorAll('.admin-tool-toggle')) {
                if (expanded.has(button.getAttribute('aria-controls'))) setToolExpanded(button, true);
            }
            filterTools();
            status.textContent = '';
            renderIcons(body);
        },
        error: showError,
        complete: function () {
            if (requestId !== toolsRequestId) return;
            refresh.button('enable');
            body.setAttribute('aria-busy', 'false');
        }
    });
}
function checkUpdateRoxy() {
	$.ajax({
		url: "/admin/update/check",
		type: "POST",
		success: function () { window.location.reload(); }
	} );
}
function confirmAjaxServiceAction(action, service) {
	let action_word = translate_div.attr('data-'+action);
	$( "#dialog-confirm-services" ).dialog({
		resizable: false,
		height: "auto",
		width: Math.min(400, window.innerWidth - 24),
		modal: true,
		title: action_word + " " + service+"?",
		buttons: [{
			text: action_word,
			click: function () {
				$(this).dialog("close");
				ajaxActionServices(action, service);
			}
		}, {
			text: cancel_word,
			click: function() {
				$( this ).dialog( "close" );
			}
		}]
	});
}
function ajaxActionServices(action, service) {
	$.ajax( {
		url: "/admin/tools/action/" + service + "/" + action,
		type: "POST",
		success: function( data ) {
			if (data.indexOf('error:') != '-1' || data.indexOf('Failed') != '-1') {
				toastr.error(data);
			} else if (data.indexOf('warning: ') != '-1') {
				toastr.warning(data);
			} else {
				window.history.pushState("services", "services", cur_url[0].split("#")[0] + "#tools");
				toastr.success('The ' + service + ' has been ' + action +'ed');
				loadServices();
			}
		}
	} );
}
