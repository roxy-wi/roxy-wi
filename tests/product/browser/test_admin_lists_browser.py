"""Check the shared list layout when switching between admin tabs."""
import os
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect


pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium'),
]


@pytest.mark.parametrize('width', [320, 1020, 1021, 1366])
def test_admin_lists_keep_search_and_actions_aligned(logged_in, product_url, product, monkeypatch, width):
    monkeypatch.setenv('ROXYWI_DEPLOYMENT_MODE', 'compose')
    page = logged_in
    page.set_viewport_size({'width': width, 'height': 850})
    page.goto(product_url + '/admin#servers')

    search_offsets = set()
    search_heights = []
    tabs = [('users', f'user-{product.admin.user_id}'), ('servers', 'server-11'),
            ('ssh', 'ssh-table-11'), ('tools', 'roxy-wi')]
    for tab, row_id in tabs:
        page.locator(f'#admin-tabs a[href="#{tab}"]').click()
        row = page.locator(f'#{row_id}')
        expect(row).to_be_visible()
        search = page.locator(f'#{tab} .rw-table-toolbar input[type="search"]')
        expect(search).to_be_visible()
        bounds = search.bounding_box()
        search_offsets.add(bounds['x'])
        search_heights.append(bounds['height'])
        if width <= 620:
            assert bounds['height'] >= 42
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')

        title = row.locator('.admin-row-title').bounding_box()
        actions = row.locator('.admin-actions-toggle').bounding_box()
        assert title['x'] + title['width'] <= actions['x']
        assert actions['x'] + actions['width'] <= width
        assert actions['y'] <= title['y'] + title['height']
        assert title['y'] <= actions['y'] + actions['height']
        if width <= 1020:
            expect(row).to_have_css('display', 'grid')
            expect(row.locator('td[data-label]').first).to_be_visible()
        else:
            expect(row).to_have_css('display', 'table-row')

    assert len(search_offsets) == 1
    # The Tools caption inherits a slightly larger font on desktop.
    assert max(search_heights) - min(search_heights) <= 1


def test_revisiting_admin_tabs_loads_scripts_once_and_saves_timezone_once(logged_in, product_url):
    page = logged_in
    scripts = []
    changes = []

    def record_request(request):
        path = urlsplit(request.url).path
        if path.endswith('.js'):
            scripts.append(path.rsplit('/', 1)[-1])

    def save(route):
        changes.append((urlsplit(route.request.url).path, route.request.post_data_json))
        route.fulfill(json={'status': 'Ok'})

    page.on('request', record_request)
    page.route('**/admin/settings/**', save)
    page.goto(product_url + '/admin#users')
    for zone in ('Europe/Paris', 'Asia/Tokyo'):
        with page.expect_response('**/server/backup'):
            page.locator('#admin-tabs-backup').click()
        page.wait_for_function('$.active === 0')
        page.locator('#backup-backup-li').click()
        page.locator('#add-backup-s3-button').click()
        expect(page.locator('#s3-backup-add-table')).to_be_visible()
        page.locator('.ui-dialog:visible .ui-dialog-titlebar-close').click()
        expect(page.locator('#s3-backup-add-table')).to_be_hidden()

        with page.expect_response('**/admin/settings'):
            page.locator('#admin-tabs a[href="#settings"]').click()
        page.wait_for_function('$.active === 0')
        page.locator('#main-section-head').click()
        expect(page.locator('#main-section-head svg[data-icon="minus"]')).to_have_count(1)
        page.locator('#select2-time_zone-container').click()
        page.locator('.select2-search__field:visible').fill(zone)
        page.locator('.select2-results__option').filter(has_text=zone).click()
        page.wait_for_function('$.active === 0')
        expect(page.locator('#time_zone')).to_have_value(zone)
        page.locator('#main-section-head').click()
        expect(page.locator('#main-section-head svg[data-icon="plus"]')).to_have_count(1)

    assert changes == [
        ('/admin/settings/main', {'param': 'time_zone', 'value': 'Europe/Paris'}),
        ('/admin/settings/main', {'param': 'time_zone', 'value': 'Asia/Tokyo'}),
    ]
    for script in ('backup.js', 'admin_settings.js', 'fontawesome.min.js'):
        assert scripts.count(script) == 1
