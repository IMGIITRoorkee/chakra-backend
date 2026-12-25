import os

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Footer, Page, XMLPage
from generator.utils.transpiler import get_html_folder_from_xml_folder


class FooterModelTestCase(TemporaryRootMixin, TestCase):
    """Test cases for Footer model"""

    def setUp(self):
        """Set up test fixtures"""
        super().setUp()
        # Create folder hierarchy: root -> department -> subdepartment
        self.root_folder = Folder.objects.create(folder_name='XML', parent=None)
        self.dept_folder = Folder.objects.create(folder_name='CSE', parent=self.root_folder)
        self.sub_folder = Folder.objects.create(folder_name='research', parent=self.dept_folder)

    def test_footer_creation(self):
        """Test creating a footer config"""
        footer = Footer.objects.create(
            folder=self.dept_folder,
            contact_name='Dr. John Doe',
            contact_phone='+91-1234-567890',
            contact_email='john@iitr.ac.in',
        )
        self.assertEqual(footer.folder, self.dept_folder)
        self.assertEqual(footer.contact_name, 'Dr. John Doe')
        self.assertEqual(str(footer), f'Footer: {self.dept_folder.folder_name}')

    def test_footer_one_to_one_constraint(self):
        """Test that only one footer can exist per folder"""
        Footer.objects.create(folder=self.dept_folder, contact_name='Test Contact')
        with self.assertRaises(Exception):
            Footer.objects.create(folder=self.dept_folder, contact_name='Another Contact')

    def test_get_footer_config_by_folder_direct(self):
        """Test getting footer config for folder that has config"""
        Footer.objects.create(
            folder=self.dept_folder,
            contact_name='Department Contact',
            contact_phone='+91-9999-999999',
            contact_email='dept@iitr.ac.in',
        )
        config = Footer.get_footer_config_by_folder(self.dept_folder.id)
        self.assertIsNotNone(config)
        self.assertEqual(config['contact_name'], 'Department Contact')
        self.assertEqual(config['contact_phone'], '+91-9999-999999')

    def test_get_footer_config_by_folder_inheritance(self):
        """Test that subfolder inherits parent folder's footer config"""
        Footer.objects.create(
            folder=self.dept_folder, contact_name='Department Contact', contact_phone='+91-9999-999999'
        )
        # Get config for subfolder (should inherit from parent)
        config = Footer.get_footer_config_by_folder(self.sub_folder.id)
        self.assertIsNotNone(config)
        self.assertEqual(config['contact_name'], 'Department Contact')

    def test_get_footer_config_by_folder_no_config(self):
        """Test that None is returned when no footer config exists"""
        config = Footer.get_footer_config_by_folder(self.root_folder.id)
        self.assertIsNone(config)


class FooterAPITestCase(TemporaryRootMixin, APITestCase):
    """Test cases for Footer API endpoints"""

    def setUp(self):
        """Set up test fixtures"""
        super().setUp()
        self.user = ChakraUser.objects.create_user(username='testadmin', password='password', is_staff=True)
        self.root_folder = Folder.objects.create(folder_name='XML', parent=None)
        self.dept_folder = Folder.objects.create(folder_name='CSE', parent=self.root_folder)

    def test_list_footers_unauthenticated(self):
        """Test that unauthenticated users cannot list footers"""
        response = self.client.get('/generator/footer/')
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_by_folder_endpoint(self):
        """Test the by-folder endpoint returns correct config"""
        Footer.objects.create(
            folder=self.dept_folder,
            contact_name='Test Contact',
            contact_phone='+91-1111-111111',
            contact_email='test@iitr.ac.in',
        )
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/generator/footer/by-folder/{self.dept_folder.id}/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data['contact_name'], 'Test Contact')
        self.assertTrue(response.data['is_custom'])

    def test_by_folder_endpoint_no_config(self):
        """Test that by-folder returns defaults when no config exists"""
        self.client.force_authenticate(user=self.user)
        response = self.client.get(f'/generator/footer/by-folder/{self.root_folder.id}/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.data['is_custom'])
        # Should return default values
        self.assertEqual(response.data['contact_phone'], '+91-1332-285311')


class GetHtmlFolderFromXmlFolderTestCase(TemporaryRootMixin, TestCase):
    """Test cases for get_html_folder_from_xml_folder auto-creation"""

    def setUp(self):
        super().setUp()
        self.xml_root = Folder.objects.create(folder_name='XML', parent=None)
        self.html_root = Folder.objects.create(folder_name='HTML', parent=None)
        self.xml_dept = Folder.objects.create(folder_name='Departments', parent=self.xml_root)

    def test_returns_existing_html_folder(self):
        """When the HTML folder already exists, return it directly"""
        html_dept = Folder.objects.create(folder_name='Departments', parent=self.html_root)
        result = get_html_folder_from_xml_folder(self.xml_dept)
        self.assertEqual(result.pk, html_dept.pk)

    def test_creates_missing_html_folder(self):
        """When the HTML folder is missing, create it automatically"""
        result = get_html_folder_from_xml_folder(self.xml_dept)
        self.assertEqual(result.folder_name, 'Departments')
        self.assertEqual(result.parent, self.html_root)
        # Verify it was persisted
        self.assertTrue(Folder.objects.filter(parent=self.html_root, folder_name='Departments').exists())

    def test_creates_nested_missing_folders(self):
        """When multiple levels of HTML folders are missing, create them all"""
        xml_sub = Folder.objects.create(folder_name='Mathematics Department', parent=self.xml_dept)
        result = get_html_folder_from_xml_folder(xml_sub)
        self.assertEqual(result.folder_name, 'Mathematics Department')
        # Verify intermediate folder was also created
        html_dept = Folder.objects.get(parent=self.html_root, folder_name='Departments')
        self.assertEqual(result.parent, html_dept)

    def test_reuses_partial_existing_path(self):
        """When some folders exist and deeper ones don't, only create the missing ones"""
        html_dept = Folder.objects.create(folder_name='Departments', parent=self.html_root)
        xml_sub = Folder.objects.create(folder_name='Physics', parent=self.xml_dept)
        result = get_html_folder_from_xml_folder(xml_sub)
        self.assertEqual(result.folder_name, 'Physics')
        self.assertEqual(result.parent, html_dept)
        # Should not have created a duplicate Departments folder
        self.assertEqual(Folder.objects.filter(parent=self.html_root, folder_name='Departments').count(), 1)


class DeleteXMLPageTestCase(TemporaryRootMixin, APITestCase):
    """
    Deleting the html file cascades to Page, but XMLPage.page is SET_NULL, so the XMLPage row
    survives its Page. Left behind it has no files at all, and every maintainer permission on it
    still resolves, which breaks folder listing for those maintainers.
    """

    def setUp(self):
        """Set up a published page with a maintainer, plus the asset dirs destroy() walks"""
        super().setUp()
        self.user = ChakraUser.objects.create_user(username='testadmin', password='password', is_chakra_admin=True)
        self.xml_folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        self.html_folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='HTML'))
        for folder in (self.xml_folder, self.html_folder):
            os.makedirs(os.path.join(folder.path, 'assets'), exist_ok=True)
        self.ct = ContentType.objects.get_for_model(XMLPage)
        self.client.force_authenticate(user=self.user)

    def create_page(self, published):
        xml_page = XMLPage.objects.create(
            title='External User Booking',
            file=create_file(parent_folder=self.xml_folder, file_name='booking.xml'),
            page=Page.objects.create(file=create_file(parent_folder=self.html_folder, file_name='booking.html'))
            if published
            else None,
        )
        Permission.objects.create(user=self.user, role=PAGE_MAINTAINER, content_type=self.ct, object_id=xml_page.pk)
        return xml_page

    def assert_delete_leaves_nothing_behind(self, published):
        xml_page = self.create_page(published)
        response = self.client.delete(f'/generator/xml_pages/{xml_page.pk}/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(XMLPage.objects.filter(pk=xml_page.pk).exists())
        self.assertFalse(Permission.objects.filter(content_type=self.ct, object_id=xml_page.pk).exists())

    def test_delete_published_page(self):
        """A published page must not outlive its Page record as a file-less row"""
        self.assert_delete_leaves_nothing_behind(published=True)

    def test_delete_unpublished_page(self):
        """An unpublished page must be removed too, not just stripped of its file"""
        self.assert_delete_leaves_nothing_behind(published=False)
