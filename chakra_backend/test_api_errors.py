from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.core.exceptions import PermissionDenied as DjangoPermissionDenied
from django.http import Http404
from django.test import SimpleTestCase
from rest_framework import exceptions
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from chakra_backend.api_errors import api_exception_handler
from filemanager.models import File, Folder
from filemanager.utils.file import create_file
from generator.models import EditLog, XMLPage


class ExceptionHandlerTests(SimpleTestCase):
    def test_validation_reports_the_first_nested_failure(self):
        exc = exceptions.ValidationError({'pages': [{'title': ['Required.', 'Invalid.']}]})
        response = api_exception_handler(exc, {})
        self.assertEqual(response.data['msg'], 'pages: title: Required.')
        self.assertEqual(response.data['code'], 'validation_error')
        self.assertEqual(response.data['pages'], [{'title': ['Required.', 'Invalid.']}])

    def test_field_names_cannot_replace_the_error_contract(self):
        exc = exceptions.ValidationError({'msg': ['Invalid.'], 'code': ['Invalid code.']})
        response = api_exception_handler(exc, {})
        self.assertEqual(response.data, {'msg': 'Invalid.', 'code': 'validation_error'})

    def test_empty_validation_errors_still_have_a_message(self):
        for detail in ({}, []):
            response = api_exception_handler(exceptions.ValidationError(detail), {})
            self.assertEqual(response.data, {'msg': 'Invalid input.', 'code': 'validation_error'})

    def test_exception_headers_survive(self):
        response = api_exception_handler(exceptions.Throttled(wait=7), {})
        self.assertEqual(response['Retry-After'], '7')
        self.assertEqual(response.data['code'], 'throttled')
        exc = exceptions.AuthenticationFailed()
        exc.auth_header = 'Bearer'
        self.assertEqual(api_exception_handler(exc, {})['WWW-Authenticate'], 'Bearer')

    def test_server_exception_keeps_status_and_masks_details(self):
        exc = exceptions.APIException('Unavailable at /private/path')
        exc.status_code = 503
        with self.assertLogs('chakra_backend.api_errors'):
            response = api_exception_handler(exc, {})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.data, {'msg': 'Internal server error.', 'code': 'server_error'})

    def test_framework_exceptions_do_not_expose_internal_details(self):
        for exc, code in [
            (DjangoPermissionDenied('internal'), 'permission_denied'),
            (Http404('internal'), 'not_found'),
        ]:
            response = api_exception_handler(exc, {})
            self.assertEqual(response.data['code'], code)
            self.assertNotIn('internal', response.data['msg'])


class ApiErrorTests(APITestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(self.settings(PERSONAL_ROOT=root))
        self.admin = ChakraUser.objects.create(username='admin', is_chakra_admin=True, is_conf_admin=True)
        self.client.force_authenticate(user=self.admin)
        Folder.objects.create(folder_name='HTML')
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        self.file = create_file(self.folder, 'home.xml')
        self.page = XMLPage.objects.create(title='Home', file=self.file)
        self.page_url = f'/generator/xml_pages/{self.page.pk}/'

    def assert_error(self, response, status, code):
        self.assertEqual(response.status_code, status, response.content[:250])
        self.assertEqual(response['Content-Type'], 'application/json')
        data = response.json()
        self.assertEqual(set(data), {'msg', 'code'})
        self.assertEqual(data['code'], code)
        self.assertIsInstance(data['msg'], str)
        self.assertTrue(data['msg'].strip())

    def test_missing_objects_across_apps(self):
        for method, path, data in [
            ('get', '/generator/menu/999999/', {}),
            ('put', '/generator/menu/999999/', {'menu': []}),
            ('get', '/generator/xml_pages/999999/get_logs/', {}),
            ('get', '/generator/menu/core/', {'xml_page': self.page.pk}),
            ('get', '/generator/footer/999999/', {}),
            ('put', '/generator/footer/999999/', {}),
            ('delete', '/generator/footer/999999/', {}),
            ('post', '/generator/footer/', {'folder': 999999}),
            ('get', '/generator/node/999999/', {}),
            ('get', '/chakra_auth/user_permissions/', {'role': 'nod', 'pk': 999999}),
            ('get', '/chakra_auth/user_permissions/', {'role': 'pag', 'pk': 999999}),
            ('get', '/chakra_auth/user_permissions/999999/get_pages/', {}),
            ('get', '/chakra_auth/user_permissions/get_nodes/', {'parent_node_pk': 999999}),
            ('delete', '/chakra_auth/user_permissions/999999/', {}),
            ('get', '/confman/subdomains/999999/get_folder_subdomains/', {}),
            ('get', '/confman/subdomains/999999/get_page_subdomains/', {}),
            ('get', '/confman/subdomains/999999/get_homepages/', {}),
            ('get', '/filemanager/folder/999999/parents/', {}),
            ('post', '/filemanager/folder/999999/copy_folder/', {'destination': self.folder.pk}),
            ('get', '/filemanager/folder/999999/create_static/', {}),
            ('post', '/filemanager/files/', {'folder': 999999}),
            ('post', '/filemanager/files/999999/update_content/', {'new_content': 'hello'}),
        ]:
            with self.subTest(method=method, path=path):
                self.assert_error(getattr(self.client, method)(path, data, format='json'), 404, 'not_found')

    def test_invalid_parameters_across_apps(self):
        for method, path, data in [
            ('get', '/generator/preview/', {}),
            ('get', '/generator/preview/', {'xml_page_pk': 'invalid'}),
            ('post', '/generator/publish_page/', {}),
            ('post', '/generator/publish_page/', {'xml_page_pk': [1]}),
            ('post', '/generator/publish_all/', {}),
            ('get', '/generator/menu/core/', {}),
            ('put', '/generator/menu/123/', {}),
            ('post', '/generator/footer/', {}),
            ('post', '/generator/xml_pages/', {}),
            ('put', self.page_url, {}),
            ('post', self.page_url + 'duplicate_page/', {}),
            ('post', '/generator/image/', {'xml_page_pk': self.page.pk}),
            ('get', '/chakra_auth/user_permissions/', {}),
            ('get', '/chakra_auth/user_permissions/get_nodes/', {}),
            ('post', '/chakra_auth/user_permissions/', {}),
            ('post', '/chakra_auth/user_permissions/', {'role': 'nod'}),
            ('post', '/confman/subdomains/1/reject/', {}),
            ('post', '/confman/shorturls/1/reject/', {}),
            ('post', '/filemanager/folder/create_node/', {}),
            ('post', '/filemanager/folder/create_node/', {'parent_node_pk': self.folder.pk}),
            ('post', '/filemanager/files/zip/', {'folder': self.folder.pk}),
            ('post', '/filemanager/files/', {'folder': self.folder.pk}),
            ('post', '/filemanager/files/1/update_content/', {}),
        ]:
            with self.subTest(method=method, path=path):
                self.assert_error(getattr(self.client, method)(path, data, format='json'), 400, 'validation_error')

    def test_invalid_permission_targets(self):
        for role in ('nod', 'pag'):
            data = {'role': role, 'users_pk': [self.admin.pk], 'pk': [999999]}
            self.assert_error(self.client.post('/chakra_auth/user_permissions/', data, format='json'), 404, 'not_found')

    def test_restricted_actions_for_signed_in_user(self):
        self.client.force_authenticate(user=ChakraUser.objects.create(username='reader'))
        for response in (
            self.client.post(self.page_url + 'duplicate_page/', {'title': 'Copy'}),
            self.client.get(self.page_url + 'page_info/'),
            self.client.get(f'/filemanager/folder/{self.folder.pk}/'),
            self.client.get(f'/confman/subdomains/{self.folder.pk}/get_folder_subdomains/'),
            self.client.get(f'/confman/subdomains/{self.page.pk}/get_page_subdomains/'),
        ):
            self.assert_error(response, 403, 'permission_denied')

    def test_session_and_method_errors(self):
        self.assert_error(self.client.post('/chakra_auth/whoami/'), 405, 'method_not_allowed')
        self.client.force_authenticate(user=None)
        self.assert_error(self.client.get('/chakra_auth/whoami/'), 403, 'not_authenticated')

    def test_malformed_json(self):
        response = self.client.post('/generator/publish_page/', '{', content_type='application/json')
        self.assert_error(response, 400, 'parse_error')

    def test_image_delete_checks_name_and_missing_asset(self):
        url = f'/generator/image/?xml_page_pk={self.page.pk}'
        self.assert_error(self.client.delete(url), 400, 'validation_error')
        self.assert_error(self.client.delete(url + '&image_name=missing.png'), 404, 'not_found')

    def test_publish_failure_does_not_expose_exception_or_log_success(self):
        with patch.object(XMLPage, 'publish', return_value=(False, '/private/file.xml')):
            response = self.client.post('/generator/publish_page/', {'xml_page_pk': self.page.pk})
        self.assert_error(response, 400, 'validation_error')
        self.assertNotIn('/private', response.json()['msg'])
        self.assertFalse(EditLog.objects.filter(page=self.page).exists())

    def test_missing_draft_retries_published_version(self):
        with patch.object(XMLPage, 'publish', side_effect=[(False, "Draft doesn't exist"), (True, 'Published')]):
            response = self.client.post('/generator/publish_page/', {'xml_page_pk': self.page.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'msg': 'Published'})

    def test_missing_publish_source(self):
        with patch.object(
            XMLPage, 'publish', side_effect=[(False, "Draft doesn't exist"), (False, 'Republish True but no XML file')]
        ):
            response = self.client.post('/generator/publish_page/', {'xml_page_pk': self.page.pk})
        self.assert_error(response, 404, 'not_found')

    def test_failed_restore_is_not_success(self):
        url = self.page_url + 'restore_publish/'
        self.assert_error(self.client.get(url), 400, 'validation_error')
        self.page.draft_file = create_file(self.folder, 'home.xml.draft')
        self.page.save()
        with (
            patch.object(File, 'delete', side_effect=OSError('private path')),
            self.assertLogs('chakra_backend.api_errors'),
        ):
            response = self.client.get(url)
        self.assert_error(response, 500, 'server_error')
        self.assertNotIn('private path', response.json()['msg'])

    def test_api_route_misses_use_json_and_unrelated_urls_stay_html(self):
        with self.settings(DEBUG=False):
            self.assert_error(self.client.get('/generator/xml_pages/not-a-number/'), 404, 'not_found')
            self.assertTrue(self.client.get('/outside-api/')['Content-Type'].startswith('text/html'))

    def test_page_creation_rejects_unknown_maintainers_and_duplicate_titles(self):
        data = {'title': 'Test', 'parent_node_pk': self.folder.pk, 'page_maintainers': [999999]}
        self.assert_error(self.client.post('/generator/xml_pages/', data, format='json'), 404, 'not_found')
        data.update(title='Home', page_maintainers=[])
        self.assert_error(self.client.post('/generator/xml_pages/', data, format='json'), 400, 'validation_error')

    def test_create_page_requires_a_valid_parent_id_for_non_admins(self):
        self.client.force_authenticate(user=ChakraUser.objects.create(username='editor'))
        data = {'title': 'Research', 'parent_node_pk': 'invalid'}
        self.assert_error(self.client.post('/generator/xml_pages/', data, format='json'), 400, 'validation_error')

    def test_static_folder_cannot_be_created_twice(self):
        url = f'/filemanager/folder/{self.folder.pk}/create_static/'
        self.assertEqual(self.client.get(url).status_code, 201)
        self.assert_error(self.client.get(url), 400, 'validation_error')

    def test_missing_hindi_folder_and_duplicate_node(self):
        url = '/filemanager/folder/create_node/'
        data = {'parent_node_pk': self.folder.pk, 'folder_name': 'Seminars'}
        self.assert_error(self.client.post(url, data), 404, 'not_found')
        hindi = Folder.objects.create(parent=self.folder.parent, folder_name='Hindi')
        Folder.objects.create(parent=hindi, folder_name=self.folder.folder_name)
        self.assertEqual(self.client.post(url, data).status_code, 201)
        self.assert_error(self.client.post(url, data), 400, 'validation_error')

    def test_duplicate_footer_and_invalid_reference(self):
        from generator.models import Footer

        Footer.objects.create(folder=self.folder)
        self.assert_error(self.client.post('/generator/footer/', {'folder': self.folder.pk}), 400, 'validation_error')
        for route in ['by-folder', 'by-page']:
            self.assert_error(self.client.get(f'/generator/footer/{route}/invalid/'), 400, 'validation_error')

    def test_invalid_save_does_not_replace_the_published_version(self):
        response = self.client.put(self.page_url, {'page_data': {'children': []}}, format='json')
        self.assert_error(response, 400, 'validation_error')
        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)
