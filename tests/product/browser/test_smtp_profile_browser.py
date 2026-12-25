import os
from pathlib import Path
import pytest
from playwright.sync_api import expect

pytestmark = [pytest.mark.browser, pytest.mark.skipif(
    os.environ.get('ROXYWI_TEST_BROWSER') != '1', reason='Requires Chromium')]


def test_select_smtp_profile(logged_in, product_url):
    page = logged_in
    page.goto(product_url + '/admin/connections')
    page.locator('#connection-profile-new').click()
    form = page.locator('#connection-profile-form')
    purpose = form.locator('[name=purpose]')
    if purpose.is_visible():
        purpose.select_option('smtp')
    else:
        page.locator('#connection-profile-purpose-button').click()
        page.locator('#connection-profile-purpose-menu').get_by_role('option', name='SMTP', exact=True).click()
    form.locator('[name=name]').fill('Mail relay')
    form.locator('[name=host]').fill('smtp.example.test')
    form.locator('[name=username]').fill('mail')
    expect(form.locator('[name=url]')).to_be_hidden()
    expect(form.locator('[name=token]')).to_be_hidden()
    expect(form.locator('[name=header_name]')).to_be_hidden()
    expect(form.locator('[name=port]')).to_have_value('587')
    if os.environ.get('ROXYWI_CAPTURE_NATIVE'):
        page.wait_for_timeout(1200)
        form.locator('.connection-profile-fields').screenshot(
            path=str(Path(os.environ['ROXYWI_CAPTURE_NATIVE']) / 'smtp-form.png'))
    form.locator('[name=password]').fill('synthetic-secret')
    form.locator('[type=submit]').click()
    row = page.locator('#profile-integrations tbody tr').filter(has_text='SMTP').first
    expect(row.locator('select option').filter(has_text='Mail relay')).to_have_count(1)
    row.locator('select').select_option(label='Mail relay · v1')
    with page.expect_response(lambda r: r.url.endswith('/bindings') and r.request.method == 'PUT') as sent:
        row.get_by_role('button', name='Save').click()
    assert sent.value.ok
    data = page.request.get(product_url + '/admin/connection-profiles/bindings').json()
    assert next(item for item in data['bindings'] if item['provider'] == 'smtp')['current']['revision'] == 1
    page.reload()
    expect(row.locator('select option:checked')).to_have_text('Mail relay · v1')
    if os.environ.get('ROXYWI_CAPTURE_NATIVE'):
        page.wait_for_timeout(1200)
        page.locator('#profile-integrations').screenshot(
            path=str(Path(os.environ['ROXYWI_CAPTURE_NATIVE']) / 'assignments.png'))
