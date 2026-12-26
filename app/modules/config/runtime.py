import json
from pathlib import Path
import re
import shlex

from flask import render_template, jsonify
from werkzeug.utils import secure_filename

import app.modules.db.sql as sql
import app.modules.config.common as config_common
from app.modules.config.viewer import haproxy_sections
from app.modules.service.haproxy import haproxy_line_tokens
from app.modules.service.managed_runtime import execute_runtime_command
import app.modules.roxywi.common as roxywi_common
from app.modules.roxywi.error_handler import safe_error_message
from app.modules.roxywi.exception import RoxywiInputError

def _runtime_command(server: str, port: int, command: str) -> tuple[list[str], str]:
	try:
		response = execute_runtime_command(server, int(port), command)
	except Exception as exception:
		return [''], safe_error_message(exception)
	lines = response.splitlines()
	return lines or [''], ''


SERVER_LINE = re.compile(r'^(\s*server\s+)(\S+)(\s+)(\S+)([^\r\n]*)(\r?\n)?$')


def _runtime_config_path(config_path: str) -> Path:
	"""Return a sanitized HAProxy work-file path inside its configured directory."""
	config_directory = Path(config_common.get_config_dir('haproxy')).resolve()
	requested_path = Path(config_path)
	config_filename = secure_filename(requested_path.name)
	if not config_filename or config_filename != requested_path.name:
		raise RoxywiInputError('Invalid runtime configuration filename')
	safe_path = (config_directory / config_filename).resolve()
	if safe_path.parent != config_directory or requested_path.resolve() != safe_path:
		raise RoxywiInputError('Runtime configuration is outside of the HAProxy configuration directory')
	return safe_path


def read_config_lines(config_path: str) -> list[str]:
	safe_path = _runtime_config_path(config_path)
	return safe_path.read_bytes().decode('utf-8').splitlines(keepends=True)


def _write_config_lines(config_path: str, lines: list[str]) -> None:
	safe_path = _runtime_config_path(config_path)
	safe_path.write_bytes(''.join(lines).encode('utf-8'))


def find_section(lines: list[str], section_types, section_name: str = '', *, required=True) -> tuple[int, int] | None:
	if isinstance(section_types, str):
		section_types = (section_types,)
	matches = [section for section in haproxy_sections(''.join(lines))
		if section['kind'] in section_types and (not section_name or section['name'] == section_name)]
	if len(matches) > 1:
		raise RuntimeError(f'Ambiguous configuration section: {section_name}')
	if matches:
		return matches[0]['header'], matches[0]['end']
	if not required:
		return None
	raise RuntimeError(f'Cannot find configuration section: {section_name or "/".join(section_types)}')


def server_line(lines, section, server) -> tuple[int, re.Match]:
	start, end = section[:2]
	matches = [(index, SERVER_LINE.fullmatch(lines[index])) for index in range(start + 1, end)
		if haproxy_line_tokens(lines[index])[:2] == ['server', server]]
	if len(matches) != 1 or matches[0][1] is None:
		raise RuntimeError(f'Cannot identify server {server} in configuration')
	return matches[0]


def server_endpoint(address: str, port: int) -> str:
	return f'[{address}]:{port}' if ':' in address else f'{address}:{port}'


def replace_server_address(config_path: str, backend: str, server: str, address: str, port: int) -> None:
	lines = read_config_lines(config_path)
	index, match = server_line(lines, find_section(lines, ('backend', 'listen'), backend), server)
	lines[index] = ''.join([match[1], match[2], match[3], server_endpoint(address, port), match[5], match[6] or ''])
	_write_config_lines(config_path, lines)


def _insert_section_line(lines, section, line) -> None:
	start, end = section
	identity = ' '.join(haproxy_line_tokens(lines[start])[:2])
	marker = f'# END Roxy-WI MANAGED {identity} do not edit it directly'
	markers = [index for index in range(start + 1, end) if lines[index].strip() == marker]
	if len(markers) > 1:
		raise RuntimeError('Ambiguous managed section marker')
	if markers:
		end = markers[0]
	if end and not lines[end - 1].endswith(('\n', '\r')):
		lines[end - 1] += '\n'
	lines.insert(end, f'    {line}\n')


def insert_server(config_path: str, backend: str, server_line: str) -> None:
	lines = read_config_lines(config_path)
	section = find_section(lines, ('backend', 'listen'), backend)
	name = haproxy_line_tokens(server_line)[1]
	for line in lines[section[0] + 1:section[1]]:
		tokens = haproxy_line_tokens(line)
		if tokens and (tokens[0] == 'server-template' or tokens[:2] == ['server', name]):
			raise RuntimeError('Server already exists or uses a server template')
	_insert_section_line(lines, section, server_line)
	_write_config_lines(config_path, lines)


def server_default_options(sources, backend: str) -> str:
	"""Resolve default-server options in configuration load order for dynamic adds."""
	defaults, current = {}, ''
	for lines in sources:
		for section in haproxy_sections(''.join(lines)):
			kind = section['kind']
			if kind not in ('defaults', 'backend', 'listen'):
				continue
			tokens = haproxy_line_tokens(lines[section['header']])
			parent = tokens[tokens.index('from') + 1] if 'from' in tokens else None
			if parent is not None and parent not in defaults:
				raise RuntimeError('Cannot resolve inherited default-server options')
			options = defaults[parent] if parent is not None else '' if kind == 'defaults' else current
			for line in lines[section['header'] + 1:section['end']]:
				values = haproxy_line_tokens(line)
				if values[:1] == ['default-server']:
					# CLI words use backslash escaping, not configuration-file quotes.
					options += ' ' + ' '.join(re.sub(r'([\\ \t])', r'\\\1', value) for value in values[1:])
			if kind == 'defaults':
				current = options
				defaults[section['name']] = options
			elif section['name'] == backend:
				return options.strip()
	raise RuntimeError('Cannot resolve backend default-server options')


def delete_server(config_path: str, backend: str, server: str) -> None:
	lines = read_config_lines(config_path)
	index, _match = server_line(lines, find_section(lines, ('backend', 'listen'), backend), server)
	del lines[index]
	_write_config_lines(config_path, lines)


def _server_command(server_ip: str, sock_port: int, command: str, success_pattern: str = '') -> str:
	# These commands are composed from validated identifiers and configuration options.
	if any(char in command for char in ';\r\n\x00'):
		raise RoxywiInputError('Invalid runtime server command')
	response = execute_runtime_command(server_ip, int(sock_port), command).strip()
	if response and (not success_pattern or not re.fullmatch(success_pattern, response)):
		raise RuntimeError('HAProxy rejected the server command')
	return response


def change_ip_and_port(serv, backend_backend, backend_server, backend_ip, backend_port, *, sock_port) -> str:
	"""Apply to one node; the caller coordinates validation, persistence and replicas."""
	return _server_command(serv, sock_port,
		f'set server {backend_backend}/{backend_server} addr {backend_ip} port {backend_port}',
		r"(?:(?:IP changed from '[^'\r\n]+' to '[^'\r\n]+'|no need to change the addr)(?:, )?)?"
		r"(?:port changed from '[^'\r\n]+' to '[^'\r\n]+'|no need to change the port)?(?: by 'stats socket command')?\.?",
	)


def add_server(
	server_ip: str, backend: str, server: str, backend_ip: str, backend_port: int, check: int, port_check: int,
	*, sock_port: int, options: str = ''
) -> str:
	"""Register, enable checks and enable traffic, stopping at the first failed command."""
	target = f'{backend}/{server}'
	options = options or f'{"check" if check else ""} port {port_check}'
	response = _server_command(server_ip, sock_port,
		f'add server {target} {server_endpoint(backend_ip, backend_port)} {options}',
		r'(?:\[NOTICE\][^\r\n]* : )?New server registered\.',
	)
	if check:
		_server_command(server_ip, sock_port, f'enable health {target}')
	# A default-server 'disabled' must remain disabled after a later reload too.
	states = [token for token in shlex.split(options) if token in ('enabled', 'disabled')]
	if not states or states[-1] == 'enabled':
		_server_command(server_ip, sock_port, f'set server {target} state ready')
	return response


def set_section_maxconn(config_path: str, section_type: str, section_name: str, maxconn: int) -> None:
	lines = read_config_lines(config_path)
	start, end = find_section(lines, section_type, section_name)
	maxconn_pattern = re.compile(r'^(\s*maxconn\s+)\d+(.*)$')
	for index in range(start + 1, end):
		match = maxconn_pattern.match(lines[index].rstrip('\r\n'))
		if match:
			newline = '\n' if lines[index].endswith('\n') else ''
			lines[index] = f'{match.group(1)}{maxconn}{match.group(2)}{newline}'
			_write_config_lines(config_path, lines)
			return
	_insert_section_line(lines, (start, end), f'maxconn {maxconn}')
	_write_config_lines(config_path, lines)


def server_numeric_options(line: re.Match, option: str, maximum: int) -> tuple[str, str, int | None]:
    """Edit only an unambiguous literal server directive, preserving all other text."""
    options, separator, comment = line[5].partition('#')
    if any(char in options for char in ('\\', '"', "'", '$')):
        raise RuntimeError('Ambiguous server options')
    positions = list(re.finditer(r'(?<!\S)' + re.escape(option) + r'(?=\s|$)', options))
    if len(positions) > 1:
        raise RuntimeError('Ambiguous server option')
    value = None
    if positions:
        match = re.match(r'\s+(\d+)(?=\s|$)', options[positions[0].end():])
        if not match or not 0 <= int(match[1]) <= maximum:
            raise RuntimeError('Invalid server option')
        value = int(match[1])
    return options, separator + comment, value


def server_weight_options(line: re.Match):
    return server_numeric_options(line, 'weight', 256)


def set_server_numeric_option(config_path, backend, server, option, value, maximum):
    lines = read_config_lines(config_path)
    index, line = server_line(lines, find_section(lines, ('backend', 'listen'), backend), server)
    options, comment, current = server_numeric_options(line, option, maximum)
    if current is None:
        trailing = options[len(options.rstrip()):]
        options = options.rstrip() + f' {option} {value}' + trailing
    else:
        expression = r'(?<!\S)(' + re.escape(option) + r'\s+)\d+(?=\s|$)'
        options = re.sub(expression, lambda m: m[1] + str(value), options, count=1)
    lines[index] = ''.join([line[1], line[2], line[3], line[4], options, comment, line[6] or ''])
    _write_config_lines(config_path, lines)


def set_server_maxconn(config_path: str, backend: str, server: str, maxconn: int) -> None:
    set_server_numeric_option(config_path, backend, server, 'maxconn', maxconn, 2147483647)


def set_server_weight(config_path: str, backend: str, server: str, weight: int) -> None:
    set_server_numeric_option(config_path, backend, server, 'weight', weight, 256)


def server_state_loading(sources, backend: str) -> str:
    """Resolve the selected section's effective state-file setting in startup order."""
    named, current = {}, 'none'
    if any(haproxy_line_tokens(line)[:1] in (['.if'], ['.elif'], ['.else'], ['.endif'])
           for lines in sources for line in lines):
        raise RuntimeError('Conditional configuration requires runtime evaluation')
    for lines in sources:
        for section in haproxy_sections(''.join(lines)):
            kind = section['kind']
            if kind not in ('defaults', 'backend', 'listen'):
                continue
            header = haproxy_line_tokens(lines[section['header']])
            # Explicitly named defaults use 'from <name>'. Unknown relationships fail closed.
            if 'from' in header:
                if header.count('from') != 1 or header.index('from') + 1 != len(header) - 1:
                    raise RuntimeError('Ambiguous defaults reference')
                parent = header[-1]
                if parent not in named:
                    raise RuntimeError('Unknown defaults reference')
                effective = named[parent]
            else:
                effective = 'none' if kind == 'defaults' else current
            for line in lines[section['header'] + 1:section['end']]:
                tokens = haproxy_line_tokens(line)
                if tokens[:1] == ['load-server-state-from-file']:
                    if len(tokens) != 2 or tokens[1] not in ('none', 'local', 'global'):
                        raise RuntimeError('Unknown state-file setting')
                    effective = tokens[1]
            if kind == 'defaults':
                current = effective
                if len(header) >= 2 and header[1] != 'from':
                    if header[1] in named:
                        raise RuntimeError('Ambiguous named defaults')
                    named[header[1]] = effective
            elif section['name'] == backend:
                return effective
    raise RuntimeError('Missing selected backend')


def escape_runtime_argument(value: str) -> str:
	"""Escape a single CLI argument, including command separators."""
	return ''.join('\\' + char if char in '\\; \t' else char for char in value)


def get_all_stick_table(serv: str, *, sock_port: int) -> str:
	return execute_runtime_command(serv, int(sock_port), 'show table')


def get_stick_table(serv: str, table: str, *, sock_port: int) -> str:
	return execute_runtime_command(serv, int(sock_port), f'show table {escape_runtime_argument(table)}')


def show_backends(server_ip, **kwargs):
	hap_sock_p = sql.get_setting('haproxy_sock_port')
	output, stderr = _runtime_command(server_ip, hap_sock_p, 'show backend')
	lines = ''
	if stderr:
		roxywi_common.logging('Roxy-WI server', ' ' + stderr, roxywi=1)
	if kwargs.get('ret'):
		ret = list()
	else:
		ret = ""
	for line in output:
		if any(s in line for s in ('#', 'stats', 'MASTER', '<')):
			continue
		if len(line) > 1:
			back = json.dumps(line).split("\"")
			if kwargs.get('ret'):
				ret.append(back[1])
			else:
				lines += back[1] + "<br>"

	if kwargs.get('ret'):
		return ret

	return lines


def clear_stick_table(serv: str, table: str, *, sock_port: int, key: str | None = None) -> str:
	"""Clear a table or one entry and preserve HAProxy's reply for the caller."""
	command = f'clear table {escape_runtime_argument(table)}'
	if key is not None:
		command += f' key {escape_runtime_argument(key)}'
	return execute_runtime_command(serv, int(sock_port), command)


def list_of_lists(serv) -> dict:
	haproxy_sock_port = sql.get_setting('haproxy_sock_port')
	output, _stderr = _runtime_command(serv, haproxy_sock_port, 'show acl')
	acl_lists = [
		' '.join(line.split()[:2])
		for line in output
		if 'loaded from' in line
	]
	return jsonify(acl_lists)


def show_lists(serv, list_id, color, list_name) -> str:
	haproxy_sock_port = sql.get_setting('haproxy_sock_port')
	output, _stderr = _runtime_command(serv, haproxy_sock_port, f'show acl #{list_id}')

	return render_template('ajax/list.html', list=output, list_id=list_id, color=color, list_name=list_name)


def delete_ip_from_list(serv, ip_id, ip, list_id, list_name) -> str:
	from app.modules.service.haproxy_lists import change_entry
	from app.modules.service.haproxy_list_models import RuntimeEntry
	color, _, name = list_name.partition('/')
	body = RuntimeEntry(color=color, name=name, entry=ip, acl_id=list_id, pointer=ip_id)
	change_entry(serv, roxywi_common.get_user_group(id=1), body, delete=True)
	return 'ok'


def add_ip_to_list(serv, ip, list_id, list_name) -> str:
	from app.modules.service.haproxy_lists import change_entry
	from app.modules.service.haproxy_list_models import RuntimeEntry
	color, _, name = list_name.partition('/')
	body = RuntimeEntry(color=color, name=name, entry=ip, acl_id=list_id)
	change_entry(serv, roxywi_common.get_user_group(id=1), body)
	return 'ok'


def select_session(server_ip: str, *, sock_port: int) -> str:
	return execute_runtime_command(server_ip, sock_port, 'show sess')


def show_session(server_ip: str, sess_id: str, *, sock_port: int) -> str:
	return execute_runtime_command(server_ip, sock_port, f'show sess {sess_id}')


def delete_session(server_ip: str, sess_id: str, *, sock_port: int) -> str:
	return execute_runtime_command(server_ip, sock_port, f'shutdown session {sess_id}')
