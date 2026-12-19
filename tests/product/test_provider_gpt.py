from unittest.mock import Mock
import requests
import pytest

from app.modules.integrations.providers.gpt import ask
from app.modules.integrations.provider_profiles import active
from app.modules.roxywi.exception import RoxywiConflictError
from tests.fixtures.provider_profiles import bind


def test_profiled_prompt(product, monkeypatch):
    disable = bind('gpt')
    post = Mock(return_value=Mock(status_code=200, json=lambda: {'response': 'answer'}))
    monkeypatch.setattr(requests, 'post', post)
    assert ask(active('gpt', 1), 'question', {}) == 'answer'
    assert post.call_args.kwargs['json'] == {'license': 'synthetic-secret', 'prompt': 'question'}
    post.return_value.json = lambda: {'response': 'synthetic-secret'}
    with pytest.raises(RoxywiConflictError) as error:
        ask(active('gpt', 1), 'question', {})
    assert 'synthetic-secret' not in str(error.value)
    disable()
    with pytest.raises(RoxywiConflictError):
        active('gpt', 1)
