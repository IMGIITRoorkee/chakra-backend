import os
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage

PAGE_XML = '<Page><Head/><Body/></Page>'


class PageActionPermissionTests(TemporaryRootMixin, APITestCase):
    """Actions on one page must be limited to that page's maintainers, like retrieve and update are."""

    def setUp(self):
        super().setUp()
        xml = Folder.objects.create(folder_name='XML')
        self.folder = Folder.objects.create(
            folder_name='CSE', parent=Folder.objects.create(folder_name='Departments', parent=xml)
        )
        Folder.objects.create(
            folder_name='CSE',
            parent=Folder.objects.create(
                folder_name='Departments', parent=Folder.objects.create(folder_name='Hindi', parent=xml)
            ),
        )
        os.makedirs(os.path.join(self.folder.path, 'assets'))
        self.page = XMLPage.objects.create(
            title='about',
            file=self.write(create_file(parent_folder=self.folder, file_name='about.xml')),
            draft_file=self.write(create_file(parent_folder=self.folder, file_name='about.xml.draft')),
        )
        self.maintainer = ChakraUser.objects.create_user(username='maintainer', password='x')
        Permission.objects.create(
            user=self.maintainer,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=self.folder.parent.pk,
        )
        self.page_maintainer = ChakraUser.objects.create_user(username='page_maintainer', password='x')
        Permission.objects.create(
            user=self.page_maintainer,
            role=PAGE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=self.page.pk,
        )
        self.stranger = ChakraUser.objects.create_user(username='stranger', password='x')

    def write(self, file):
        with open(file.path, 'w') as handle:
            handle.write(PAGE_XML)
        return file

    def as_user(self, user):
        self.client.force_authenticate(user=user)

    def restore(self):
        return self.client.get(f'/generator/xml_pages/{self.page.pk}/restore_publish/')

    def convert(self):
        with patch('generator.views.xmlpage.write_xml_hindi') as write_xml_hindi:
            response = self.client.post(
                f'/generator/xml_pages/{self.page.pk}/convert_hindi/', {'force_overwrite': True}
            )
        return response, write_xml_hindi.delay

    def eng(self):
        return self.client.get(f'/generator/xml_pages/{self.page.pk}/eng/')

    def test_stranger_cannot_discard_a_draft(self):
        self.as_user(self.stranger)
        self.assertEqual(self.restore().status_code, status.HTTP_403_FORBIDDEN)
        self.page.refresh_from_db()
        self.assertIsNotNone(self.page.draft_file)

    def test_maintainer_can_discard_a_draft(self):
        self.as_user(self.maintainer)
        self.assertEqual(self.restore().status_code, status.HTTP_200_OK)
        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)

    def test_a_draft_that_cannot_be_discarded_is_a_logged_500(self):
        self.as_user(self.maintainer)
        error = OSError('disk error')
        with patch('filemanager.models.File.delete', side_effect=error):
            with self.assertLogs('generator.views.xmlpage', level='ERROR') as logs:
                response = self.restore()
        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(response.json(), {'msg': 'Page restoring failed'})
        self.assertIs(logs.records[0].exc_info[1], error)
        self.page.refresh_from_db()
        self.assertIsNotNone(self.page.draft_file)

    def test_stranger_cannot_start_a_hindi_conversion(self):
        self.as_user(self.stranger)
        response, queued = self.convert()
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        queued.assert_not_called()
        self.assertFalse(XMLPage.objects.exclude(pk=self.page.pk).exists())

    def test_maintainers_can_start_a_hindi_conversion(self):
        for user in (self.maintainer, self.page_maintainer):
            with self.subTest(user=user.username):
                self.as_user(user)
                response, queued = self.convert()
                self.assertEqual(response.status_code, status.HTTP_200_OK)
                queued.assert_called_once()

    def test_stranger_cannot_read_the_english_source(self):
        self.as_user(self.stranger)
        self.assertEqual(self.eng().status_code, status.HTTP_403_FORBIDDEN)

    def test_maintainers_can_read_the_english_source(self):
        for user in (self.maintainer, self.page_maintainer):
            with self.subTest(user=user.username):
                self.as_user(user)
                self.assertEqual(self.eng().status_code, status.HTTP_200_OK)

    def test_page_maintainer_can_discard_a_draft(self):
        self.as_user(self.page_maintainer)
        self.assertEqual(self.restore().status_code, status.HTTP_200_OK)
