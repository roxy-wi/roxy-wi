import re
from urllib.parse import urlsplit

from app.modules.db import profile_owners
from app.modules.integrations.provider_profiles import Provider, Owner, active
from app.modules.roxywi.exception import RoxywiValidationError


def target(repo):
    if not isinstance(repo, str) or not re.fullmatch(r'[A-Za-z0-9._@:/-]+', repo):
        return None
    if repo.startswith('ssh://'):
        parts = urlsplit(repo)
        try:
            host, port, user, path = parts.hostname, parts.port or 22, parts.username, parts.path
        except ValueError:
            return None
        if parts.password is not None:
            return None
    else:
        match = re.fullmatch(r'([A-Za-z0-9_-]+)@([A-Za-z0-9.-]+):(.+)', repo)
        if not match:
            return None
        user, host, path = match.groups()
        port = 22
    if not user or not host or not path or user.startswith('-') or host.startswith('-'):
        return None
    return Owner(host, host=host, port=port, username=user)


def owners(group):
    result = {}
    for job in profile_owners.backup_rows('git', group):
        parsed = target(job.repo)
        if parsed:
            result[str(job.id)] = Owner(f'{parsed.host} · #{job.id}', host=parsed.host,
                                        port=parsed.port, username=parsed.username,
                                        identity=job.profile_identity)
    return result


SPEC = Provider('Git (SSH)', 'tcp', '', owners, port=22, username=True)


def options(group, job_id, repo, branch):
    expected = target(repo)
    connection = active('git', group, job_id, expected=expected)
    if not connection:
        return {}
    if not expected or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./-]*', branch or ''):
        raise RoxywiValidationError('An SSH remote and a branch are required')
    return {'PROFILE_GIT': True, 'PROFILE_PORT': connection.settings['port'],
            'PROFILE_TIMEOUT': connection.settings['timeout']}
