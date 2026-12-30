/* Each selection pins a specific revision. Never silently substitute a newer one. */
window.RoxywiHttpsProfile = (control, url, choices, saved, onChange, dialog) => {
    const key = item => item.profile_id + '/' + item.revision;
    const items = new Map((choices || []).map(item => [key(item), item]));
    const options = [new Option(control.dataset.local, '')];
    for (const [id, item] of items) options.push(new Option(item.name + ' · v' + item.revision, id));
    if (saved && !items.has(key(saved))) options.push(new Option(control.dataset.missing, 'missing'));
    control.replaceChildren(...options);
    control.value = saved ? (items.has(key(saved)) ? key(saved) : 'missing') : '';
    const widget = jQuery(control);
    let active = !!saved;
    let localUrl = active ? '' : url.value;
    const refresh = () => {
        const profile = items.get(control.value);
        const nextActive = control.value !== '';
        if (nextActive && !active) localUrl = url.value;
        if (!nextActive && active) url.value = localUrl;
        url.readOnly = nextActive;
        if (profile) url.value = profile.url;
        active = nextActive;
        if (onChange) onChange(active);
    };
    widget.off('.httpsProfile').on('change.httpsProfile selectmenuchange.httpsProfile', refresh);
    if (widget.selectmenu('instance')) widget.selectmenu('refresh');
    else widget.selectmenu({width: '100%', ...(dialog ? {appendTo: dialog} : {})});
    refresh();
    return () => {
        if (!control.value) return null;
        const item = items.get(control.value);
        if (!item) throw new Error(control.dataset.missing);
        return {profile_id: item.profile_id, revision: item.revision};
    };
};
