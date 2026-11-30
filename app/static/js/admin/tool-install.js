document.addEventListener('DOMContentLoaded', () => {
    const form = document.getElementById('tool-install-form');
    if (!form) return;
    const text = JSON.parse(document.getElementById('tool-install-messages').textContent);
    const field = name => form.elements.namedItem(name);
    const result = document.getElementById('tool-install-check-result');
    const installed = document.getElementById('tool-install-current');
    const options = JSON.parse(document.getElementById('tool-install-options').textContent);
    const labels = {checker: 'Checker', metrics: 'Metrics', portscanner: 'Portscanner', socket: 'Socket', keep_alive: 'Keep Alive'};
    let checking = false, generation = 0, inspection = 0, currentTask;
    let action, observed;
    const message = code => text[code] || text.command_failed;
    const error = response => {
        const data = response.responseJSON || {};
        const detail = data.error_code ? message(data.error_code) : (data.error || text.command_failed);
        toastr.error(jQuery('<span>').text(detail).html());
    };
    function payload() {
        const component = field('component').value, engine = field('engine').value;
        return {component, engine, version: engine === 'native' ? '' : field('version').value,
            server_id: field('server_id').value ? Number(field('server_id').value) : null,
            database_url: ['socket', 'keep_alive'].includes(component) ? '' : field('database_url').value.trim(),
            socket_port: Number(field('socket_port').value)};
    }
    function fields() {
        const component = field('component').value, localOnly = component === 'keep_alive';
        document.getElementById('tool-install-engine-options').hidden = Boolean(action);
        form.querySelector('aside').hidden = Boolean(action);
        document.getElementById('tool-install-worker-options').hidden = Boolean(action) || localOnly;
        document.getElementById('tool-install-state-db').hidden = component === 'socket';
        document.getElementById('tool-install-socket-options').hidden = component !== 'socket';
        document.getElementById('tool-install-socket-help').hidden = component !== 'socket';
        field('server_id').disabled = localOnly;
        field('engine').disabled = localOnly;
        if (localOnly) { field('engine').value = 'native'; field('server_id').value = ''; }
        document.getElementById('tool-install-container-options').hidden = Boolean(action) || field('engine').value === 'native';
        jQuery(field('server_id')).selectmenu('refresh');
        jQuery(field('engine')).selectmenu('refresh');
    }
    function canSubmit() {
        if (checking || currentTask) return false;
        if (!action) return true;
        if (!observed || !observed.installed) return false;
        if (action === 'start') return observed.state === 'inactive';
        return action === 'restart' || observed.state === 'active';
    }
    function busy(value) {
        checking = value;
        dialog.dialog('widget').find('.ui-dialog-buttonpane button').first().prop('disabled', !canSubmit());
        field('server_id').disabled = value || Boolean(currentTask) || field('component').value === 'keep_alive';
        field('engine').disabled = value || field('component').value === 'keep_alive';
        field('version').disabled = value;
        for (const name of ['server_id', 'engine', 'version']) {
            if (jQuery(field(name)).selectmenu('instance')) jQuery(field(name)).selectmenu('refresh');
        }
    }
    async function inspectServer() {
        const requestGeneration = generation, attempt = ++inspection;
        observed = null;
        if (!options.local && !field('server_id').value) {
            installed.textContent = text.server_unavailable;
            busy(false);
            return;
        }
        installed.textContent = text.checking;
        busy(true);
        try {
            const target = {component: field('component').value, server_id: Number(field('server_id').value) || null};
            const data = await jQuery.ajax({url: '/admin/tools/install/check' + (action === 'stop' ? '?action=stop' : ''), method: 'POST',
                contentType: 'application/json', data: JSON.stringify(target), suppressGlobalError: true});
            if (requestGeneration !== generation || attempt !== inspection) return;
            observed = data;
            if (data.installed) {
                field('engine').value = data.engine;
                fields();
                const version = data.engine === 'native' ? data.version : data.version.split(':').pop();
                installed.textContent = [text.installed, data.engine, version && `${text.version}: ${version}`, message(data.state)].filter(Boolean).join(' · ');
            } else installed.textContent = text.not_installed;
        } catch (response) {
            if (requestGeneration === generation && attempt === inspection) { installed.textContent = text.unknown; error(response); }
        } finally { if (requestGeneration === generation && attempt === inspection) busy(false); }
    }
    async function submit() {
        if (!canSubmit() || !form.reportValidity()) return;
        if (!options.local && !field('server_id').value) { toastr.error(text.local_systemd_required); return; }
        if (!action && field('engine').value !== 'native' && !field('version').value) {
            toastr.error(text.version_unavailable); return;
        }
        const requestGeneration = generation;
        const service = 'roxy-wi-' + field('component').value;
        const url = action ? `/admin/tools/action/${service}/${action}` : '/admin/tools/update/' + service;
        const dataToSend = action ? {server_id: Number(field('server_id').value) || null, engine: observed.engine} : payload();
        const started = action ? text.running : text.started;
        busy(true);
        try {
            const data = await jQuery.ajax({url, method: 'POST',
                contentType: 'application/json', data: JSON.stringify(dataToSend), suppressGlobalError: true});
            runInstallationTaskCheck(data.tasks_ids, started);
            if (requestGeneration !== generation) return;
            currentTask = data.tasks_ids[0];
            result.textContent = started;
        } catch (response) {
            if (requestGeneration === generation) { result.textContent = ''; error(response); }
        } finally { if (requestGeneration === generation) busy(false); }
    }
    const dialog = jQuery('#tool-install-dialog').removeAttr('hidden').hide().dialog({
        autoOpen: false, modal: true, resizable: false, width: Math.min(600, window.innerWidth - 24),
        classes: {'ui-dialog': 'rw-dialog-responsive tool-install-dialog'},
        open() {
            jQuery(this).find('select').selectmenu({width: '100%', appendTo: jQuery(this).dialog('widget')});
            jQuery(this).find('select').selectmenu('refresh');
            fields();
        },
        close() { generation++; form.reset(); },
        buttons: [
            {text: text.install, click: () => submit()},
            {text: text.close, click: () => dialog.dialog('close')}
        ]
    });
    async function open(component, selectedAction = null, actionLabel = '') {
        if (!Object.hasOwn(labels, component)) return;
        const requestGeneration = ++generation;
        try {
            if (requestGeneration !== generation) return;
            form.reset(); result.textContent = ''; installed.textContent = ''; currentTask = null;
            action = selectedAction;
            observed = null;
            document.getElementById('tool-install-state-db').open = false;
            field('component').value = component;
            field('server_id').replaceChildren(new Option(text.local, ''));
            field('server_id').firstElementChild.disabled = !options.local;
            for (const server of options.servers) field('server_id').add(new Option(server.name + ' · ' + server.address, server.id));
            if (!options.local && component !== 'keep_alive' && options.servers.length) field('server_id').value = options.servers[0].id;
            field('version').replaceChildren(...(options.versions[component] || []).map(value => new Option(value, value)));
            dialog.dialog('option', 'title', (action ? actionLabel : text.title) + ' · ' + labels[component]);
            dialog.dialog('widget').find('.ui-dialog-buttonpane button').first().text(action ? actionLabel : text.install);
            busy(false); dialog.dialog('open');
            await inspectServer();
        } catch (response) { if (requestGeneration === generation) error(response); }
    }
    form.addEventListener('submit', event => { event.preventDefault(); submit(); });
    jQuery(field('engine')).on('selectmenuchange', fields);
    jQuery(field('server_id')).on('selectmenuchange', inspectServer);
    document.addEventListener('roxywi:installation-finished', event => {
        const task = event.detail;
        if (task.service_name.startsWith('roxy-wi-')) loadServices();
        if (task.task_id === currentTask && dialog.dialog('isOpen')) {
            currentTask = null;
            result.textContent = message(task.status);
            inspectServer();
        }
    });
    document.addEventListener('click', event => {
        const button = event.target.closest('[data-tool-install], [data-tool-action]');
        if (!button) return;
        if (button.dataset.toolAction) open(button.dataset.component, button.dataset.toolAction, button.textContent.trim());
        else open(button.dataset.toolInstall);
    });
    window.RoxywiToolInstall = {open};
});
