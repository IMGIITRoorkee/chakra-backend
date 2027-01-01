import shutil
import tempfile

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import JOSH_USER, NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage


class PermissionCreateTests(APITestCase):
    """A role someone already has through a parent folder is not stored a second time."""

    def setUp(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        override = override_settings(PERSONAL_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)
        self.departments = Folder.objects.create(
            folder_name='Departments', parent=Folder.objects.create(folder_name='XML')
        )
        self.cse = Folder.objects.create(folder_name='CSE', parent=self.departments)
        self.page = XMLPage.objects.create(title='Home', file=create_file(self.cse, 'index.xml'))
        self.user = ChakraUser.objects.create(username='maintainer', email='maintainer@iitr.ac.in')
        admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.client.force_authenticate(user=admin)

    def has(self, role, on):
        Permission.objects.create(
            user=self.user, role=role, content_type=ContentType.objects.get_for_model(on), object_id=on.pk
        )

    def grant(self, role, on):
        data = {'users_pk': [self.user.pk], 'role': role, 'pk': [on.pk]}
        response = self.client.post('/chakra_auth/user_permissions/', data, format='json')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def rows(self):
        return sorted(Permission.objects.filter(user=self.user).values_list('role', 'object_id'))

    def test_a_node_role_held_on_a_parent_folder_is_not_added_again(self):
        self.has(NODE_MAINTAINER, self.departments)

        self.grant(NODE_MAINTAINER, self.cse)

        self.assertEqual(self.rows(), [(NODE_MAINTAINER, self.departments.pk)])

    def test_a_page_already_maintained_through_its_folder_gets_no_page_role(self):
        self.has(NODE_MAINTAINER, self.departments)

        self.grant(PAGE_MAINTAINER, self.page)

        self.assertEqual(self.rows(), [(NODE_MAINTAINER, self.departments.pk)])

    def test_a_different_role_on_a_parent_folder_does_not_stand_in(self):
        self.has(JOSH_USER, self.departments)

        self.grant(NODE_MAINTAINER, self.cse)

        self.assertEqual(self.rows(), [(JOSH_USER, self.departments.pk), (NODE_MAINTAINER, self.cse.pk)])

    def test_a_role_nobody_holds_yet_is_added_once(self):
        for role, on in ((NODE_MAINTAINER, self.cse), (NODE_MAINTAINER, self.cse), (JOSH_USER, self.cse)):
            self.grant(role, on)

        self.assertEqual(self.rows(), [(JOSH_USER, self.cse.pk), (NODE_MAINTAINER, self.cse.pk)])

    def test_a_page_role_is_added_for_someone_who_maintains_nothing_above_it(self):
        self.grant(PAGE_MAINTAINER, self.page)
        self.grant(PAGE_MAINTAINER, self.page)

        self.assertEqual(self.rows(), [(PAGE_MAINTAINER, self.page.pk)])
