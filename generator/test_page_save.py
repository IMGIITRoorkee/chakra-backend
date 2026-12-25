import os
import shutil
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PUBLISHED
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import File, Folder
from filemanager.utils.file import create_file
from generator.models import EditLog, XMLPage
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

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(XMLPage.objects.filter(title='new').exists())
        self.assertFalse(File.objects.filter(file_name='new.xml.draft').exists())


TWO_ITEMS_XML = (
    '<HTML><Head/><Body><BasicList>'
    '<ListItem link="">Syllabus</ListItem><ListItem link="">Fees</ListItem>'
    '</BasicList></Body></HTML>'
)


class PageSaveCase(APITestCase):
    """A published page with two list items, and two node maintainers of its folder."""

    def setUp(self):
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(self.folder.path, exist_ok=True)
        published = create_file(parent_folder=self.folder, file_name='index.xml')
        with open(published.path, 'w') as handle:
            handle.write(TWO_ITEMS_XML)
        self.page = XMLPage.objects.create(title='index', file=published)
        self.url = f'/generator/xml_pages/{self.page.pk}/'
        self.a = self.maintainer('a')
        self.b = self.maintainer('b')
        # A failure is asserted on the response, not raised into the test.
        self.client.raise_request_exception = False

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            shutil.rmtree(self.folder.parent.path, ignore_errors=True)

    def maintainer(self, name):
        user = ChakraUser.objects.create_user(username=name, password='x')
        Permission.objects.create(
            user=user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=self.folder.pk,
        )
        return user

    def open(self, user):
        """The page as the editor gets it: its JSON and the version to send back."""
        self.client.force_authenticate(user=user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data['json'], response.data['version']

    def edit(self, page_data, item, text):
        page_data['children'][1]['children'][0]['children'][item]['innerText'] = text
        return page_data

    def save(self, user, page_data, version=None):
        self.client.force_authenticate(user=user)
        data = {'page_data': page_data}
        if version is not None:
            data['version'] = version
        return self.client.put(self.url, data, format='json')

    def items(self):
        page_data, _ = self.open(self.a)
        return [item['innerText'] for item in page_data['children'][1]['children'][0]['children']]


class PageSaveConflictTests(PageSaveCase):
    """A save that carries the version its editor opened is refused once the page has changed."""

    def test_the_second_of_two_people_is_refused_and_after_reloading_both_changes_are_kept(self):
        for_a, version_a = self.open(self.a)
        for_b, version_b = self.open(self.b)

        saved = self.save(self.a, self.edit(for_a, 0, 'Syllabus 2027'), version_a)
        # Publishing is logged too, but it is not a save: the conflict must not name the publisher.
        EditLog.objects.create(user=self.maintainer('c'), page=self.page, action=PUBLISHED)
        refused = self.save(self.b, self.edit(for_b, 1, 'Fees 2027'), version_b)

        self.assertEqual(saved.status_code, status.HTTP_200_OK)
        self.assertEqual(refused.status_code, status.HTTP_409_CONFLICT)
        self.assertIn('changed after you opened it', refused.data['msg'])
        self.assertEqual(refused.data['version'], saved.data['version'])
        self.assertEqual(refused.data['last_saved_by'], 'a')
        self.assertIsNotNone(refused.data['last_saved_at'])
        self.assertEqual(self.items(), ['Syllabus 2027', 'Fees'])

        reloaded, version = self.open(self.b)
        response = self.save(self.b, self.edit(reloaded, 1, 'Fees 2027'), version)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.items(), ['Syllabus 2027', 'Fees 2027'])

    def test_one_person_saves_again_and_again_with_the_version_each_save_returns(self):
        page_data, version = self.open(self.a)
        for text in ('Syllabus 2027', 'Syllabus 2028', 'Syllabus 2029'):
            with self.subTest(text=text):
                response = self.save(self.a, self.edit(page_data, 0, text), version)

                self.assertEqual(response.status_code, status.HTTP_200_OK)
                self.assertNotEqual(response.data['version'], version)
                # The answer is what a fresh read of the page returns.
                self.assertEqual(response.data, self.client.get(self.url).data)
                version = response.data['version']

    def test_a_save_without_a_version_is_not_checked(self):
        for_a, _ = self.open(self.a)
        for_b, _ = self.open(self.b)
        self.save(self.a, self.edit(for_a, 0, 'Syllabus 2027'))

        response = self.save(self.b, self.edit(for_b, 1, 'Fees 2027'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.items(), ['Syllabus', 'Fees 2027'])

    def test_a_change_to_the_head_makes_an_open_copy_stale(self):
        page_data, version = self.open(self.b)
        self.client.force_authenticate(user=self.a)
        head = self.client.put(f'{self.url}update_head/', {'title': 'index', 'description': 'Courses'}, format='json')
        self.assertEqual(head.status_code, status.HTTP_200_OK)
        # The answer is what a fresh read of the page returns.
        fresh = self.client.get(self.url).data
        self.assertEqual((head.data['version'], head.data['json']), (fresh['version'], fresh['json']))

        refused = self.save(self.b, self.edit(page_data, 1, 'Fees 2027'), version)

        self.assertEqual(refused.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(refused.data['version'], head.data['version'])

    def test_publishing_a_draft_does_not_make_an_open_copy_stale(self):
        page_data, version = self.open(self.a)
        draft = self.save(self.a, self.edit(page_data, 0, 'Syllabus 2027'), version)
        # What publishing does: the draft's content becomes the published file, and the draft is removed.
        self.page.refresh_from_db()
        shutil.copy(self.page.draft_file.path, self.page.file.path)
        self.page.draft_file.delete()
        self.page.draft_file = None
        self.page.save()
        self.assertFalse(os.path.exists(os.path.join(self.folder.path, 'index.xml.draft')))

        response = self.save(self.a, self.edit(page_data, 1, 'Fees 2027'), draft.data['version'])

        self.assertEqual(response.status_code, status.HTTP_200_OK)


class PageSaveFailureTests(PageSaveCase):
    """What a save and a retrieve do when the page's files are not in the usual state."""

    def test_a_draft_that_is_cut_off_can_be_saved_over(self):
        draft = create_file(parent_folder=self.folder, file_name='index.xml.draft', override=False)
        with open(draft.path, 'w') as handle:
            handle.write('<HTML><Head/><Bo')
        self.page.draft_file = draft
        self.page.save()
        page_data, _ = json_from_file(self.page.file.path)

        response = self.save(self.a, self.edit(page_data, 0, 'Syllabus 2027'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.items(), ['Syllabus 2027', 'Fees'])

    def test_a_save_that_fails_on_a_first_draft_leaves_no_draft_file_behind(self):
        page_data, _ = self.open(self.a)

        with patch('generator.views.xmlpage.read_page', side_effect=RuntimeError('boom')):
            failed = self.save(self.a, self.edit(page_data, 0, 'Syllabus 2027'))

        self.assertEqual(failed.status_code, status.HTTP_400_BAD_REQUEST)
        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)
        self.assertEqual(os.listdir(self.folder.path), ['index.xml'])
        self.assertEqual(EditLog.objects.count(), 0)
        # Without the cleanup, this fails with "file with same name already exists".
        self.assertEqual(self.save(self.a, self.edit(page_data, 0, 'Syllabus 2027')).status_code, 200)

    def test_a_head_update_that_fails_on_a_first_draft_leaves_no_draft_file_behind(self):
        self.client.force_authenticate(user=self.a)
        head = {'title': 'index', 'description': 'Courses'}

        with patch('generator.views.xmlpage.read_page', side_effect=RuntimeError('boom')):
            failed = self.client.put(f'{self.url}update_head/', head, format='json')

        self.assertEqual(failed.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)
        self.assertEqual(os.listdir(self.folder.path), ['index.xml'])
        self.assertEqual(EditLog.objects.count(), 0)
        self.assertEqual(self.client.put(f'{self.url}update_head/', head, format='json').status_code, 200)

    def test_a_page_whose_file_is_missing_is_an_error_as_before_not_an_empty_page(self):
        os.remove(self.page.file.path)
        self.client.force_authenticate(user=self.a)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)
