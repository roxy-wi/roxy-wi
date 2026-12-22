const openSettingSections = new Set();

function showSettingSection(section, expanded) {
    const button = section.querySelector('.settings-toggle');
    if (button.getAttribute('aria-expanded') === String(expanded)) return;
    button.setAttribute('aria-expanded', String(expanded));
    button.classList.toggle('minus-after', expanded);
    button.classList.toggle('plus-after', !expanded);
    document.getElementById(button.getAttribute('aria-controls')).hidden = !expanded;
    renderIcons(button.parentElement);
}

function filterSettings() {
    const query = document.getElementById('settings-filter').value.trim().toLowerCase();
    const sections = document.querySelectorAll('#settings-sections .settings-section:not([data-pending])');
    let total = 0;
    for (const section of sections) {
        const name = section.querySelector('.settings-toggle span').textContent;
        const rows = section.querySelectorAll('.setting-row');
        const matchesText = row => row.querySelector('.setting-info').textContent.toLowerCase().includes(query);
        // The policy is confirmed as a whole. Keep both inputs visible when either matches.
        const showAll = (section.dataset.section + ' ' + name).toLowerCase().includes(query)
            || (section.id === 'security-policy' && Array.from(rows).some(matchesText));
        let matches = 0;
        for (const row of rows) {
            // Search labels and descriptions only, never the contents of a field.
            row.hidden = !showAll && !matchesText(row);
            if (!row.hidden) matches++;
        }
        total += matches;
        section.hidden = !matches;
        section.querySelector('.settings-count').textContent = matches;
        showSettingSection(section, query ? matches > 0 : openSettingSections.has(section.dataset.section));
    }
    document.getElementById('settings-empty').hidden = !sections.length || total > 0;
}

function loadSettings() {
    const panel = $('#admin-general-settings');
    const refresh = $('#settings-refresh');
    if (!refresh.length || refresh.prop('disabled')) return;
    const status = document.getElementById('settings-status');
    refresh.button({disabled: true});
    panel.attr('aria-busy', 'true').prop('inert', true);
    status.classList.remove('admin-error');
    status.textContent = status.dataset.loading;

    function showError() {
        status.classList.add('admin-error');
        status.textContent = status.dataset.error;
    }

    $.ajax({
        url: '/admin/settings',
        suppressGlobalError: true,
        success(data) {
            const settings = $($.parseHTML(data)).filter('#admin-settings-table');
            if (!settings.length) {
                showError();
                return;
            }
            panel.find('#time_zone.select2-hidden-accessible').select2('destroy');
            panel.empty().append(settings);
            panel.find('#time_zone').select2({width: '100%', dropdownParent: panel});
            panel.find('.setting-control > input, .setting-control > select').each(function () {
                if (this.type !== 'password') this.dataset.saved = settingValue(this);
            });
            filterSettings();
            renderIcons(panel[0]);
            status.textContent = '';
        },
        error: showError,
        complete() {
            panel.removeAttr('aria-busy').prop('inert', false);
            refresh.button('enable');
        }
    });
}

function settingValue(field) {
    return field.type === 'checkbox' ? String(Number(field.checked)) : field.value;
}

function saveSetting() {
    const field = this;
    const value = settingValue(field);
    if (field.disabled || !field.reportValidity()) return;
    const section = field.closest('.settings-section').dataset.section;
    const messages = document.getElementById('admin-general-settings').dataset;
    const result = field.closest('.setting-row').querySelector('.setting-result');
    const refresh = $('#settings-refresh').button('disable');
    field.disabled = true;
    result.textContent = '';

    function showError() {
        if (field.type === 'checkbox') {
            field.checked = field.dataset.saved === '1';
        } else {
            field.value = field.dataset.saved ?? '';
            if (field.tagName === 'SELECT') $(field).trigger('change.select2');
        }
        result.classList.add('admin-error');
        result.textContent = messages.failed;
    }

    $.ajax({
        url: '/admin/settings/' + encodeURIComponent(section),
        type: 'POST',
        contentType: 'application/json; charset=utf-8',
        data: JSON.stringify({param: field.id, value}),
        suppressGlobalError: true,
        success(data) {
            if (data?.status !== 'Ok') {
                showError();
                return;
            }
            if (field.type === 'password') {
                field.value = '';
                field.placeholder = value ? '******' : '';
            } else {
                field.dataset.saved = value;
            }
            result.classList.remove('admin-error');
            result.textContent = messages.saved;
        },
        error: showError,
        complete() {
            field.disabled = false;
            if (!document.querySelector('#admin-general-settings .setting-control :disabled')) refresh.button('enable');
        }
    });
}

$(function () {
    const panel = $('#admin-general-settings');
    const policy = $('#security-policy');
    initAdminEditorSelects(policy);
    policy.on('policyready', filterSettings);
    $('#settings-filter').on('input', filterSettings);
    $('#settings-refresh').on('click', loadSettings);
    $('#settings-sections').on('click', '.settings-toggle', function () {
        const section = this.closest('.settings-section');
        const expand = this.getAttribute('aria-expanded') !== 'true';
        if (!$('#settings-filter').val().trim()) {
            if (expand) openSettingSections.add(section.dataset.section);
            else openSettingSections.delete(section.dataset.section);
        }
        showSettingSection(section, expand);
    });
    panel.on('change', '.setting-control input, .setting-control select', saveSetting);
    panel.on('input', '.setting-control input', function () {
        this.closest('.setting-row').querySelector('.setting-result').textContent = '';
    });
});
