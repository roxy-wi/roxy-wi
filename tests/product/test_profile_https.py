import pytest

from app.modules.integrations import connection_profiles as profiles, profile_https as https
from app.modules.roxywi.exception import RoxywiConflictError, RoxywiResourceNotFound, RoxywiValidationError
from tests.product.test_connection_profiles import body


def test_https_binding_requires_group_exact_address_and_current_revision(product):
    actor = dict(group_id=1, role=1, actor_id=1)
    item = profiles.save(body(), **actor)
    ident = item['id']
    url = item['settings']['url']
    ref = dict(profile_id=ident, revision=1)
    assert https.choices(1) == [dict(ref, name=item['name'], url=url)]
    assert not https.choices(2)
    with pytest.raises(RoxywiResourceNotFound):
        https.bind(ref, url, 2, 'feed', 1)
    with pytest.raises(RoxywiValidationError), product.db.atomic():
        https.bind(ref, url + '/different', 1, 'feed', 1)
    assert not profiles.unbind_use(ident, 1, consumer='feed', consumer_id=1)
    with product.db.atomic():
        https.bind(ref, url, 1, 'feed', 1)
    profiles.save(body(revision=1, secrets={'password': 'other'}), profile_id=ident, **actor)
    with pytest.raises(RoxywiConflictError), product.db.atomic():
        https.bind(ref, url, 1, 'feed', 2)
    assert https.resolve(ref, url, 1).credentials == body()['secrets']
    https.release(ref, 1, 'feed', 1)
    profiles.delete(ident, revision=2, **actor)
