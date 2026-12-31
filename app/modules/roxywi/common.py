import os
import glob
from typing import Any, Union

from flask import Response, request, g, abort, has_request_context
from flask_jwt_extended import get_jwt
from flask_jwt_extended import verify_jwt_in_request

import app.modules.db.udp as udp_sql
import app.modules.db.ha_cluster as ha_sql
import app.modules.db.roxy as roxy_sql
import app.modules.db.user as user_sql
import app.modules.db.group as group_sql
import app.modules.db.server as server_sql
import app.modules.db.sql as sql
import app.modules.db.history as history_sql
import app.modules.roxy_wi_tools as roxy_wi_tools
from app.modules.roxywi.exception import RoxywiGroupMismatch
from app.modules.roxywi.error_handler import handle_exception, log_error
from app.modules.roxywi import logger

get_config_var = roxy_wi_tools.GetConfigVar()


def text_response(body: str, status: int = 200) -> Response:
	"""Return literal file or command output without browser content sniffing."""
	return Response(body, status=status, mimetype='text/plain', headers={'X-Content-Type-Options': 'nosniff'})


def get_jwt_token_claims() -> dict:
	verify_jwt_in_request()
	claims = get_jwt()
	claim = {'user_id': claims['user_id'], 'group': claims['group']}
	for key in ('auth_epoch', 'auth_account', 'auth_method', 'auth_time', 'credential_version', 'jti', 'credential_type'):
		if key in claims:
			claim[key] = claims[key]
	return claim


def get_user_group(**kwargs) -> int:
	try:
		claims = get_jwt_token_claims()
		user_group_id = claims['group']
		group = group_sql.get_group(user_group_id)
		if group.group_id == int(user_group_id):
			if kwargs.get('id'):
				user_group = group.group_id
			else:
				user_group = group.name
		else:
			user_group = ''
	except Exception as e:
		raise Exception(f'error: {e}')
	return user_group


def check_user_group_for_flask() -> bool:
	claims = get_jwt_token_claims()
	user_id = claims['user_id']
	group_id = claims['group']

	if user_sql.check_user_group(user_id, group_id):
		return True
	else:
		logging('Roxy-WI server', 'warning: has tried to actions in not his group')
	return False


def check_user_group_for_socket(user_id: int, group_id: int) -> bool:
	if user_sql.check_user_group(user_id, group_id):
		return True
	else:
		logging('Roxy-WI server', 'warning: has tried to actions in not his group')
		return False


def check_is_server_in_group(server_ip: str) -> bool:
	group_id = get_user_group(id=1)
	server = server_sql.get_server_by_ip(server_ip)
	if server.ip == server_ip and int(server.group_id) == int(group_id):
		return True
	else:
		logging('Roxy-WI server', 'warning: has tried to actions in not his group server')
		abort(403, 'error: You have no access to this server')


def get_files(folder, file_format, server_ip=None) -> list:
	if file_format == 'log':
		file = []
	else:
		file = set()
	return_files = set()
	i = 0
	for files in sorted(glob.glob(os.path.join(folder, f'*.{file_format}*'))):
		if file_format == 'log':
			try:
				file += [(i, files.split('/')[4])]
			except Exception as e:
				print(e)
		else:
			file.add(files.split('/')[-1])
		i += 1
	files = file
	if file_format == 'cfg' or file_format == 'conf':
		for file in files:
			ip = file.split("-")
			if server_ip == ip[0]:
				return_files.add(file)
		return sorted(return_files, reverse=True)
	else:
		return file


def logging(server_ip: Union[str, int], action: str, **kwargs) -> None:
	"""
	Log an action with detailed information.

	Args:
		server_ip: The IP of the server where the action occurred
		action: The action that was performed
		**kwargs: Additional arguments, including:
			keep_history: Whether to keep the action in the history
			service: The service where the action occurred
	"""
	# Determine log level and clean up action string before accessing Flask's
	# request context: jobs and server checks call this function in the background.
	if 'error' in action:
		log_level = logger.ERROR
		action = action.replace('error: : ', '')
		action = action.replace('error: ', '')
	elif 'warning' in action:
		log_level = logger.WARNING
		action = action.replace('warning: ', '')
	else:
		log_level = logger.INFO

	if not has_request_context():
		logger.log(
			log_level,
			action,
			server_ip=server_ip,
			service=kwargs.get('service'),
			execution_context='background'
		)
		return

	try:
		# JWT validation and extracting user's information
		claims = get_jwt_token_claims()
		user_id = claims['user_id']
		user = user_sql.get_user_id(user_id=user_id)
		user_group = get_user_group()
		ip = request.remote_addr

		# Log the message with structured context
		logger.log(
			log_level,
			action,
			server_ip=server_ip,
			user_id=user.user_id,
			username=user.username,
			user_group=user_group,
			group_id=int(claims['group']),
			client_ip=ip,
			service=kwargs.get('service')
		)

		# Keep action history if requested
		if kwargs.get('keep_history'):
			try:
				keep_action_history(kwargs.get('service'), action, server_ip, user.user_id, ip)
			except Exception as e:
				logger.error(f'Cannot save history: {e}', server_ip=server_ip)
	except Exception as e:
		# Preserve the original event even if an unauthenticated request has no
		# usable JWT/user context. Do not turn a logging-context failure into a
		# second, misleading application error.
		logger.log(
			log_level,
			action,
			server_ip=server_ip,
			client_ip=request.remote_addr,
			service=kwargs.get('service'),
			logging_context_error=str(e)
		)


def keep_action_history(service: str, action: str, server_ip: str, user_id: int, user_ip: str):
	"""
	Keep a history of actions in the database.

	Args:
		service: The service where the action occurred
		action: The action that was performed
		server_ip: The IP of the server where the action occurred
		user_id: The ID of the user who performed the action
		user_ip: The IP of the user who performed the action
	"""
	if user_ip == '':
		user_ip = 'localhost'

	if service == 'HA cluster':
		try:
			server_id = server_ip
			hostname = ha_sql.select_cluster_name(int(server_id))
		except Exception as e:
			logger.error(
				f'Cannot get info about cluster {server_ip} for history',
				server_ip='Roxy-WI server',
				exception=e
			)
			return
	elif service == 'UDP listener':
		try:
			server_id = int(server_ip)
			listener = udp_sql.get_listener(server_id)
			hostname = listener.name
		except Exception as e:
			logger.error(
				f'Cannot get info about Listener {server_ip} for history',
				server_ip='Roxy-WI server',
				exception=e
			)
			return
	else:
		try:
			server = server_sql.get_server_by_ip(server_ip)
			server_id = server.server_id
			hostname = server.hostname
		except Exception as e:
			logger.error(
				f'Cannot get info about {server_ip} for history',
				server_ip='Roxy-WI server',
				exception=e
			)
			return

	try:
		history_sql.insert_action_history(service, action, server_id, user_id, user_ip, server_ip, hostname)
	except Exception as e:
		logger.error(
			'Cannot save a history',
			server_ip='Roxy-WI server',
			exception=e,
			service=service,
			action=action
		)


def get_dick_permit(**kwargs):
	group_id = get_user_group(id=1)
	if check_user_group_for_flask():
		try:
			servers = server_sql.get_dick_permit(group_id, **kwargs)
		except Exception as e:
			raise Exception(e)
		else:
			return servers
	else:
		logging('Roxy-WI server', 'warning: has tried to actions in not his group')
		return []


def get_users_params(**kwargs):
	user_data = get_jwt_token_claims()

	try:
		user_id = user_data['user_id']
		user = user_sql.get_user_id(user_id)
	except Exception:
		raise Exception('error: Cannot get user id')

	if user_data.get('credential_type') != 'pat' and int(user_data['group']) != int(user.group_id):
		raise Exception('error: Wrong active group')

	effective_group = user_data['group'] if user_data.get('credential_type') == 'pat' else user.group_id
	try:
		role = user_sql.get_role_id(user_id, effective_group)
	except Exception as e:
		raise Exception(f'error: Cannot get user role {e}')

	try:
		user_services = user_sql.select_user_services(user_id)
	except Exception as e:
		raise Exception(f'error: Cannot get user services {e}')

	if kwargs.get('virt') and kwargs.get('service') == 'haproxy':
		servers = get_dick_permit(virt=1, haproxy=1)
	elif kwargs.get('virt'):
		servers = get_dick_permit(virt=1)
	elif kwargs.get('disable'):
		servers = get_dick_permit(disable=0)
	elif kwargs.get('service'):
		servers = get_dick_permit(service=kwargs.get('service'))
	else:
		servers = get_dick_permit()

	user_lang = get_user_lang_for_flask()

	user_params = {
		'user': user.username,
		'role': role,
		# Finish the read cursor before a handler starts writing. An open SQLite
		# cursor can retain a stale WAL snapshot and make a concurrent save fail.
		'servers': list(servers),
		'user_services': user_services,
		'lang': user_lang,
		'user_id': user_id,
		'group_id': effective_group
	}

	return user_params


def get_ldap_uri() -> str:
	"""Use the configured directory port and allow plain LDAP only for an explicit zero."""
	scheme = 'ldap' if sql.get_setting('ldap_type') == 0 else 'ldaps'
	server = sql.get_setting('ldap_server')
	port = sql.get_setting('ldap_port')
	return f'{scheme}://{server}:{port}/'


def get_user_lang_for_flask() -> str:
	try:
		user_lang = request.cookies.get('lang')
	except Exception:
		return 'en'

	if user_lang is None:
		user_lang = 'en'

	return user_lang


def return_user_status() -> dict:
	user_subscription = {}
	user_subscription.setdefault('user_status', roxy_sql.get_user().Status)
	user_subscription.setdefault('user_plan', roxy_sql.get_user().Plan)

	return user_subscription


def return_unsubscribed_user_status() -> dict:
	user_subscription = {'user_status': 0, 'user_plan': 0}

	return user_subscription


def return_user_subscription():
	try:
		user_subscription = return_user_status()
	except Exception as e:
		user_subscription = return_unsubscribed_user_status()
		logging('Roxy-WI server', f'Cannot get a user plan: {e}')

	return user_subscription


def handle_exceptions(ex: Exception, server_ip: str, message: str, **kwargs: Any) -> None:
	"""
	:param server_ip:
	:param ex: The exception that was caught
	:param message: The error message to be logged and raised
	:param kwargs: Additional keyword arguments to be passed to the logging function
	:return: None
	"""
	log_error(ex, server_ip, message, kwargs.get('keep_history', False), kwargs.get('service'))
	raise Exception(f'{message}: {ex}')


def is_user_has_access_to_its_group(user_id: int) -> None:
	if not user_sql.check_user_group(user_id, g.user_params['group_id']) and g.user_params['role'] != 1:
		raise RoxywiGroupMismatch


def is_user_has_access_to_group(user_id: int, group_id: int) -> None:
	if not user_sql.check_user_group(user_id, group_id) and g.user_params['role'] != 1:
		raise RoxywiGroupMismatch


def require_active_group_access(group_id: int) -> None:
	"""Require a resource to belong to the group selected in the current token."""
	# Role 1 is the global administrator. The admin page intentionally lists
	# resources from every group for this role, so its follow-up AJAX requests
	# must use the same authorization rule.
	if str(g.user_params.get('role', '')) == '1':
		return
	if int(group_id) != int(g.user_params['group_id']):
		raise RoxywiGroupMismatch


def require_server_access(server_ip: str):
	"""Resolve a managed target before accessing its credentials or files."""
	try:
		server = server_sql.get_server_by_ip(str(server_ip))
		require_active_group_access(server.group_id)
	except Exception:
		abort(403, 'Server does not belong to the active group')
	return server


def require_request_server_access() -> None:
	"""Authorize a managed server referenced by a legacy blueprint request."""
	view_args = request.view_args or {}
	references = [(key, view_args[key]) for key in ('server_id', 'server_ip') if view_args.get(key) is not None]
	request_data = request.get_json(silent=True) or request.form
	if not hasattr(request_data, 'get'):
		request_data = {}
	for key in ('server_id', 'server_ip', 'serv', 'server_from'):
		if request_data.get(key) is not None:
			references.append((key, request_data.get(key)))

	if not references:
		return

	try:
		resolved_server_ids = set()
		for key, server_reference in references:
			if server_reference in ('', None, 'all'):
				continue
			# Nettools intentionally supports running diagnostics from the
			# Roxy-WI host itself. It has no managed-server record or SSH
			# credential, so there is no tenant-owned resource to authorize.
			if key == 'server_from' and server_reference == 'localhost':
				continue
			# Some legacy routes use the name ``server_ip`` for a value selected
			# by server ID and distinguish it with Flask's ``int`` converter, for
			# example /runtimeapi/backends/<int:server_ip>. Preserve that type
			# information instead of looking up the integer as an IP address.
			is_server_id = (
				key == 'server_id' and (
					isinstance(server_reference, int) or str(server_reference).isdigit()
				)
			) or (key == 'server_ip' and isinstance(server_reference, int))
			if is_server_id:
				server = server_sql.get_server(int(server_reference))
			else:
				server = server_sql.get_server_by_ip(str(server_reference))
			require_active_group_access(server.group_id)
			resolved_server_ids.add(server.server_id)
		if len(resolved_server_ids) > 1:
			raise PermissionError('Server ID and IP refer to different servers')
	except Exception:
		abort(403, 'Server does not belong to the active group')


def handle_json_exceptions(ex: Exception, message: str, server_ip='Roxy-WI server') -> dict:
	"""
	Handle an exception and return a JSON error response.

	Args:
		ex: The exception that was raised
		message: Additional information to include in the response
		server_ip: The IP of the server where the error occurred

	Returns:
		A dictionary containing the error response
	"""
	if not isinstance(ex, Exception):
		ex = Exception(str(ex))
	response, _status_code = handle_exception(ex, server_ip=server_ip, additional_info=message)
	return response


def handler_exceptions_for_json_data(ex: Exception, main_ex_mes: str = '') -> tuple[dict, int]:
	"""
	Handle an exception and return a JSON error response with an appropriate HTTP status code.

	Args:
		ex: The exception that was raised
		main_ex_mes: Additional information to include in the response

	Returns:
		A tuple containing the error response and HTTP status code
	"""

	# If main_ex_mes is provided, use it as additional_info
	additional_info = main_ex_mes if main_ex_mes else ""

	# Use the centralized error handler
	return handle_exception(ex, additional_info=additional_info)
