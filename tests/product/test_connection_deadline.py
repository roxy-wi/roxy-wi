"""Use an in-memory clock to check transport timeout allocation."""
from types import SimpleNamespace
import json
import socket

from app.modules.integrations import connection_transport as transport
from app.modules.integrations import profile_https
from app.modules.service import network_probe


def test_dns_passes_remaining_budget_to_resolver(monkeypatch):
    monkeypatch.setattr(network_probe.time, 'monotonic', lambda: 10.2)
    calls = []

    def resolve(*args, timeout, **kwargs):
        calls.append(timeout)
        return SimpleNamespace(stdout='["192.0.2.1"]')

    monkeypatch.setattr(network_probe.subprocess, 'run', resolve)
    assert network_probe.resolve('example.test', deadline=11) == ['192.0.2.1']
    assert round(calls[0], 3) == 0.8


def test_https_request_carries_dns_deadline_to_socket(monkeypatch):
    from contextlib import contextmanager

    current = [10.]
    monkeypatch.setattr(profile_https, 'monotonic', lambda: current[0])
    observed = []

    def resolve(host, *, deadline):
        observed.append((host, deadline))
        current[0] += 0.8
        return ['192.0.2.1']

    @contextmanager
    def bounded(settings, credentials, deadline, *, addresses):
        observed.append((round(deadline - current[0], 3), addresses))
        raise TimeoutError('mock transport finished')
        yield

    monkeypatch.setattr(profile_https.network_probe, 'resolve', resolve)
    monkeypatch.setattr(profile_https.transport, 'bounded_stream', bounded)
    conn = SimpleNamespace(settings={'url': 'https://example.test/', 'host': 'example.test',
                                    'port': 443, 'transport': 'https', 'auth': 'none', 'timeout': 1},
                           credentials={})
    import pytest
    with pytest.raises(TimeoutError, match='mock transport'):
        profile_https.request(conn, method='GET', headers={}, check_address=lambda address: None)
    assert observed == [('example.test', 11), (0.2, [(socket.AF_INET, ('192.0.2.1', 443))])]


def test_socket_attempts_and_handshake_share_remaining_time(monkeypatch):
    current = [10.]
    observed = []
    monkeypatch.setattr(transport, 'monotonic', lambda: current[0])

    class Stream:
        def settimeout(self, value):
            observed.append(round(value, 3))

        def connect(self, address):
            current[0] += 0.2
            if address[0] == '192.0.2.1':
                raise OSError('mock first peer unavailable')

        def do_handshake(self):
            current[0] += 0.4

        def close(self):
            pass

    def wrap(stream, *, do_handshake_on_connect, **kwargs):
        assert not do_handshake_on_connect
        return stream

    monkeypatch.setattr(transport.socket, 'socket', lambda *args: Stream())
    monkeypatch.setattr(transport, 'tls_context', lambda c: SimpleNamespace(wrap_socket=wrap))
    transport.open_socket({'host': 'example.test', 'transport': 'https'}, {}, deadline=11,
                          addresses=[(socket.AF_INET, (f'192.0.2.{n}', 443)) for n in (1, 2)])
    assert observed == [1, 0.8, 0.6, 0.2]


def test_existing_destination_resolver_preserves_address_order_and_scope(monkeypatch):
    monkeypatch.setattr(transport, 'monotonic', lambda: 10.25)
    addresses = [(socket.AF_INET6, ('2001:db8::1', 443, 0, 3)),
                 (socket.AF_INET, ('192.0.2.1', 443))]

    def resolve(*args, timeout, **kwargs):
        assert timeout == 0.75
        return SimpleNamespace(stdout=json.dumps(
            [(family, socket.SOCK_STREAM, 6, '', addr) for family, addr in addresses]))

    monkeypatch.setattr(transport.subprocess, 'run', resolve)
    assert transport.destination_addresses('example.test', 443, deadline=11) == addresses
