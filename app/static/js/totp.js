(function () {
    'use strict';
    const {t, countCodes, message} = window.roxywiMfaText;
    const request = window.roxywiSecurityRequest;
    function setup(container, data, submit) {
        container.find('img').attr('src', data.qr);
        container.find('[data-setup-secret]').val(data.secret);
        container.find('form').off('submit').on('submit', function (event) {event.preventDefault(); submit(container.find('[data-setup-code]').val());});
    }
    window.roxywiTotpEnrollment = function (initial, step, complete, failed, started, resumeOnly = false) {
        return request('/auth/enrollment/start', 'POST', {challenge:initial.challenge, resume_only:resumeOnly}).then(function (data) {
            if (data.status === 'not_started') return false;
            if (started) started();
            const panel = $('<div>').appendTo(step);
            $('<img>').attr('alt', t('qr')).appendTo(panel);
            $('<input data-setup-secret readonly>').appendTo($('<label>').text(t('setup_key')).appendTo(panel));
            const form = $('<form>').appendTo(panel);
            $('<input data-setup-code autocomplete="one-time-code" inputmode="numeric" maxlength="6" required>')
                .appendTo($('<label>').text(t('verification_code')).appendTo(form));
            $('<button type="submit" class="rw-button rw-button-primary">').text(t('confirm')).appendTo(form);
            setup(panel,data,code => request('/auth/enrollment/confirm','POST',{challenge:data.challenge,otp:code}).then(complete,failed));
            return true;
        },failed);
    };
    window.roxywiInitTotp = function (status) {
        let challenge = '';
        const confirm = $('#totp-confirm-form [type="submit"]');
        const cancel = $('#cancel-totp');
        const setup = $('#setup-totp');
        const remove = $('#remove-totp');
        const otherFactor = status.factors.some(factor => factor !== 'totp');

        function feedback(error) {
            if (error?.code !== 'auth_cancelled') $('#security-feedback').text(message(error, 'request_failed'));
        }

        function render(enabled) {
            $('#totp-status').text(t(enabled ? 'enabled' : 'not_configured'))
                .toggleClass('rw-status-running', enabled).toggleClass('rw-status-stale', !enabled);
            setup.text(t(enabled ? 'replace' : 'setup')).button('enable');
            const required = enabled && status.mfa_required && !otherFactor;
            remove.prop('hidden', !enabled || required);
            $('#totp-help').text(t(required ? 'required_factor' : 'authenticator_intro'));
        }

        function clear() {
            challenge = '';
            $('#totp-setup').prop('hidden', true);
            $('#totp-qr').removeAttr('src');
            $('#totp-secret,#totp-confirm-code').val('');
            setup.closest('.security-actions').prop('hidden', false);
        }

        render(status.totp);
        window.roxywiBindSensitiveAction('#setup-totp', 'totp.setup', async token => {
            const data = await request('/auth/totp/setup', 'POST', {reauth_token: token});
            $('#security-feedback').empty();
            challenge = data.challenge;
            setup.closest('.security-actions').prop('hidden', true);
            $('#totp-qr').attr('src', data.qr);
            $('#totp-secret').val(data.secret);
            $('#totp-setup').prop('hidden', false);
            $('#totp-confirm-code').trigger('focus');
        }, feedback);
        cancel.on('click', clear);
        window.addEventListener('pagehide', clear);
        $('#totp-confirm-form').on('submit', async function (event) {
            event.preventDefault();
            if (!challenge || confirm.prop('disabled')) return;
            const code = $('#totp-confirm-code').val();
            $('#totp-confirm-code').val('');
            confirm.add(cancel).prop('disabled', true);
            try {
                const data = await request('/auth/totp/confirm', 'POST', {challenge, otp: code});
                clear();
                render(true);
                $('#security-login-method').text(t('method_totp'));
                $('#security-feedback').empty();
                $('#regenerate-recovery').button('enable');
                $('#recovery-help').text(t('recovery_offline'));
                $('#recovery-count').text(countCodes(data.recovery_codes.length));
                window.roxywiSecurityCodes(data.recovery_codes);
            } catch (error) {
                feedback(error);
            } finally {
                confirm.add(cancel).prop('disabled', false);
            }
        });
        window.roxywiBindSensitiveAction('#remove-totp', 'totp.remove', async token => {
            await request('/auth/totp', 'DELETE', {reauth_token: token});
            window.location = '/login';
        }, feedback);
    };
}());
