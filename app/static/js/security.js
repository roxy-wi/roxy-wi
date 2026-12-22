/* Persistent local authentication; credentials and one-use proofs stay in memory. */
(function () {
    'use strict';
    const dict = JSON.parse(document.getElementById('local-mfa-messages').textContent);
    const t = key => dict[key];
    const countCodes = count => t('unused_codes').replace('{count}', String(count));
    const message = (error, fallback) => ['passkey_invalid_name', 'passkey_saved_sign_in', 'passkey_added'].includes(error?.code) ? t(error.code)
        : error?.code === 'passkey_storage' ? t('passkey_storage')
        : error?.code === 'passkey_cancelled' ? t('passkey_cancelled') : error?.status === 503 ? t('audit_unavailable') : t(fallback);
    window.roxywiMfaText = {t, countCodes, message};
    function request(url, method, data) {
        return $.ajax({url: url, type: method, contentType: 'application/json',
            headers: {'X-CSRF-TOKEN': Cookies.get('csrf_access_token') || ''},
            data: data ? JSON.stringify(data) : undefined}).fail((xhr, textStatus) => {
            if (textStatus === 'parsererror') xhr.uncertain = true;
        });
    }
    function uncertainResult(error) {
        return error?.uncertain || error?.status === 0 || error?.status >= 500;
    }
    function renderRecoveryStatus(status) {
        $('#recovery-count').text(countCodes(status.recovery_remaining));
        $('#recovery-help').text(t(status.factors.length ? 'recovery_offline' : 'recovery_disabled'));
    }
    async function refreshRecoveryCount({retry = false} = {}) {
        try {
            const status = await request('/auth/security', 'GET');
            if (!Number.isInteger(status?.recovery_remaining) || status.recovery_remaining < 0) {
                $('#recovery-count').empty();
                return false;
            }
            renderRecoveryStatus(status);
            return true;
        } catch (error) {
            $('#recovery-count').empty();
            // A gateway failure just after registration says nothing about the new session.
            if (retry && uncertainResult(error)) return refreshRecoveryCount();
            return false;
        }
    }
    window.roxywiRefreshRecoveryCount = refreshRecoveryCount;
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
    function reauthenticate(purpose, includeExpiry = false, action = {}) {
        return new Promise(function (resolve, reject) {
            request('/auth/security', 'GET').then(function (status) {
                let done = false, busy = false;
                const dialog = $('<form class="security-reauth">');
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
                    busy = false;
                    dialog.dialog('close');
                    resolve(includeExpiry ? {token, expiresAt: requestedAt + proofLifetimeMs} : token);
                }
                function setBusy(value) {
                    busy = value;
                    dialog.dialog('widget').find('button, input').prop('disabled', value);
                }
                function failed(xhr) {
                    if (done) return;
                    setBusy(false);
                    error.text(message(xhr, 'auth_failed'));
                    if (!uncertainResult(xhr)) {password.val(''); otp.val('');}
                    password.trigger('focus');
                }
                async function submit(event) {
                    if (event) event.preventDefault();
                    if (!passwordAllowed || busy || done || !dialog[0].reportValidity()) return;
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
                            if (!uncertainResult(xhr)) throw xhr;
                            // The verification may have spent a code even if the gateway lost the reply.
                            try {
                                if (!action.operation_id) throw xhr;
                                result = await request('/auth/reauthenticate', 'POST', {purpose, ...action, resume: true});
                            } catch (_) {throw xhr;}
                            finally {await refreshRecoveryCount();}
                        }
                        finish(result.reauth_token, Math.min(requestedAt,
                            Date.now() - proofLifetimeMs + (result.expires_in ?? 120) * 1000));
                    } catch (xhr) {failed(xhr);}
                }
                dialog.on('submit', submit);
                const buttons = [{text: t('cancel'), click: () => dialog.dialog('close')}];
                if (passwordAllowed) buttons.unshift({text: t('verify'), click: submit});
                if (passkey) {
                    buttons.unshift({text: t('use_passkey'), click: () => {
                        if (busy || done) return;
                        const requestedAt = Date.now();
                        setBusy(true);
                        Promise.resolve().then(() => window.roxywiPasskeyReauthenticate(purpose, action))
                            .then(token => finish(token, requestedAt), failed);
                    }});
                }
                function discard() {
                    busy = false;
                    dialog.dialog('close');
                }
                window.addEventListener('pagehide', discard, {once: true});
                dialog.dialog({title: t('verify_identity'), modal: true, width: Math.min(440, window.innerWidth - 24), buttons: buttons,
                    classes: {'ui-dialog': 'rw-dialog-responsive security-confirm-dialog'},
                    beforeClose: () => !busy || done,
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
                if (error?.status === 503 || (action && uncertainResult(error))) {
                    await refreshRecoveryCount();
                } else {
                    forget();
                }
                throw error;
            }
        };
    }
    window.roxywiRetrySensitiveAction = retrySensitiveAction;
    window.roxywiBindSensitiveAction = function (selector, purpose, operation, feedback, validate, action) {
        const run = retrySensitiveAction(purpose, operation, action);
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
                let totpUncertain = false;
                async function startTotp(resumeOnly = false) {
                    choices.find('button').prop('disabled', true);
                    error.empty();
                    try {
                        const started = await window.roxywiTotpEnrollment(initial, step, complete, result => {
                            // A typed rollback leaves both buttons usable. Otherwise
                            // the original switch may already own the enrollment.
                            totpUncertain = uncertainResult(result) &&
                                result?.responseJSON?.code !== 'enrollment_not_started';
                            failed(result);
                        }, () => {
                            clearPasskey();
                            choices.remove();
                        }, resumeOnly);
                        if (started === false) {
                            totpUncertain = false;
                            return true;
                        }
                        return false;
                    } finally {
                        if (!resumeOnly) choices.find('button').prop('disabled', false);
                    }
                }
                $('<button type="button">').text(t('setup')).appendTo(choices).on('click', () => startTotp());
                const clearPasskey = window.roxywiPasskeyEnrollment(initial, choices, complete, failed, async () => {
                    if (!totpUncertain) return true;
                    // Reconcile the original choice before any new WebAuthn prompt.
                    return await startTotp(true);
                });
            } else if (totp) window.roxywiTotpEnrollment(initial, step, complete, failed);
            else if (passkey) window.roxywiPasskeyEnrollment(initial, step, complete, failed);
            $('<a href="/login">').text(t('restart')).appendTo(step).css({display:'block', marginTop:'16px'});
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
        form.appendTo(step); // Recovery remains available even if a provider is unconfigured.
        if ($('#passkey-login').length && typeof window.roxywiPasskeyContinueLogin === 'function' && initial.methods.includes('passkeys')) {
            $('<button type="button">').text(t('use_passkey')).appendTo(step).on('click', function () {
                const button = $(this).prop('disabled', true);
                window.roxywiPasskeyContinueLogin(initial).then(complete, failed).finally(() => button.prop('disabled', false));
            });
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
        policy.val(status.policy).on('change selectmenuchange', update);
        if (policy.selectmenu('instance')) policy.selectmenu('refresh');
        update();
        window.roxywiBindSensitiveAction('#save-mfa-policy', 'policy.update', async token => {
            await request('/auth/policy', 'POST', {
                reauth_token: token, mode: policy.val(), grace_days: grace.disabled ? 7 : Number(grace.value)
            });
            window.location = '/login';
        }, feedback, () => grace.disabled || grace.reportValidity());
        $('#security-policy').removeAttr('data-pending').trigger('policyready');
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
            renderRecoveryStatus(status);
            $('#regenerate-recovery').button('option', 'disabled', !status.factors.length);
            window.roxywiBindSensitiveAction('#regenerate-recovery', 'recovery.regenerate', async token => {
                const data = await request('/auth/recovery-codes', 'POST', {reauth_token: token});
                $('#security-feedback').empty();
                window.roxywiSecurityCodes(data.recovery_codes);
                sessionStorage.removeItem('passkey-recovery-pending');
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
