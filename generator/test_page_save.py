import os
import shutil
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import File, Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage
from generator.utils.parse_xml import json_from_file
from generator.utils.write_xml import validate_link

PAGE_XML = '<HTML><Head/><Body><BasicList><ListItem link="">Syllabus</ListItem></BasicList></Body></HTML>'


class ValidateLinkTests(APITestCase):
    def test_empty_link_is_kept(self):
        self.assertEqual(validate_link(''), '')


class PageSaveTests(APITestCase):
    """Saving a page must not leave a draft row behind when the XML cannot be written."""

    def setUp(self):
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(self.folder.path, exist_ok=True)
        published = create_file(parent_folder=self.folder, file_name='index.xml')
        with open(published.path, 'w') as handle:
            handle.write(PAGE_XML)
        self.page = XMLPage.objects.create(title='index', file=published)
        self.page_data, _ = json_from_file(published.path)
        user = ChakraUser.objects.create_user(username='maintainer', password='x')
        Permission.objects.create(
            user=user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=self.folder.pk,
        )
        self.client.force_authenticate(user=user)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            shutil.rmtree(self.folder.parent.path, ignore_errors=True)

    def save(self, page_data):
        return self.client.put(f'/generator/xml_pages/{self.page.pk}/', {'page_data': page_data}, format='json')

    def list_item(self, page_data):
        return page_data['children'][1]['children'][0]['children'][0]

    def test_page_with_empty_link_saves(self):
        response = self.save(self.page_data)

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.page.refresh_from_db()
        self.assertTrue(os.path.exists(self.page.draft_file.path))

    def test_failed_save_leaves_no_draft_row(self):
        self.list_item(self.page_data)['link'] = 'not a url'

        response = self.save(self.page_data)

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)
        self.assertFalse(File.objects.filter(file_name='index.xml.draft').exists())
        self.assertEqual(self.client.get(f'/generator/xml_pages/{self.page.pk}/').status_code, status.HTTP_200_OK)

    def test_head_update_creates_draft(self):
        response = self.client.put(
            f'/generator/xml_pages/{self.page.pk}/update_head/', {'title': 'Home', 'description': 'd'}, format='json'
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.page.refresh_from_db()
        self.assertTrue(os.path.exists(self.page.draft_file.path))

    def test_failed_create_leaves_no_page(self):
        with patch('generator.views.xmlpage.write_xml', side_effect=OSError('disk full')):
            response = self.client.post(
                '/generator/xml_pages/',
                {'title': 'new', 'parent_node_pk': self.folder.pk, 'template_id': ''},
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.assertEqual(response.json(), {'msg': 'Internal server error.', 'code': 'server_error'})
        self.assertFalse(XMLPage.objects.filter(title='new').exists())
        self.assertFalse(File.objects.filter(file_name='new.xml.draft').exists())
