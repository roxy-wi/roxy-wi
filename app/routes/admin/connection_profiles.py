from http.client import HTTPException
from functools import wraps

from flask import current_app, g, jsonify, render_template, request
from werkzeug.exceptions import BadRequest, Forbidden, UnsupportedMediaType
from flask_jwt_extended import jwt_required

from app.middleware import get_user_params
from app.modules.integrations import connection_profiles as profiles, provider_profiles
from app.modules.integrations.connection_errors import ProfileConflictError, ProfileValidationError
from app.modules.integrations.connection_transport import check_connection
from app.modules.roxywi import auth, logger
from app.modules.roxywi.error_handler import error_response
from app.modules.roxywi.exception import (
    RoxywiPermissionError, RoxywiResourceNotFound,
)
from app.routes.admin import bp


def interactive_session(fn):
    @wraps(fn)
    def wrapped(*args, **kwargs):
        if request.headers.get('Authorization'):
            return jsonify(code='forbidden', error='Use the interactive cookie session'), 403, {'Cache-Control': 'no-store'}
        return fn(*args, **kwargs)
    return wrapped


def _profile_api_role(level):
    """Preserve the standard permission denial with a stable API code."""
    def decorate(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            try:
                auth.page_for_admin(level=level)
            except Forbidden as error:
                response = error_response(str(error), 403, http_error=error)
                if response.is_json:
                    payload = response.get_json()
                    payload['code'] = 'forbidden'
                    response.set_data(current_app.json.dumps(payload))
                return response
            return fn(*args, **kwargs)
        return wrapped
    return decorate


def _response(call, success_status=200):
    try:
        result = jsonify(call())
        result.status_code = success_status
    except RoxywiResourceNotFound:
        result = jsonify(code='not_found', error='Connection profile not found')
        result.status_code = 404
    except RoxywiPermissionError:
        result = jsonify(code='forbidden', error='Not permitted to manage this connection profile')
        result.status_code = 403
    except ProfileConflictError as error:
        result = jsonify(code=error.code, error=error.public_message)
        result.status_code = 409
    except (BadRequest, UnsupportedMediaType) as error:
        result = jsonify(code='invalid_profile', error='Expected a JSON document')
        result.status_code = error.code
    except ProfileValidationError as error:
        result = jsonify(code=error.code, error=error.public_message)
        result.status_code = 400
    result.headers['Cache-Control'] = 'no-store'
    return result


@bp.get('/connections')
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
def connections_page():
    auth.page_for_admin(level=2)
    return render_template('connection_profiles.html', lang=g.user_params['lang'],
                           providers=provider_profiles.available(g.user_params['group_id'], g.user_params['role']))


@bp.get('/connection-profiles')
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
@_profile_api_role(level=3)
def connection_profiles_list():
    return _response(lambda: {'profiles': profiles.list_profiles(g.user_params['group_id'])})


@bp.post('/connection-profiles')
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
@_profile_api_role(level=2)
def connection_profile_create():
    return _response(lambda: profiles.save(
        request.get_json(), group_id=g.user_params['group_id'], role=g.user_params['role'],
        actor_id=g.user_params['user_id'],
    ), 201)


@bp.put('/connection-profiles/<int:profile_id>')
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
@_profile_api_role(level=2)
def connection_profile_update(profile_id):
    return _response(lambda: profiles.save(
        request.get_json(), profile_id=profile_id, group_id=g.user_params['group_id'],
        role=g.user_params['role'], actor_id=g.user_params['user_id'],
    ))


@bp.delete('/connection-profiles/<int:profile_id>')
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
@_profile_api_role(level=2)
def connection_profile_delete(profile_id):

    def remove():
        data = request.get_json()
        revision = data.get('revision') if isinstance(data, dict) else None
        if type(revision) is not int or revision < 1:
            raise ProfileValidationError('revision_required', 'The current revision is required')
        profiles.delete(profile_id, group_id=g.user_params['group_id'], role=g.user_params['role'],
                        actor_id=g.user_params['user_id'], revision=revision)
        return {'status': 'deleted'}
    return _response(remove)


@bp.post('/connection-profiles/<int:profile_id>/test')
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
@_profile_api_role(level=2)
def connection_profile_test(profile_id):

    def test():
        connection = profiles.resolve(profile_id, g.user_params['group_id'])
        try:
            result = check_connection(connection)
        except (OSError, ValueError, KeyError, TimeoutError, HTTPException):
            result = {'status': 'failed', 'detail': 'Connection check failed; verify destination, TLS and credentials'}
        logger.info('Connection profile checked', user_id=g.user_params['user_id'],
                    profile_id=profile_id, revision=connection.revision, result=result['status'])
        return dict(result, code='check_' + result['status'])
    return _response(test)



@bp.route('/connection-profiles/bindings', methods=['GET', 'PUT'])
@jwt_required(locations=['cookies'])
@interactive_session
@get_user_params()
@_profile_api_role(level=2)
def provider_bindings():
    group_id, role = g.user_params['group_id'], g.user_params['role']
    if request.method == 'GET':
        return _response(lambda: provider_profiles.catalog(group_id, role))
    return _response(lambda: provider_profiles.assign(request.get_json(), group_id, role))
