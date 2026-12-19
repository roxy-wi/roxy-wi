from app.modules.service.haproxy_releases import (
    Target, native_choices, optional_source, requested_series, validate_native,
)

import pytest

DEBIAN = Target('debian', '13', 'trixie', 'x86_64', 'apt')
UBUNTU = Target('ubuntu', '26.04', 'resolute', 'aarch64', 'apt')
ROCKY = Target('rocky', '9.7', 'blue', 'x86_64', 'dnf')


def test_existing_configured_version_takes_priority():
    choices = {entry['version']: entry for entry in native_choices(DEBIAN, ['1:3.4.10-1~bpo13+1', '3.0.12-1'])}
    assert choices['3.4']['availability'] == 'configured'
    assert choices['3.0']['availability'] == 'configured'
    assert choices['3.2']['availability'] == 'optional_source'
    assert choices['2.8']['availability'] == 'unavailable'
    assert validate_native(DEBIAN, ['3.4.10'], '3.4', False) == ('3.4', {})


def test_source_is_selected_by_series_and_exact_target():
    series, source = validate_native(DEBIAN, [], '3.2', True)
    assert series == '3.2'
    assert source['suite'] == 'trixie-backports-3.2'
    assert source['source'].endswith('-32.sources')
    assert validate_native(UBUNTU, [], '3.4', True)[1]['suite'] == 'resolute'
    assert optional_source(Target('ubuntu', '24.04', 'noble', 'amd64', 'apt'), '3.4') is None
    assert optional_source(Target('debian', '13', 'trixie', 'riscv64', 'apt'), '3.4') is None


def test_native_default_and_unsupported_or_missing_consent():
    assert validate_native(ROCKY, [], 'system', False) == ('system', {})
    assert validate_native(ROCKY, ['2.8.15'], '2.8.1-1', False) == ('2.8', {})
    with pytest.raises(ValueError, match='not supported'):
        validate_native(ROCKY, ['3.4.10'], '3.4', True)
    with pytest.raises(ValueError, match='explicit authorization'):
        validate_native(DEBIAN, [], '3.4', False)
    with pytest.raises(ValueError, match='not available'):
        validate_native(ROCKY, [], '3.4', False)
    with pytest.raises(ValueError, match='not available'):
        validate_native(Target('', '', '', 'amd64', ''), [], 'system', False)
    with pytest.raises(ValueError):
        requested_series('system', 'docker')


def test_reads_os_release_values_as_data_and_keeps_only_package_metadata():
    from app.modules.service.haproxy_target import parse_target

    target, versions = parse_target(
        'ID="debian"\nVERSION_ID="13"\nVERSION_CODENAME=trixie\nRW_ARCH=x86_64\n'
        'RW_PM=apt\nRW_VERSION=1:3.0.12-2\nUNRELATED="ignored"\n'
    )
    assert target == DEBIAN
    assert versions == ['1:3.0.12-2']
    assert not parse_target('ID="unknown"\nRW_PM=apt')[0].native_known


def test_container_series_are_separate_and_tied_to_target_architecture():
    from app.modules.service.haproxy_releases import container_choices, container_image

    stable_series, stable = container_image(DEBIAN, '3.4', 'docker')
    newest_series, newest = container_image(DEBIAN, '3.5', 'docker')
    assert stable_series == '3.4' and ':3.4.10@sha256:' in stable
    assert newest_series == '3.5' and ':3.5.1@sha256:' in newest
    assert stable != newest
    unsupported = Target('debian', '13', 'trixie', 'riscv64', 'apt')
    assert not container_choices(unsupported, 'docker')
    assert not container_choices(Target('rocky', '10.0', 'red', 'x86_64', 'dnf'), 'podman')
