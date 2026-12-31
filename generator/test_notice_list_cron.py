import os
from unittest.mock import patch

from django.test import TestCase

from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.cron import notice_list_publish_cron
from generator.models import XMLPage

NOTICE_LIST_XML = '<HTML><Head/><Body><NoticeList/></Body></HTML>'


class NoticeListCronTests(TemporaryRootMixin, TestCase):
    """One page that cannot be regenerated must not stop the pages after it."""

    def setUp(self):
        super().setUp()
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(self.folder.path, exist_ok=True)
        self.first = self.published('first')
        self.second = self.published('second')
        patcher = patch('generator.cron.generate_html')
        self.generate_html = patcher.start()
        self.addCleanup(patcher.stop)

    def published(self, name):
        file = create_file(parent_folder=self.folder, file_name=f'{name}.xml')
        self.write(file.path, NOTICE_LIST_XML)
        return XMLPage.objects.create(title=name, file=file)

    @staticmethod
    def write(path, text):
        with open(path, 'w') as handle:
            handle.write(text)

    def assert_cron_tries(self, *pages):
        """Run the cron, then check which pages it tried and that it logged the first page's failure."""
        with self.assertLogs('generator.cron', 'ERROR') as logs:
            notice_list_publish_cron()
            tried = [call.args[0] for call in self.generate_html.call_args_list]
            self.assertEqual(tried, [page.file.path for page in pages])
        [record] = logs.records
        self.assertIn(self.first.file.path, record.getMessage())

    def test_failed_generation_is_logged_and_the_next_page_is_regenerated(self):
        self.generate_html.side_effect = [Exception('transpiler unavailable'), None]
        self.assert_cron_tries(self.first, self.second)

    def test_malformed_xml_is_logged_and_the_next_page_is_regenerated(self):
        self.write(self.first.file.path, '<HTML><Body>')
        self.assert_cron_tries(self.second)

    def test_missing_xml_is_logged_and_the_next_page_is_regenerated(self):
        os.remove(self.first.file.path)
        self.assert_cron_tries(self.second)
