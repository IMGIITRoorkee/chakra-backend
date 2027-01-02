"""The shared error contract for Chakra's DRF endpoints."""

import logging

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.core.exceptions import ValidationError as ModelValidationError
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.defaults import page_not_found
from rest_framework import exceptions
from rest_framework.response import Response
from rest_framework.views import exception_handler, set_rollback

logger = logging.getLogger(__name__)


class Conflict(exceptions.APIException):
    status_code = 409
    default_code = 'conflict'


def _message(detail):
    """Pick the first validation failure, keeping the field name for nested serializers."""
    if isinstance(detail, dict):
        if not detail:
            return 'Invalid input.'
        field, value = next(iter(detail.items()))
        message = _message(value)
        if field in ('detail', 'non_field_errors', 'error', 'msg', '__all__'):
            return message
        return f'{field}: {message}'
    if isinstance(detail, (list, tuple)):
        return _message(detail[0]) if detail else 'Invalid input.'
    return str(detail)


def api_exception_handler(exc, context):
    if isinstance(exc, ModelValidationError):
        exc = exceptions.ValidationError(exc.messages)
    elif isinstance(exc, Http404):
        exc = exceptions.NotFound()
    elif isinstance(exc, DjangoPermissionDenied):
        exc = exceptions.PermissionDenied()

    # Let DRF handle transaction rollback and headers such as Retry-After and WWW-Authenticate.
    response = exception_handler(exc, context)
    if response is None:
        set_rollback()
        response = Response(status=500)
    if response.status_code >= 500:
        logger.exception('API server error', exc_info=exc)
        response.data = {'msg': 'Internal server error.', 'code': 'server_error'}
        return response

    validation = isinstance(exc, exceptions.ValidationError)
    code = 'validation_error' if validation else exc.default_code
    # The menu editor and other forms read serializer errors by field name.
    fields = response.data if validation and isinstance(response.data, dict) else {}
    response.data = {**fields, 'msg': _message(response.data), 'code': code}
    return response


def required_id(value, field):
    """Validate request data before passing it to an integer primary key lookup."""
    if not isinstance(value, (str, int)) or not str(value).isdecimal() or len(str(value)) > 19:
        raise exceptions.ValidationError(f'{field} must be an integer.')
    return int(value)


def lookup(model, pk):
    """Resolve a URL id without exposing ORM details or treating a missing row as bad input."""
    try:
        return get_object_or_404(model, pk=pk)
    except (TypeError, ValueError, Http404):
        raise exceptions.NotFound(f'{model.__name__} does not exist') from None


def route_not_found(request, exception):
    """DRF cannot format a 404 when Django didn't resolve an API endpoint."""
    if request.path_info.startswith(('/chakra_auth/', '/confman/', '/filemanager/', '/generator/')):
        return JsonResponse({'msg': 'Not found.', 'code': 'not_found'}, status=404)
    return page_not_found(request, exception)
