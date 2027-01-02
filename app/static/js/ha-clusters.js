document.addEventListener('DOMContentLoaded', () => {
    const root = document.getElementById('ha-clusters');
    if (!root) return;
    const labels = JSON.parse(document.getElementById('ha-labels').textContent);
    const grid = root.querySelector('.ha-clusters-grid'), snapshots = new Map(), observations = new Map();
    const controllers = {readiness: window.RoxywiHAReadiness, maintenance: window.RoxywiHAMaintenance};
    const dialogs = {}, feedback = document.getElementById('ha-clusters-message');
    let plans = [], cardsLoading = false, plansLoading = false, plansTimer, cardsTimer, initial = true;
    let activePanel = null;
    const key = card => card.dataset.haProvider + '/' + card.dataset.haCluster;
    const errorText = (error, fallback) => error.responseJSON?.error || fallback;
    function observationFor(card) {
        const id = key(card), revision = card.dataset.haStatusRevision;
        let observation = observations.get(id);
        if (!observation || observation.revision !== revision) {
            observation = {revision, health: null, services: new Map(), pending: new Set()};
            observations.set(id, observation);
        }
        return observation;
    }
    function currentCard(card, observation) {
        const current = document.getElementById(card.id);
        return observations.get(key(card)) === observation && current?.dataset.haStatusRevision === observation.revision
            ? current : null;
    }
    function clearHealth(card) {
        showHealth(card, 'unknown', labels.unknown);
        card.querySelectorAll('[data-ha-service]').forEach(badge => {
            badge.dataset.state = 'unknown'; badge.title = labels.unknown;
        });
    }

    function sizeDialog(dialog) {
        dialog.dialog('option', {width: Math.min(1100, window.innerWidth - 24),
            maxHeight: window.innerHeight - 24, position: {my: 'center', at: 'center', of: window}});
    }
    Object.entries(controllers).forEach(([name, controller]) => {
        dialogs[name] = jQuery('#ha-' + name + '-dialog').dialog({
            autoOpen: false, modal: true, resizable: false, draggable: false,
            classes: {'ui-dialog': 'admin-editor-dialog rw-dialog-responsive ha-cluster-dialog'},
            open: openHaWizard,
            close() {
                controller.close(); activePanel = null;
                const url = new URL(window.location.href);
                ['panel', 'provider', 'cluster', 'change'].forEach(param => url.searchParams.delete(param));
                window.history.replaceState(null, '', url);
                refreshPlans();
            }
        });
    });
    function openPanel(card, panel, change) {
        if (!controllers[panel]) return;
        if (activePanel) dialogs[activePanel].dialog('close');
        const context = {provider: card.dataset.haProvider, id: card.dataset.haCluster, name: card.dataset.haName, change};
        const dialog = dialogs[panel];
        sizeDialog(dialog);
        dialog.dialog('widget').find('.ui-dialog-title').text(
            labels[panel] + ' · ' + context.name);
        activePanel = panel;
        dialog.dialog('open'); controllers[panel].open(context);
        const url = new URL(window.location.href);
        url.searchParams.set('panel', panel); url.searchParams.set('provider', context.provider); url.searchParams.set('cluster', context.id);
        if (change) url.searchParams.set('change', change); else url.searchParams.delete('change');
        window.history.replaceState(null, '', url);
    }
    window.addEventListener('resize', () => { if (activePanel) sizeDialog(dialogs[activePanel]); });
    grid.addEventListener('click', event => {
        const action = event.target.closest('[data-ha-action]'), card = action?.closest('[data-ha-cluster]');
        if (!card) return;
        const id = Number(card.dataset.haCluster), name = card.dataset.haName;
        switch (action.dataset.haAction) {
            case 'readiness': case 'maintenance': openPanel(card, action.dataset.haAction, action.dataset.change); break;
            case 'edit': createHaClusterStep1(true, id); break;
            case 'delete': confirmDeleteCluster(id); break;
            case 'vip': openVipEditor(id, name); break;
            case 'edit-vip': openVipEditor(id, name, action.dataset.vipId, action.dataset.vip); break;
        }
    });
    function showPlans() {
        for (const card of grid.children) {
            const related = plans.filter(plan => plan.provider + '/' + plan.cluster_id === key(card));
            // A node already draining or reserved takes precedence over an unused draft.
            const priority = plan => plan.operation || ['draining', 'ready', 'unknown', 'resuming', 'return-reviewed'].includes(plan.status) ? 0 : 1;
            related.sort((a, b) => priority(a) - priority(b) || b.id - a.id);
            const badge = card.querySelector('.ha-plan-status'), plan = related[0];
            badge.hidden = !plan;
            if (!plan) continue;
            badge.textContent = plan.node_name + ' · ' + RoxywiMaintenance.status(plan) + (related.length > 1 ? ` (+${related.length - 1})` : '');
            badge.dataset.change = plan.change_id; badge.dataset.status = plan.status;
            badge.title = 'Open maintenance plan #' + plan.id;
        }
    }
    async function refreshPlans() {
        clearTimeout(plansTimer);
        if (plansLoading || document.hidden || !root.dataset.plans) return;
        plansLoading = true;
        try {
            const response = await jQuery.ajax({url: root.dataset.plans, global: false});
            plans = response.data; showPlans();
            if (feedback.dataset.error === 'plans') { feedback.textContent = ''; delete feedback.dataset.error; }
        } catch (error) {
            feedback.textContent = errorText(error, 'Unable to refresh maintenance status. Retrying automatically.');
            feedback.dataset.error = 'plans';
            grid.querySelectorAll('.ha-plan-status:not([hidden])').forEach(badge => { badge.title = 'Status may be outdated. Open the plan to check.'; });
        } finally {
            plansLoading = false;
            if (!document.hidden) plansTimer = setTimeout(refreshPlans, 10000);
        }
    }
    function showVipOwners(card, state) {
        const members = new Map(Array.from(card.querySelectorAll('[data-member-id]'),
            row => [Number(row.dataset.memberId), row.querySelector('strong').textContent.trim()]));
        const vips = new Map((state?.vips || []).map(item => [item.vip, item]));
        for (const row of card.querySelectorAll('[data-address]')) {
            const vip = vips.get(row.dataset.address);
            const badge = row.querySelector('[data-ha-owner]');
            const owners = (vip?.owners || []).map(id => members.get(id) || '#' + id);
            badge.hidden = !owners.length;
            badge.textContent = owners.length ? labels.vip_owner + ' · ' + owners.join(', ') : '';
            badge.className = 'rw-status-badge rw-status-' + (vip?.status === 'ok' ? 'running'
                : vip?.status === 'error' ? 'stopped' : 'stale');
        }
    }
    function showPacemakerStatus(card, state) {
        const isTrue = value => value === true || value === 'true';
        const nodes = new Map((state?.nodes || []).map(node => [node.name, node]));
        for (const row of card.querySelectorAll('[data-ha-node]')) {
            const node = nodes.get(row.dataset.haNode), badge = row.querySelector('[data-ha-node-status]');
            const [label, tone] = !node ? [labels.unknown, 'stale']
                : isTrue(node.unclean) ? [labels.unclean, 'stopped']
                : !isTrue(node.online) ? [labels.offline, 'stopped']
                : isTrue(node.maintenance) ? [labels.in_service, 'unavailable']
                : isTrue(node.standby) ? [labels.standby, 'unavailable'] : [labels.online, 'running'];
            badge.textContent = label;
            badge.className = 'rw-status-badge rw-status-' + tone;
        }
        const quorum = card.querySelector('[data-ha-quorum]');
        quorum.textContent = !state ? labels.unknown : state.quorate ? labels.available : labels.no_quorum;
        quorum.className = 'rw-status-badge rw-status-' + (!state ? 'stale' : state.quorate ? 'running' : 'stopped');
        card.querySelector('[data-ha-coordinator]').textContent = state?.dc || '—';
        card.querySelector('[data-ha-failures]').textContent = state?.failures ?? '—';
        const resources = card.querySelector('[data-ha-resources]');
        if (!state) { resources.textContent = '—'; return; }
        const active = state.resources.filter(resource => isTrue(resource.active)).length;
        const failed = state.resources.filter(resource => isTrue(resource.failed) || isTrue(resource.blocked)).length;
        resources.textContent = `${active} / ${state.resources.length} ${labels.active}` + (failed ? ` · ${failed} ${labels.failed.toLowerCase()} / ${labels.blocked.toLowerCase()}` : '');
    }
    function showHealth(card, status, title, state) {
        const [label, tone, border] = ({
            ok: ['UP', 'running', 'up'], healthy: ['UP', 'running', 'up'],
            error: ['DOWN', 'stopped', 'down'], failed: ['DOWN', 'stopped', 'down'],
            'quorum-lost': [labels.no_quorum, 'stopped', 'down'],
            'node-unavailable': [labels.node_down, 'unavailable', 'unknown'],
            'resource-failed': [labels.resource_down, 'stopped', 'down'],
            'witness-unavailable': [labels.witness_down, 'unavailable', 'unknown'],
            warning: [labels.degraded, 'unavailable', 'unknown']
        })[status] || [labels.unknown, 'stale', 'dis'];
        const badge = card.querySelector('[data-ha-health]');
        badge.dataset.haHealth = status;
        badge.className = 'rw-status-badge service-status-badge rw-status-' + tone;
        badge.textContent = label;
        badge.title = title;
        card.classList.remove('div-server-head-up', 'div-server-head-down', 'div-server-head-unknown', 'div-server-head-dis');
        card.classList.add('div-server-head-' + border);
        if (card.dataset.haProvider === 'pacemaker') showPacemakerStatus(card, state);
        else showVipOwners(card, state);
    }
    async function checkHealth(card, observation) {
        if (!card.querySelector('.ha-card-member') || observation.pending.has('cluster')) return;
        observation.pending.add('cluster');
        let status, title, state;
        try {
            const response = await jQuery.ajax({url: card.dataset.haStatusUrl, global: false});
            status = card.dataset.haProvider === 'pacemaker' ? response.health : response.status;
            state = card.dataset.haProvider === 'pacemaker' ? response.data : response;
            title = (response.message ? response.message + '\n' : '') +
                'Last checked: ' + new Date().toLocaleString();
        } catch (error) { status = 'unknown'; title = errorText(error, 'Unable to check cluster status'); }
        observation.pending.delete('cluster');
        if (observations.get(key(card)) !== observation) return;
        observation.health = {status, title, state};
        const current = currentCard(card, observation);
        if (current) showHealth(current, status, title, state);
    }
    async function checkServices(card, observation) {
        if (!card.dataset.haVip) return;
        for (const badge of card.querySelectorAll('[data-ha-service]')) {
            if (observations.get(key(card)) !== observation) return;
            const service = badge.dataset.haService, requestKey = 'service/' + service;
            if (observation.pending.has(requestKey)) continue;
            observation.pending.add(requestKey);
            let status, title;
            try {
                const response = await jQuery.ajax({url: api_prefix + '/service/' + service + '/' + encodeURIComponent(card.dataset.haVip) + '/status', global: false});
                status = response.status === 'running' ? 'up' : response.status === 'failed' ? 'down' : 'unknown';
                title = service + ': ' + status;
            } catch (error) { status = 'unknown'; title = errorText(error, 'Unable to check ' + service); }
            observation.pending.delete(requestKey);
            if (observations.get(key(card)) !== observation) return;
            observation.services.set(service, {status, title});
            const current = currentCard(card, observation)?.querySelector('[data-ha-service="' + service + '"]');
            if (current) { current.dataset.state = status; current.title = title; }
        }
    }
    let changedCard = null;
    async function refresh(changedId) {
        clearTimeout(cardsTimer);
        if (changedId) changedCard = changedId;
        if (cardsLoading || document.hidden) return;
        const changed = changedCard;
        changedCard = null;
        cardsLoading = true;
        try {
            const html = await jQuery.ajax({url: root.dataset.cards, dataType: 'html', global: false});
            const template = document.createElement('template'); template.innerHTML = html;
            const incoming = Array.from(template.content.querySelectorAll('.ha-cluster-card'));
            const ids = new Set(incoming.map(card => card.id));
            for (const card of Array.from(grid.children)) {
                if (!ids.has(card.id)) { snapshots.delete(card.id); observations.delete(key(card)); card.remove(); }
            }
            for (const card of incoming) {
                const current = document.getElementById(card.id), snapshot = card.outerHTML;
                if (!current) { grid.append(card); snapshots.set(card.id, snapshot); }
                else if (snapshots.get(card.id) !== snapshot &&
                    (card.id === changed || !current.contains(document.activeElement)) &&
                    !current.querySelector('.admin-actions-toggle[aria-expanded="true"]')) {
                    const focused = current.contains(document.activeElement) ? document.activeElement : null;
                    current.replaceWith(card); snapshots.set(card.id, snapshot);
                    if (focused) {
                        const vip = Array.from(card.querySelectorAll('[data-vip-id]')).find(item =>
                            item.dataset.vipId === focused.dataset.vipId);
                        (vip || card.querySelector('.admin-actions-toggle')).focus({preventScroll: true});
                    }
                }
                const observation = observationFor(card), visible = currentCard(card, observation);
                if (visible) {
                    const saved = observation.health;
                    if (saved) showHealth(visible, saved.status, saved.title, saved.state);
                    visible.querySelectorAll('[data-ha-service]').forEach(badge => {
                        const cached = observation.services.get(badge.dataset.haService);
                        if (cached) { badge.dataset.state = cached.status; badge.title = cached.title; }
                    });
                } else {
                    // A focused card can retain its old markup, but not its old evidence.
                    clearHealth(document.getElementById(card.id));
                }
                checkHealth(card, observation);
                checkServices(card, observation);
            }
            if (window.FontAwesome) await FontAwesome.dom.i2svg({node: grid});
            document.getElementById('ha-clusters-empty').hidden = Boolean(incoming.length);
            if (feedback.dataset.error === 'cards') { feedback.textContent = ''; delete feedback.dataset.error; }
            showPlans();
            if (initial) {
                initial = false;
                const query = new URLSearchParams(window.location.search), panel = query.get('panel');
                if (controllers[panel]) {
                    const card = Array.from(grid.children).find(item => key(item) === query.get('provider') + '/' + query.get('cluster'));
                    if (card) openPanel(card, panel, query.get('change'));
                    else if (!query.has('cluster') && grid.children.length === 1) openPanel(grid.firstElementChild, panel, query.get('change'));
                    else feedback.textContent = 'Open Actions on the cluster to view ' + panel + '.';
                }
            }
        } catch (error) {
            feedback.textContent = errorText(error, 'Unable to load HA clusters. Retrying automatically.');
            feedback.dataset.error = 'cards';
        } finally {
            cardsLoading = false;
            if (!document.hidden) cardsTimer = setTimeout(refresh, changedCard ? 0 : 60000);
        }
    }
    document.addEventListener('visibilitychange', () => {
        if (!document.hidden) { refresh(); refreshPlans(); }
        else { clearTimeout(cardsTimer); clearTimeout(plansTimer); }
    });
    window.RoxywiHAClusters = {refresh, refreshPlans};
    refresh(); refreshPlans();
});
