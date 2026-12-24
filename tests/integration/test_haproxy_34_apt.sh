#!/usr/bin/env bash
# Run only package tasks, always inside a disposable target.
set -euo pipefail
case "${1:-}" in
  debian:trixie-slim|ubuntu:26.04) ;;
  *) echo "Pass debian:trixie-slim or ubuntu:26.04" >&2; exit 2 ;;
esac
repo="$(cd "$(dirname "$0")"/../.. && pwd)"
role="$repo/app/scripts/ansible/roles/haproxy"
# The Ubuntu installer must work even when the keyserver is unreachable.
"${CONTAINER_ENGINE:-docker}" run --rm -i -v "$role:/recipe:ro" \
  --add-host=keyserver.ubuntu.com:127.0.0.1 \
  -v "$repo/app/modules/service/haproxy_releases.py:/catalog.py:ro" \
  -e DEBIAN_FRONTEND=noninteractive "docker.io/library/$1" bash -sEeuo pipefail <<'CONTAINER'
# Keep assertion failures distinguishable from package-source/network issues.
# The playbook outputs below contain only disposable, public repository data.
phase='install test prerequisites'
report_failure() {
    local rc=$1 line=$2 command=$3
    printf 'APT integration failed: %s (line %s, exit %s): %s\n' "$phase" "$line" "$rc" "$command" >&2
    case "$phase" in
        'verify unavailable series'|'verify operator source collision'|'verify wrong checksum'|'verify wrong signer')
            if test -f output; then cat output >&2; fi
            ;;
        'verify unchanged operator source')
            if test -f repeat; then cat repeat >&2; fi
            ;;
    esac
}
trap 'report_failure "$?" "$LINENO" "$BASH_COMMAND"' ERR
apt-get update -qq
apt-get install -y --no-install-recommends ansible-core ca-certificates >/dev/null
phase='prepare disposable playbook'
cd "$(mktemp -d)"
cp /recipe/tasks/{check_series,check_series_apt,probe_series_apt,repository_series,install_apt,verify_binary}.yml .
cp -R /recipe/files .
cat > target.yml <<'PLAYBOOK'
- hosts: localhost
  connection: local
  vars:
    PROXY: ''
    HAPVER: '3.4'
    HAPROXY_TARGET: {manager: apt, codename: "{{ ansible_facts.distribution_release }}"}
  tasks:
    - include_tasks: check_series.yml
    - include_tasks: install_apt.yml
    - include_tasks: verify_binary.yml
PLAYBOOK

# Use the same backend catalog without importing the web application.
python3 - <<'PY'
import importlib.util
import json
import os
import platform
spec = importlib.util.spec_from_file_location('haproxy_releases', '/catalog.py')
catalog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(catalog)
release = {}
with open('/etc/os-release') as f:
    for line in f:
        if '=' in line:
            key, value = line.strip().split('=', 1)
            release[key] = value.strip('"')
target = catalog.Target(release['ID'], release['VERSION_ID'], release['VERSION_CODENAME'], platform.machine(), 'apt')
series, source = catalog.validate_native(target, [], '3.4', True)
with open('approved.json', 'w') as f:
    json.dump({'HAPROXY_SOURCE': source}, f)
PY
source_file=/etc/apt/sources.list.d/roxywi-haproxy-34.sources
expect_failure() {
    local expected="$1"
    shift
    if ansible-playbook target.yml "$@" > output 2>&1 || ! grep -Fq "$expected" output; then
        printf 'Expected playbook failure: %s\n' "$expected" >&2
        cat output >&2
        exit 1
    fi
}
assert_clean() {
    test ! -e "$source_file"
    test ! -e /etc/apt/keyrings/roxywi-haproxy-34.gpg
    test ! -e /etc/apt/keyrings/roxywi-haproxy-34.asc
}
# The stock releases provide an older release. An unavailable explicit
# series must never fall back to the distribution package.
phase='verify unavailable series'
expect_failure 'Cannot install HAProxy 3.4'
assert_clean
if grep -q '^ID=debian$' /etc/os-release; then
    phase='install distribution series'
    ansible-playbook target.yml -e HAPVER=3.0
    /usr/sbin/haproxy -v | grep '^HAProxy version 3[.]0[.]'
fi
phase='verify operator source collision'
echo '# operator managed' > "$source_file"
expect_failure 'Refuse to overwrite' -e @approved.json
grep -Fxq '# operator managed' "$source_file"
rm "$source_file"

# A changed key or wrong authorized signer must leave neither file behind.
phase='prepare incorrect signing identities'
python3 - <<'PY'
import json
with open('approved.json') as f:
    good = json.load(f)
for file, key, wrong in [('wrong-checksum.json', 'sha256', 'a'*64), ('wrong-signer.json', 'fingerprint', 'A'*40)]:
    result = {'HAPROXY_SOURCE': dict(good['HAPROXY_SOURCE'], **{key: wrong})}
    with open(file, 'w') as f:
        json.dump(result, f)
PY
phase='verify wrong checksum'
expect_failure 'Could not verify the HAProxy 3.4 repository' -e @wrong-checksum.json
grep -qi 'checksum' output
assert_clean
phase='verify wrong signer'
expect_failure 'Could not verify the HAProxy 3.4 repository' -e @wrong-signer.json
grep -Eq 'NO_PUBKEY|not signed|signatures|signature|Signing key' output
assert_clean

phase='install approved series'
ansible-playbook target.yml -e @approved.json
grep -q '^Signed-By: /etc/apt/keyrings/roxywi-haproxy-34' "$source_file"
/usr/sbin/haproxy -v | grep '^HAProxy version 3[.]4[.]'
mv "$source_file" /etc/apt/sources.list.d/operator.sources
sha256sum /etc/apt/sources.list.d/operator.sources /etc/apt/keyrings/roxywi-haproxy-34.* > before
phase='verify unchanged operator source'
ansible-playbook target.yml -e @approved.json > repeat || { cat repeat; exit 1; }
grep -q 'changed=0 ' repeat
test ! -e "$source_file"
sha256sum --check before
CONTAINER
