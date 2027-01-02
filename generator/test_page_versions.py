import os
from datetime import timedelta
from time import time
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import MODIFIED, NODE_MAINTAINER, PAGE_MAINTAINER, PUBLISHED
from chakra_auth.models import ChakraUser, Permission
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import EditLog, PageVersion, XMLPage
from generator.utils.page_history import keep_current, record_version

PAGE_XML = '<HTML><Head/><Body><BasicList><ListItem link="">{}</ListItem></BasicList></Body></HTML>'


class PageVersionTests(TemporaryRootMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(os.path.join(self.folder.path, 'assets'), exist_ok=True)
        self.html_folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='HTML'))
        self.page = XMLPage.objects.create(title='index', file=self.write_file('index.xml', 'published before'))
        self.url = f'/generator/xml_pages/{self.page.pk}/'
        self.maintainer = self.make_user('maintainer', self.folder, NODE_MAINTAINER)
        self.client.force_authenticate(user=self.maintainer)

        self.time = timezone.now()
        clock = patch('generator.utils.page_history.now', side_effect=lambda: self.time)
        clock.start()
        self.addCleanup(clock.stop)

    def make_user(self, username, target, role):
        user = ChakraUser.objects.create_user(username=username, password='x')
        Permission.objects.create(
            user=user, role=role, content_type=ContentType.objects.get_for_model(target), object_id=target.pk
        )
        return user

    def write_file(self, name, text):
        file = create_file(parent_folder=self.folder, file_name=name)
        with open(file.path, 'w') as handle:
            handle.write(PAGE_XML.format(text))
        an_hour_ago = time() - 3600
        os.utime(file.path, (an_hour_ago, an_hour_ago))
        return file

    def wait(self, **delay):
        self.time += timedelta(**delay)

    def text_of(self, page_json):
        return page_json['children'][1]['children'][0]['children'][0]['innerText']

    def save(self, text):
        page_data = self.client.get(self.url).data['json']
        page_data['children'][1]['children'][0]['children'][0]['innerText'] = text
        response = self.client.put(self.url, {'page_data': page_data}, format='json')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)

    def publish(self, page=None):
        with patch('generator.models.page.generate_html'):
            return self.client.post('/generator/publish_page/', {'xml_page_pk': (page or self.page).pk}, format='json')

    def versions(self, query=''):
        response = self.client.get(f'{self.url}versions/{query}')
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        return response.data['results']

    def history(self):
        """(action, text) for each version, newest first."""
        return [
            (version['action'], self.text_of(self.client.get(f'{self.url}versions/{version["id"]}/').data['json']))
            for version in self.versions()
        ]

    def draft_text(self):
        self.page.refresh_from_db()
        with open(self.page.draft_file.path) as handle:
            return handle.read()

    def restore(self, version_id):
        return self.client.post(f'{self.url}versions/{version_id}/restore/')

    def test_restores_the_first_of_three_saves_into_the_draft(self):
        for text in ('one', 'two', 'three'):
            self.save(text)
            self.wait(minutes=10)
        self.assertEqual(self.history(), [('Modified', 'three'), ('Modified', 'two'), ('Modified', 'one')])

        response = self.restore(self.versions()[-1]['id'])

        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(self.text_of(response.data['json']), 'one')
        self.assertIn('>one<', self.draft_text())
        with open(self.page.file.path) as published:
            self.assertEqual(published.read(), PAGE_XML.format('published before'))
        # The restore is a version too, so it can be undone.
        self.assertEqual([text for _, text in self.history()], ['one', 'three', 'two', 'one'])
        self.assertEqual(EditLog.objects.filter(page=self.page, user=self.maintainer, action=MODIFIED).count(), 4)

    def test_a_version_has_the_same_shape_as_the_page(self):
        self.save('one')

        version = self.client.get(f'{self.url}versions/{self.versions()[0]["id"]}/')

        page = self.client.get(self.url).data
        # `version` is what a save is checked against, so only the page has it.
        del page['version']
        self.assertEqual(version.data, page)

    def test_the_list_says_who_and_when_and_has_no_content(self):
        self.save('one')

        (version,) = self.versions()

        self.assertEqual(set(version), {'id', 'time', 'action', 'user'})
        self.assertEqual(version['user']['username'], 'maintainer')

    def test_the_list_is_paginated(self):
        for number in range(25):
            self.save(str(number))
            self.wait(minutes=10)

        response = self.client.get(f'{self.url}versions/')

        self.assertEqual((response.data['count'], len(response.data['results'])), (25, 20))
        self.assertEqual(len(self.versions('?page=2')), 5)

    def test_quick_saves_keep_the_first_and_the_last(self):
        for text in ('a day of work', 'a typo', 'an accident'):
            self.save(text)
            self.wait(seconds=30)

        self.assertEqual([text for _, text in self.history()], ['an accident', 'a day of work'])

        self.wait(minutes=5)
        self.save('later')
        self.assertEqual([text for _, text in self.history()], ['later', 'an accident', 'a day of work'])

    def test_saving_every_minute_still_leaves_a_version_every_few_minutes(self):
        for minute in range(31):
            self.save(str(minute))
            self.wait(minutes=1)

        kept = [int(text) for _, text in reversed(self.history())]

        self.assertEqual((kept[0], kept[-1]), (0, 30))
        self.assertLessEqual(max(later - earlier for earlier, later in zip(kept, kept[1:])), 5)
        self.assertLess(len(kept), 10)

    def test_quick_saves_by_two_people_are_all_kept(self):
        other = self.make_user('other', self.page, PAGE_MAINTAINER)
        for text, user in (('one', self.maintainer), ('two', other), ('three', self.maintainer), ('four', other)):
            self.client.force_authenticate(user=user)
            self.save(text)

        self.assertEqual([text for _, text in self.history()], ['four', 'three', 'two', 'one'])

    def test_a_restore_right_after_a_mistake_keeps_the_mistake_too(self):
        for text in ('first', 'second'):
            self.save(text)

        self.restore(self.versions()[-1]['id'])

        self.assertEqual([text for _, text in self.history()], ['first', 'second', 'first'])

    def test_saving_without_a_change_adds_nothing(self):
        self.save('one')
        self.wait(minutes=10)
        self.save('one')

        self.assertEqual(len(self.versions()), 1)

    def test_only_the_newest_versions_are_kept(self):
        with patch('generator.utils.page_history.MAX_PAGE_VERSIONS', 3):
            for text in ('one', 'two', 'three', 'four'):
                self.save(text)
                self.wait(minutes=10)

        self.assertEqual([text for _, text in self.history()], ['four', 'three', 'two'])

    def test_publishing_keeps_the_page_it_replaces(self):
        self.save('new')
        self.wait(minutes=10)

        self.assertEqual(self.publish().status_code, status.HTTP_200_OK)

        self.assertEqual(self.history(), [('Published', 'new'), ('Modified', 'new'), ('Published', 'published before')])
        self.assertEqual(self.versions()[0]['user']['username'], 'maintainer')
        # It was published before there was a history, so nobody knows by whom.
        self.assertIsNone(self.versions()[-1]['user'])

    def test_publishing_with_a_full_history_keeps_the_page_it_replaces(self):
        with patch('generator.utils.page_history.MAX_PAGE_VERSIONS', 3):
            for text in ('one', 'two', 'three', 'four'):
                self.save(text)
                self.wait(minutes=10)

            self.assertEqual(self.publish().status_code, status.HTTP_200_OK)
            self.assertEqual(
                self.history(), [('Published', 'four'), ('Modified', 'four'), ('Published', 'published before')]
            )

            # The next save doesn't push it out either, though it has the oldest time.
            self.wait(minutes=10)
            self.save('five')
            self.assertEqual(
                self.history(), [('Modified', 'five'), ('Published', 'four'), ('Published', 'published before')]
            )

    def test_publishing_keeps_the_page_it_replaces_when_that_is_the_oldest_version(self):
        with patch('generator.utils.page_history.MAX_PAGE_VERSIONS', 3):
            self.save('one')
            self.publish()
            for text in ('two', 'three'):
                self.wait(minutes=10)
                self.save(text)
            self.assertEqual(self.history(), [('Modified', 'three'), ('Modified', 'two'), ('Published', 'one')])

            self.wait(minutes=10)
            self.assertEqual(self.publish().status_code, status.HTTP_200_OK)

            self.assertEqual(self.history(), [('Published', 'three'), ('Modified', 'three'), ('Published', 'one')])

    def test_saving_keeps_the_draft_it_replaces_when_that_is_the_oldest_version(self):
        with patch('generator.utils.page_history.MAX_PAGE_VERSIONS', 3):
            for text in ('one', 'two', 'three'):
                self.save(text)
                self.wait(minutes=10)
            # A task or a script can write a draft that is the same as an old version.
            oldest = self.page.versions.last()
            self.page.refresh_from_db()
            with open(self.page.draft_file.path, 'wb') as draft:
                draft.write(oldest.content)

            self.save('four')

            self.assertEqual(self.history(), [('Modified', 'four'), ('Modified', 'three'), ('Modified', 'one')])

    def test_publishing_again_without_a_draft_adds_nothing(self):
        self.save('new')
        self.publish()
        count = len(self.versions())

        self.assertEqual(self.publish().status_code, status.HTTP_200_OK)

        self.assertEqual(len(self.versions()), count)

    def test_restores_into_a_new_draft_after_publishing(self):
        self.save('new')
        self.wait(minutes=10)
        self.publish()
        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)

        self.assertEqual(self.restore(self.versions()[-1]['id']).status_code, status.HTTP_200_OK)

        self.assertIn('published before', self.draft_text())

    def test_a_restore_counts_as_a_change_for_a_page_opened_before_it(self):
        self.save('one')
        self.wait(minutes=10)
        self.save('two')
        opened = self.client.get(self.url).data

        restored = self.restore(self.versions()[-1]['id']).data

        body = {'page_data': opened['json'], 'version': opened['version']}
        self.assertEqual(self.client.put(self.url, body, format='json').status_code, status.HTTP_409_CONFLICT)
        self.assertIn('>one<', self.draft_text())
        body = {'page_data': restored['json'], 'version': restored['version']}
        self.assertEqual(self.client.put(self.url, body, format='json').status_code, status.HTTP_200_OK)

    def test_a_failed_restore_leaves_no_draft_behind(self):
        self.save('one')
        self.publish()
        version = self.versions()[-1]['id']

        self.client.raise_request_exception = False
        with patch('generator.views.xmlpage.record_version', side_effect=OSError('disk full')):
            self.assertEqual(self.restore(version).status_code, status.HTTP_500_INTERNAL_SERVER_ERROR)

        self.page.refresh_from_db()
        self.assertIsNone(self.page.draft_file)
        self.assertEqual(self.restore(version).status_code, status.HTTP_200_OK)

    def test_a_draft_from_before_the_history_is_kept_when_it_is_saved_over(self):
        self.page.draft_file = self.write_file('index.xml.draft', 'old draft')
        self.page.save()

        self.save('new')

        self.assertEqual([text for _, text in self.history()], ['new', 'old draft'])

    def test_a_discarded_draft_can_be_brought_back(self):
        self.page.draft_file = self.write_file('index.xml.draft', 'discarded')
        self.page.save()

        self.client.get(f'{self.url}restore_publish/')

        self.assertEqual(self.history(), [('Modified', 'discarded')])

    def test_changing_the_title_and_description_makes_a_version(self):
        self.client.put(f'{self.url}update_head/', {'title': 'Home', 'description': 'd'}, format='json')

        self.assertEqual(len(self.versions()), 1)

    def test_a_new_page_starts_with_a_version(self):
        with patch('generator.views.xmlpage.get_new_json', return_value=self.client.get(self.url).data['json']):
            response = self.client.post(
                '/generator/xml_pages/',
                {'title': 'new', 'parent_node_pk': self.folder.pk, 'template_id': ''},
                format='json',
            )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED, response.data)
        self.assertEqual(PageVersion.objects.get().page.title, 'new')

    def test_others_get_403(self):
        self.save('one')
        version = self.versions()[0]['id']
        elsewhere = Folder.objects.create(folder_name='ECE', parent=self.folder.parent)
        self.client.force_authenticate(user=self.make_user('outsider', elsewhere, NODE_MAINTAINER))

        for response in (
            self.client.get(f'{self.url}versions/'),
            self.client.get(f'{self.url}versions/{version}/'),
            self.restore(version),
        ):
            self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(PageVersion.objects.count(), 1)

    def test_a_page_maintainer_can_restore(self):
        self.save('one')
        self.client.force_authenticate(user=self.make_user('page', self.page, PAGE_MAINTAINER))

        self.assertEqual(self.restore(self.versions()[0]['id']).status_code, status.HTTP_200_OK)

    def test_a_version_of_another_page_is_not_found(self):
        self.save('one')
        version = PageVersion.objects.get()
        version.page = XMLPage.objects.create(title='other', file=self.write_file('other.xml', 'secret'))
        version.save()

        self.assertEqual(self.client.get(f'{self.url}versions/{version.pk}/').status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(self.restore(version.pk).status_code, status.HTTP_404_NOT_FOUND)

    def test_the_faculty_app_changing_keywords_makes_a_version_without_a_user(self):
        head = '<HTML><Head><Meta name="keywords" content="old"/></Head><Body/></HTML>'
        with open(self.page.file.path, 'w') as handle:
            handle.write(head)

        with (
            patch('generator.views.xmlpage.FacultyProfilePermission.has_permission', return_value=True),
            patch('generator.views.xmlpage.get_faculty_details') as details,
        ):
            for keyword in ('new', 'newer'):
                self.page.refresh_from_db()
                details.return_value = (self.page, False, False, None)
                response = self.client.post('/generator/keywords/', {'action': 'put', 'keyword': keyword})
                self.assertEqual(response.status_code, status.HTTP_201_CREATED)
                self.wait(minutes=1)

        contents = [bytes(version.content).decode() for version in PageVersion.objects.all()]
        self.assertEqual(contents, [head.replace('old', 'newer'), head.replace('old', 'new')])
        self.assertFalse(PageVersion.objects.filter(user__isnull=False).exists())

    def test_a_missing_file_adds_nothing(self):
        os.remove(self.page.file.path)

        record_version(self.page, self.page.file, PUBLISHED)
        keep_current(self.page, self.page.file)
        keep_current(self.page, None)

        self.assertFalse(PageVersion.objects.exists())

    def test_deleting_a_user_keeps_the_versions(self):
        self.save('one')
        self.maintainer.delete()

        self.assertIsNone(PageVersion.objects.get().user)
