from unittest import mock

from django.test import TestCase, override_settings

from chakra_auth.models import ChakraUser

CALLBACK_URL = '/chakra_auth/oauth_redirect/'
USER_JSON = {
    'userId': 7,
    'person': {'fullName': 'Test Editor', 'roles': []},
    'contactInformation': {'instituteWebmailAddress': 'editor@iitr.ac.in'},
}


@mock.patch('chakra_auth.views.auth.exchange_code', return_value=(USER_JSON, 'success'))
class LoginStateHeaderTests(TestCase):
    def assert_logged_in(self, response):
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()['user']['id'], 7)
        self.assertTrue(ChakraUser.objects.filter(id=7).exists())

    def assert_refused(self, response, exchange_code):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {'msg': 'Login state is missing', 'code': 'validation_error'})
        exchange_code.assert_not_called()
        self.assertFalse(ChakraUser.objects.filter(id=7).exists())

    def test_header_is_not_required_by_default(self, exchange_code):
        self.assert_logged_in(self.client.get(CALLBACK_URL, {'code': 'abc'}))
        exchange_code.assert_called_once_with('abc')

    @override_settings(OAUTH_LOGIN_STATE_REQUIRED=True)
    def test_request_without_the_header_is_refused_when_required(self, exchange_code):
        self.assert_refused(self.client.get(CALLBACK_URL, {'code': 'abc'}), exchange_code)

    @override_settings(OAUTH_LOGIN_STATE_REQUIRED=True)
    def test_request_with_an_empty_header_is_refused_when_required(self, exchange_code):
        response = self.client.get(CALLBACK_URL, {'code': 'abc'}, headers={'X-Chakra-Login-State': ''})
        self.assert_refused(response, exchange_code)

    @override_settings(OAUTH_LOGIN_STATE_REQUIRED=True)
    def test_request_with_the_header_proceeds_when_required(self, exchange_code):
        response = self.client.get(CALLBACK_URL, {'code': 'abc'}, headers={'X-Chakra-Login-State': 'f' * 32})
        self.assert_logged_in(response)
        exchange_code.assert_called_once_with('abc')

    @override_settings(OAUTH_LOGIN_STATE_REQUIRED=True)
    def test_signed_in_user_is_still_recognised_when_required(self, exchange_code):
        user = ChakraUser.objects.create(username='existing', email='existing@iitr.ac.in')
        self.client.force_login(user)
        response = self.client.get(CALLBACK_URL, {'code': 'abc'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'user': 'existing'})
        exchange_code.assert_not_called()
