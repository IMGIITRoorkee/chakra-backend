from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from confman.constants import APPROVED_STATUS, FACULTY_SHORT_URL, PENDING_STATUS
from confman.models import Shorturl
from confman.tests.test_decline_after_approval import use_temporary_root
from confman.tests.test_shorturl_configuration import ACCEPTED_VALUES, REJECTED_VALUES
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage

TOKEN = 'faculty-app-token'


@mock.patch('generator.permissions.publish.FACULTY_PROFILE_TOKEN', TOKEN)
@mock.patch('confman.views.shorturl.ShortURLFacultyProfile.generate_email_template')
@mock.patch('confman.views.shorturl._send_mail')
@mock.patch('confman.signals.short_url.create_shorturl_configuration.delay')
class FacultyShorturlValidationTests(TestCase):
    def setUp(self):
        use_temporary_root(self)
        xml = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        html = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='HTML'))
        faculty = Folder.objects.create(folder_name='Faculty', parent=xml)
        self.page = XMLPage.objects.create(
            title='Profile',
            file=create_file(parent_folder=faculty, file_name='emp101.xml'),
            page=Page.objects.create(file=create_file(parent_folder=html, file_name='emp101.html')),
        )

    def request(self, action, **data):
        payload = {'token': TOKEN, 'dept': 'CSE', 'employee_id': 'emp101', 'action': action, **data}
        return self.client.post('/confman/faculty_shorturls/', payload, content_type='application/json')

    def existing(self):
        return Shorturl.objects.create(
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=self.page.pk,
            shorturl='cse-profile',
            url_type=FACULTY_SHORT_URL,
            approval_status=APPROVED_STATUS,
        )

    def test_create_accepts_values_in_the_supported_format(self, *_mocks):
        for value in ACCEPTED_VALUES:
            with self.subTest(value=value):
                response = self.request('post', short=value)
                self.assertEqual(response.status_code, 201)
                self.assertTrue(Shorturl.objects.filter(shorturl=value, approval_status=PENDING_STATUS).exists())

    def test_create_rejects_values_outside_the_supported_format(self, *_mocks):
        for value in REJECTED_VALUES:
            with self.subTest(value=value):
                response = self.request('post', short=value)
                self.assertEqual(response.status_code, 400)
                self.assertFalse(Shorturl.objects.exists())

    def test_update_accepts_values_in_the_supported_format(self, *_mocks):
        shorturl = self.existing()
        for value in ACCEPTED_VALUES:
            with self.subTest(value=value):
                response = self.request('put', id=shorturl.pk, short=value)
                self.assertEqual(response.status_code, 201)
                shorturl.refresh_from_db()
                self.assertEqual((shorturl.shorturl, shorturl.approval_status), (value, PENDING_STATUS))

    def test_update_rejects_values_outside_the_supported_format(self, *_mocks):
        shorturl = self.existing()
        for value in REJECTED_VALUES + (None,):
            with self.subTest(value=value):
                response = self.request('put', id=shorturl.pk, short=value)
                self.assertEqual(response.status_code, 400)
                shorturl.refresh_from_db()
                self.assertEqual((shorturl.shorturl, shorturl.approval_status), ('cse-profile', APPROVED_STATUS))

    def test_missing_fields_and_unknown_actions(self, *_mocks):
        for action in ('post', 'put', 'delete', 'other'):
            with self.subTest(action=action):
                response = self.request(action)
                self.assertEqual(response.status_code, 400)
                self.assertEqual(response.json()['code'], 'validation_error')

    def test_get_and_delete_missing_shorturl(self, *_mocks):
        self.assertEqual(self.request('get').status_code, 200)
        response = self.request('delete', id=999999)
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()['code'], 'not_found')
