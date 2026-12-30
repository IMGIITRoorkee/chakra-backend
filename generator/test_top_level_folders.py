import shutil
import tempfile

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage


class TopLevelFolderTests(APITestCase):
    """A top-level folder (XML, HTML, JoshUsers) is never walked past: asking about it is an answer, not a 500."""

    def setUp(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        override = override_settings(PERSONAL_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)
        self.xml = Folder.objects.create(folder_name='XML')
        self.departments = Folder.objects.create(folder_name='Departments', parent=self.xml)
        self.cse = Folder.objects.create(folder_name='CSE', parent=self.departments)
        self.user = ChakraUser.objects.create(username='user', email='user@iitr.ac.in')
        self.admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=self.user)

    def maintain(self, folder):
        Permission.objects.create(
            user=self.user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=folder.pk,
        )

    def test_a_page_cannot_be_created_under_the_top_level_folder_by_a_non_admin(self):
        response = self.client.post(
            '/generator/xml_pages/', {'parent_node_pk': self.xml.pk, 'title': 'x'}, format='json'
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_a_node_of_the_top_level_folder_is_read_without_error(self):
        response = self.client.get(f'/generator/node/{self.xml.pk}/')
        self.assertIn(response.status_code, (status.HTTP_200_OK, status.HTTP_403_FORBIDDEN))
        self.assertNotEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)

    def test_permissions_of_the_top_level_folder_are_listed_by_an_admin(self):
        self.client.force_authenticate(user=self.admin)
        response = self.client.get(f'/chakra_auth/user_permissions/?role={NODE_MAINTAINER}&pk={self.xml.pk}')
        self.assertEqual(response.status_code, status.HTTP_200_OK)

    def test_valid_nodes_lists_nothing_for_a_maintainer_of_only_the_top_level_folder(self):
        self.maintain(self.xml)

        response = self.client.get('/generator/valid_nodes/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {})

    def test_valid_nodes_lists_only_the_folders_a_node_can_be_created_in(self):
        self.maintain(self.xml)
        self.maintain(self.cse)

        response = self.client.get('/generator/valid_nodes/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, {'Departments': [{'id': self.cse.pk, 'name': 'CSE'}]})

    def maintain_page(self, folder, name):
        page = XMLPage.objects.create(title=name, file=create_file(folder, f'{name}.xml'))
        Permission.objects.create(
            user=self.user,
            role=PAGE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=page.pk,
        )
        return page

    def test_the_home_page_leaves_out_a_page_directly_in_a_top_level_folder(self):
        self.maintain_page(self.xml, 'stray')
        inside = self.maintain_page(self.cse, 'syllabus')

        response = self.client.get('/generator/home/')

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        listed = {'page': 'syllabus', 'status': 'draft', 'id': inside.pk, 'can_duplicate': False}
        self.assertEqual(
            response.data,
            {'Departments': {'special_leaf_nodes': [], 'nodes': [{'parent_node': 'CSE', 'child_node': [listed]}]}},
        )

    def test_the_home_page_of_a_maintainer_of_only_the_top_level_folder_is_answered(self):
        self.maintain(self.xml)
        response = self.client.get('/generator/home/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
