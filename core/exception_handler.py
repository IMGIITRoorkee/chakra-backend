import logging

from django.conf import settings
from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

logger = logging.getLogger(__name__)


def chakra_exception_handler(exc, context):
    """
    Custom DRF exception handler.

    1. Converts django.core.exceptions.ValidationError → 400 JSON with msg key.
    2. Normalizes DRF framework errors ({"detail": "..."}) → {"msg": "..."}.
    3. Collapses bare list bodies from raise ValidationError('string') → {"msg": "..."}.
    4. In production, returns a safe generic 500 for unhandled exceptions.
       In DEBUG, re-raises so DRF provides the full traceback page locally.
    """
    if isinstance(exc, DjangoValidationError):
        if hasattr(exc, 'message'):
            msg = exc.message
        elif hasattr(exc, 'messages'):
            msg = '; '.join(exc.messages)
        else:
            msg = str(exc)
        logger.warning('Django ValidationError in view: %s', msg, exc_info=True)
        return Response({'msg': msg}, status=status.HTTP_400_BAD_REQUEST)

    response = drf_exception_handler(exc, context)

    if response is None:
        if settings.DEBUG:
            return None
        logger.error(
            'Unhandled exception in %s',
            context.get('view', 'unknown'),
            exc_info=True,
        )
        return Response(
            {'msg': 'An unexpected error occurred. Please try again.'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )

    if isinstance(response.data, dict) and 'detail' in response.data:
        response.data = {'msg': str(response.data['detail'])}
    elif isinstance(response.data, list) and response.data:
        response.data = {'msg': '; '.join(str(d) for d in response.data)}

    return response
