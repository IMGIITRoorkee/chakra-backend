import os
from unittest.mock import patch

from django.test import TestCase
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Menu, XMLPage
from generator.tasks import index_page, unindex_page
from generator.utils import search

PAGE_XML = (
    '<Page><Head><Meta name="description" content="About CSE"/><Meta name="keywords" content="cse cse labs"/>'
    '</Head><Body/></Page>'
)


class SearchTestMixin(TemporaryRootMixin):
    def setUp(self):
        super().setUp()
        search._client.cache_clear()
        self.xml_folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        Folder.objects.create(folder_name='HTML')
        Menu.objects.create(folder=self.xml_folder, menu='[]')

    def tearDown(self):
        search._client.cache_clear()

    def make_page(self, published):
        name = 'about.xml' if published else 'about.xml.draft'
        xml_file = create_file(parent_folder=self.xml_folder, file_name=name)
        with open(xml_file.path, 'w') as handle:
            handle.write(PAGE_XML)
        if published:
            return XMLPage.objects.create(title='About', file=xml_file)
        return XMLPage.objects.create(title='About', draft_file=xml_file)


@patch('generator.utils.search.Elasticsearch')
class PublishDoesNotWaitForSearchTests(SearchTestMixin, TestCase):
    def test_publish_queues_indexing_instead_of_calling_elasticsearch(self, elasticsearch):
        page = self.make_page(published=False)
        with patch('generator.models.page.generate_html'), patch('generator.tasks.index_page.delay') as delay:
            with self.captureOnCommitCallbacks(execute=True):
                published, message = page.publish(republish=False)
        self.assertTrue(published, message)
        elasticsearch.assert_not_called()
        delay.assert_called_once_with(page.pk)

    def test_indexing_waits_for_the_publish_to_commit(self, elasticsearch):
        page = self.make_page(published=False)
        with patch('generator.models.page.generate_html'), patch('generator.tasks.index_page.delay') as delay:
            with self.captureOnCommitCallbacks() as callbacks:
                page.publish(republish=False)
            delay.assert_not_called()
        self.assertEqual(len(callbacks), 1)


@patch('generator.utils.search.Elasticsearch')
class DeleteDoesNotWaitForSearchTests(SearchTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        os.makedirs(os.path.join(self.xml_folder.path, 'assets'), exist_ok=True)
        user = ChakraUser.objects.create_user(username='admin', password='password', is_chakra_admin=True)
        self.client.force_authenticate(user=user)

    def delete(self, page):
        with patch('generator.tasks.unindex_page.delay') as delay:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.delete(f'/generator/xml_pages/{page.pk}/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return delay

    def test_deleting_a_published_page_queues_its_removal(self, elasticsearch):
        page = self.make_page(published=True)
        self.delete(page).assert_called_once_with(page.pk)
        elasticsearch.assert_not_called()

    def test_deleting_a_draft_only_page_leaves_the_index_alone(self, elasticsearch):
        self.delete(self.make_page(published=False)).assert_not_called()


@patch('generator.utils.search.Elasticsearch')
class SearchTaskTests(SearchTestMixin, TestCase):
    def test_index_page_writes_the_published_page(self, elasticsearch):
        page = self.make_page(published=True)
        index_page(page.pk)
        es = elasticsearch.return_value
        es.index.assert_called_once()
        kwargs = es.index.call_args.kwargs
        self.assertEqual(kwargs['id'], page.pk)
        self.assertEqual(kwargs['document']['title'], 'About')
        self.assertEqual(sorted(kwargs['document']['search_keywords'].split()), ['About', 'CSE', 'cse', 'labs'])

    def test_cached_worker_requires_the_alias_on_every_publish(self, elasticsearch):
        page = self.make_page(published=True)
        es = search._client()
        index_page(page.pk)
        es.index.side_effect = RuntimeError('missing alias')
        with self.assertRaisesMessage(RuntimeError, 'missing alias'):
            index_page(page.pk)
        elasticsearch.assert_called_once()
        self.assertEqual(es.index.call_count, 2)
        for write in es.index.call_args_list:
            self.assertEqual(write.kwargs['index'], search.INDEX_NAME)
            self.assertIs(write.kwargs.get('require_alias'), True)

    def test_index_page_skips_a_page_without_a_published_file(self, elasticsearch):
        index_page(self.make_page(published=False).pk)
        elasticsearch.return_value.index.assert_not_called()

    def test_index_page_skips_a_page_deleted_before_the_task_ran(self, elasticsearch):
        index_page(0)
        elasticsearch.assert_not_called()

    def test_unindex_page_tolerates_a_missing_document(self, elasticsearch):
        unindex_page(7)
        es = elasticsearch.return_value
        es.options.assert_called_once_with(ignore_status=404)
        es.options.return_value.delete.assert_called_once_with(index=search.INDEX_NAME, id=7)


@patch('generator.utils.search.Elasticsearch')
class SearchClientTests(SearchTestMixin, TestCase):
    def test_client_fails_fast_instead_of_retrying(self, elasticsearch):
        search._client()
        kwargs = elasticsearch.call_args.kwargs
        self.assertEqual(kwargs['request_timeout'], search.REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(kwargs['max_retries'], 0)

    def test_index_is_created_once_when_missing(self, elasticsearch):
        elasticsearch.return_value.indices.exists.return_value = False
        search._client()
        search._client()
        elasticsearch.assert_called_once()
        elasticsearch.return_value.indices.create.assert_called_once_with(
            index=search.INITIAL_INDEX, aliases={search.INDEX_NAME: {}}, **search.INDEX_CONFIG
        )

    def test_failed_connection_is_retried_on_the_next_task(self, elasticsearch):
        elasticsearch.return_value.indices.exists.side_effect = [ConnectionError('down'), True]
        with self.assertRaises(ConnectionError):
            search._client()
        search._client()
        self.assertEqual(elasticsearch.call_count, 2)
