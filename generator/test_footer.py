import shutil
import tempfile

from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from generator.models import Footer


class FooterTests(APITestCase):
    """PATCH works, and a maintainer of a folder is one on every footer route for the folders inside it."""

    def setUp(self):
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        override = override_settings(PERSONAL_ROOT=root)
        override.enable()
        self.addCleanup(override.disable)
        departments = Folder.objects.create(folder_name='Departments', parent=Folder.objects.create(folder_name='XML'))
        self.cse = Folder.objects.create(folder_name='CSE', parent=departments)
        self.research = Folder.objects.create(folder_name='Research', parent=self.cse)
        self.labs = Folder.objects.create(folder_name='Labs', parent=self.research)
        self.ece = Folder.objects.create(folder_name='ECE', parent=departments)
        # A folder whose name only starts like CSE's is not inside it.
        self.cse_alumni = Folder.objects.create(folder_name='CSE Alumni', parent=departments)
        self.admin = ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_chakra_admin=True)
        self.maintainer = self.user('cse', self.cse)
        self.sibling = self.user('ece', self.ece)
        self.outsider = self.user('outsider')
        # A failure is asserted on the response, not raised into the test.
        self.client.raise_request_exception = False

    def user(self, name, folder=None):
        user = ChakraUser.objects.create(username=name, email=f'{name}@iitr.ac.in')
        if folder:
            Permission.objects.create(
                user=user,
                role=NODE_MAINTAINER,
                content_type=ContentType.objects.get_for_model(Folder),
                object_id=folder.pk,
            )
        return user

    def footer(self, folder, **fields):
        return Footer.objects.create(folder=folder, contact_name='Office', contact_phone='01332', **fields)

    def request(self, method, user, footer=None, data=None):
        self.client.force_authenticate(user=user)
        url = f'/generator/footer/{footer.pk}/' if footer else '/generator/footer/'
        return getattr(self.client, method)(url, data, format='json')

    def test_patch_changes_the_fields_it_is_given(self):
        footer = self.footer(self.cse)

        response = self.request('patch', self.admin, footer, {'contact_name': 'Head, CSE'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        footer.refresh_from_db()
        self.assertEqual((footer.contact_name, footer.contact_phone), ('Head, CSE', '01332'))

    def test_an_update_cannot_move_a_footer_to_another_folder(self):
        footer = self.footer(self.cse)
        for method in ('patch', 'put'):
            with self.subTest(method=method):
                response = self.request(method, self.admin, footer, {'folder': self.ece.pk, 'contact_name': 'Moved'})

                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                footer.refresh_from_db()
                self.assertEqual((footer.folder_id, footer.contact_name), (self.cse.pk, 'Office'))

    def test_an_update_that_names_the_footers_own_folder_is_accepted(self):
        footer = self.footer(self.cse)

        response = self.request('patch', self.admin, footer, {'folder': self.cse.pk, 'contact_name': 'Head'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        footer.refresh_from_db()
        self.assertEqual((footer.folder_id, footer.contact_name), (self.cse.pk, 'Head'))

    def test_put_still_updates(self):
        footer = self.footer(self.cse)

        response = self.request('put', self.admin, footer, {'contact_phone': '285311'})

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        footer.refresh_from_db()
        self.assertEqual((footer.contact_name, footer.contact_phone), ('Office', '285311'))

    def test_a_parent_folder_maintainer_creates_a_footer_in_a_sub_folder(self):
        for folder in (self.cse, self.research, self.labs):
            with self.subTest(folder=folder.folder_name):
                response = self.request('post', self.maintainer, data={'folder': folder.pk, 'contact_name': 'Office'})

                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                self.assertTrue(Footer.objects.filter(folder=folder).exists())

    def test_a_parent_folder_maintainer_lists_edits_and_deletes_footers_of_sub_folders(self):
        footers = [self.footer(folder) for folder in (self.cse, self.research, self.labs)]
        self.footer(self.ece)
        self.footer(self.cse_alumni)

        listed = self.request('get', self.maintainer).data

        self.assertEqual(sorted(footer['id'] for footer in listed), [footer.pk for footer in footers])
        for footer in footers:
            with self.subTest(folder=footer.folder.folder_name):
                self.assertEqual(self.request('get', self.maintainer, footer).status_code, status.HTTP_200_OK)
                patch = self.request('patch', self.maintainer, footer, {'contact_name': 'Head'})
                self.assertEqual(patch.status_code, status.HTTP_200_OK)
                self.assertEqual(self.request('delete', self.maintainer, footer).status_code, status.HTTP_200_OK)
                self.assertFalse(Footer.objects.filter(pk=footer.pk).exists())

    def test_someone_who_maintains_no_folder_above_is_refused(self):
        footer = self.footer(self.research)
        for user in (self.sibling, self.outsider):
            with self.subTest(user=user.username):
                create = self.request('post', user, data={'folder': self.labs.pk, 'contact_name': 'Office'})
                self.assertEqual(create.status_code, status.HTTP_403_FORBIDDEN)
                self.assertEqual(self.request('get', user).data, [])
                for method in ('get', 'patch', 'put', 'delete'):
                    response = self.request(method, user, footer, {'contact_name': 'Head'})
                    self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        footer.refresh_from_db()
        self.assertEqual(footer.contact_name, 'Office')
        self.assertFalse(Footer.objects.filter(folder=self.labs).exists())

    def test_creating_for_a_folder_that_is_not_one_is_refused_not_an_error(self):
        for folder in ('abc', 999999, None, [1]):
            with self.subTest(folder=folder):
                response = self.request('post', self.maintainer, data={'folder': folder, 'contact_name': 'Office'})

                self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
