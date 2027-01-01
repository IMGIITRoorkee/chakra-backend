import shutil
import tempfile
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from confman.constants import APPROVED_STATUS
from confman.models import Subdomain
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage


class SubdomainMaintainerTests(APITestCase):
    """Who may list the subdomains of a folder or of a page's folder."""

    def setUp(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        override = override_settings(PERSONAL_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)
        departments = Folder.objects.create(folder_name='Departments', parent=Folder.objects.create(folder_name='XML'))
        self.cse = Folder.objects.create(folder_name='CSE', parent=departments)
        ece = Folder.objects.create(folder_name='ECE', parent=departments)
        self.page = XMLPage.objects.create(title='Home', file=create_file(self.cse, 'index.xml'))
        with mock.patch('confman.models.subdomain.create_subdomain_configuration'):
            self.subdomain = Subdomain.objects.create(
                folder=self.cse, shortname='cse', homepage=self.page, approval_status=APPROVED_STATUS
            )
        self.folder_url = f'/confman/subdomains/{self.cse.pk}/get_folder_subdomains/'
        self.page_url = f'/confman/subdomains/{self.page.pk}/get_page_subdomains/'
        self.node_maintainer = self.user('node', NODE_MAINTAINER, self.cse)
        self.parent_maintainer = self.user('parent', NODE_MAINTAINER, departments)
        self.page_maintainer = self.user('page', PAGE_MAINTAINER, self.page)
        self.sibling_maintainer = self.user('sibling', NODE_MAINTAINER, ece)
        self.outsider = self.user('outsider')

    def user(self, name, role=None, on=None, **more):
        user = ChakraUser.objects.create(username=name, email=f'{name}@iitr.ac.in', **more)
        if role:
            Permission.objects.create(
                user=user, role=role, content_type=ContentType.objects.get_for_model(on), object_id=on.pk
            )
        return user

    def get(self, user, url):
        self.client.force_authenticate(user=user)
        return self.client.get(url)

    def assert_listed(self, user, url):
        response = self.get(user, url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual([subdomain['id'] for subdomain in response.data['subdomains']], [self.subdomain.pk])

    def test_a_node_maintainer_sees_the_subdomains_of_the_folder_and_of_its_page(self):
        for user in (self.node_maintainer, self.parent_maintainer):
            for url in (self.folder_url, self.page_url):
                with self.subTest(user=user.username, url=url):
                    self.assert_listed(user, url)

    def test_a_page_maintainer_sees_the_subdomains_of_the_page(self):
        self.assert_listed(self.page_maintainer, self.page_url)

    def test_a_chakra_admin_sees_both(self):
        admin = self.user('admin', is_chakra_admin=True)
        for url in (self.folder_url, self.page_url):
            with self.subTest(url=url):
                self.assert_listed(admin, url)

    def test_someone_who_maintains_neither_is_refused(self):
        refused = [
            (self.outsider, self.folder_url),
            (self.outsider, self.page_url),
            (self.sibling_maintainer, self.folder_url),
            (self.sibling_maintainer, self.page_url),
            (self.page_maintainer, self.folder_url),
        ]
        for user, url in refused:
            with self.subTest(user=user.username, url=url):
                response = self.get(user, url)
                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
                self.assertNotIn('subdomains', response.data)
