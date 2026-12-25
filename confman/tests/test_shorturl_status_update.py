from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from chakra_auth.models import ChakraUser
from confman.constants import APPROVED_STATUS, FACULTY_SHORT_URL, PENDING_STATUS
from confman.models import Shorturl
from confman.tests.test_decline_after_approval import use_temporary_root
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage


@mock.patch('confman.views.shorturl.ShorturlViewSet.generate_email_template')
@mock.patch('confman.views.shorturl._send_mail')
class ShorturlStatusOnUpdateTests(TestCase):
    def setUp(self):
        use_temporary_root(self)
        regenerate = mock.patch('confman.signals.short_url.create_shorturl_configuration.delay')
        regenerate.start()
        self.addCleanup(regenerate.stop)
        folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        html_folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='HTML'))
        page = XMLPage.objects.create(
            title='HOD',
            file=create_file(parent_folder=folder, file_name='hod.xml'),
            page=Page.objects.create(file=create_file(parent_folder=html_folder, file_name='hod.html')),
        )
        self.shorturl = Shorturl.objects.create(
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=page.pk,
            shorturl='cse-hod',
            url_type=FACULTY_SHORT_URL,
            approval_status=APPROVED_STATUS,
        )
        # Failures are asserted on the response and the row, not raised into the test.
        self.client.raise_request_exception = False

    def login(self, **flags):
        self.client.force_login(ChakraUser.objects.create(username='user', email='user@iitr.ac.in', **flags))

    def patch(self, value):
        return self.client.patch(
            f'/confman/shorturls/{self.shorturl.pk}/', {'shorturl': value}, content_type='application/json'
        )

    def assert_row(self, shorturl, approval_status):
        self.shorturl.refresh_from_db()
        self.assertEqual((self.shorturl.shorturl, self.shorturl.approval_status), (shorturl, approval_status))

    def test_new_value_goes_back_to_pending_and_notifies(self, send_mail, _template):
        self.login(is_chakra_admin=True)
        response = self.patch('cse-head')
        self.assertEqual(response.status_code, 200)
        self.assert_row('cse-head', PENDING_STATUS)
        send_mail.delay.assert_called_once()

    def test_failed_notification_leaves_the_row_unchanged(self, send_mail, _template):
        send_mail.delay.side_effect = RuntimeError('broker down')
        self.login(is_chakra_admin=True)
        self.assertEqual(self.patch('cse-head').status_code, 500)
        self.assert_row('cse-hod', APPROVED_STATUS)

    def test_rejected_value_leaves_the_row_unchanged(self, *_mocks):
        self.login(is_chakra_admin=True)
        self.assertEqual(self.patch('two words').status_code, 400)
        self.assert_row('cse-hod', APPROVED_STATUS)

    def test_user_without_rights_on_the_page_leaves_the_row_unchanged(self, *_mocks):
        self.login()
        self.assertEqual(self.patch('cse-head').status_code, 403)
        self.assert_row('cse-hod', APPROVED_STATUS)

    def test_request_without_login_leaves_the_row_unchanged(self, *_mocks):
        self.assertIn(self.patch('cse-head').status_code, (401, 403))
        self.assert_row('cse-hod', APPROVED_STATUS)
