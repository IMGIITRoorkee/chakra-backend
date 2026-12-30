import os
import shutil
import threading
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.db import connection, connections
from django.test import TransactionTestCase
from rest_framework.test import APIClient

from chakra_auth.models import ChakraUser
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage
from generator.utils.parse_xml import json_from_file
from generator.utils.write_xml import write_xml

PAGE_XML = '<HTML><Head/><Body><BasicList><ListItem link="">Syllabus</ListItem></BasicList></Body></HTML>'


@skipUnless(connection.features.has_select_for_update, 'needs a database that locks rows')
class PageSaveRaceTests(TransactionTestCase):
    """Two saves that arrive together take turns, so the later one sees what the earlier one wrote."""

    def setUp(self):
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(self.folder.path, exist_ok=True)
        published = create_file(parent_folder=self.folder, file_name='index.xml')
        with open(published.path, 'w') as handle:
            handle.write(PAGE_XML)
        self.page = XMLPage.objects.create(title='index', file=published)
        self.user = ChakraUser.objects.create_user(username='admin', password='x', is_chakra_admin=True)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            shutil.rmtree(self.folder.parent.path, ignore_errors=True)

    def client_for_a_thread(self):
        client = APIClient()
        client.force_authenticate(user=self.user)
        return client

    def test_of_two_saves_at_once_with_the_same_version_one_is_refused(self):
        url = f'/generator/xml_pages/{self.page.pk}/'
        opened = self.client_for_a_thread().get(url).data
        first_is_writing, let_first_finish = threading.Event(), threading.Event()
        statuses = {}

        def slow_first_write(page_data, path):
            # The first save stops here, holding the page, until the second has had time to arrive.
            if not first_is_writing.is_set():
                first_is_writing.set()
                let_first_finish.wait(timeout=10)
            write_xml(page_data, path)

        def save(name, text):
            try:
                page_data = json_from_file(self.page.file.path)[0]
                page_data['children'][1]['children'][0]['children'][0]['innerText'] = text
                body = {'page_data': page_data, 'version': opened['version']}
                statuses[name] = self.client_for_a_thread().put(url, body, format='json').status_code
            finally:
                connections.close_all()

        with patch('generator.views.xmlpage.write_xml', side_effect=slow_first_write):
            first = threading.Thread(target=save, args=('first', 'Syllabus 2027'))
            second = threading.Thread(target=save, args=('second', 'Syllabus 2028'))
            first.start()
            self.assertTrue(first_is_writing.wait(timeout=10))
            second.start()
            # Long enough for the second save to read the version, were nothing making it wait.
            second.join(timeout=1)
            let_first_finish.set()
            first.join(timeout=10)
            second.join(timeout=10)

        self.assertEqual(statuses, {'first': 200, 'second': 409})
        saved = self.client_for_a_thread().get(url).data['json']
        self.assertEqual(saved['children'][1]['children'][0]['children'][0]['innerText'], 'Syllabus 2027')
