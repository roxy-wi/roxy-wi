"""HAProxy installer release policy for the selected registered target."""

import re
from dataclasses import dataclass

SERIES = ('2.8', '3.0', '3.2', '3.3', '3.4', '3.5')
SYSTEM = 'system'
_ARCH = {'x86_64': 'amd64', 'amd64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}
_APT = {'debian', 'ubuntu'}
_RPM = {'almalinux', 'amzn', 'centos', 'fedora', 'ol', 'rhel', 'rocky'}
_VERSION = re.compile(r'(?:[0-9]+:)?([0-9]+\.[0-9]+)\.[0-9]+(?:[+~._-].*)?\Z')
_LEGACY = re.compile(r'([0-9]+\.[0-9]+)\.[0-9]+(?:-[0-9]+)?\Z')


class ReleaseSelectionError(ValueError):
    """Client-safe HAProxy selection error."""


@dataclass(frozen=True)
class Target:
    distribution: str
    version: str
    codename: str
    architecture: str
    manager: str

    @property
    def native_known(self):
        return bool(self.version and self.architecture and (
            (self.distribution in _APT and self.manager == 'apt')
            or (self.distribution in _RPM and self.manager == 'dnf')
        ))


@dataclass(frozen=True)
class Source:
    uri: str
    suite: str
    key: str
    fingerprint: str
    sha256: str
    extension: str

    def inventory(self, series):
        suffix = series.replace('.', '')
        return {
            'uri': self.uri, 'suite': self.suite,
            'key': self.key, 'fingerprint': self.fingerprint, 'sha256': self.sha256,
            'path': f'/etc/apt/keyrings/roxywi-haproxy-{suffix}.{self.extension}',
            'source': f'/etc/apt/sources.list.d/roxywi-haproxy-{suffix}.sources',
        }


def optional_source(target, series):
    if target.manager != 'apt' or _ARCH.get(target.architecture) not in {'amd64', 'arm64'}:
        return None
    if (target.distribution, target.version, target.codename) == ('debian', '13', 'trixie') and series in (
        '3.2', '3.3', '3.4', '3.5'
    ):
        return Source(
            'https://haproxy.debian.net',
            f'trixie-backports-{series}',
            'https://haproxy.debian.net/haproxy-archive-keyring.gpg',
            'AEF2348766F371C689A7360095A42FE8353525F9',
            'bf5d90e2e278fca69901ade9e9c132b733df169eb88190704a26562b56b9b2e0',
            'gpg',
        )
    if (target.distribution, target.version, target.codename, series) == ('ubuntu', '26.04', 'resolute', '3.4'):
        return Source(
            'https://ppa.launchpadcontent.net/vbernat/haproxy-3.4/ubuntu',
            'resolute',
            'https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x3D653970FBAB0A890E4E4E9A0F14D8B0CF4EFE96',
            '3D653970FBAB0A890E4E4E9A0F14D8B0CF4EFE96',
            '3f346cadc74b6b6c6188bf0e17ac693324d2fd6787465ded43835c39b1e4ca74',
            'asc',
        )
    return None


def version_series(package_version):
    match = _VERSION.fullmatch(package_version.strip())
    return match[1] if match and match[1] in SERIES else None


def requested_series(value, engine):
    if value == SYSTEM and engine == 'native':
        return value
    if value in SERIES:
        return value
    # Retain old API spellings as a request for the same series, never as
    # permission to fall back to an unversioned package.
    match = _LEGACY.fullmatch(value or '')
    if match and match[1] in SERIES:
        return match[1]
    raise ReleaseSelectionError('Select an available HAProxy release series or Native System default')


def native_choices(target, versions):
    if not target.native_known:
        return []
    present = {version_series(value) for value in versions}
    choices = [{'version': SYSTEM, 'availability': 'configured'}]
    for series in SERIES:
        source = optional_source(target, series)
        if series in present:
            choices.append({'version': series, 'availability': 'configured'})
        elif source:
            choices.append({
                'version': series, 'availability': 'optional_source',
                'source': f'{source.uri} {source.suite}',
            })
        else:
            choices.append({'version': series, 'availability': 'unavailable'})
    return choices


def validate_native(target, versions, version, opt_in):
    series = requested_series(version, 'native')
    choice = next((entry for entry in native_choices(target, versions) if entry['version'] == series), None)
    if not choice or choice['availability'] == 'unavailable':
        raise ReleaseSelectionError('HAProxy release is not available on the selected server; refresh server information')
    if opt_in and (series == SYSTEM or not optional_source(target, series)):
        raise ReleaseSelectionError('Automatic HAProxy APT repository setup is not supported on the selected server for this series')
    if choice['availability'] == 'optional_source' and not opt_in:
        raise ReleaseSelectionError('The selected HAProxy series requires explicit authorization to add its APT source')
    source = optional_source(target, series) if opt_in else None
    return series, source.inventory(series) if source else {}


# Stable publisher tags and Linux manifest-list digests for amd64/arm64.
# Don't use the floating series tags: the publisher can move them to a dev build.
_IMAGES = {
    '2.8': ('2.8.34', 'f3b67d3ccc9cb4fa078f369204f15abb3e4a76c5f3ac25e5d86eab97cb5fb766'),
    '3.0': ('3.0.33', 'f3ea03443a7085810f848b0c89f2b447c717f0665fba691f6fbb2c6c59e1e4a8'),
    '3.2': ('3.2.29', 'b4a16103540469b77f6115a85dde9ccb723756d88819f886108e506e832bc264'),
    '3.3': ('3.3.20', '79d093adfff9b7398f97c068de5d1a44e70fb43de55e6417c6f1f94efe5566d3'),
    '3.4': ('3.4.10', '0a4812bf944641a237283fa76fcace075a00555b1d7edbda8bd1726504f6a523'),
    '3.5': ('3.5.1', 'bd77dbf4a6ef261d3b87c35658e8a155514f66e03d173159cfb3209bbdf6a642'),
}


def container_choices(target, engine):
    if not target.native_known or target.architecture not in _ARCH:
        return []
    if engine not in {'docker', 'podman'}:
        return []
    if engine == 'podman' and target.distribution in _RPM and target.version.split('.')[0] not in {'8', '9'}:
        return []
    return [{'version': series, 'availability': 'configured', 'image_version': version}
            for series, (version, _) in _IMAGES.items()]


def container_image(target, value, engine):
    series = requested_series(value, engine)
    if not any(choice['version'] == series for choice in container_choices(target, engine)):
        raise ReleaseSelectionError('This HAProxy image is not available for the selected server')
    version, digest = _IMAGES[series]
    # The digest identifies the verified index; both runtimes independently
    # select the platform-specific image inside it.
    return series, f'docker.io/haproxytech/haproxy-alpine:{version}@sha256:{digest}'
