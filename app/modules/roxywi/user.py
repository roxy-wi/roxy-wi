import json
import os

from peewee import IntegrityError
from flask import render_template, make_response

import app.modules.db.sql as sql
from app.modules.common.execution_context import group_settings
import app.modules.db.user as user_sql
import app.modules.db.service as service_sql
import app.modules.roxywi.common as roxywi_common
import app.modules.tools.alerting as alerting
from app.modules.db.common import not_unique_error
from app.modules.roxywi.exception import RoxywiPermissionError, RoxywiValidationError


def create_user(new_user: str, email: str, password: str | None, role: int, enabled: int, group: int,
                *, ldap_login: str | None = None) -> int:
    """Create a local or verified directory account with its first role."""
    if ldap_login:
        verify_ldap_user(ldap_login, new_user, email)
    try:
        user_id = user_sql.add_user(new_user, email, password, role, enabled, group, ldap_user=bool(ldap_login))
    except IntegrityError as e:
        not_unique_error(e)
    roxywi_common.logging('Roxy-WI server', f'a new user {new_user} has been created')
    try:
        if ldap_login:
            password = 'your domain password'
        message = f"A user has been created for you on Roxy-WI portal!\n\n" \
                  f"Now you can login to https://{os.environ.get('HTTP_HOST', '')}\n\n" \
                  f"Your credentials are:\n" \
                  f"Login: {new_user}\n" \
                  f"Password: {password}"
        with group_settings(group):
            alerting.send_email(email, 'A user has been created for you', message)
    except Exception as e:
        roxywi_common.logging('', f'error: Cannot send email for a new user: {e}')

    return user_id


def delete_user(user_id: int):
    if user_sql.is_user_super_admin(user_id):
        count_super_admin_users = user_sql.get_super_admin_count()
        if count_super_admin_users < 2:
            raise Exception('error: you cannot delete a last user with superAdmin role')
    try:
        user = user_sql.get_user_id(user_id)
        user_sql.delete_user(user_id)
        user_sql.delete_user_groups(user_id)
        roxywi_common.logging(user.username, 'has been deleted user')
    except Exception as e:
        return roxywi_common.handler_exceptions_for_json_data(e)


def update_user_password(password, user_id):
    user = user_sql.get_user_id(user_id)
    user_sql.update_user_password(password, user_id)
    roxywi_common.logging('Roxy-WI server', f'User {user.username} has changed password')


def get_user_services(user_id: int) -> str:
    lang = roxywi_common.get_user_lang_for_flask()
    services = service_sql.select_services()

    return render_template(
        'ajax/user_services.html', user_services=user_sql.select_user_services(user_id).split(), id=user_id, services=services, lang=lang
    )


def change_user_services(user: str, user_id: int, user_services: dict):
    services = ''

    for _k, v in user_services.items():
        for k2, _v2 in v.items():
            services += ' ' + k2

    try:
        user_sql.update_user_services(services=services, user_id=user_id)
    except Exception as e:
        raise Exception(f'error: Cannot save: {e}')
    roxywi_common.logging('Roxy-WI server', f'Access to the services has been updated for user: {user}')


def change_user_active_group(group_id: int, user_id: int) -> str:
    try:
        user_sql.update_user_current_groups(group_id, user_id)
        return 'Ok'
    except Exception as e:
        roxywi_common.handle_exceptions(e, 'Roxy-WI server', 'Cannot change the group')


def get_user_active_group(group_id: int, user_id: int) -> str:
    groups = user_sql.select_user_groups_with_names(user_id)
    lang = roxywi_common.get_user_lang_for_flask()
    return render_template('ajax/user_current_group.html', groups=groups, group=group_id, lang=lang)


def save_user_group_and_role(groups_and_roles: dict, user_params: dict):
    resp = make_response('ok')
    for k, v in groups_and_roles.items():
        user_id = int(k)
        if user_params['role'] != 1:
            raise PermissionError("Insufficient permissions to update another user's password")
        if not user_sql.delete_user_groups(user_id):
            return 'error: Cannot delete old groups'
        for k2, v2 in v.items():
            group_id = int(k2)
            role_id = int(v2['role_id'])
            try:
                user_sql.update_user_role(user_id, group_id, role_id)
            except Exception as e:
                raise Exception(f'error: Cannot update groups: {e}')
        else:
            roxywi_common.logging('Roxy-WI server', f'Groups and roles have been updated for user: {user_params["user"]}')
            return resp


def verify_ldap_user(login: str, username: str, email: str) -> None:
    """Check the submitted identity against the directory again at creation time."""
    if sql.get_setting('ldap_enable') != 1:
        raise RoxywiPermissionError('LDAP is disabled')
    address, domain = json.loads(get_ldap_email(login))
    expected = login if '@' in login else f'{login}@{domain}'
    if not address or username != expected or email != address:
        raise RoxywiValidationError('LDAP user details have changed')


def get_ldap_email(username) -> str:
    import ldap
    import ldap.filter

    server = sql.get_setting('ldap_server')
    port = sql.get_setting('ldap_port')
    user = sql.get_setting('ldap_user')
    password = sql.get_setting('ldap_password')
    ldap_base = sql.get_setting('ldap_base')
    domain = sql.get_setting('ldap_domain')
    ldap_search_field = sql.get_setting('ldap_search_field')
    ldap_class_search = sql.get_setting('ldap_class_search')
    ldap_user_attribute = sql.get_setting('ldap_user_attribute')
    ldap_type = sql.get_setting('ldap_type')
    ldap_proto = 'ldap' if ldap_type == "0" else 'ldaps'

    try:
        ldap_bind = ldap.initialize(f'{ldap_proto}://{server}:{port}/')
    except Exception as e:
        raise Exception(f'Cannot initialize connect to LDAP: {e}')

    try:
        ldap_bind.protocol_version = ldap.VERSION3
        ldap_bind.set_option(ldap.OPT_REFERRALS, 0)
        ldap_bind.simple_bind_s(user, password)

        criteria = ldap.filter.filter_format("(&(objectClass=%s)(%s=%s))", [ldap_class_search, ldap_user_attribute, username])
        attributes = [ldap_search_field]
        result = ldap_bind.search_s(ldap_base, ldap.SCOPE_SUBTREE, criteria, attributes)

        results = [entry for dn, entry in result if isinstance(entry, dict)]
        try:
            return json.dumps([results[0][ldap_search_field][0].decode('utf-8'), domain])
        except Exception:
            raise Exception('user not found')
    except Exception as e:
        raise Exception(e)
    finally:
        ldap_bind.unbind()
