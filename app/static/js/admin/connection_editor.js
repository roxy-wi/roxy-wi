/* Reapply the current filter when a profile or receiver is saved or removed. */
function initConnectionList(page, table) {
    const filter = page.querySelector('input[type="search"]');
    const empty = page.querySelector('.profile-empty');
    const noEntries = empty.textContent;

    function applyFilter() {
        const query = filter.value.trim().toLocaleLowerCase();
        let visible = 0;
        for (const row of table.rows) {
            row.hidden = !row.dataset.search.includes(query);
            if (!row.hidden) visible++;
        }
        empty.textContent = table.rows.length ? empty.dataset.noResults : noEntries;
        empty.hidden = visible > 0;
    }

    filter.addEventListener('input', applyFilter);
    return function renderRows(rows) {
        for (const row of rows) {
            row.dataset.search = Array.from(row.cells)
                .filter(cell => !cell.classList.contains('admin-actions-cell'))
                .map(cell => cell.textContent.trim()).join(' ').toLocaleLowerCase();
        }
        table.replaceChildren(...rows);
        applyFilter();
        if (window.FontAwesome) window.FontAwesome.dom.i2svg({node: table});
    };
}

/* Transport-specific inputs shared by connection profiles and inline audit receivers. */
function createConnectionEditor(form, provider) {
    'use strict';
    provider = provider || (() => null);
    const fields = form.elements;
    const tls = form.querySelector('.profile-tls');
    const secretFields = Array.from(form.querySelectorAll('[data-secret]'));
    const defaultPorts = {tcp_tls: 6514, tcp: 514, udp: 514};
    let previous;
    let configured;
    let unused = [];

    function load(settings = {}, saved = {}) {
        previous = settings;
        configured = saved;
        tls.open = false;
        for (const [name, value] of Object.entries(settings)) {
            if (fields[name]) fields[name].value = value;
        }
        updateFields();
    }

    function showField(name, visible) {
        fields[name].closest('.rw-form-field').hidden = !visible;
        fields[name].disabled = !visible;
    }

    function updateFields() {
        const spec = provider();
        const transport = fields.transport.value;
        const https = transport === 'https';
        const auth = https ? fields.auth.value : 'none';
        const secure = https || transport === 'tcp_tls';
        showField('host', !https);
        showField('port', !https);
        showField('url', https);
        showField('framing', !spec && (transport === 'tcp' || transport === 'tcp_tls'));
        showField('auth', !spec && https);
        showField('username', spec ? spec.username : auth === 'basic');
        showField('header_name', !spec && auth === 'api_key');
        if (fields.purpose) {
            fields.transport.disabled = Boolean(spec);
            fields.url.readOnly = Boolean(spec?.url);
        }
        tls.hidden = spec ? !spec.tls : !secure;

        const active = {
            password: spec ? spec.secret === 'password' : auth === 'basic',
            token: spec ? spec.secret === 'token' : auth === 'bearer' || auth === 'api_key',
            ca_pem: spec ? spec.tls : secure,
            client_cert_pem: spec ? spec.tls : secure,
            client_key_pem: spec ? spec.tls : secure
        };
        unused = [];
        for (const field of secretFields) {
            const key = field.dataset.secret;
            const clear = fields['clear_' + key];
            const saved = !!configured[key];
            if (saved && !active[key]) unused.push(key);
            field.hidden = !active[key];
            field.querySelector('[data-configured]').hidden = !saved;
            const requiredNative = spec?.secret === key;
            clear.parentElement.hidden = !saved || requiredNative;
            clear.disabled = !saved || !active[key] || requiredNative;
            fields[key].disabled = !active[key] || clear.checked;
            fields[key].required = !saved && (key === 'password' || key === 'token');
        }
        // Switching protocols must never silently erase a saved credential.
        const removal = fields.clear_unused;
        removal.disabled = unused.length === 0;
        removal.parentElement.hidden = removal.disabled;
        removal.parentElement.querySelector('strong').textContent = unused.map(key => fields[key].labels[0].textContent).join(', ');
        form.querySelector('.profile-hint').hidden = !Object.keys(configured).some(key => configured[key] && active[key]);
        tls.querySelector('summary span').hidden = !tls.querySelector('[data-configured]:not([hidden])');
    }

    form.addEventListener('change', event => {
        // Basic, Bearer and API key cannot be saved without their credential.
        if (!provider() && (event.target === fields.clear_password || event.target === fields.clear_token)) {
            fields.auth.value = 'none';
            fields.clear_unused.checked = true;
            event.target.checked = false;
            updateFields();
            fields.clear_unused.focus();
            return;
        }
        if (event.target === fields.transport) {
            const port = Number(fields.port.value);
            if ([6514, 514, 443].includes(port) && defaultPorts[fields.transport.value]) {
                fields.port.value = defaultPorts[fields.transport.value];
            }
        }
        if (event.target === fields.transport || event.target === fields.auth) {
            fields.clear_unused.checked = false;
        }
        if (event.target === fields.auth) {
            // Bearer and API key share the same control but not the same credentials.
            fields.token.value = '';
            fields.clear_token.checked = false;
        }
        if (event.target.tagName === 'SELECT' || event.target.type === 'checkbox') updateFields();
    });

    function payload() {
        const data = {
            transport: fields.transport.value,
            timeout: Number(fields.timeout.value), secrets: {},
            clear_secrets: fields.clear_unused.checked ? [...unused] : []
        };
        for (const key of ['host', 'port', 'url', 'framing', 'auth', 'username', 'header_name']) {
            if (!fields[key].disabled) data[key] = key === 'port' ? Number(fields[key].value) : fields[key].value;
        }
        // Older forms saved inactive identity fields. Dropping those on a rename
        // would force the user to replace otherwise unchanged credentials.
        if (previous?.transport === data.transport && previous.auth === (data.auth || 'none')) {
            for (const key of ['url', 'username', 'header_name']) {
                if (fields[key].disabled) data[key] = previous[key];
            }
        }
        for (const field of secretFields) {
            const key = field.dataset.secret;
            const clear = fields['clear_' + key];
            if (!clear.disabled && clear.checked) data.clear_secrets.push(key);
            if (!fields[key].disabled && fields[key].value) data.secrets[key] = fields[key].value;
        }
        return data;
    }

    return {load, payload};
}
