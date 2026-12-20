/* Persistent local authentication; credentials and one-use proofs stay in memory. */
(function () {
    'use strict';
    const dict = JSON.parse(document.getElementById('local-mfa-messages').textContent);
    const t = key => dict[key];
    const countCodes = count => t('unused_codes').replace('{count}', String(count));
    const message = (error, fallback) => error?.status === 503 ? t('audit_unavailable') : t(fallback);
    window.roxywiMfaText = {t, countCodes, message};
    function request(url, method, data) {
        return $.ajax({url: url, type: method, contentType: 'application/json', headers: {'X-CSRF-TOKEN': Cookies.get('csrf_access_token') || ''}, data: data ? JSON.stringify(data) : undefined});
    }
    window.roxywiSecurityRequest = request;
    window.roxywiSecurityCodes = function (codes, finished) {
        const dialog = $('<div class="security-recovery-dialog">');
        const discard = () => dialog.remove();
        $('<p>').text(t('save_once')).appendTo(dialog);
        $('<pre class="security-recovery">').text(codes.join('\n')).appendTo(dialog);
        window.addEventListener('pagehide', discard, {once: true});
        dialog.dialog({title: t('recovery_codes'), modal: true, width: Math.min(570, window.innerWidth - 24),
            classes: {'ui-dialog': 'rw-dialog-responsive'}, maxHeight: window.innerHeight - 24,
            close() {
                window.removeEventListener('pagehide', discard);
                discard();
                if (finished) finished();
            },
            buttons: [{text: t('codes_saved'), click: function () {dialog.dialog('close');}}]});
    };
    const proofLifetimeMs = 120000; // Matches the server's reauthentication challenge TTL.
    function reauthenticate(purpose, includeExpiry = false) {
        return new Promise(function (resolve, reject) {
            request('/auth/security', 'GET').then(function (status) {
                let done = false;
                const dialog = $('<form class="security-reauth">');
                let pending = false;
                const password = $('<input type="password" autocomplete="current-password" required>').attr('id', 'reauth-password');
                $('<label for="reauth-password">').text(t('password')).appendTo(dialog); password.appendTo(dialog);
                const otp = $('<input autocomplete="one-time-code">').attr('id', 'reauth-code');
                const totp = status.factors.includes('totp');
                const recovery = status.factors.length > 0 && status.recovery_remaining > 0;
                const passwordAllowed = !status.factors.length || totp || recovery;
                const passkey = typeof window.roxywiPasskeyReauthenticate === 'function' && status.factors.includes('passkeys');
                if (!passwordAllowed && !passkey) {
                    reject(new Error(t('auth_failed')));
                    return;
                }
                if (!passwordAllowed) dialog.empty();
                if (totp || recovery) {
                    const label = totp ? (recovery ? 'factor_code' : 'verification_code') : 'recovery_code';
                    $('<label for="reauth-code">').text(t(label)).appendTo(dialog);
                    otp.attr({required: true, spellcheck: 'false', autocapitalize: 'none'}).appendTo(dialog);
                }
                const error = $('<p role="alert" class="security-error">').appendTo(dialog);
                function finish(token, requestedAt) {
                    if (done) return;
                    done = true;
                    pending = false;
                    dialog.dialog('close');
                    resolve(includeExpiry ? {token, expiresAt: requestedAt + proofLifetimeMs} : token);
                }
                function failed(xhr) {
                    if (done) return;
                    pending = false;
                    error.text(message(xhr, 'auth_failed'));
                    password.val(''); otp.val('');
                    password.trigger('focus');
                }
                function submit(event) {
                    if (event) event.preventDefault();
                    if (!passwordAllowed || pending || !dialog[0].reportValidity()) return;
                    pending = true;
                    const value = String(otp.val() || '').trim();
                    const data = {purpose: purpose, password: password.val()};
                    data[value.replace(/-/g, '').length === 32 ? 'recovery_code' : 'otp'] = value;
                    const requestedAt = Date.now();
                    request('/auth/reauthenticate', 'POST', data).then(result => finish(result.reauth_token, requestedAt), failed);
                }
                dialog.on('submit', submit);
                const buttons = [{text: t('cancel'), click: () => dialog.dialog('close')}];
                if (passwordAllowed) buttons.unshift({text: t('verify'), click: submit});
                if (passkey) {
                    buttons.unshift({text: t('use_passkey'), click: () => {
                        if (pending) return;
                        pending = true;
                        const requestedAt = Date.now();
                        Promise.resolve().then(() => window.roxywiPasskeyReauthenticate(purpose))
                            .then(token => finish(token, requestedAt), failed);
                    }});
                }
                function discard() {
                    pending = false;
                    dialog.dialog('close');
                }
                window.addEventListener('pagehide', discard, {once: true});
                dialog.dialog({title: t('verify_identity'), modal: true, width: Math.min(440, window.innerWidth - 24), buttons: buttons,
                    classes: {'ui-dialog': 'rw-dialog-responsive security-confirm-dialog'},
                    beforeClose: () => !pending,
                    close() {
                        window.removeEventListener('pagehide', discard);
                        password.val(''); otp.val('');
                        dialog.remove();
                        if (!done) reject(Object.assign(new Error(), {code: 'auth_cancelled'}));
                        done = true;
                    }});
            }, reject);
        });
    }
    window.roxywiReauthenticate = reauthenticate;
    // The audit transaction rolls back proof consumption on a retryable failure.
    function retrySensitiveAction(purpose, operation) {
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
                    const issued = await reauthenticate(purpose, true);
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
                if (error?.status === 503) {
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
    window.roxywiBindSensitiveAction = function (selector, purpose, operation, feedback, validate) {
        const run = retrySensitiveAction(purpose, operation);
        $(selector).on('click', async function () {
            if (this.disabled || (validate && !validate())) return;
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
        $('#auth').hide();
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
            const passkey = typeof window.roxywiPasskeyEnrollment === 'function';
            if (totp && passkey) {
                const choices = $('<div>').appendTo(step);
                $('<button type="button">').text(t('setup')).appendTo(choices).on('click', function () {choices.remove(); window.roxywiTotpEnrollment(initial, step, complete, failed);});
                $('<button type="button">').text(t('setup_passkey')).appendTo(choices).on('click', function () {choices.remove(); window.roxywiPasskeyEnrollment(initial, step, complete, failed);});
            } else if (totp) window.roxywiTotpEnrollment(initial, step, complete, failed);
            else if (passkey) window.roxywiPasskeyEnrollment(initial, step, complete, failed);
            return;
        }
        prompt.text(t('login_prompt'));
        const form = $('<form>');
        const input = $('<input id="login-verification-code" autocomplete="one-time-code" autocapitalize="none" spellcheck="false" required>')
            .attr('aria-label', t('factor_code')).appendTo(form);
        $('<button type="submit" class="rw-button rw-button-primary">').text(t('verify_login')).appendTo(form);
        form.on('submit', function (event) {
            event.preventDefault(); const value = String(input.val()).trim();
            const data = {challenge: initial.challenge};
            data[value.replace(/-/g, '').length === 32 ? 'recovery_code' : 'otp'] = value;
            request('/auth/login/complete', 'POST', data).then(complete, failed); input.val('');
        });
        if (initial.methods.includes('totp')) form.appendTo(step);
        if (typeof window.roxywiPasskeyContinueLogin === 'function' && initial.methods.includes('passkeys')) {
            $('<button type="button">').text(t('use_passkey')).appendTo(step).on('click', () => window.roxywiPasskeyContinueLogin(initial).then(complete, failed));
            if (!initial.methods.includes('totp')) form.appendTo(step); // Recovery remains available.
        }
        $('<a href="/login">').text(t('restart')).appendTo(step);
        input.trigger('focus');
    };
    function feedback(error) {
        if (error?.code !== 'auth_cancelled') $('#security-feedback').text(message(error, 'request_failed'));
    }

    function showPolicy(status) {
        if (!status.admin || !status.local_account || status.enrollment_required) return;
        const policy = $('#mfa-policy');
        const grace = document.getElementById('mfa-grace');
        const save = $('#save-mfa-policy');
        const needsFactor = !status.factors.length;
        const update = () => {
            const required = policy.val() !== 'off';
            grace.disabled = !required;
            save.button('option', 'disabled', required ? needsFactor : status.policy === 'off');
            $('#policy-enroll').prop('hidden', !needsFactor);
        };
        $('#security-policy').prop('hidden', false);
        policy.val(status.policy).on('change selectmenuchange', update);
        if (policy.selectmenu('instance')) policy.selectmenu('refresh');
        update();
        window.roxywiBindSensitiveAction('#save-mfa-policy', 'policy.update', async token => {
            await request('/auth/policy', 'POST', {
                reauth_token: token, mode: policy.val(), grace_days: grace.disabled ? 7 : Number(grace.value)
            });
            window.location = '/login';
        }, feedback, () => grace.disabled || grace.reportValidity());
    }

    $(function () {
        const policy = document.getElementById('security-policy');
        if (!policy && !document.getElementById('regenerate-recovery')) return;
        request('/auth/security', 'GET').then(status => {
            if (policy) {
                showPolicy(status);
                return;
            }
            if (status.enrollment_required) $('#security-feedback').text(t('required_mfa'));
            $('#recovery-count').text(countCodes(status.recovery_remaining));
            $('#regenerate-recovery').button('option', 'disabled', !status.factors.length);
            $('#recovery-help').text(t(status.factors.length ? 'recovery_offline' : 'recovery_disabled'));
            window.roxywiBindSensitiveAction('#regenerate-recovery', 'recovery.regenerate', async token => {
                const data = await request('/auth/recovery-codes', 'POST', {reauth_token: token});
                $('#security-feedback').empty();
                window.roxywiSecurityCodes(data.recovery_codes);
                $('#recovery-count').text(countCodes(data.recovery_codes.length));
            }, feedback);
            if (window.roxywiInitTotp) window.roxywiInitTotp(status);
        }, error => {
            if (policy) $(policy).before($('<p role="alert">').text(message(error, 'request_failed')));
            else {
                $('#totp-status, #recovery-count').empty();
                feedback(error);
            }
        });
    });
}());
