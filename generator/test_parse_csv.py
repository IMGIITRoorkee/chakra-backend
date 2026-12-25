import os
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.models import ChakraUser
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.constants import CSV_FETCH_TIMEOUT_SECONDS
from generator.models import XMLPage
from generator.utils.parse_csv import parse_csv

SHEET_URL = 'https://docs.google.com/spreadsheets/d/e/abc/pub?gid=1940484652&single=true&output=csv'


def csv_response(body):
    response = Mock(is_redirect=False)
    response.iter_content.return_value = [body.encode('utf-8')]
    response.raise_for_status.return_value = None
    return response


@patch('generator.utils.parse_csv.requests.Session.get')
class ParseCsvTestCase(SimpleTestCase):
    def test_builds_table_from_sheet(self, get):
        get.return_value = csv_response('Name,Year\nGuntu Ravikumar,2024\n')

        table = parse_csv(SHEET_URL)

        header, row = table['children']
        self.assertEqual(table['src'], SHEET_URL)
        self.assertEqual([cell['innerText'] for cell in header['children']], ['Name', 'Year'])
        self.assertEqual([cell['label'] for cell in header['children']], ['TableHeadCell', 'TableHeadCell'])
        self.assertEqual([cell['innerText'] for cell in row['children']], ['Guntu Ravikumar', '2024'])

    def test_fetch_is_bounded_by_timeout(self, get):
        get.return_value = csv_response('Name\nA\n')

        parse_csv(SHEET_URL)

        self.assertEqual(get.call_args.kwargs['timeout'], CSV_FETCH_TIMEOUT_SECONDS)

    def test_timeout_names_the_sheet(self, get):
        get.side_effect = requests.Timeout()

        with self.assertRaisesMessage(ValueError, 'gid 1940484652) for a table: timed out after'):
            parse_csv(SHEET_URL)

    def test_http_error_is_reported(self, get):
        get.return_value.is_redirect = False
        get.return_value.raise_for_status.side_effect = requests.HTTPError('400 Client Error')

        with self.assertRaisesMessage(ValueError, "Couldn't load the Google Sheet (gid 1940484652) for a table."):
            parse_csv(SHEET_URL)

    def test_connection_error_without_gid(self, get):
        get.side_effect = requests.ConnectionError()

        with self.assertRaisesMessage(ValueError, "Couldn't load the Google Sheet for a table."):
            parse_csv('https://example.com/table.csv')


class SaveDraftWithUnreachableSheetTestCase(TemporaryRootMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.user = ChakraUser.objects.create_user(username='testadmin', password='password', is_chakra_admin=True)
        self.folder = Folder.objects.create(folder_name='Alumni', parent=Folder.objects.create(folder_name='XML'))
        os.makedirs(self.folder.path, exist_ok=True)
        self.xml_page = XMLPage.objects.create(
            title='Alumni', draft_file=create_file(parent_folder=self.folder, file_name='Alumni.xml.draft')
        )
        self.client.force_authenticate(user=self.user)

    @patch('generator.utils.parse_csv.requests.Session.get', side_effect=requests.Timeout())
    def test_save_returns_readable_error(self, get):
        page_data = {'label': 'HTML', 'children': [{'label': 'Table', 'src': SHEET_URL}]}

        response = self.client.put(f'/generator/xml_pages/{self.xml_page.pk}/', {'page_data': page_data}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('timed out after', response.data['msg'])

    @patch('generator.utils.parse_csv.requests.Session.get', side_effect=requests.Timeout())
    def test_failed_first_save_keeps_published_page_editable(self, get):
        published = XMLPage.objects.create(
            title='Alumni Published', file=create_file(parent_folder=self.folder, file_name='Alumni Published.xml')
        )
        with open(published.file.path, 'w') as xml:
            xml.write('<HTML><Head/><Body/></HTML>')
        page_data = {'label': 'HTML', 'children': [{'label': 'Table', 'src': SHEET_URL}]}

        response = self.client.put(f'/generator/xml_pages/{published.pk}/', {'page_data': page_data}, format='json')

        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        published.refresh_from_db()
        self.assertIsNone(published.draft_file)
        self.assertEqual(self.client.get(f'/generator/xml_pages/{published.pk}/').status_code, status.HTTP_200_OK)
