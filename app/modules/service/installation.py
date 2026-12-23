import os
import json
import re
import shlex
import subprocess
import tempfile
from pathlib import PurePosixPath
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from copy import deepcopy
from typing import Callable, Union, Literal
from urllib.parse import urlparse

import ansible
from ansible.module_utils.common.json import AnsibleJSONEncoder
from ansible.utils.unsafe_proxy import wrap_var
from packaging import version
from packaging.specifiers import SpecifierSet
from peewee import SqliteDatabase, fn
from werkzeug.utils import secure_filename

import app.modules.db.sql as sql
import app.modules.db.add as add_sql
import app.modules.db.ha_cluster as ha_sql
import app.modules.db.server as server_sql
from app.modules.service.ha_mutation import guarded_service
from app.modules.service import haproxy_install_mode
from app.modules.service.haproxy_releases import ReleaseSelectionError
from app.modules.roxywi.exception import RoxywiResourceNotFound, RoxywiConflictError
import app.modules.db.service as service_sql
import app.modules.service.udp as udp_mod
import app.modules.service.common as service_common
import app.modules.service.action as service_action
import app.modules.common.common as common
from app.modules.config import candidate, haproxy_files
from app.modules.common.time import utc_now
import app.modules.server.server as server_mod
import app.modules.roxywi.common as roxywi_common
from app.modules.roxy_wi_tools import GetConfigVar
from app.modules.server.ssh import return_ssh_keys_path
from app.modules.db.db_model import InstallationTasks, Server
from app.modules.roxywi.class_models import ServiceInstall, HAClusterRequest, HaproxyGlobalRequest, \
	HaproxyDefaultsRequest, HaproxyConfigRequest


_runtime_config = GetConfigVar()
_full_path = _runtime_config.get_config_var('main', 'fullpath', '/var/www/haproxy-wi')
_lib_path = _runtime_config.get_config_var('main', 'lib_path', '/var/lib/roxy-wi')
ANSIBLE_PROJECT_DIR = f'{_full_path}/app/scripts/ansible'
ANSIBLE_PRIVATE_DATA_DIR = _runtime_config.get_config_var(
	'ansible', 'private_data_dir', f'{_lib_path}/ansible'
)
ANSIBLE_INVENTORY_DIR = f'{ANSIBLE_PRIVATE_DATA_DIR}/inventory'
ANSIBLE_ROLES_DIR = _runtime_config.get_config_var(
	'ansible', 'roles_path', f'{ANSIBLE_PRIVATE_DATA_DIR}/roles'
)
ANSIBLE_COLLECTIONS_DIR = _runtime_config.get_config_var(
	'ansible', 'collections_path', f'{ANSIBLE_PRIVATE_DATA_DIR}/collections'
)
ANSIBLE_ROLE_SEARCH_PATHS = tuple(dict.fromkeys((
	ANSIBLE_ROLES_DIR,
	f'{ANSIBLE_PROJECT_DIR}/roles',
	'/usr/share/ansible/roles',
)))
ANSIBLE_COLLECTION_SEARCH_PATHS = tuple(dict.fromkeys((
	ANSIBLE_COLLECTIONS_DIR,
	'/usr/share/ansible/collections',
	'/usr/share/httpd/.ansible/collections',
)))
_ANSIBLE_ROLE_NAMES = (
	'apache', 'apache_exporter', 'backup', 'git_backup', 'haproxy',
	'haproxy_exporter', 'haproxy_geoip', 'haproxy_section', 'keepalived',
	'keepalived_exporter', 'ha_cluster_exporter', 'letsencrypt', 'letsencrypt_standalone', 'nginx',
	'nginx_exporter', 'nginx_geoip', 'nginx_section', 'node_exporter',
	's3_backup', 'udp', 'waf_haproxy', 'waf_nginx', 'podman_proxy', 'roxywi_service',
)
_ANSIBLE_PLAYBOOKS = {
	role: f'{ANSIBLE_PROJECT_DIR}/roles/{role}.yml'
	for role in _ANSIBLE_ROLE_NAMES
}


def _ansible_runner():
	# ansible-runner imports Linux-only modules. Keep route imports and unit
	# tests platform-neutral; load it only when an installation is executed.
	import ansible_runner

	return ansible_runner


_ANSIBLE_FAILURE_EVENTS = {
	'runner_on_failed',
	'runner_on_unreachable',
	'runner_on_async_failed',
	'error',
}


def _capture_ansible_failure(
		failures: list[dict], output_lines: list[str], event: dict,
) -> bool:
	"""Keep the useful failed-task events while allowing runner to persist them."""
	if event.get('event') in _ANSIBLE_FAILURE_EVENTS:
		failures.append(event)
	stdout = str(event.get('stdout') or '').strip()
	if stdout:
		output_lines.append(stdout)
	return True


def _ansible_event_error(event: dict) -> str:
	event_data = event.get('event_data') or {}
	result = event_data.get('res') or {}
	detail = ''
	if isinstance(result, dict):
		for key in ('msg', 'stderr', 'module_stderr', 'exception', 'stdout', 'module_stdout'):
			value = result.get(key)
			if value:
				detail = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
				break
	if not detail:
		detail = str(event.get('stdout') or 'Ansible task failed')
	return detail


def _ansible_runner_error(failure_events: list[dict], output_lines: list[str]) -> str:
	details = []
	for event in failure_events:
		detail = _ansible_event_error(event)
		if detail not in details:
			details.append(detail)
	if details:
		return ' | '.join(details)
	for output in reversed(output_lines):
		lines = [line.strip() for line in output.splitlines() if line.strip()]
		for line in reversed(lines):
			if '[Errno ' in line:
				return line[line.index('[Errno '):]
			if line.startswith('ERROR!'):
				return line.removeprefix('ERROR!').lstrip(': ')
	return 'Ansible execution failed'


def _ansible_stats_error(output: dict) -> str:
	parts = []
	failures = output.get('failures') or {}
	unreachable = output.get('dark') or {}
	if failures:
		parts.append(f"failed hosts: {', '.join(map(str, failures))}")
	if unreachable:
		parts.append(f"unreachable hosts: {', '.join(map(str, unreachable))}")
	return f"Installation failed ({'; '.join(parts)})"


def _ansible_runtime_environment() -> dict[str, str]:
	return {
		'ANSIBLE_LOCAL_TEMP': os.path.join(ANSIBLE_PRIVATE_DATA_DIR, 'tmp'),
		'ANSIBLE_SSH_CONTROL_PATH_DIR': os.path.join(ANSIBLE_PRIVATE_DATA_DIR, 'cp'),
	}


def _prepare_ansible_runtime_dirs() -> dict[str, str]:
	runtime_environment = _ansible_runtime_environment()
	for directory in runtime_environment.values():
		os.makedirs(directory, mode=0o700, exist_ok=True)
		if os.name == 'posix':
			os.chmod(directory, 0o700)
	return runtime_environment


def _authorize_installation_servers(json_data: dict) -> None:
	"""Authorize every server supplied in an installation request body."""
	for requested_server in json_data.get('servers') or []:
		server = server_sql.get_server(requested_server['id'])
		roxywi_common.require_active_group_access(server.group_id)


def _ansible_playbook(ansible_role: str) -> str:
	try:
		return _ANSIBLE_PLAYBOOKS[ansible_role]
	except (KeyError, TypeError) as exc:
		raise ValueError('Unsupported Ansible role') from exc


def _create_secure_inventory(inv: dict) -> str:
	"""Write an Ansible inventory to a unique owner-only temporary file."""
	os.makedirs(ANSIBLE_INVENTORY_DIR, mode=0o700, exist_ok=True)
	if os.name == 'posix':
		os.chmod(ANSIBLE_INVENTORY_DIR, 0o700)

	file_descriptor, inventory = tempfile.mkstemp(
		prefix='roxywi-inventory-', suffix='.json', dir=ANSIBLE_INVENTORY_DIR, text=True
	)
	try:
		with os.fdopen(file_descriptor, 'w', encoding='utf-8') as inventory_file:
			# Preserve literal strings through Ansible's JSON loader, including
			# nested config values that Ansible would otherwise template again.
			json.dump(wrap_var(inv), inventory_file, cls=AnsibleJSONEncoder, preprocess_unsafe=True)
		if os.name == 'posix':
			os.chmod(inventory, 0o600)
	except Exception:
		try:
			os.close(file_descriptor)
		except OSError:
			pass
		try:
			os.remove(inventory)
		except OSError:
			pass
		raise

	return inventory


def _remove_inventory(inventory: str) -> None:
	if not inventory:
		return
	inventory_root = os.path.realpath(ANSIBLE_INVENTORY_DIR)
	inventory_name = os.path.basename(inventory)
	safe_name = secure_filename(inventory_name)
	if (
		not safe_name
		or safe_name != inventory_name
		or not safe_name.startswith('roxywi-inventory-')
		or not safe_name.endswith('.json')
	):
		roxywi_common.logging('Roxy-WI server', 'error: Refusing to remove an invalid Ansible inventory path')
		return
	safe_inventory = os.path.realpath(os.path.join(inventory_root, safe_name))
	if os.path.dirname(safe_inventory) != inventory_root or os.path.realpath(inventory) != safe_inventory:
		roxywi_common.logging('Roxy-WI server', 'error: Refusing to remove an Ansible inventory outside its directory')
		return
	if os.path.exists(safe_inventory):
		try:
			os.remove(safe_inventory)
		except OSError as error:
			roxywi_common.logging('Roxy-WI server', f'error: Cannot remove temporary Ansible inventory: {error}')


def generate_udp_inv(listener_id: int, action: str) -> object:
	inv = {"server": {"hosts": {}}}
	server_ips = []
	listener = udp_mod.get_listener_config(listener_id)
	if listener['cluster_id']:
		server_ips = udp_mod.get_slaves_for_udp_listener(listener['cluster_id'], listener['vip'])
	elif listener['server_id']:
		server = server_sql.get_server(listener['server_id'])
		server_ips.append(server.ip)
	for server_ip in server_ips:
		inv['server']['hosts'][server_ip] = {
			'action': action,
			"vip": listener['vip'],
			"port": listener['port'],
			"id": listener['id'],
			"config": listener['config'],
			"lb_algo": listener['lb_algo'],
			"check_enabled": listener['check_enabled'],
			"delay_before_retry": listener['delay_before_retry'],
			"delay_loop": listener['delay_loop'],
			"retry": listener['retry'],
		}
	return inv, server_ips


def generate_geoip_inv(server_ip: str, installed_service: str, geoip_update: int) -> object:
	inv = {"server": {"hosts": {}}}
	server_ips = []

	inv['server']['hosts'][server_ip] = {
		'service_dir': common.return_nice_path(sql.get_setting(f'{installed_service}_dir')),
		'maxmind_key': sql.get_setting('maxmind_key'),
		'UPDATE': geoip_update

	}
	server_ips.append(server_ip)

	return inv, server_ips


def generate_kp_inv(json_data: json, installed_service) -> object:
	from app.modules.connectors import containers

	inv = {"server": {"hosts": {}}}
	server_ips = []
	cluster_id = int(json_data['cluster_id'])
	haproxy = json_data['services']['haproxy']['enabled']
	nginx = json_data['services']['nginx']['enabled']
	apache = json_data['services']['apache']['enabled']
	keepalived_path_logs = sql.get_setting('keepalived_path_logs')
	syn_flood_protect = str(json_data['syn_flood'])
	proxy_checks = {}
	for service in ('haproxy', 'nginx'):
		options = json_data['services'][service]
		if not options['enabled']:
			continue
		engine = installation_engine(options)
		proxy_checks[service] = {'engine': engine}
		if engine != 'native':
			# Match the container name used by the queued proxy installation.
			proxy_checks[service]['container'] = containers.name(
				sql.get_setting(f'{service}_container_name')
			)
	routers = {}
	vips = ha_sql.select_cluster_vips(cluster_id)

	for vip in vips:
		router_id = str(vip.router_id)
		vrid = vip.router_id.vrid
		if type(vrid) is not int or not 1 <= vrid <= 255:
			raise ValueError('Keepalived router has no valid VRID; complete database migrations before provisioning')
		routers[router_id] = {}
		routers[router_id]['vrid'] = vrid
		routers[router_id].setdefault('return_master', vip.return_master)
		routers[router_id].setdefault('vip', vip.vip)
		routers[router_id].setdefault('use_src', vip.use_src)
		slaves = ha_sql.select_cluster_slaves_for_inv(router_id)
		for slave in slaves:
			slave_ip = slave.server_id.ip
			routers[router_id].setdefault(slave_ip, dict())
			routers[router_id][slave_ip].setdefault('master', slave.master)
			routers[router_id][slave_ip].setdefault('eth', slave.eth)

	for v in json_data['servers']:
		s = server_sql.get_server(v['id'])
		inv['server']['hosts'][s.ip] = {
			"HAPROXY": haproxy,
			"NGINX": nginx,
			"APACHE": apache,
			"KEEPALIVED_PROXY_CHECKS": proxy_checks,
			"RESTART": 1,
			"SYN_FLOOD": syn_flood_protect,
			"keepalived_path_logs": keepalived_path_logs,
			"routers": routers
		}
		server_ips.append(s.ip)

	return inv, server_ips


def generate_waf_inv(server_ip: str, installed_service: str) -> object:
	inv = {"server": {"hosts": {}}}
	server_ips = []

	inv['server']['hosts'][server_ip] = {}
	if installed_service == 'haproxy':
		server_id = server_sql.get_server_by_ip(server_ip).server_id
		context = haproxy_files.configuration_context(server_ip, server_id, verify_startup=True)
		from app.modules.service import container_settings
		container = (container_settings.name(server_id, 'haproxy')
			if service_sql.select_service_setting(server_id, 'haproxy', 'dockerized') == '1' else '')
		inv['server']['hosts'][server_ip].update({
			'SERVICE_PATH': context['root'],
			'HAPROXY_CONFIG_PATH': context['main'],
			# The role supplies its temporary candidate and original checksum.
			'HAPROXY_CONFIG_COMMAND': shlex.split(candidate.candidate_command(
				'haproxy', context['main'], '', 'save', **context, container=container)),
		})
	elif installed_service == 'nginx':
		server_id = server_sql.get_server_by_ip(server_ip).server_id
		runtime = service_common.waf_runtime_settings('nginx', server_id)
		if runtime['container']:
			raise ValueError('Install the NGINX ModSecurity module in the container image before configuring WAF')
		if (not isinstance(runtime['main'], str) or not runtime['main'].startswith('/')
				or any(char in runtime['main'] for char in ('\x00', '\n', '\r', '\\'))):
			raise ValueError('Invalid NGINX main configuration path')
		root = common.get_waf_directory('nginx')
		# ModSecurity expands Include paths as shell words, even inside quotes.
		if not re.fullmatch(r'/[A-Za-z0-9_./:-]+', root):
			raise ValueError('ModSecurity requires nginx_dir to use ASCII letters, digits or / _ . : - characters, without spaces or quotes')
		inv['server']['hosts'][server_ip].update({
			'SERVICE_PATH': str(PurePosixPath(root).parent),
			'NGINX_CONFIG_PATH': runtime['main'],
			'NGINX_CONFIG_COMMAND': shlex.split(candidate.candidate_command(
				'nginx', runtime['main'], '', 'reload', root=root, **runtime,
				action_command=service_action.get_action_command('nginx', 'reload', server_id))),
		})
	else:
		raise ValueError('Unsupported WAF service')
	server_ips.append(server_ip)

	return inv, server_ips


def _verify_haproxy_server_address(server_id, address, registration_key):
	if (not isinstance(server_id, int) or not isinstance(address, str) or not address
			or not isinstance(registration_key, str) or not registration_key):
		raise ReleaseSelectionError('legacy_job')
	try:
		server = server_sql.get_server(server_id)
	except RoxywiResourceNotFound:
		raise ReleaseSelectionError('changed_address') from None
	if server is None or server.ip != address:
		raise ReleaseSelectionError('changed_address')
	if server.registration_key != registration_key:
		raise ReleaseSelectionError('changed_registration')


def _haproxy_installation_action(action):
	return bool(action and action.get('type') == 'service-installed' and action.get('service') == 'haproxy')


def _verify_haproxy_inventory(inv, server_ips, action=None):
	"""Use only the registration, ID and address captured before the release probe.

	Legacy queued jobs lack this binding: they must be resubmitted rather than
	implicitly acquiring consent or running against whatever now owns the IP.
	"""
	hosts = (inv or {}).get('server', {}).get('hosts', {})
	if not hosts or not server_ips or set(hosts) != set(server_ips) or len(hosts) != len(server_ips):
		raise ReleaseSelectionError('legacy_job')
	server_ids = []
	registrations = {}
	for address in server_ips:
		host = hosts[address]
		server_id = host.get('HAPROXY_SERVER_ID')
		if not host.get('HAPROXY_TARGET') or host.get('HAPROXY_SERVER_IP') != address:
			raise ReleaseSelectionError('legacy_job')
		registration = host.get('HAPROXY_SERVER_REGISTRATION')
		_verify_haproxy_server_address(server_id, address, registration)
		registrations[address] = (server_id, registration)
		server_ids.append(server_id)
	if len(set(server_ids)) != len(server_ids):
		raise ReleaseSelectionError('changed_address')
	if action is not None:
		nodes = action.get('request', {}).get('servers') or []
		approved = {node.get('haproxy_approved_ip'): (node.get('id'), node.get('haproxy_approved_registration')) for node in nodes}
		if (len(nodes) != len(server_ids) or approved != registrations
				or action.get('server_ips') != server_ips):
			raise ReleaseSelectionError('changed_address')
	return server_ids


def _validate_haproxy_target_releases(json_data):
	from app.modules.service.haproxy_target import inspect_target
	from app.modules.service.haproxy_releases import (
		container_image, requested_series, source_consent, validate_native,
	)

	engine = installation_engine(json_data['services']['haproxy'])
	for node in json_data.get('servers') or []:
		# Cluster and legacy API requests omit the selector. Explicit invalid
		# releases still fail instead of falling back.
		selected = node.get('version')
		if selected is None:
			selected = 'system' if engine == 'native' else '3.3'
		requested_series(selected, engine)
		server = server_sql.get_server(node['id'])
		server_ip, registration = server.ip, server.registration_key
		target, versions = inspect_target(server_ip)
		_verify_haproxy_server_address(node['id'], server_ip, registration)
		if engine == 'native':
			series, source = validate_native(target, versions, selected, node.get('configure_haproxy_apt'))
			if source and node.get('haproxy_apt_consent') != source_consent(
					node['id'], server_ip, registration, target, series, source):
				raise ReleaseSelectionError('changed_source')
			node['haproxy_source'] = source
		else:
			series, image = container_image(target, selected, engine)
			node['haproxy_image'] = image
		node['version'] = series
		node['haproxy_approved_ip'] = server_ip
		node['haproxy_approved_registration'] = registration
		node['haproxy_target'] = {
			'distribution': target.distribution, 'version': target.version,
			'codename': target.codename, 'architecture': target.architecture,
			'manager': target.manager,
		}
	# A later cluster-member probe must not invalidate an earlier member.
	for node in json_data.get('servers') or []:
		_verify_haproxy_server_address(node['id'], node['haproxy_approved_ip'], node['haproxy_approved_registration'])


def generate_haproxy_inv(json_data: ServiceInstall, installed_service: str) -> object:
	inv = {"server": {"hosts": {}}}
	slaves = []
	server_ips = []
	master_ip = 0
	hap_sock_p = str(sql.get_setting('haproxy_sock_port'))
	stats_port = str(sql.get_setting('haproxy_stats_port'))
	stats_user = sql.get_setting('haproxy_stats_user')
	stats_password = sql.get_setting('haproxy_stats_password')
	haproxy_dir = sql.get_setting('haproxy_dir')
	container_name = sql.get_setting('haproxy_container_name')
	haproxy_ver = json_data['servers'][0].get('version', '3.3.1-1')
	is_docker = json_data['services']['haproxy']['docker']

	for v in json_data['servers']:
		address = v.get('haproxy_approved_ip')
		_verify_haproxy_server_address(v['id'], address, v.get('haproxy_approved_registration'))
		if not v['master']:
			slaves.append(address)
		else:
			master_ip = address

		if 'version' in v:
			haproxy_ver = v['version']

		inv['server']['hosts'][address] = {
			"SOCK_PORT": hap_sock_p,
			"STAT_PORT": stats_port,
			"STATS_USER": stats_user,
			"CONT_NAME": container_name,
			"HAP_DIR": haproxy_dir,
			"STATS_PASS": stats_password,
			"HAPVER": haproxy_ver,
			"HAPROXY_APT_REPOSITORY": v.get('configure_haproxy_apt') is True,
			"HAPROXY_SOURCE": v.get('haproxy_source', {}),
			"HAPROXY_TARGET": v.get('haproxy_target', {}),
			"HAPROXY_SERVER_ID": v['id'],
			"HAPROXY_SERVER_IP": address,
			"HAPROXY_SERVER_REGISTRATION": v['haproxy_approved_registration'],
			"HAPROXY_IMAGE": v.get('haproxy_image', ''),
			"SYN_FLOOD": '0',
			"M_OR_S": v['master'],
			"MASTER": master_ip,
			"slaves": slaves,
			"DOCKER": is_docker
		}
		server_ips.append(address)

	return inv, server_ips


def installation_engine(options):
	"""An explicit engine wins; old docker booleans keep their original meaning."""
	engine = options.get('container_engine')
	if engine is None:
		return 'docker' if options.get('docker') else 'native'
	if engine not in ('native', 'docker', 'podman'):
		raise ValueError('Select Native, Docker or Podman')
	return engine


def podman_inventory(inv, service, json_data):
	from app.modules.connectors import containers
	for address, host in inv['server']['hosts'].items():
		host['service'] = service
		host['CONTAINER_ENGINE'] = 'podman'
		host['CONT_NAME'] = containers.name(host['CONT_NAME'])
		host['CERT_DIR'] = '/var/lib/roxy-wi/certificates/' + service
		host['LOG_DIR'] = sql.get_setting(service + '_path_logs').rstrip('/')
		host['SYN_FLOOD'] = bool(json_data.get('syn_flood'))
		host['service_dir'] = host.get('service_dir', host.get('HAP_DIR'))
		host['CONFIG_PATH'] = host.get('CONFIG_PATH', sql.get_setting(service + '_config_path'))
		if service == 'haproxy':
			host['IMAGE'] = host['HAPROXY_IMAGE']
		else:
			host['IMAGE'] = {'nginx': 'docker.io/library/nginx:stable-alpine', 'apache': 'docker.io/library/httpd:2.4-alpine'}[service]
	return inv


def generate_section_inv(json_data: dict, cfg: str, service: Literal['haproxy', 'nginx']) -> dict:
	cert_path = sql.get_setting('cert_path')
	service_dir = sql.get_setting(f'{service}_dir')
	if 'external-check command' in json_data:
		raise Exception('External check command is not supported for HAProxy')
	inv = {"server": {"hosts": {}}}
	inv['server']['hosts']['localhost'] = {
		"config": json_data,
		"cert_path": cert_path,
		"service_dir": service_dir,
		"cfg": cfg,
		"action": 'create'
	}
	return inv


def generate_section_inv_for_del(cfg: str, section_type: str, section_name: str) -> dict:
	config = {'type': section_type, 'name': section_name}
	inv = {"server": {"hosts": {}}}
	inv['server']['hosts']['localhost'] = {
		"config": config,
		"cfg": cfg,
		"action": 'delete'
	}

	return inv


def generate_section_preview(json_data: dict, service: Literal['haproxy', 'nginx']) -> str:
	"""Render a preview in a private per-request directory and always clean it up."""
	if service not in ('haproxy', 'nginx'):
		raise ValueError('Unsupported section service')
	runtime_environment = _prepare_ansible_runtime_dirs()
	with tempfile.TemporaryDirectory(
		prefix=f'roxywi-{service}-section-', dir=runtime_environment['ANSIBLE_LOCAL_TEMP'],
	) as directory:
		extension = 'cfg' if service == 'haproxy' else 'conf'
		cfg = os.path.join(directory, f'generated-config.{extension}')
		# HAProxy's blockinfile requires an existing file. Close it before Ansible
		# runs so that its modules can replace it atomically.
		with open(cfg, 'x', encoding='utf-8'):
			pass
		inv = generate_section_inv(json_data, cfg, service)
		output = run_ansible_locally(inv, f'{service}_section')
		if output.get('failures') or output.get('dark'):
			raise RuntimeError(_ansible_stats_error(output))
		with open(cfg, encoding='utf-8') as config_file:
			return config_file.read()


def generate_service_inv(json_data: ServiceInstall, installed_service: str) -> object:
	inv = {"server": {"hosts": {}}}
	server_ips = []
	stats_user = sql.get_setting(f'{installed_service}_stats_user')
	stats_password = sql.get_setting(f'{installed_service}_stats_password')
	stats_port = str(sql.get_setting(f'{installed_service}_stats_port'))
	stats_page = sql.get_setting(f'{installed_service}_stats_page')
	config_path = sql.get_setting(f'{installed_service}_config_path')
	service_dir = sql.get_setting(f'{installed_service}_dir')
	container_name = sql.get_setting(f'{installed_service}_container_name')
	is_docker = json_data['services'][installed_service]['docker']

	for v in json_data['servers']:
		s = server_sql.get_server(v['id'])
		if installed_service == 'apache' and installation_engine(json_data['services'][installed_service]) != 'podman':
			correct_service_name = service_common.get_correct_apache_service_name(server_id=v['id'])
			if service_dir == '/etc/httpd' and correct_service_name == 'apache2':
				service_dir = '/etc/apache2'
			elif service_dir == '/etc/apache2' and correct_service_name == 'httpd':
				service_dir = '/etc/httpd'

		inv['server']['hosts'][s.ip] = {
			"STAT_PORT": stats_port,
			"DOCKER": is_docker,
			"STATS_USER": stats_user,
			"CONT_NAME": container_name,
			"STATS_PASS": stats_password,
			"service_dir": service_dir,
			"SYN_FLOOD": "0",
			"CONFIG_PATH": config_path,
			"STAT_PAGE": stats_page,
			"service": installed_service,
		}
		server_ips.append(s.ip)

	return inv, server_ips


@guarded_service
def run_ansible(inv: dict, server_ips: list, ansible_role: str) -> dict:
	proxy = sql.get_setting('proxy')
	proxy_serv = proxy if proxy not in (None, '', 'None') else ''
	tags = ''
	agent_pid = None
	inventory = ''
	failure_events = []
	output_lines = []
	ansible_runtime_environment = {}
	pinned_hosts = None
	approved_keys = []

	playbook = _ansible_playbook(ansible_role)
	try:
		try:
			agent_pid = server_mod.start_ssh_agent()
		except Exception as error:
			raise RuntimeError(f'Cannot start SSH agent: {error}') from error

		ansible_runtime_environment = _prepare_ansible_runtime_dirs()
		if ansible_role not in ('ha_cluster_exporter', 'podman_proxy', 'roxywi_service'):
			_install_ansible_collections()
		_prepare_service_collections(inv, ansible_role)
		_install_ansible_roles(ansible_role)

		bound_haproxy = any('HAPROXY_SERVER_ID' in host for host in inv['server']['hosts'].values())
		if bound_haproxy:
			_verify_haproxy_inventory(inv, server_ips)
		for server_ip in server_ips:
			if server_ip != 'localhost':
				ssh_settings = return_ssh_keys_path(server_ip)
				if ssh_settings.get('host_key'):
					approved_keys.append(ssh_settings['host_key'])
				if ssh_settings['enabled']:
					inv['server']['hosts'][server_ip]['ansible_ssh_private_key_file'] = ssh_settings['key']
				inv['server']['hosts'][server_ip]['ansible_password'] = ssh_settings['password']
				inv['server']['hosts'][server_ip]['ansible_user'] = ssh_settings['user']
				inv['server']['hosts'][server_ip]['ansible_port'] = ssh_settings['port']
				inv['server']['hosts'][server_ip]['ansible_become'] = True

				if ssh_settings['enabled']:
					server_mod.add_key_to_agent(ssh_settings, agent_pid)

			inv['server']['hosts'][server_ip]['PROXY'] = proxy_serv

			if 'DOCKER' in inv['server']['hosts'][server_ip] and ansible_role != 'podman_proxy':
				tags = 'docker' if inv['server']['hosts'][server_ip]['DOCKER'] else 'system'

		if ansible_role in ('ha_cluster_exporter', 'podman_proxy'):
			from app.modules.pacemaker.exporter import pin_ansible_hosts
			os.makedirs(ANSIBLE_INVENTORY_DIR,mode=0o700,exist_ok=True)
			pinned_hosts=pin_ansible_hosts(server_ips,ANSIBLE_INVENTORY_DIR)
			for server_ip in server_ips:
				inv['server']['hosts'][server_ip]['ansible_ssh_common_args'] = shlex.join(
					['-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + pinned_hosts,
					 '-o', 'GlobalKnownHostsFile=/dev/null'])
		elif approved_keys:
			from app.modules.server.host_keys import write_known_hosts
			os.makedirs(ANSIBLE_INVENTORY_DIR, mode=0o700, exist_ok=True)
			pinned_hosts = write_known_hosts(approved_keys, ANSIBLE_INVENTORY_DIR)
			for pin in approved_keys:
				inv['server']['hosts'][pin['host']]['ansible_ssh_common_args'] = shlex.join(
					['-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=' + pinned_hosts,
					 '-o', 'GlobalKnownHostsFile=/dev/null'])
		inventory = _create_secure_inventory(inv)
		envvars = {
			'ANSIBLE_DISPLAY_OK_HOSTS': 'no',
			'ANSIBLE_SHOW_CUSTOM_STATS': 'no',
			'ANSIBLE_DISPLAY_SKIPPED_HOSTS': 'no',
			'ANSIBLE_DEPRECATION_WARNINGS': 'no',
			'ANSIBLE_HOST_KEY_CHECKING': 'yes',
			'ANSIBLE_SSH_USETTY': 'false',
			'ACTION_WARNINGS': 'no',
			'LOCALHOST_WARNING': 'no',
			'COMMAND_WARNINGS': 'no',
			'AWX_DISPLAY': False,
			'SSH_AUTH_PID': agent_pid['pid'],
			'SSH_AUTH_SOCK': agent_pid['socket'],
			'ANSIBLE_PYTHON_INTERPRETER': '/usr/bin/python3',
			'ANSIBLE_ROLES_PATH': os.pathsep.join(ANSIBLE_ROLE_SEARCH_PATHS),
			'ANSIBLE_COLLECTIONS_PATH': os.pathsep.join(ANSIBLE_COLLECTION_SEARCH_PATHS),
			**ansible_runtime_environment,
		}
		if bound_haproxy:
			_verify_haproxy_inventory(inv, server_ips)
		result = _ansible_runner().run(
			private_data_dir=ANSIBLE_PRIVATE_DATA_DIR,
			inventory=inventory,
			envvars=envvars,
			playbook=playbook,
			tags=tags,
			event_handler=lambda event: _capture_ansible_failure(
				failure_events, output_lines, event
			),
		)
		if result.rc != 0:
			raise RuntimeError(_ansible_runner_error(failure_events, output_lines))
		return _ansible_result_stats(result, ansible_role)
	finally:
		_remove_inventory(inventory)
		if agent_pid is not None:
			if pinned_hosts:
				try: os.remove(pinned_hosts)
				except FileNotFoundError: pass
				except OSError:
					roxywi_common.logging('Roxy-WI server', 'error: Cannot remove temporary SSH host key file')
			try:
				server_mod.stop_ssh_agent(agent_pid)
			except Exception as error:
				roxywi_common.logging('Roxy-WI server', f'error: Cannot stop SSH agent {error}')


def run_ansible_locally(inv: dict, ansible_role: str) -> dict:
	proxy = sql.get_setting('proxy')
	inv['server']['hosts']['localhost']['PROXY'] = proxy if proxy not in (None, '', 'None') else ''
	ansible_runtime_environment = _prepare_ansible_runtime_dirs()
	_prepare_service_collections(inv, ansible_role)

	envvars = {
		'ANSIBLE_REMOTE_TEMP': os.path.join(ANSIBLE_PRIVATE_DATA_DIR, 'remote-tmp'),
		'ANSIBLE_DISPLAY_OK_HOSTS': 'no',
		'ANSIBLE_SHOW_CUSTOM_STATS': 'no',
		'ANSIBLE_DISPLAY_SKIPPED_HOSTS': "no",
		'ANSIBLE_DEPRECATION_WARNINGS': "no",
		'ANSIBLE_HOST_KEY_CHECKING': "yes",
		'ACTION_WARNINGS': "no",
		'LOCALHOST_WARNING': "no",
		'COMMAND_WARNINGS': "no",
		'AWX_DISPLAY': False,
		'ANSIBLE_PYTHON_INTERPRETER': '/usr/bin/python3',
		'ANSIBLE_ROLES_PATH': os.pathsep.join(ANSIBLE_ROLE_SEARCH_PATHS),
		'ANSIBLE_COLLECTIONS_PATH': os.pathsep.join(ANSIBLE_COLLECTION_SEARCH_PATHS),
		**ansible_runtime_environment,
	}
	playbook = _ansible_playbook(ansible_role)
	inventory = ''
	failure_events = []
	output_lines = []
	try:
		inventory = _create_secure_inventory(inv)
		result = _ansible_runner().run(
			private_data_dir=ANSIBLE_PRIVATE_DATA_DIR,
			inventory=inventory,
			envvars=envvars,
			playbook=playbook,
			event_handler=lambda event: _capture_ansible_failure(
				failure_events, output_lines, event
			),
		)
		if result.rc != 0:
			raise RuntimeError(_ansible_runner_error(failure_events, output_lines))
		return _ansible_result_stats(result, ansible_role)
	finally:
		_remove_inventory(inventory)


def service_actions_after_install(server_ips: list[str], service: str, json_data: dict) -> None:
	engine = installation_engine(json_data['services'][service]) if service != 'keepalived' else 'native'
	server_ids = [server_sql.get_server_by_ip(ip).server_id for ip in server_ips]
	with haproxy_install_mode.guard(service, server_ids):
		haproxy_install_mode.validate_switch(service, server_ids, engine)
		_service_actions_after_install(server_ips, server_ids, service, engine)


def _service_actions_after_install(server_ips, server_ids, service, engine):
	update_functions = {
		'haproxy': service_sql.update_haproxy,
		'nginx': service_sql.update_nginx,
		'apache': service_sql.update_apache,
		'keepalived': service_sql.update_keepalived,
	}

	for server_ip, server_id in zip(server_ips, server_ids):
		try:
			update_functions[service](server_ip)
		except Exception as e:
			roxywi_common.handle_exceptions(e, 'Roxy-WI server', f'Cannot activate {service} on server {server_ip}')
		if service != 'keepalived':
			is_docker = engine != 'native'
			service_sql.insert_or_update_service_setting(server_id, service, 'restart', '1')
			if is_docker:
				service_sql.insert_or_update_service_setting(server_id, service, 'dockerized', '1')
			else:
				service_sql.insert_or_update_service_setting(server_id, service, 'dockerized', '0')
			for key, value in {'container_engine': 'podman' if engine == 'podman' else 'docker',
				'container_owner': 'root', 'container_name': sql.get_setting(service + '_container_name'),
				'container_unit': 'roxywi-' + service + '.service' if engine == 'podman' else '',
				'certificate_directory': '/var/lib/roxy-wi/certificates/' + service if engine == 'podman' else ''}.items():
				service_sql.insert_or_update_service_setting(server_id, service, key, value)
		if service == 'haproxy':
			try:
				_create_default_config_in_db(server_id, container=engine == 'podman')
			except Exception:
				pass


def waf_actions_after_install(server_ip: str, service: str) -> None:
	from app.modules.db import waf as waf_sql

	if service == 'haproxy':
		waf_sql.insert_waf_metrics_enable(server_ip, '0')
		waf_sql.insert_waf_rules(server_ip)
	elif service == 'nginx':
		waf_sql.insert_nginx_waf_rules(server_ip)
		waf_sql.insert_waf_nginx_server(server_ip)
	else:
		raise ValueError('Unsupported WAF service')


def _create_default_config_in_db(server_id: int, *, container=False) -> None:
	hap_sock_p = sql.get_setting('haproxy_sock_port')
	stats_port = sql.get_setting('haproxy_stats_port')
	stats_user = sql.get_setting('haproxy_stats_user')
	stats_password = sql.get_setting('haproxy_stats_password')
	config = HaproxyGlobalRequest(
		socket=[f'*:{hap_sock_p} level admin', '/var/run/haproxy.sock mode 600 level admin', '/var/lib/haproxy/stats']
	)
	if container:
		config.chroot = None
		config.daemon = False
		config.log = ['127.0.0.1 len 8192 local0']
		config.socket = [f'*:{hap_sock_p} level admin', '/var/run/haproxy.sock mode 600 level admin']
	add_sql.insert_or_update_new_section(server_id, 'global', 'global', config)
	add_sql.insert_or_update_new_section(server_id, 'defaults', 'defaults', HaproxyDefaultsRequest())
	option = (
		'http-request use-service prometheus-exporter if { path /metrics }\r\nstats enable\r\nstats uri /stats\r\n'
		f'stats realm HAProxy-04\\ Statistics\r\nstats auth {stats_user}:{stats_password}\r\nstats admin if TRUE'
	)
	stats_config = HaproxyConfigRequest(
		binds=[{'ip': '', 'port': stats_port}],
		option=option,
		type='listen',
		name='stats',
	)
	add_sql.insert_new_section(server_id, 'listen', 'stats', stats_config)


_cluster_haproxy_selection = ContextVar('cluster_haproxy_selection', default=None)


def _cluster_registration_snapshot(data):
	"""Bind every selected member before probing any remote target."""
	approved = {}
	for member in data.get('servers') or []:
		server = server_sql.get_server(member['id'])
		roxywi_common.require_active_group_access(server.group_id)
		approved[member['id']] = (server.ip, server.registration_key, server.group_id)
	return approved


def _locked_installation_servers(server_ids):
	# A stable row-lock order also serializes standalone and cluster enqueue
	# requests on MySQL. SQLite takes the write reservation before this read.
	query = Server.select(Server.server_id, Server.ip, Server.registration_key, Server.group_id).where(
		Server.server_id.in_(server_ids)).order_by(Server.server_id)
	if not isinstance(Server._meta.database, SqliteDatabase):
		query = query.for_update()
	return {row.server_id: (row.ip, row.registration_key, row.group_id) for row in query}


@contextmanager
def _reserve_cluster_enqueue(approved, *, install_haproxy, engine):
	"""Commit the cluster and all its durable outbox inserts as one DB mutation."""
	database = InstallationTasks._meta.database
	with database.atomic(*(('IMMEDIATE',) if isinstance(database, SqliteDatabase) else ())):
		locked = _locked_installation_servers(list(approved))
		if {ident: values[0] for ident, values in locked.items()} != {
				ident: values[0] for ident, values in approved.items()}:
			raise ReleaseSelectionError('changed_address')
		if locked != approved:
			raise ReleaseSelectionError('changed_registration')
		for _address, _registration, group_id in locked.values():
			roxywi_common.require_active_group_access(group_id)
		if install_haproxy:
			haproxy_install_mode.validate_switch('haproxy', list(approved), engine)
			# This is a current read under the same reservation used by the
			# standalone enqueue. The earlier probe-time check was advisory.
			if active_haproxy_installations(list(approved), locking=True):
				raise RoxywiConflictError('HAProxy installation is already queued or running on the selected server')
		yield


@contextmanager
def cluster_installation_guard(body: HAClusterRequest):
	"""Probe first, then hold the DB reservation through cluster save and enqueue."""
	previous = _cluster_haproxy_selection.get()
	if previous is not None and previous[0] is body:
		yield
		return
	data = body.model_dump(mode='json')
	options = data['services'].get('haproxy', {})
	install_haproxy = bool(options.get('enabled'))
	engine = installation_engine(options)
	if not install_haproxy and not body.reconfigure:
		yield
		return
	server_ids = [server['id'] for server in data.get('servers') or []]
	if body.reconfigure and not server_ids:
		raise ReleaseSelectionError('no_members')
	approved = _cluster_registration_snapshot(data)
	with haproxy_install_mode.guard('haproxy' if install_haproxy else 'keepalived', server_ids):
		if install_haproxy:
			haproxy_install_mode.validate_switch('haproxy', server_ids, engine)
			_validate_haproxy_target_releases(data)
			if body.reconfigure and active_haproxy_installations(server_ids):
				raise RoxywiConflictError('HAProxy installation is already queued or running on the selected server')
		token = _cluster_haproxy_selection.set((body, data['servers']))
		try:
			# All remote inspection happened before the write transaction.
			# Nested create/update/queue transactions become savepoints; no job
			# becomes visible to a publisher until the complete request commits.
			with (_reserve_cluster_enqueue(approved, install_haproxy=install_haproxy, engine=engine)
				  if body.reconfigure else nullcontext()):
				yield
		finally:
			_cluster_haproxy_selection.reset(token)


@guarded_service
def install_service(service: str, json_data: Union[str, ServiceInstall, HAClusterRequest], cluster_id: int = None) -> int:
	generate_functions = {
		'haproxy': generate_haproxy_inv,
		'nginx': generate_service_inv,
		'apache': generate_service_inv,
		'keepalived': generate_kp_inv,
	}

	prepared = _cluster_haproxy_selection.get()
	use_prepared = service == 'haproxy' and prepared is not None and prepared[0] is json_data
	json_data = json_data.model_dump(mode='json')
	if use_prepared:
		json_data['servers'] = deepcopy(prepared[1])
	for name, options in (json_data.get('services') or {}).items():
		if options.get('container_engine') is None and json_data.get('container_engine') is not None:
			options['container_engine'] = json_data['container_engine']
		engine = installation_engine(options)
		if name == 'keepalived' and engine == 'podman':
			raise ValueError('Keepalived provisioning uses native packages; adopt a supported existing container in service settings')
		options['docker'] = engine != 'native'
	for node in json_data.get('servers') or []:
		if node.get('configure_haproxy_apt') and (
			service != 'haproxy' or installation_engine(json_data['services'][service]) != 'native'
		):
			raise ValueError('APT repository setup requires native HAProxy')
	if cluster_id:
		json_data['cluster_id'] = cluster_id
	_authorize_installation_servers(json_data)
	server_ids = [node['id'] for node in json_data.get('servers') or []]
	engine = installation_engine((json_data.get('services') or {}).get(service, {}))
	with haproxy_install_mode.guard(service, server_ids):
		haproxy_install_mode.validate_switch(service, server_ids, engine)
		if service == 'haproxy' and not use_prepared:
			_validate_haproxy_target_releases(json_data)
		try:
			inv, server_ips = generate_functions[service](json_data, service)
			if engine == 'podman':
				inv = podman_inventory(inv, service, json_data)
		except ReleaseSelectionError:
			raise
		except Exception as e:
			raise Exception(f'Cannot generate inv {service}: {e}')
		try:
			success_action = {
				'type': 'service-installed',
				'server_ips': server_ips,
				'service': service,
				'request': json_data,
			}
			role = 'podman_proxy' if engine == 'podman' else service
			if service == 'haproxy':
				_verify_haproxy_inventory(inv, server_ips, success_action)
			return run_ansible_thread(
				inv, server_ips, role, service.title(), success_action=success_action
			)
		except (ReleaseSelectionError, RoxywiConflictError):
			raise
		except Exception as e:
			raise Exception(f'Cannot install {service}: {e}')


@contextmanager
def _galaxy_install_lock():
	"""Serialize Galaxy writes when operations workers share the data volume."""
	os.makedirs(ANSIBLE_PRIVATE_DATA_DIR, mode=0o750, exist_ok=True)
	lock_path = os.path.join(ANSIBLE_PRIVATE_DATA_DIR, '.galaxy-install.lock')
	with open(lock_path, 'a+', encoding='utf-8') as lock_file:
		if os.name == 'posix':
			import fcntl
			fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
		try:
			yield
		finally:
			if os.name == 'posix':
				fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _galaxy_environment() -> dict:
	environment = os.environ.copy()
	environment.update(_ansible_runtime_environment())
	proxy = sql.get_setting('proxy')
	if proxy is not None and proxy != '' and proxy != 'None':
		parsed_proxy = urlparse(proxy)
		if parsed_proxy.scheme not in {'http', 'https'} or not parsed_proxy.hostname:
			raise ValueError('Proxy must be a valid HTTP or HTTPS URL')
		if any(character in proxy for character in ('\r', '\n', '\x00')):
			raise ValueError('Proxy contains invalid control characters')
		environment['HTTPS_PROXY'] = proxy
	return environment


def _role_is_installed(role_name: str) -> bool:
	return any(os.path.isdir(os.path.join(path, role_name)) for path in ANSIBLE_ROLE_SEARCH_PATHS)


def _collection_is_installed(collection: str) -> bool:
	name, _, constraint = collection.partition(':')
	collection_path = os.path.join('ansible_collections', *name.split('.'))
	for search_path in ANSIBLE_COLLECTION_SEARCH_PATHS:
		path = os.path.join(search_path, collection_path)
		if not os.path.isdir(path):
			continue
		if not constraint:
			return True
		try:
			with open(os.path.join(path, 'MANIFEST.json'), encoding='utf-8') as manifest:
				installed_version = json.load(manifest)['collection_info']['version']
			# Ansible loads the first directory, even if a later one is newer.
			return isinstance(installed_version, str) and version.parse(installed_version) in SpecifierSet(constraint)
		except (OSError, ValueError, KeyError):
			return False
	return False


def _install_ansible_roles(ansible_role: str) -> None:
	requirements = {
		'nginx': ('nginxinc.nginx', 'nginxinc.nginx,0.24.3'),
		'haproxy_exporter': (
			'bdellegrazie.ansible-role-prometheus_exporter',
			'bdellegrazie.ansible-role-prometheus_exporter',
		),
		'nginx_exporter': (
			'bdellegrazie.ansible-role-prometheus_exporter',
			'bdellegrazie.ansible-role-prometheus_exporter',
		),
		'apache_exporter': (
			'bdellegrazie.ansible-role-prometheus_exporter',
			'bdellegrazie.ansible-role-prometheus_exporter',
		),
	}
	requirement = requirements.get(ansible_role)
	if requirement is None or _role_is_installed(requirement[0]):
		return
	with _galaxy_install_lock():
		if _role_is_installed(requirement[0]):
			return
		os.makedirs(ANSIBLE_ROLES_DIR, mode=0o750, exist_ok=True)
		result = subprocess.run(
			[
				'ansible-galaxy', 'role', 'install', requirement[1], '-f',
				'--roles-path', ANSIBLE_ROLES_DIR,
			],
			env=_galaxy_environment(),
			check=False,
		)
		if result.returncode != 0:
			raise RuntimeError(f'Cannot install the {requirement[0]} Ansible role')


def _ansible_result_stats(result, ansible_role: str) -> dict:
	"""Include optional-service facts omitted by Runner.stats in runner 2.x."""
	if ansible_role != 'roxywi_service':
		return result.stats
	stats = dict(result.stats or {})
	for event in getattr(result, 'events', ()):
		if event.get('event') == 'playbook_on_stats':
			stats['artifact_data'] = event.get('event_data', {}).get('artifact_data', {})
	return stats


def _prepare_service_collections(inv: dict, ansible_role: str) -> None:
	"""Install only the collection required by the selected worker runtime."""
	if ansible_role != 'roxywi_service':
		return
	for host in inv['server']['hosts'].values():
		request = host.get('roxywi_install', {})
		if request.get('stage') != 'install':
			continue
		collection = {'docker': 'community.docker:>=4.0.0,<5.0.0',
			'podman': 'containers.podman:>=1.21.2,<2.0.0'}.get(request.get('engine'))
		if collection:
			collections = (collection,)
			if request.get('engine') == 'docker':
				collections += ('community.general:>=9.0.0,<12.0.0',)  # Core 2.16-compatible repository role.
			_install_ansible_collections(collections)


def _install_ansible_collections(collections=None) -> None:
	if collections is None:
		collections = ('community.general', 'ansible.posix', 'community.docker', 'community.grafana', 'ansible.netcommon', 'ansible.utils')
	trouble_link = 'Read <a href="https://roxy-wi.org/troubleshooting#ansible_collection" target="_blank" class="link">troubleshooting</a>'
	missing_collections = [collection for collection in collections if not _collection_is_installed(collection)]
	if not missing_collections:
		return

	with _galaxy_install_lock():
		os.makedirs(ANSIBLE_COLLECTIONS_DIR, mode=0o750, exist_ok=True)
		for collection in missing_collections:
			if _collection_is_installed(collection):
				continue
			try:
				command = [
					'ansible-galaxy', 'collection', 'install', collection,
					'--collections-path', ANSIBLE_COLLECTIONS_DIR,
				]
				if version.parse(ansible.__version__) < version.parse('2.13.9'):
					command.extend(['--server', 'https://old-galaxy.ansible.com/'])
				exit_code = subprocess.run(command, env=_galaxy_environment(), check=False).returncode
			except Exception as e:
				roxywi_common.handle_exceptions(
					e, 'Roxy-WI server', f'Cannot install as collection. {trouble_link}'
				)
			else:
				if exit_code != 0:
					raise Exception(f'error: Ansible collection installation was not successful: {exit_code}. {trouble_link}')


def active_haproxy_installations(server_ids, *, locking=False):
    """Return active HAProxy service jobs intersecting the requested server IDs."""
    ids = {int(ident) for ident in server_ids}
    query = InstallationTasks.select(InstallationTasks.id, InstallationTasks.server_ids,
                                     InstallationTasks.group_id).where(
        (InstallationTasks.operation_type == 'ansible') &
        (fn.LOWER(InstallationTasks.service_name) == 'haproxy') &
        InstallationTasks.status.in_(('created', 'published', 'running')))
    if locking and not isinstance(InstallationTasks._meta.database, SqliteDatabase):
        query = query.for_update()
    return [task for task in query if ids.intersection(int(ident) for ident in (task.server_ids or []))]


@contextmanager
def _reserve_haproxy_enqueue(inv, server_ips, action, server_ids):
    """Serialize check + enqueue across controllers, not just local file locks."""
    database = InstallationTasks._meta.database
    with database.atomic(*(('IMMEDIATE',) if isinstance(database, SqliteDatabase) else ())):
        locked = {ident: values[:2] for ident, values in _locked_installation_servers(server_ids).items()}
        hosts = inv['server']['hosts']
        approved = {hosts[address]['HAPROXY_SERVER_ID']: (address, hosts[address]['HAPROXY_SERVER_REGISTRATION'])
                    for address in server_ips}
        if locked != approved:
            raise ReleaseSelectionError('changed_registration')
        if active_haproxy_installations(server_ids, locking=True):
            raise RoxywiConflictError('HAProxy installation is already queued or running on the selected server')
        yield


def run_ansible_thread(
		inv: dict, server_ips: list, ansible_role: str, service_name: str,
		success_action: dict = None,
		run_locally: bool = False,
) -> int:
	claims = roxywi_common.get_jwt_token_claims()
	if _haproxy_installation_action(success_action):
		server_ids = _verify_haproxy_inventory(inv, server_ips, success_action)
	else:
		server_ids = [server_sql.get_server_by_ip(ip).server_id for ip in server_ips]

	from app.modules.operations.queue import create_ansible_task
	reservation = (_reserve_haproxy_enqueue(inv, server_ips, success_action, server_ids)
				   if _haproxy_installation_action(success_action) else nullcontext())
	with reservation:
		return create_ansible_task(
			service_name=service_name,
			server_ids=server_ids,
			user_id=claims.get('user_id'),
			group_id=claims.get('group'),
			inventory=inv,
			server_ips=server_ips,
			ansible_role=ansible_role,
			success_action=success_action,
			run_locally=run_locally,
		)


def run_ansible_workflow(steps: list[dict], service_name: str) -> int:
	server_ids = []
	for step in steps:
		for server_ip in step.get('server_ips', []):
			if server_ip == 'localhost':
				continue
			server_id = server_sql.get_server_by_ip(server_ip).server_id
			if server_id not in server_ids:
				server_ids.append(server_id)
	claims = roxywi_common.get_jwt_token_claims()
	from app.modules.operations.queue import create_ansible_workflow_task
	return create_ansible_workflow_task(
		service_name=service_name,
		server_ids=server_ids,
		user_id=claims.get('user_id'),
		group_id=claims.get('group'),
		steps=steps,
	)


@contextmanager
def _installation_mode_reservation(action, server_ids):
	if not _haproxy_installation_action(action):
		yield
		return
	engine = installation_engine(action['request']['services']['haproxy'])
	# A cluster request may still hold the mode locks after queuing its
	# HAProxy task. Wait in the worker, then validate the live settings
	# before starting Ansible. HTTP callers still fail fast on contention.
	with haproxy_install_mode.guard('haproxy', server_ids, blocking=True):
		haproxy_install_mode.validate_switch('haproxy', server_ids, engine)
		yield


def run_installations(
		inv: dict, server_ips: list, service: str, task_id: int,
		on_success: Callable[[], None] = None,
		already_running: bool = False,
		run_locally: bool = False,
		steps: list[dict] | None = None,
		success_action: dict | None = None,
) -> None:
	if not already_running:
		InstallationTasks.update(
			status='running', attempts=InstallationTasks.attempts + 1, updated_at=utc_now()
		).where(InstallationTasks.id == task_id).execute()
	try:
		operation_steps = steps or [{
			'inventory': inv,
			'server_ips': server_ips,
			'ansible_role': service,
			'run_locally': run_locally,
		}]
		approved_ids = (_verify_haproxy_inventory(inv, server_ips, success_action)
						if _haproxy_installation_action(success_action) else [])
		with _installation_mode_reservation(success_action, approved_ids):
			for step in operation_steps:
				if approved_ids:
					_verify_haproxy_inventory(step['inventory'], step['server_ips'], success_action)
				if step.get('run_locally'):
					output = run_ansible_locally(step['inventory'], step['ansible_role'])
				else:
					output = run_ansible(
						step['inventory'], step['server_ips'], step['ansible_role']
					)
				if output.get('failures') or output.get('dark'):
					raise RuntimeError(_ansible_stats_error(output))
			if on_success is not None:
				if approved_ids:
					_verify_haproxy_inventory(inv, server_ips, success_action)
				on_success()
	except Exception as e:
		InstallationTasks.update(
			status='failed', finish_date=utc_now(), updated_at=utc_now(), error=str(e)
		).where(InstallationTasks.id == task_id).execute()
		operation_name = service or 'Ansible workflow'
		roxywi_common.logging('', f'error: Cannot run {operation_name}: {e}')
	else:
		InstallationTasks.update(
			status='completed', finish_date=utc_now(), updated_at=utc_now(), error=None
		).where(InstallationTasks.id == task_id).execute()
