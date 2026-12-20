/* Save membership changes before applying browser preferences. */
(() => {
    'use strict';
    const form = document.getElementById('user-settings-form');
    const {group, language, theme, alerts} = form.elements;
    const status = form.querySelector('[role="status"]');
    const currentGroup = group.value;
    const savedKey = 'user-settings-saved';

    theme.value = localStorage.getItem('theme') === 'dark' ? 'dark' : 'light';
    theme.selectedOptions[0].defaultSelected = true;
    alerts.defaultChecked = localStorage.getItem('disabled_alert') !== '1';

    if (sessionStorage.getItem(savedKey)) {
        sessionStorage.removeItem(savedKey);
        status.textContent = form.dataset.saved;
    }

    function clearStatus() {
        status.textContent = '';
        status.classList.remove('settings-error');
    }

    form.addEventListener('change', clearStatus);
    form.addEventListener('reset', clearStatus);
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (form.getAttribute('aria-busy') === 'true') return;
        clearStatus();
        form.setAttribute('aria-busy', 'true');
        for (const control of form.elements) control.disabled = true;
        try {
            if (group.value !== currentGroup) {
                const result = await $.ajax({
                    url: '/user/' + form.dataset.userId + '/groups/' + group.value,
                    type: 'PATCH',
                    dataType: 'json',
                    suppressGlobalError: true
                });
                if (result.status !== 'Ok') throw new Error(form.dataset.failed);
            }
            if (alerts.checked) localStorage.removeItem('disabled_alert');
            else localStorage.setItem('disabled_alert', '1');
            localStorage.setItem('theme', theme.value);
            Cookies.set('lang', language.value, {expires: 365, path: '/', secure: true});
            sessionStorage.setItem(savedKey, '1');
            window.location.reload();
        } catch {
            status.textContent = form.dataset.failed;
            status.classList.add('settings-error');
            for (const control of form.elements) control.disabled = false;
            form.setAttribute('aria-busy', 'false');
        }
    });
})();
