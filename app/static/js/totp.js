(function () {
    'use strict';
    const {t, countCodes, message} = window.roxywiMfaText;
    const request = window.roxywiSecurityRequest;
    function setup(container, data, submit) {
        container.find('img').attr('src', data.qr);
        container.find('[data-setup-secret]').val(data.secret);
        container.find('form').off('submit').on('submit', function (event) {event.preventDefault(); submit(container.find('[data-setup-code]').val());});
    }
    window.roxywiTotpEnrollment = function (initial, step, complete, failed, started) {
        return request('/auth/enrollment/start', 'POST', {challenge:initial.challenge}).then(function (data) {
            if (started) started();
            const panel = $('<div>').appendTo(step);
            $('<img>').attr('alt', t('qr')).appendTo(panel);
            $('<input data-setup-secret readonly>').appendTo($('<label>').text(t('setup_key')).appendTo(panel));
            const form = $('<form>').appendTo(panel);
            $('<input data-setup-code autocomplete="one-time-code" inputmode="numeric" maxlength="6" required>')
                .appendTo($('<label>').text(t('verification_code')).appendTo(form));
            $('<button type="submit">').text(t('confirm')).appendTo(form);
            setup(panel,data,code => request('/auth/enrollment/confirm','POST',{challenge:data.challenge,otp:code}).then(complete,failed));
        },failed);
    };
    $(function () {
        if (!$('#account-security').length) return;
        let challenge = '';
        function feedback(error) {if (error?.code === 'auth_cancelled') return; $('#security-feedback').text(message(error, 'request_failed'));}
        function clear() {challenge=''; $('#totp-setup').prop('hidden',true); $('#totp-qr').removeAttr('src'); $('#totp-secret,#totp-confirm-code').val('');}
        request('/auth/security','GET').then(function (status) {
            $('#totp-status').text(status.totp ? t('enabled') : t('not_configured'));
            $('#setup-totp').text(status.totp ? t('replace') : t('setup')); $('#remove-totp').prop('hidden',!status.totp);
        });
        window.roxywiBindSensitiveAction('#setup-totp', 'totp.setup', async token => {
            const data = await request('/auth/totp/setup', 'POST', {reauth_token: token});
            $('#security-feedback').empty();
            challenge = data.challenge;
            $('#totp-qr').attr('src', data.qr);
            $('#totp-secret').val(data.secret);
            $('#totp-setup').prop('hidden', false);
            $('#totp-confirm-code').trigger('focus');
        }, feedback);
        $('#cancel-totp').on('click',clear);
        $('#totp-confirm-form').on('submit',function (event) {
            event.preventDefault(); request('/auth/totp/confirm','POST',{challenge:challenge,otp:$('#totp-confirm-code').val()}).then(function (data) {
                clear(); $('#totp-status').text(t('enabled')); $('#setup-totp').text(t('replace')); $('#remove-totp').prop('hidden',false);
                $('#regenerate-recovery').prop('disabled',false); $('#recovery-count').text(countCodes(data.recovery_codes.length));
                window.roxywiSecurityCodes(data.recovery_codes);
            },feedback); $('#totp-confirm-code').val('');
        });
        window.roxywiBindSensitiveAction('#remove-totp', 'totp.remove', async token => {
            await request('/auth/totp', 'DELETE', {reauth_token: token});
            window.location = '/login';
        }, feedback);
    });
}());
