import os
from pathlib import Path

from flask import render_template, g

import app.modules.db.sql as sql
import app.modules.db.add as add_sql
import app.modules.db.server as server_sql
import app.modules.common.common as common
import app.modules.config.config as config_mod
import app.modules.config.common as config_common
import app.modules.server.server as server_mod
import app.modules.roxywi.common as roxywi_common
import app.modules.service.common as service_common
from app.modules.service import certificates
import app.modules.roxy_wi_tools as roxy_wi_tools
from app.modules.roxywi.class_models import EscapedString
from app.modules.roxywi.error_handler import safe_error_message
from app.modules.roxywi.exception import RoxywiInputError

get_config = roxy_wi_tools.GetConfigVar()


def save_nginx_config(config_add: str, server_ip: str, config_name: str) -> str:
	roxywi_common.check_is_server_in_group(server_ip)
	sub_folder = 'conf.d' if 'upstream' in config_name else 'sites-enabled'

	cfg = config_common.generate_config_path('nginx', server_ip)
	nginx_dir = common.return_nice_path(sql.get_setting('nginx_dir'))

	config_file_name = f'{nginx_dir}{sub_folder}/{config_name}.conf'

	try:
		with open(cfg, "w") as conf:
			conf.write(config_add)
	except IOError:
		return "error: Cannot save a new config"

	try:
		roxywi_common.logging(server_ip, "add/nginx add new %s" % config_name)
	except Exception:
		pass

	output = config_mod.master_slave_upload_and_restart(server_ip, cfg, "save", 'nginx', config_file_name=config_file_name)

	if output:
		return output
	else:
		return config_name


def get_bwlist(color: str, group: str, list_name: str) -> str:
	from app.modules.service.haproxy_lists import local_path
	from app.modules.service.haproxy_list_models import ListIdentity
	from app.modules.roxywi.exception import RoxywiResourceNotFound
	from app.scripts.haproxy_lists import read_file
	value = read_file(local_path(int(group), ListIdentity(color=color, name=list_name)))
	if value is None:
		raise RoxywiResourceNotFound('List not found')
	return value


def get_bwlists_for_autocomplete(color: str, group: str) -> str:
	from app.modules.service.haproxy_lists import local_path
	from app.modules.service.haproxy_list_models import ListIdentity
	directory = local_path(int(group), ListIdentity(color=color, name='catalog.lst')).parent
	return ' '.join(path.name for path in sorted(directory.glob('*.lst')) if path.is_file())


def create_bwlist(server_ip: str, list_name: str, color: str, group: str) -> str:
	from app.modules.common.file_lock import file_lock
	from app.modules.service.haproxy_lists import local_path, ListError
	from app.modules.service.haproxy_list_models import ListIdentity
	from app.scripts.haproxy_lists import write_file
	roxywi_common.require_active_group_access(group)
	path = local_path(int(group), ListIdentity(color=color, name=list_name))
	path.parent.mkdir(parents=True, exist_ok=True)
	with file_lock(path.parent.parent / '.lists.lock'):
		if path.exists():
			raise ListError('already_exists')
		write_file(path, '', mode=0o600)
	return 'success: '


def save_bwlist(list_name: str, list_con: str, color: str, group: str, server_ip: str, action: str) -> str:
	from typing import Literal
	from pydantic import TypeAdapter
	from app.modules.service import haproxy_lists
	from app.modules.service.haproxy_list_models import ListIdentity, ListChange
	mode = TypeAdapter(Literal['runtime', 'reload', 'restart']).validate_python(
		'runtime' if action in ('save', 'None', None) else action)
	identity = ListIdentity(color=color, name=list_name)
	haproxy_lists.targets(str(server_ip), int(group), write=True)
	snapshot = haproxy_lists.detail(str(server_ip), int(group), identity)
	result = haproxy_lists.change(str(server_ip), int(group), ListChange(
		**identity.model_dump(), content=list_con, revision=snapshot['revision'],
		apply_mode=mode))
	return ' , '.join(f'success: List saved on {node["server"]}' for node in result['nodes'])


def delete_bwlist(list_name: str, color: str, group: str, server_ip: str) -> str:
	from app.modules.service import haproxy_lists
	from app.modules.service.haproxy_list_models import ListIdentity, ListChange
	identity = ListIdentity(color=color, name=list_name)
	haproxy_lists.targets(str(server_ip), int(group), write=True)
	snapshot = haproxy_lists.detail(str(server_ip), int(group), identity)
	haproxy_lists.change(str(server_ip), int(group), ListChange(
		**identity.model_dump(), revision=snapshot['revision'], operation='delete'))
	return 'success: List deleted'


def _map_path(map_name: str, group: str) -> Path:
	"""Resolve a plain map filename inside the active group's directory."""
	if not map_name or map_name in ('.', '..') or any(char in map_name for char in ('/', '\\', '\0')):
		raise RoxywiInputError('Map name must be a filename')
	if Path(map_name).name != map_name:
		raise RoxywiInputError('Map name must be a filename')
	maps_root = (Path(get_config.get_config_var('main', 'lib_path')) / 'maps').resolve()
	group_path = maps_root / str(group)
	if group_path.parent != maps_root or group_path.resolve() != group_path:
		raise RoxywiInputError('Map directory does not belong to the selected group')
	resolved = os.path.realpath(group_path / map_name)
	if not resolved.startswith(os.path.join(str(group_path), '')):
		raise RoxywiInputError('Map path does not belong to the selected group')
	candidate = Path(resolved)
	if candidate.parent != group_path:
		raise RoxywiInputError('Map path does not belong to the selected group')
	return candidate


def edit_map(map_name: str, group: str) -> str:
	return _map_path(map_name, group).read_text()


def create_map(server_ip: str, map_name: str, group: str) -> str:
	_map_path(map_name, group)
	map_name = f"{map_name.split('.')[0]}.map"
	full_path = _map_path(map_name, group)
	map_path = full_path.parent

	try:
		map_path.mkdir(parents=True, exist_ok=True)
	except Exception as e:
		raise Exception(f'error: cannot create a local folder for maps: {e}')
	try:
		full_path.touch(exist_ok=False)
		roxywi_common.logging(server_ip, f'A new map {map_name} has been created', roxywi=1, login=1)
	except IOError as e:
		raise Exception(f'error: Cannot create a new {map_name} map. {e}')
	else:
		return 'success: '


def save_map(map_name: str, list_con: str, group: str, server_ip: str, action: str) -> str:
	map_path = str(_map_path(map_name, group))
	output = ''

	try:
		with open(map_path, "w") as file:
			file.write(list_con)
	except IOError as e:
		return f'error: Cannot save {map_name} list. {safe_error_message(e)}'

	path = sql.get_setting('haproxy_dir') + "/maps"
	servers = []

	if server_ip != 'all':
		servers.append(server_ip)

		masters = server_sql.is_master(server_ip)
		for master in masters:
			if master[0] is not None:
				servers.append(master[0])
	else:
		server = roxywi_common.get_dick_permit()
		for s in server:
			servers.append(s[2])

	for serv in servers:
		server_mod.ssh_command(serv, f"sudo mkdir {path}")
		server_mod.ssh_command(serv, f"sudo chown $(whoami) {path}")
		try:
			config_mod.upload(serv, f'{path}/{map_name}', map_path)
		except Exception as e:
			output += f'error: Upload fail to: {serv}: {safe_error_message(e)} , '

		try:
			roxywi_common.logging(serv, f'Has been edited the map {map_name}', roxywi=1, login=1)
		except Exception:
			pass

		server_id = server_sql.get_server_by_ip(serv).server_id
		haproxy_service_name = service_common.get_correct_service_name('haproxy', server_id)

		if action == 'restart':
			server_mod.ssh_command(serv, f"sudo systemctl restart {haproxy_service_name}")
		elif action == 'reload':
			server_mod.ssh_command(serv, f"sudo systemctl reload {haproxy_service_name}")

		output += f'success: Edited {map_name} map was uploaded to {serv} , '

	return output


def delete_map(map_name: str, group: str, server_ip: str) -> str:
	servers = []
	list_path = _map_path(map_name, group)
	path = f"{sql.get_setting('haproxy_dir')}/maps"
	output = ''

	try:
		os.remove(list_path)
	except IOError as e:
		return f'error: Cannot delete {map_name} map from Roxy-WI server. {safe_error_message(e)} , '

	if server_ip != 'all':
		servers.append(server_ip)

		masters = server_sql.is_master(server_ip)
		for master in masters:
			if master[0] is not None:
				servers.append(master[0])
	else:
		server = roxywi_common.get_dick_permit()
		for s in server:
			servers.append(s[2])

	for serv in servers:
		try:
			server_mod.ssh_command(serv, f"sudo rm {path}/{map_name}")
		except Exception as e:
			return f'error: Deleting fail: {safe_error_message(e)} , '

		roxywi_common.logging(serv, f'has been deleted the {map_name} map', roxywi=1, login=1)
		output += f'success: the {map_name} map has been deleted on {serv} , '

	return output


def create_saved_option(option: str, group: int) -> str:
	if add_sql.insert_new_option(option, group):
		return render_template(
			'ajax/new_option.html', options=add_sql.select_options(option=option, group=group),
			display_value=EscapedString.display_value,
		)


def get_saved_option(group: str, term: str) -> dict:
	options = add_sql.select_options(group=group, term=term)
	a = {}
	v = 0

	for i in options:
		a[v] = EscapedString.display_value(i.options)
		v = v + 1

	return a


def create_saved_server(server: str, group: str, desc: str) -> str:
	if add_sql.insert_new_saved_server(server, desc, group):
		return render_template(
			'ajax/new_saved_servers.html', server=add_sql.select_saved_servers(server=server, group=group),
			display_value=EscapedString.display_value,
		)


def get_saved_servers(group: str, term: str) -> dict:
	servers = add_sql.select_saved_servers(group=group, term=term)
	a = {}
	v = 0
	for i in servers:
		a[v] = {}
		a[v]['value'] = {}
		a[v]['desc'] = {}
		a[v]['value'] = i.server
		a[v]['desc'] = EscapedString.display_value(i.description)
		v = v + 1

	return a


def get_ssl_cert(server_ip: str, cert_id: int) -> str:
	cert_path = sql.get_setting('cert_path')
	command = f"sudo openssl x509 -in {cert_path}/{cert_id} -text"

	try:
		return server_mod.ssh_command(server_ip, command)
	except Exception as e:
		return f'error: Cannot connect to the server {safe_error_message(e)}'


def get_ssl_raw_cert(server_ip: str, cert_id: str) -> str:
	cert_path = sql.get_setting('cert_path')
	command = f"sudo cat {cert_path}/{cert_id}"

	try:
		return server_mod.ssh_command(server_ip, command)
	except Exception as e:
		return f'error: Cannot connect to the server {safe_error_message(e)}'


def get_ssl_certs(server_ip: str, cert_type: str = None) -> str:
	cert_path = sql.get_setting('cert_path')
	if cert_type == 'pem':
		cert_type = 'pem'
	elif cert_type == 'crt':
		cert_type = 'crt'
	elif cert_type == 'key':
		cert_type = 'key'
	else:
		cert_type = 'pem|crt|key'
	command = f"sudo ls -1t {cert_path} |grep -E '{cert_type}'"
	try:
		return server_mod.ssh_command(server_ip, command)
	except Exception as e:
		return f'error: Cannot connect to the server: {safe_error_message(e)}'


def del_ssl_cert(server_ip: str, cert_id: str) -> str:
	cert_path = sql.get_setting('cert_path')
	command = f"sudo rm -f {cert_path}/{cert_id}"

	try:
		return server_mod.ssh_command(server_ip, command)
	except Exception as e:
		return f'error: Cannot delete the certificate {safe_error_message(e)}'


def upload_ssl_cert(server_ip: str, ssl_name: str, ssl_cont: str, ssl_type: str = 'pem') -> list[str]:
	cert_path = sql.get_setting('cert_path')
	output = []
	server_ip = str(server_ip)
	roxywi_common.check_is_server_in_group(server_ip)

	if ssl_name is None:
		raise Exception('Please enter a desired name')
	else:
		name = f"{ssl_name}.{ssl_type}"

	masters = server_sql.is_master(server_ip)
	for master in masters:
		if master[0] is not None:
			roxywi_common.check_is_server_in_group(master[0])
			certificates.store_uploaded_file(master[0], name, ssl_cont)
			output.append(f'success: the SSL file has been uploaded to {master[0]} into: {cert_path}/{name}')
	try:
		certificates.store_uploaded_file(server_ip, name, ssl_cont)
		output.append(f'success: the SSL file has been uploaded to {server_ip} into: {cert_path}/{name}')
	except Exception as e:
		roxywi_common.logging('Roxy-WI server', str(e), roxywi=1)
		raise Exception(f'Cannot upload SSL cert: {e}')

	roxywi_common.logging(server_ip, f"A new certificate {name} has been uploaded to {server_ip}", roxywi=1, login=1)
	return output
