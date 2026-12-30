import os
import re
from packaging import version

import requests
from requests.adapters import HTTPAdapter
from requests.packages.urllib3.util.retry import Retry

import app.modules.db.sql as sql
import app.modules.db.roxy as roxy_sql
import app.modules.common.common as common
import app.modules.roxywi.common as roxywi_common
import app.modules.server.server as server_mod
from app.version import get_service_version
from app.modules.roxy_wi_tools import GetConfigVar
from app.modules.roxywi import logger
from app.modules.server.command import run_local


def deployment_mode() -> str:
	return str(GetConfigVar().get_config_var('main', 'deployment_mode', 'package')).lower()


def is_docker() -> bool:
	path = "/proc/self/cgroup"
	if not os.path.isfile(path):
		return False
	with open(path) as f:
		for line in f:
			if re.match(r"\d+:[\w=]+:/docker(-[ce]e)?/\w+", line):
				return True
	return_out = server_mod.subprocess_execute_with_rc('systemctl status rsyslog')
	if return_out['rc']:
		return True
	return False


def check_ver():
	return get_service_version()


def versions():
	current_ver = get_service_version()
	new_ver = roxy_sql.get_tool_new_version('roxy-wi')
	try:
		available = version.Version(new_ver) if new_ver and new_ver.strip() != '0' else None
	except version.InvalidVersion:
		available = None

	return {
		'current_ver': current_ver,
		'new_ver': new_ver.strip() if available else '',
		'need_update': int(available is not None and version.Version(current_ver) < available),
	}


def check_new_version(service):
	current_ver = check_ver()
	res = ''
	proxy_dict = common.return_proxy_dict()

	try:
		from app.modules.integrations.provider_profiles import active
		from app.modules.integrations.providers.version import check
		profile = active('version', 1)
		if profile:
			return check(profile, service, current_ver, proxy_dict)
		response = requests.get(f'https://roxy-wi.org/version/get/{service}', timeout=5, proxies=proxy_dict)
		if service == 'roxy-wi':
			requests.get(f'https://roxy-wi.org/version/send/{current_ver}', timeout=5, proxies=proxy_dict)

		res = response.content.decode(encoding='UTF-8')
	except requests.exceptions.RequestException as e:
		roxywi_common.logging('Roxy-WI server', f' {e}', roxywi=1)

	return res


def update_user_status() -> None:
	user_license = sql.get_setting('license')
	proxy_dict = common.return_proxy_dict()
	retry_strategy = Retry(
		total=3,
		status_forcelist=[429, 500, 502, 503, 504]
	)
	adapter = HTTPAdapter(max_retries=retry_strategy)
	roxy_wi_get_plan = requests.Session()
	roxy_wi_get_plan.mount("https://", adapter)
	json_body = {'license': user_license}
	roxy_wi_get_plan = requests.post('https://roxy-wi.org/user/license', timeout=5, proxies=proxy_dict, json=json_body)
	try:
		status = roxy_wi_get_plan.json()
		roxy_sql.update_user_status(status['status'], status['plan'], status['method'])
		roxywi_common.logging('Roxy-WI server', 'Update Roxy-WI user status', roxywi=1)
	except Exception as e:
		roxywi_common.logging('Roxy-WI server', f'error: Cannot get Roxy-WI user status {e}', roxywi=1)


def action_service(action: str, service: str) -> str:
	if deployment_mode() != 'package':
		return (
			'warning: Container services are managed by Compose, Podman Quadlet or Kubernetes. '
			'Additional Roxy-WI services are controlled through RabbitMQ.'
		)
	actions = {
		'start': 'enable --now',
		'stop': 'disable --now',
		'restart': 'restart',
	}
	if action not in actions or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._-]*', service):
		return 'error: Invalid service action'
	if not roxy_sql.get_user().Status:
		return 'warning: The service is disabled because you are not subscribed. Read <a href="https://roxy-wi.org/pricing" ' \
				   'title="Roxy-WI pricing" target="_blank">here</a> about subscriptions'
	if is_docker():
		command = ['sudo', '-n', 'supervisorctl', action, service]
	else:
		command = ['sudo', '-n', 'systemctl', *actions[action].split(), service]
	result = run_local(command, timeout=60)
	if not result.succeeded:
		logger.error('Local service action failed', service=service, action=action,
					 return_code=result.return_code, timed_out=result.timed_out)
		if result.timed_out:
			return f'error: Timed out waiting to {action} {service}. Refresh its status before retrying.'
		return f'error: Cannot {action} {service}. Check the web process sudo permissions and the service journal.'
	roxywi_common.logging('Roxy-WI server', f'The service {service} has been {action}ed', roxywi=1, login=1)
	return 'ok'


def update_plan():
	roxy_sql.insert_user_name('user')
	update_user_status()
