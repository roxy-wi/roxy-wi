/* Persistent local authentication; credentials and one-use proofs stay in memory. */
(function () {
    'use strict';
    const dict = JSON.parse(document.getElementById('local-mfa-messages').textContent);
    const t = key => dict[key];
    const countCodes = count => t('unused_codes').replace('{count}', String(count));
    const message = (error, fallback) => ['passkey_invalid_name', 'passkey_saved_sign_in'].includes(error?.code) ? t(error.code)
        : error?.code === 'passkey_storage' ? t('passkey_storage')
        : error?.code === 'passkey_cancelled' ? t('passkey_cancelled') : error?.status === 503 ? t('audit_unavailable') : t(fallback);
    window.roxywiMfaText = {t, countCodes, message};
    function request(url, method, data) {
        return $.ajax({url: url, type: method, contentType: 'application/json', headers: {'X-CSRF-TOKEN': Cookies.get('csrf_access_token') || ''}, data: data ? JSON.stringify(data) : undefined});
    }
    window.roxywiSecurityRequest = request;
    window.roxywiSecurityCodes = function (codes, finished) {
        const dialog = $('<div class="security-recovery-dialog">');
        $('<p>').text(t('save_once')).appendTo(dialog);
        $('<pre class="security-recovery">').text(codes.join('\n')).appendTo(dialog);
        dialog.dialog({title: t('recovery_codes'), modal: true, width: Math.min(570, window.innerWidth - 24),
            close: function () {dialog.remove(); if (finished) finished();},
            buttons: [{text: t('codes_saved'), click: function () {dialog.dialog('close');}}]});
    };
    const proofLifetimeMs = 120000; // Matches the server's reauthentication challenge TTL.
    function reauthenticate(purpose, includeExpiry = false, action = {}) {
        return new Promise(function (resolve, reject) {
            request('/auth/security', 'GET').then(function (status) {
                let done = false, busy = false;
                const dialog = $('<form class="security-reauth">');
                const password = $('<input type="password" autocomplete="current-password" required>').attr('id', 'reauth-password');
                $('<label for="reauth-password">').text(t('password')).appendTo(dialog); password.appendTo(dialog);
                const otp = $('<input autocomplete="one-time-code">').attr('id', 'reauth-code');
                if (status.factors.length) {
                    $('<label for="reauth-code">').text(t('factor_code')).appendTo(dialog); otp.appendTo(dialog);
                }
                const error = $('<p role="alert" class="security-error">').appendTo(dialog);
                function finish(token, requestedAt) {
                    done = true;
                    dialog.dialog('close');
                    resolve(includeExpiry ? {token, expiresAt: requestedAt + proofLifetimeMs} : token);
                }
                function setBusy(value) {
                    busy = value;
                    const widget = dialog.dialog('widget');
                    widget.find('button, input').prop('disabled', value);
                }
                function failed(xhr) {
                    error.text(message(xhr, 'auth_failed'));
                    if (xhr?.status !== 0) {password.val(''); otp.val('');}
                    setBusy(false);
                }
                async function submit(event) {
                    if (event) event.preventDefault();
                    if (busy) return;
                    const value = String(otp.val() || '').trim();
                    const data = {purpose, password: password.val(), ...action};
                    data[value.replace(/-/g, '').length === 32 ? 'recovery_code' : 'otp'] = value;
                    const requestedAt = Date.now();
                    setBusy(true);
                    try {
                        let result;
                        try {
                            result = await request('/auth/reauthenticate', 'POST', data);
                        } catch (xhr) {
                            if (xhr?.status !== 0 || !action.operation_id) throw xhr;
                            // Only ask whether this exact operation has a proof.
                            try {
                                result = await request('/auth/reauthenticate', 'POST', {purpose, ...action, resume: true});
                            } catch (_) {throw xhr;}
                        }
                        finish(result.reauth_token, Math.min(requestedAt,
                            Date.now() - proofLifetimeMs + (result.expires_in ?? 120) * 1000));
                    } catch (xhr) {failed(xhr);}
                }
                dialog.on('submit', submit);
                const buttons = [{text: t('verify'), click: submit}, {text: t('cancel'), click: () => dialog.dialog('close')}];
                if (typeof window.roxywiPasskeyReauthenticate === 'function' && status.factors.includes('passkeys')) {
                    buttons.unshift({text: t('use_passkey'), click: () => {
                        if (busy) return;
                        const requestedAt = Date.now();
                        setBusy(true);
                        window.roxywiPasskeyReauthenticate(purpose, action).then(token => finish(token, requestedAt), failed);
                    }});
                }
                dialog.dialog({title: t('verify_identity'), modal: true, width: Math.min(440, window.innerWidth - 24), buttons: buttons,
                    beforeClose: () => !busy || done,
            close: function () {password.val(''); otp.val(''); dialog.remove(); if (!done) reject(Object.assign(new Error(), {code: 'auth_cancelled'}));}});
            }, reject);
        });
    }
    window.roxywiReauthenticate = reauthenticate;
    // The audit transaction rolls back proof consumption on a retryable failure.
    function retrySensitiveAction(purpose, operation, action = null) {
        let proof, generation = 0;
        function forget() {
            if (proof) clearTimeout(proof.timer);
            proof = null;
        }
        window.addEventListener('pagehide', () => {generation++; forget();});
        return async function () {
            const page = generation;
            try {
                if (proof && Date.now() >= proof.expiresAt) forget();
                if (!proof) {
                    const parameters = action ? await action() : undefined;
                    const issued = await reauthenticate(purpose, true, parameters);
                    if (page !== generation) return;
                    const remaining = issued.expiresAt - Date.now();
                    if (remaining > 0) proof = {...issued, timer: setTimeout(forget, remaining)};
                    await operation(issued.token);
                } else {
                    await operation(proof.token);
                }
                forget();
            } catch (error) {
                if (page !== generation) return;
                if (error?.status === 503 || (action && (error?.status === 0 || error?.uncertain))) {
                    try {
                        const status = await request('/auth/security', 'GET');
                        $('#recovery-count').text(countCodes(status.recovery_remaining));
                    } catch (_) {
                        $('#recovery-count').empty();
                    }
                } else {
                    forget();
                }
                throw error;
            }
        };
    }
    window.roxywiRetrySensitiveAction = retrySensitiveAction;
    window.roxywiBindSensitiveAction = function (selector, purpose, operation, feedback, action) {
        const run = retrySensitiveAction(purpose, operation, action);
        $(selector).on('click', async function () {
            const button = $(this).prop('disabled', true);
            try {
                await run();
            } catch (error) {
                feedback(error);
            } finally {
                button.prop('disabled', false);
            }
        });
    };
    window.roxywiLocalLogin = function (initial) {
        $('#pass').val('');
        $('#auth, #passkey-login').hide();
        $('#passkey-status').empty();
        $('#local-auth-step').remove();
        const step = $('<div id="local-auth-step">').appendTo('.login-auth-column');
        const prompt = $('<p role="status">').appendTo(step);
        const error = $('<p role="alert" class="security-error">').appendTo(step);
        function failed(xhr) {error.text(message(xhr, 'login_failed'));}
        function complete(result) {
            const proceed = () => {sessionStorage.removeItem('check-service'); window.location.replace(result.next_url);};
            if (result.recovery_codes) window.roxywiSecurityCodes(result.recovery_codes, proceed); else proceed();
        }
        if (initial.status === 'enrollment_required') {
            prompt.text(t('required_enrollment'));
            const totp = typeof window.roxywiTotpEnrollment === 'function';
            const passkey = typeof window.roxywiPasskeyEnrollment === 'function' && $('#passkey-login').length;
            if (totp && passkey) {
                const choices = $('<div>').appendTo(step);
                $('<button type="button">').text(t('setup')).appendTo(choices).on('click', async () => {
                    choices.find('button').prop('disabled', true);
                    error.empty();
                    try {
                        await window.roxywiTotpEnrollment(initial, step, complete, failed, () => {
                            clearPasskey();
                            choices.remove();
                        });
                    } finally {
                        choices.find('button').prop('disabled', false);
                    }
                });
                const clearPasskey = window.roxywiPasskeyEnrollment(initial, choices, complete, failed);
            } else if (totp) window.roxywiTotpEnrollment(initial, step, complete, failed);
            else if (passkey) window.roxywiPasskeyEnrollment(initial, step, complete, failed);
            $('<a href="/login">').text(t('restart')).appendTo(step).css({display:'block', marginTop:'16px'});
            return;
        }
        prompt.text(t('login_prompt'));
        const form = $('<form>');
        const input = $('<input id="login-verification-code" autocomplete="one-time-code" required>').attr('aria-label', t('factor_code')).appendTo(form);
        $('<button type="submit">').text(t('verify_login')).appendTo(form);
        form.on('submit', function (event) {
            event.preventDefault(); const value = String(input.val()).trim();
            const data = {challenge: initial.challenge};
            data[value.replace(/-/g, '').length === 32 ? 'recovery_code' : 'otp'] = value;
            request('/auth/login/complete', 'POST', data).then(complete, failed); input.val('');
        });
        form.appendTo(step); // Recovery remains available even if a provider is unconfigured.
        if ($('#passkey-login').length && typeof window.roxywiPasskeyContinueLogin === 'function' && initial.methods.includes('passkeys')) {
            $('<button type="button">').text(t('use_passkey')).appendTo(step).on('click', function () {
                const button = $(this).prop('disabled', true);
                window.roxywiPasskeyContinueLogin(initial).then(complete, failed).finally(() => button.prop('disabled', false));
            });
        }
        $('<a href="/login">').text(t('restart')).appendTo(step).css({display:'block', marginTop:'16px'});
        input.trigger('focus');
    };
    $(function () {
        if (!$('#account-security').length) return;
        const policy = $('#mfa-policy');
        let savedPolicy;
        function showSavedPolicy() {
            policy.val(savedPolicy);
            if ($.fn.selectmenu && policy.selectmenu('instance')) policy.selectmenu('refresh');
        }
        request('/auth/security', 'GET').then(function (status) {
            $('#recovery-count').text(countCodes(status.recovery_remaining));
            $('#regenerate-recovery').prop('disabled', !status.factors.length);
            $('#security-policy').prop('hidden', !status.admin || status.enrollment_required);
            if (status.enrollment_required) $('#security-feedback').text(t('required_mfa'));
            savedPolicy = status.policy;
            showSavedPolicy();
        });
        function feedback(error) {if (error?.code === 'auth_cancelled') return; $('#security-feedback').text(message(error, 'request_failed'));}
        window.roxywiBindSensitiveAction('#regenerate-recovery', 'recovery.regenerate', async token => {
            const data = await request('/auth/recovery-codes', 'POST', {reauth_token: token});
            $('#security-feedback').empty();
            window.roxywiSecurityCodes(data.recovery_codes);
            $('#recovery-count').text(countCodes(data.recovery_codes.length));
        }, feedback);
        window.roxywiBindSensitiveAction('#save-mfa-policy', 'policy.update', async token => {
            await request('/auth/policy', 'POST', {
                reauth_token: token, mode: policy.val(), grace_days: $('#mfa-grace').val()
            });
            window.location = '/login';
        }, feedback);
    });
}());
