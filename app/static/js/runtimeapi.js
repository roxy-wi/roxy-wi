$(function () {
    'use strict';
    const root = document.getElementById('runtime-console');
    const labels = JSON.parse(root.dataset.labels);
    const fields = JSON.parse(root.dataset.fields);
    const el = id => document.getElementById(id);
    const server = el('serv');
    const input = el('runtime-command');
    const raw = el('ajaxruntime');
    const details = el('runtime-details');
    const tableBox = el('runtime-table');
    let catalog = {};
    let generation = 0;
    let running = false;

    function ready() {
        $('#runtime-run').button('option', 'disabled', running || !hasServer() || !input.value.trim());
    }

    function hasServer() {
        return server.selectedIndex >= 0 && !server.options[server.selectedIndex].disabled;
    }

    function resetResult() {
        tableBox.replaceChildren();
        details.open = false;
        details.hidden = true;
        raw.hidden = true;
        raw.textContent = '';
        el('runtime-error').hidden = true;
        el('runtime-status').textContent = '';
    }

    function errorText(xhr) {
        const body = xhr.responseJSON || {};
        const message = labels[body.code] || ({401: labels.access, 403: labels.access})[xhr.status] || labels.request_failed;
        return body.detail ? message + '\n' + body.detail : message;
    }

    function catalogFor(kind) {
        if (!catalog[kind]) {
            const current = generation;
            const request = $.ajax({
                url: '/runtimeapi/suggestions/' + encodeURIComponent(server.value),
                data: {kind}, dataType: 'json', suppressGlobalError: true
            });
            catalog[kind] = request;
            request.done(() => {
                if (current === generation) el('runtime-hint').textContent = '';
            }).fail(xhr => {
                if (current !== generation || xhr.statusText === 'abort') return;
                el('runtime-hint').textContent = labels.hints_failed + ' ' + errorText(xhr);
                delete catalog[kind];
            });
        }
        return catalog[kind];
    }

    // Only complete the target argument. Later arguments retain their original meaning.
    const targetFor = new Map([
        ['show servers state', 'backend'], ['show servers conn', 'backend'],
        ['enable frontend', 'frontend'], ['disable frontend', 'frontend'],
        ['shutdown frontend', 'frontend'], ['set maxconn frontend', 'frontend'],
        ['set server', 'server'], ['enable server', 'server'], ['disable server', 'server'],
        ['del server', 'server'], ['get weight', 'server'], ['set weight', 'server'],
        ['set maxconn server', 'server'], ['shutdown sessions server', 'server'],
        ['enable health', 'server'], ['disable health', 'server'],
        ['enable agent', 'server'], ['disable agent', 'server']
    ]);
    $(input).autocomplete({
        appendTo: root, minLength: 0, delay: 120,
        source(request, respond) {
            if (!hasServer()) return respond([]);
            const term = request.term.trimStart();
            const current = generation;
            const words = term.split(/\s+/);
            const fragment = words.pop();
            const target = targetFor.get(words.join(' '));
            const prefix = term.slice(0, term.length - fragment.length);
            catalogFor(target ? 'objects' : 'commands').done(data => {
                if (generation !== current || input.value !== request.term) return respond([]);
                const options = target
                    ? data.suggestions[target].filter(name => name.startsWith(fragment)).map(name => ({
                        label: name, value: prefix + name
                    }))
                    : data.suggestions.filter(item => item.value.startsWith(term.trimEnd())).map(item => ({
                        label: item.label, value: item.value + (item.label === item.value ? '' : ' ')
                    }));
                respond(options.slice(0, 40));
            }).fail(() => respond([]));
        },
        focus: () => false,
        select(event, ui) {
            input.value = ui.item.value;
            ready();
            if (input.value.endsWith(' ')) setTimeout(() => $(input).autocomplete('search'), 0);
            return false;
        }
    });
    $(input).on('focus', () => {
        if (hasServer() && !input.value) $(input).autocomplete('search', '');
    });

    $(server).on('change selectmenuchange', () => {
        generation++;
        Object.values(catalog).forEach(req => req.abort());
        catalog = {};
        $(input).autocomplete('close');
        resetResult();
        el('runtime-hint').textContent = '';
        if (hasServer()) catalogFor('commands');
        ready();
    });
    input.addEventListener('input', ready);

    function renderResult(data) {
        const table = data.table;
        raw.textContent = data.output;
        if (!data.output.trim()) {
            el('runtime-status').textContent = labels.completed;
            return;
        }
        raw.hidden = false;
        if (!table) {
            root.insertBefore(raw, details);
            return;
        }
        const grid = document.createElement('table');
        const head = grid.createTHead().insertRow();
        (table.columns.length ? table.columns : [labels.field, labels.value]).forEach(column => {
            const th = document.createElement('th');
            th.scope = 'col';
            th.textContent = fields[column] || column;
            head.append(th);
        });
        const body = grid.createTBody();
        table.rows.forEach(values => {
            const row = body.insertRow();
            values.forEach(value => { row.insertCell().textContent = value; });
        });
        tableBox.append(grid);
        if (table.total > table.rows.length) {
            el('runtime-status').textContent = labels.rows.replace('{shown}', table.rows.length).replace('{total}', table.total);
        }
        details.append(raw);
        details.hidden = false;
    }

    $('#runtimeapiform').on('submit', event => {
        event.preventDefault();
        if (!hasServer() || !input.value.trim() || running) return;
        $(input).autocomplete('close');
        const current = generation;
        const command = input.value;
        running = true;
        ready();
        resetResult();
        el('runtime-status').textContent = labels.running;
        $.ajax({
            url: '/runtimeapi/action/' + encodeURIComponent(server.value),
            method: 'POST', contentType: 'application/json', dataType: 'json', suppressGlobalError: true,
            data: JSON.stringify({command})
        }).done(data => {
            if (current !== generation) return;
            el('runtime-status').textContent = '';
            renderResult(data);
        }).fail(xhr => {
            if (current !== generation) return;
            el('runtime-status').textContent = '';
            el('runtime-error').textContent = errorText(xhr);
            el('runtime-error').hidden = false;
        }).always(() => {
            if (current === generation && catalog.objects && /^(?:add|del)\s+server\b/.test(command.trim())) {
                catalog.objects.abort();
                delete catalog.objects;
            }
            running = false;
            ready();
        });
    });
    ready();
});
