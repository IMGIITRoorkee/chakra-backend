from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework import status
from rest_framework.test import APITestCase

ChakraUser = get_user_model()


class ErrorShapeTests(APITestCase):
    """
    Verify that chakra_exception_handler normalizes all error responses to
    {"msg": "..."} regardless of how the exception was raised.
    """

    def setUp(self):
        self.user = ChakraUser.objects.create_user(
            username='test_error_shape',
            password='testpass123',
        )
        self.client.force_authenticate(self.user)

    def test_chakra_validation_error_returns_msg_dict(self):
        """
        raise ChakraValidationError('string') must produce {"msg": "..."} not ["string"].
        """
        r = self.client.patch('/confman/shorturls/999999/', {}, format='json')
        self.assertEqual(r.status_code, status.HTTP_400_BAD_REQUEST)
        data = r.json()
        self.assertIsInstance(data, dict, 'Response body must be a dict, not a bare list')
        self.assertIn('msg', data)
        self.assertNotIn('detail', data)

    def test_drf_detail_normalized_to_msg(self):
        """
        DRF framework errors ({"detail": "..."}) must be normalized to {"msg": "..."}.
        """
        self.client.force_authenticate(user=None)
        r = self.client.get('/confman/shorturls/')
        data = r.json()
        self.assertIn('msg', data)
        self.assertNotIn('detail', data)

    def test_unhandled_exception_returns_generic_500(self):
        """
        An unhandled exception in a view must return {"msg": "..."} with HTTP 500
        rather than leaking the traceback or crashing with an HTML error page.

        Only applies in non-DEBUG mode; in DEBUG the handler re-raises.
        """
        from generator.views.publish import PublishPageView

        with patch.object(PublishPageView, 'post', side_effect=RuntimeError('unexpected boom')):
            with self.settings(DEBUG=False):
                r = self.client.post('/generator/publish_page/', {}, format='json')

        self.assertEqual(r.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        data = r.json()
        self.assertIsInstance(data, dict)
        self.assertIn('msg', data)
        self.assertNotIn('detail', data)
        self.assertNotIn('unexpected boom', data.get('msg', ''))
