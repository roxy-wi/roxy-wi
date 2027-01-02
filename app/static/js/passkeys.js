/* WebAuthn browser adapter. Credentials and challenges never enter local storage. */
(() => {
    'use strict';
    const {t, countCodes, message} = window.roxywiMfaText;
    const request = window.roxywiSecurityRequest;
    const decode = value => Uint8Array.from(atob(value.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
    const encode = value => btoa(String.fromCharCode(...new Uint8Array(value))).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
    const csrf = () => document.cookie.split('; ').find(v => v.startsWith('csrf_access_token='))?.split('=')[1] || '';
    async function post(path, data) {
        try {
            const response = await fetch('/security/passkeys' + path, {method: 'POST', credentials: 'same-origin',
                headers: {'Content-Type': 'application/json', 'X-CSRF-TOKEN': csrf()}, body: JSON.stringify(data)});
            return await readResponse(response);
        } catch (error) {
            if (error.status == null) error.uncertain = true;
            throw error;
        }
    }
    async function readResponse(response) {
        const result = await response.json().catch(() => null);
        if (!response.ok) throw Object.assign(new Error(), {status: response.status, code: result?.code});
        if (!result) throw new Error(t('request_failed'));
        return result;
    }
    function options(value) {
        const result = {...value, challenge: decode(value.challenge)};
        if (result.user) result.user = {...result.user, id: decode(result.user.id)};
        for (const field of ['allowCredentials', 'excludeCredentials']) {
            if (result[field]) result[field] = result[field].map(c => ({...c, id: decode(c.id)}));
        }
        return result;
    }
    function serialize(credential) {
        const response = {};
        for (const field of ['clientDataJSON', 'attestationObject', 'authenticatorData', 'signature', 'userHandle']) {
            if (credential.response[field] != null) response[field] = encode(credential.response[field]);
        }
        return {id: credential.id, rawId: encode(credential.rawId), type: credential.type, response,
                authenticatorAttachment: credential.authenticatorAttachment,
                clientExtensionResults: credential.getClientExtensionResults()};
    }
    async function assertion(begin, data, onOptions) {
        if (!window.PublicKeyCredential) throw new Error(t('passkey_unsupported'));
        const start = await post(begin, data);
        if (onOptions) onOptions(start);
        let credential;
        try {
            credential = await navigator.credentials.get({publicKey: options(start.publicKey)});
        } catch (error) {
            if (error?.name === 'NotAllowedError') throw Object.assign(new Error(), {code: 'passkey_cancelled'});
            throw error;
        }
        if (!credential) throw Object.assign(new Error(), {code: 'passkey_cancelled'});
        return {...start, credential: serialize(credential)};
    }
    window.roxywiPasskeyReauthenticate = async (purpose, action = {}) => {
        const proof = await assertion('/reauth/options', {purpose, ...action});
        const result = await post('/reauth/finish', {purpose, challenge_token: proof.challenge_token, credential: proof.credential});
        return result.reauth_token;
    };
    window.roxywiPasskeyFactor = async (challenge, purpose = 'login:web', updateChallenge) => {
        const proof = await assertion('/factor/options', {login_challenge: challenge, purpose},
            options => {if (updateChallenge) updateChallenge(options.login_challenge);});
        return {challenge: proof.login_challenge, passkey_challenge: proof.challenge_token, credential: proof.credential};
    };
    window.roxywiPasskeyContinueLogin = async data => {
        const proof = await window.roxywiPasskeyFactor(data.challenge, 'login:web', challenge => {data.challenge = challenge;});
        const response = await fetch('/auth/login/complete', {method: 'POST', credentials: 'same-origin',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify(proof)});
        return readResponse(response);
    };
    const newOperation = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
        value => value.toString(16).padStart(2, '0')).join('');
    const validName = name => name && Array.from(name).length <= 80 && !/[\x00-\x1f]/.test(name);
    // Keep only transient options and the exact device response for the authorized
    // action. A missing HTTP response can represent either rollback or completion.
    function registration(begin, finish, updatePending = () => {}) {
        let start, pending, operation, timer, uncertain, generation = 0;
        function clear() {
            generation++;
            clearTimeout(timer);
            start = pending = operation = null;
            uncertain = false;
            updatePending(false);
        }
        window.addEventListener('pagehide', clear);
        return {
            clear,
            async run(name) {
                if (start && start.expiresAt <= Date.now()) clear();
                const page = generation;
                try {
                    if (!start) {
                        operation ??= newOperation();
                        const issued = await begin(operation, name);
                        if (!issued || page !== generation) return;
                        const expiresAt = issued.expiresAt;
                        if (expiresAt <= Date.now()) throw Object.assign(new Error(), {code: 'passkey_cancelled'});
                        start = {...issued, expiresAt};
                        timer = setTimeout(clear, expiresAt - Date.now());
                    }
                    if (!pending) {
                        const credential = await navigator.credentials.create({publicKey: options(start.publicKey)});
                        if (page !== generation) return;
                        if (!credential || !start) throw Object.assign(new Error(), {code: 'passkey_cancelled'});
                        pending = {name, challenge_token: start.challenge_token, credential: serialize(credential)};
                        updatePending(true);
                    }
                    const statusData = {operation_id: operation, challenge_token: pending.challenge_token};
                    let result;
                    clearTimeout(timer);
                    if (uncertain) {
                        const status = await post('/register/status', statusData);
                        if (status.completed) result = {reconciled: true, recoveryCodesIssued: status.recovery_codes_issued};
                    }
                    if (!result) {
                        try {
                            result = await post(finish, pending);
                        } catch (error) {
                            if (!error.uncertain && error.status < 500 && error.status !== 401 && !uncertain) throw error;
                            // If status is unavailable, keep the same response for retry.
                            uncertain = true;
                            const status = await post('/register/status', statusData);
                            if (!status.completed) throw error;
                            result = {reconciled: true, recoveryCodesIssued: status.recovery_codes_issued};
                        }
                    }
                    if (page !== generation) return;
                    clear();
                    return result;
                } catch (error) {
                    if (page !== generation) return;
                    if (['NotAllowedError', 'InvalidStateError', 'UnknownError'].includes(error?.name))
                        throw Object.assign(new Error(), {code: 'passkey_cancelled'});
                    if (!error.uncertain && (error.status ?? 0) < 500 && error?.code !== 'passkey_cancelled') clear();
                    else if (start) {
                        clearTimeout(timer);
                        timer = setTimeout(clear, Math.max(0, start.expiresAt - Date.now()));
                    }
                    throw error;
                }
            },
        };
    }
    window.roxywiPasskeyEnrollment = (initial, step, complete, failed, canBegin = null) => {
        let name;
        const ceremony = registration(async (operation_id, name) => {
            const sentAt = Date.now();
            const issued = await post('/enrollment/options', {challenge: initial.challenge, operation_id, name});
            initial.challenge = issued.login_challenge;
            return {...issued, expiresAt: sentAt + 1000 * issued.expires_in};
        }, '/enrollment/finish');
        $('<button type="button">').text(t('setup_passkey')).appendTo(step).on('click', async () => {
            step.find('button').prop('disabled', true);
            try {
                if (canBegin && !await canBegin()) return;
                if (!name) name = window.prompt(t('passkey_prompt'))?.trim();
                if (!name) return;
                if (!validName(name)) {
                    name = null;
                    failed({code: 'passkey_invalid_name'});
                    return;
                }
                const result = await ceremony.run(name);
                if (result?.reconciled) {
                    const signedIn = await window.roxywiRefreshRecoveryCount({retry: true});
                    failed({code: signedIn ? 'passkey_added' : 'passkey_saved_sign_in'});
                    step.find('button').remove();
                    if (result.recoveryCodesIssued) {
                        rememberRecoveryNotice(step[0], signedIn);
                    }
                } else if (result) complete(result);
            } catch (error) {
                failed(error);
            } finally {
                step.find('button').prop('disabled', false);
            }
        });
        return ceremony.clear;
    };
    const recoveryNoticeFragment = '#recovery-codes-not-shown';
    const recoveryNoticeKey = 'passkey-recovery-pending';
    function rememberRecoveryNotice(container, signedIn) {
        // Only a UI flag lives in this tab. The URL can outlive a successful regeneration.
        sessionStorage.setItem(recoveryNoticeKey, '1');
        if (signedIn && !document.getElementById('passkey-add')) {
            location.replace('/security/passkeys' + recoveryNoticeFragment);
            return;
        }
        history.replaceState(history.state, '', recoveryNoticeFragment);
        showRecoveryNotice(container, signedIn);
    }
    function restoreRecoveryNotice() {
        if (location.hash !== recoveryNoticeFragment) return;
        if (!sessionStorage.getItem(recoveryNoticeKey)) {
            history.replaceState(history.state, '', location.pathname + location.search);
            document.getElementById('passkey-recovery-notice')?.remove();
            return;
        }
        const panel = document.querySelector('.passkeys-panel');
        const container = panel || document.querySelector('.login-auth-column');
        if (container && !document.getElementById('passkey-recovery-notice'))
            showRecoveryNotice(container, Boolean(panel));
    }
    window.addEventListener('pageshow', restoreRecoveryNotice);
    function showRecoveryNotice(container, signedIn) {
        const warning = document.createElement('p');
        warning.id = 'passkey-recovery-notice';
        warning.className = 'settings-feedback';
        warning.setAttribute('role', 'status');
        warning.textContent = t('passkey_recovery_not_shown') + ' ';
        const link = document.createElement('a');
        link.className = 'link';
        link.href = signedIn ? '/security#regenerate-recovery' : '/login?next=/security';
        link.textContent = t(signedIn ? 'account_security' : 'restart');
        warning.append(link);
        const status = container.querySelector('#passkey-status');
        if (status) status.after(warning);
        else container.append(warning);
    }
    function show(message) {
        const element = document.getElementById('passkey-status');
        if (element) element.textContent = message;
    }
    function errorMessage(error) {
        return error?.name === 'NotAllowedError' ? t('passkey_cancelled') : message(error, 'request_failed');
    }
    function feedback(error) {
        if (error?.code === 'auth_cancelled') return;
        show(errorMessage(error));
    }
    document.addEventListener('DOMContentLoaded', () => {
        document.getElementById('passkey-login')?.addEventListener('click', async event => {
            const button = event.currentTarget; button.disabled = true;
            try {
                const proof = await assertion('/login/options', {login: document.getElementById('login').value});
                const result = await post('/login/finish', {challenge_token: proof.challenge_token,
                    credential: proof.credential, next: new URLSearchParams(location.search).get('next') || ''});
                location.assign(result.next_url);
            } catch (error) { feedback(error); }
            finally { button.disabled = false; }
        });
        const addButton = document.getElementById('passkey-add');
        document.querySelectorAll('[data-passkey-time]').forEach(cell => {
            if (cell.dataset.passkeyTime)
                cell.textContent = new Date(Number(cell.dataset.passkeyTime) * 1000).toISOString().slice(0, 19).replace('T', ' ');
        });
        const refreshRecovery = window.roxywiRefreshRecoveryCount;
        async function precheck(purpose, action = {}) {
            await post('/management/check', {purpose, ...action});
            return action;
        }
        // A server-allowed action is enabled only after its listener exists.
        // Deferred scripts can postpone DOMContentLoaded after the page is visible.
        function enablePrepared(button) {
            button.disabled = false;
            if ($(button).button('instance')) $(button).button('refresh');
        }
        if (addButton?.hasAttribute('data-passkey-available')) {
            const form = document.getElementById('passkey-editor').content.firstElementChild;
            const input = form.querySelector('#passkey-name');
            const errorText = form.querySelector('#passkey-error');
            const editor = $(form).appendTo(document.body).dialog({
                autoOpen: false, modal: true, resizable: false, draggable: false,
                title: t('passkey_add'), width: Math.min(440, window.innerWidth - 24),
                classes: {'ui-dialog': 'rw-dialog-responsive security-confirm-dialog'},
                buttons: [
                    {id: 'passkey-submit', class: 'rw-button rw-button-primary',
                        text: t('passkey_add'), click: () => form.requestSubmit()},
                    {text: t('cancel'), click: () => editor.dialog('close')}
                ],
                close() {
                    errorText.textContent = '';
                    if (!addButton.disabled && !input.readOnly) form.reset();
                }
            });
            addButton.addEventListener('click', () => editor.dialog('open'));
            input.addEventListener('input', () => {errorText.textContent = '';});
            let activeOperation, issued;
            const begin = window.roxywiRetrySensitiveAction('passkeys.register', async proof => {
                await refreshRecovery();
                const sentAt = Date.now();
                const result = await post('/register/options', {reauth_token: proof, operation_id: activeOperation});
                issued = {...result, expiresAt: sentAt + 1000 * result.expires_in};
            }, () => precheck('passkeys.register', {operation_id: activeOperation}));
            const ceremony = registration(async operation => {
                activeOperation = operation;
                issued = null;
                await begin();
                return issued;
            }, '/register/finish', pending => {input.readOnly = pending;});
            form.addEventListener('submit', async event => {
                event.preventDefault();
                if (addButton.disabled) return;
                const name = input.value.trim();
                if (!validName(name)) {
                    errorText.textContent = t('passkey_invalid_name');
                    input.focus();
                    return;
                }
                addButton.disabled = true;
                editor.dialog('close');
                show('');
                try {
                    const result = await ceremony.run(name);
                    if (!result) return;
                    if (result.reconciled) {
                        const signedIn = await refreshRecovery({retry: true});
                        if (result.recoveryCodesIssued) {
                            addButton.hidden = true;
                            input.readOnly = true;
                            rememberRecoveryNotice(document.querySelector('.passkeys-panel'), signedIn);
                        } else if (signedIn) {
                            location.reload();
                        } else {
                            show(t('passkey_saved_sign_in'));
                            addButton.hidden = true;
                            input.readOnly = true;
                            const signIn = document.createElement('a');
                            signIn.href = '/login';
                            signIn.textContent = t('restart');
                            document.getElementById('passkey-status').after(signIn);
                        }
                    } else if (result.recovery_codes?.length) {
                        const recovery = document.getElementById('passkey-recovery');
                        recovery.hidden = false;
                        document.getElementById('passkey-recovery-codes').textContent = result.recovery_codes.join('\n');
                        $('#recovery-count').text(countCodes(result.recovery_codes.length));
                        $('#recovery-help, #passkey-security-link').prop('hidden', true);
                        show(t('passkey_added'));
                        addButton.hidden = true;
                        recovery.focus();
                    } else location.reload();
                } catch (error) {
                    await refreshRecovery();
                    if (error?.code !== 'auth_cancelled') {
                        errorText.textContent = errorMessage(error);
                        editor.dialog('open');
                    }
                } finally {
                    addButton.disabled = false;
                }
            });
            enablePrepared(addButton);
        }
        if (addButton) void refreshRecovery();
        document.querySelectorAll('[data-passkey-remove][data-passkey-available]').forEach(button => {
            const target = {credential_hash: button.dataset.passkeyRemove};
            window.roxywiBindSensitiveAction(button, 'passkeys.remove', async proof => {
                await refreshRecovery();
                await post('/' + target.credential_hash + '/remove', {reauth_token: proof});
                location.assign('/login');
            }, async error => {await refreshRecovery(); feedback(error);},
            null, () => precheck('passkeys.remove', {...target, operation_id: newOperation()}));
            enablePrepared(button);
        });
    });
})();
