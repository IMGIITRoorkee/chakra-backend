from django.contrib.contenttypes.models import ContentType
from django.test import TestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from generator.models import XMLPage

GET_FOLDERS_URL = '/chakra_auth/user_permissions/get_folders/'
HOME_URL = '/generator/home/'


class MaintainerFolderListingTests(TemporaryRootMixin, TestCase):
    """
    A permission can outlive the object it points at: Permission uses a GenericForeignKey so
    nothing cascades, and File.folder is CASCADE while XMLPage.file is SET_NULL.
    Such a row must not hide the folders the user legitimately maintains.
    """

    def setUp(self):
        super().setUp()
        self.user = ChakraUser.objects.create(username='maintainer', email='maintainer@iitr.ac.in')
        xml_root = Folder.objects.create(folder_name='XML')
        special_node = Folder.objects.create(folder_name='Centres', parent=xml_root)
        self.folder = Folder.objects.create(folder_name='Instrumentation Centre', parent=special_node)
        Permission.objects.create(
            user=self.user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=self.folder.pk,
        )
        self.client.force_login(self.user)

    def grant_page_permission(self, object_id):
        Permission.objects.create(
            user=self.user,
            role=PAGE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=object_id,
        )

    def assert_folder_still_listed(self):
        response = self.client.get(GET_FOLDERS_URL)
        self.assertEqual(response.status_code, 200)
        self.assertIn(self.folder.pk, [folder['id'] for folder in response.json()])
        self.assertEqual(self.client.get(HOME_URL).status_code, 200)

    def test_lists_maintained_folder(self):
        self.assert_folder_still_listed()

    def test_page_with_no_file_and_no_draft_file_is_skipped(self):
        self.grant_page_permission(XMLPage.objects.create(title='External User Booking').pk)
        self.assert_folder_still_listed()

    def test_permission_pointing_at_a_deleted_page_is_skipped(self):
        page = XMLPage.objects.create(title='Removed')
        self.grant_page_permission(page.pk)
        page.delete()
        self.assert_folder_still_listed()

    def test_permission_pointing_at_a_deleted_folder_is_skipped(self):
        stale = Folder.objects.create(folder_name='Removed', parent=self.folder)
        Permission.objects.create(
            user=self.user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=stale.pk,
        )
        stale.delete()
        self.assert_folder_still_listed()
