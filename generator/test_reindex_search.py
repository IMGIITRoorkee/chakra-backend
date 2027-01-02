from io import StringIO
from pathlib import Path
from unittest.mock import call, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import transaction
from django.test import TestCase
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from chakra_backend.settings import IITR_BASE_WEBSITE
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage
from generator.tasks import index_page
from generator.test_search import PAGE_XML, SearchTestMixin


@patch('generator.utils.search.Elasticsearch')
class ReindexTests(SearchTestMixin, TestCase):
    def run_command(self, *args):
        output = StringIO()
        call_command('reindex_search', *args, stdout=output, stderr=output)
        return output.getvalue()

    def test_reuses_existing_index_and_handles_missing_description(self, client):
        es = client.return_value
        es.indices.exists.side_effect = [False, True]
        page = self.make_page(True)
        Path(page.file.path).write_text('<Page><Head><Meta name="keywords"/></Head></Page>')
        self.make_page(False)
        self.assertIn('indexed: 1, skipped: 1, failed: 0', self.run_command())
        es.indices.put_alias.assert_called_once_with(index='xmlpages-000001', name='xmlpages')
        es.indices.create.assert_not_called()
        self.assertEqual(es.index.call_args.kwargs['index'], 'xmlpages')
        self.assertEqual(es.index.call_args.kwargs['document']['description'], '')

    def test_dry_run_and_invalid_paths_never_touch_the_cluster(self, client):
        self.make_page(True)
        self.assertIn('would index: 1', self.run_command('--dry-run', '--new-index', 'xmlpages-next'))
        with self.assertRaisesMessage(CommandError, 'full rebuild'):
            self.run_command('--new-index', '')
        for path in ['XML/missing', '/']:
            with self.assertRaises(CommandError):
                self.run_command('--folder', path)
        client.assert_not_called()

    def test_folder_includes_nested_pages_only(self, client):
        self.make_page(True)
        child = Folder.objects.create(folder_name='Lab', parent=self.xml_folder)
        file = create_file(parent_folder=child, file_name='lab.xml')
        Path(file.path).write_text(PAGE_XML)
        page = XMLPage.objects.create(file=file)
        self.assertIn('indexed: 1', self.run_command('--folder', 'XML/CSE/Lab'))
        self.assertEqual(client.return_value.index.call_args.kwargs['id'], page.pk)
        self.assertIn('indexed: 2', self.run_command('--folder', 'XML/CSE'))

    def test_refresh_before_atomic_alias_swap(self, client):
        self.make_page(True)
        es = client.return_value
        es.indices.exists.side_effect = [True, False]
        es.indices.get_alias.return_value = {'xmlpages-old': {}}
        es.indices.refresh.return_value = {'_shards': {'failed': 0}}
        self.run_command('--new-index', 'xmlpages-next')
        self.assertEqual(es.index.call_args.kwargs['index'], 'xmlpages-next')
        self.assertIs(es.index.call_args.kwargs.get('require_alias', False), False)
        self.assertEqual(
            es.indices.method_calls[-2:],
            [
                call.refresh(index='xmlpages-next'),
                call.update_aliases(
                    actions=[
                        {'remove': {'index': 'xmlpages-old', 'alias': 'xmlpages', 'must_exist': True}},
                        {'add': {'index': 'xmlpages-next', 'alias': 'xmlpages'}},
                    ]
                ),
            ],
        )
        es.indices.delete.assert_not_called()

    def test_failed_refresh_keeps_the_old_index(self, client):
        es = client.return_value
        es.indices.exists.side_effect = [True, False]
        es.indices.refresh.return_value = {'_shards': {'failed': 1}}
        with self.assertRaisesMessage(CommandError, 'Refresh failed'):
            self.run_command('--new-index', 'xmlpages-next')
        es.indices.update_aliases.assert_not_called()

    def test_refuses_existing_index_and_never_switches_on_failure(self, client):
        self.make_page(True)
        es = client.return_value
        es.indices.exists.side_effect = [True, True, False]
        with self.assertRaisesMessage(CommandError, 'already exists'):
            self.run_command('--new-index', 'xmlpages-old')
        es.index.assert_not_called()
        es.index.side_effect = ConnectionError('cluster unavailable')
        with self.assertRaisesMessage(CommandError, 'failed to index'):
            self.run_command('--new-index', 'xmlpages-next')
        es.indices.update_aliases.assert_not_called()


class FolderSearchTests(SearchTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(ChakraUser.objects.create(username='editor', is_chakra_admin=True))
        self.make_page(False)
        self.page = self.make_page(True)

    @patch('generator.tasks.index_page.delay')
    def test_rename_queues_published_page_after_commit(self, delay):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f'/filemanager/folder/{self.xml_folder.pk}/rename_folder/', {'new_name': 'CS'})
            self.assertEqual(response.status_code, 200)
            delay.assert_not_called()
        delay.assert_called_once_with(self.page.pk)
        with patch('generator.utils.search.Elasticsearch') as client:
            index_page(self.page.pk)
            doc = client.return_value.index.call_args.kwargs['document']
            self.assertTrue(doc['page_link'].endswith('/CS/about.html'))

    @patch('generator.tasks.index_page.delay')
    def test_rename_keeps_the_live_html_link(self, delay):
        html = create_file(
            Folder.objects.create(folder_name='CSE', parent=Folder.objects.get(folder_name='HTML')), 'about.html'
        )
        self.page.page = Page.objects.create(file=html)
        self.page.save()
        self.client.post(f'/filemanager/folder/{self.xml_folder.pk}/rename_folder/', {'new_name': 'CS'})
        with patch('generator.utils.search.Elasticsearch') as client:
            index_page(self.page.pk)
        self.assertEqual(
            client.return_value.index.call_args.kwargs['document']['page_link'], f'{IITR_BASE_WEBSITE}/CSE/about.html'
        )

    @patch('generator.tasks.index_page.delay')
    def test_move_reindexes_descendants_but_not_siblings(self, delay):
        root = self.xml_folder.parent
        branch = Folder.objects.create(parent=root, folder_name='Science')
        destination = Folder.objects.create(parent=root, folder_name='Departments')
        self.client.post(f'/filemanager/folder/{self.xml_folder.pk}/move_folder/', {'destination': branch.pk})
        other = create_file(parent_folder=destination, file_name='other.xml')
        XMLPage.objects.create(file=other)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(
                f'/filemanager/folder/{branch.pk}/move_folder/', {'destination': destination.pk}
            )
            self.assertEqual(response.status_code, 200)
        delay.assert_called_once_with(self.page.pk)
        self.page.refresh_from_db()
        self.assertTrue(self.page.link.endswith('/Departments/Science/CSE/about.html'))

    @patch('generator.tasks.index_page.delay')
    def test_rollback_drops_queued_work(self, delay):
        with self.captureOnCommitCallbacks(execute=True), transaction.atomic():
            self.client.post(f'/filemanager/folder/{self.xml_folder.pk}/rename_folder/', {'new_name': 'EE'})
            transaction.set_rollback(True)
        delay.assert_not_called()
