from rest_framework.exceptions import ValidationError as DRFValidationError


class ChakraValidationError(DRFValidationError):
    """
    Drop-in for django.core.exceptions.ValidationError raises inside DRF views.
    Inherits from DRF's ValidationError so the exception handler picks it up
    and returns a 400 JSON response instead of an unhandled 500.
    """

    pass
