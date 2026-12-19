"""Read-only inventory of HAProxy packages on an authorized SSH target."""

import shlex

from app.modules.service.haproxy_releases import ReleaseSelectionError, Target


# Never source the target's os-release. Cached package metadata is sufficient
# here; the installation role will refresh and verify before modifying the host.
TARGET_COMMAND = r"""
exec 2>/dev/null
export LC_ALL=C
printf 'RW_ARCH=%s\n' "$(uname -m)"
grep -E '^(ID|VERSION_ID|VERSION_CODENAME|UBUNTU_CODENAME)=' /etc/os-release
if command -v apt-cache >/dev/null && command -v apt-get >/dev/null; then
    printf 'RW_PM=apt\n'
    apt-cache madison haproxy | awk -F'|' 'NF == 3 && $1 ~ /^ *haproxy *$/ {gsub(/^ +| +$/, "", $2); print "RW_VERSION=" $2}'
elif command -v dnf >/dev/null; then
    printf 'RW_PM=dnf\n'
    if versions=$(sudo -n dnf -q --cacheonly repoquery --available --archlist="$(uname -m)" --queryformat='%{epoch}:%{version}-%{release}' haproxy 2>/dev/null) ||
       versions=$(dnf -q --cacheonly repoquery --available --archlist="$(uname -m)" --queryformat='%{epoch}:%{version}-%{release}' haproxy 2>/dev/null); then
        printf '%s\n' "$versions" | sed -e '/^$/d' -e 's/^/RW_VERSION=/'
    fi
fi
"""


def parse_target(output):
    fields = {}
    versions = []
    for line in (output or '').splitlines():
        name, sep, value = line.partition('=')
        if not sep or name not in {'RW_ARCH', 'RW_PM', 'RW_VERSION', 'ID', 'VERSION_ID',
                                   'VERSION_CODENAME', 'UBUNTU_CODENAME'}:
            continue
        try:
            values = shlex.split(value)
        except ValueError:
            continue
        if len(values) != 1:
            continue
        if name == 'RW_VERSION':
            versions.append(values[0])
        else:
            fields[name] = values[0]
    return Target(
        fields.get('ID', ''), fields.get('VERSION_ID', ''),
        fields.get('VERSION_CODENAME') or fields.get('UBUNTU_CODENAME', ''),
        fields.get('RW_ARCH', ''), fields.get('RW_PM', ''),
    ), versions


def inspect_target(server_ip):
    from app.modules.server.ssh import ssh_connect

    # A fixed command, no interpolation from browser or remote files. Bound the
    # channel read and use the registered server's pinned host key as usual.
    from paramiko import SSHException

    try:
        return _read_target(ssh_connect, server_ip)
    except (OSError, EOFError, SSHException):
        raise ReleaseSelectionError('Could not read the selected server; refresh server information and check SSH') from None


def _read_target(ssh_connect, server_ip):
    with ssh_connect(server_ip, connect_timeout=4, banner_timeout=4) as connection:
        stdin, stdout, stderr = connection.ssh.exec_command(
            TARGET_COMMAND, timeout=6,
        )
        stdin.close()
        try:
            output = stdout.read(16385)
            if len(output) > 16384:
                return parse_target('')
            return parse_target(output.decode('utf-8', errors='replace'))
        finally:
            stdout.close()
            stderr.close()
