from base64 import b64encode
from unittest.mock import patch

from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.settings import api_settings
from rest_framework.test import APIClient, APITestCase

from chakra_auth.models import ChakraUser

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
RATES = 'rest_framework.throttling.ScopedRateThrottle.THROTTLE_RATES'
WHOAMI_URL = '/chakra_auth/whoami/'
LOGIN_URL = '/chakra_auth/oauth_redirect/'
SHARED_TOKEN_URLS = (
    '/generator/publish_faculty_profile/',
    '/generator/keywords/',
    '/confman/faculty_shorturls/',
)


class AuthenticationDefaultsTests(APITestCase):
    def setUp(self):
        self.user = ChakraUser.objects.create_user(username='editor', password='editor-pass-1')

    def test_only_the_session_authenticates_by_default(self):
        self.assertEqual(
            [cls.__name__ for cls in api_settings.DEFAULT_AUTHENTICATION_CLASSES], ['SessionAuthentication']
        )

    def test_username_and_password_header_is_not_accepted(self):
        header = 'Basic ' + b64encode(b'editor:editor-pass-1').decode()

        response = self.client.get(WHOAMI_URL, HTTP_AUTHORIZATION=header)

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_session_still_authenticates(self):
        self.client.force_login(self.user)

        response = self.client.get(WHOAMI_URL)

        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_session_write_without_the_request_token_is_refused(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.user)

        response = client.post('/generator/publish_page/', {'xml_page_pk': 1})

        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertIn('CSRF', response.data['msg'])


@override_settings(CACHES=LOCMEM)
@patch.dict(RATES, {'login': '3/min', 'shared_token': '3/min'})
class RequestLimitTests(APITestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    @patch('chakra_auth.views.auth.exchange_code', return_value=(None, 'Invalid code'))
    def test_login_is_limited(self, _exchange):
        for _ in range(3):
            self.assertEqual(self.client.get(LOGIN_URL, {'code': 'x'}).status_code, status.HTTP_400_BAD_REQUEST)

        self.assertEqual(self.client.get(LOGIN_URL, {'code': 'x'}).status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    @patch('chakra_auth.views.auth.exchange_code', return_value=(None, 'Invalid code'))
    def test_login_limit_uses_the_address_added_by_the_proxy(self, _exchange):
        for i in range(3):
            forwarded = f'10.0.0.{i}, 203.0.113.7'
            response = self.client.get(LOGIN_URL, {'code': 'x'}, HTTP_X_FORWARDED_FOR=forwarded)
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.get(LOGIN_URL, {'code': 'x'}, HTTP_X_FORWARDED_FOR='10.0.0.9, 203.0.113.7')
        self.assertEqual(response.status_code, status.HTTP_429_TOO_MANY_REQUESTS)
        other = self.client.get(LOGIN_URL, {'code': 'x'}, HTTP_X_FORWARDED_FOR='203.0.113.8')
        self.assertEqual(other.status_code, status.HTTP_400_BAD_REQUEST)

    def test_shared_token_endpoints_are_limited_even_when_refused(self):
        for url in SHARED_TOKEN_URLS:
            cache.clear()
            for _ in range(3):
                self.assertEqual(self.client.post(url, {'token': 'wrong'}).status_code, status.HTTP_403_FORBIDDEN)

            self.assertEqual(self.client.post(url, {'token': 'wrong'}).status_code, status.HTTP_429_TOO_MANY_REQUESTS)

    def test_other_endpoints_are_not_limited(self):
        for _ in range(5):
            self.assertEqual(self.client.get('/health/').status_code, status.HTTP_200_OK)

    def test_default_rates_are_configured(self):
        self.assertEqual(set(api_settings.DEFAULT_THROTTLE_RATES), {'login', 'shared_token'})
