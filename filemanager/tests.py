import os
import shutil
import tempfile
import zipfile
from unittest.mock import MagicMock, mock_open, patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import SimpleTestCase
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import JOSH_USER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.site_audit import audit_folder
from filemanager.views.file import _extract_safe_zip_member, _get_safe_zip_member_path


def _make_folder(name='qnstl'):
    folder = MagicMock()
    folder.id = 1
    folder.folder_name = name
    folder.relative_path = f'JoshUsers/{name}'
    folder.is_website_uploadable = True
    folder.josh_shorturls.exists.return_value = False
    return folder


class SiteAuditTests(SimpleTestCase):
    @patch('filemanager.utils.site_audit.network_storage')
    def test_correct_build_passes(self, mock_storage):
        folder = _make_folder()
        html = b'<html><head><script src="/qnstl/assets/main.js"></script></head><body></body></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = True

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'pass')
        check = next(c for c in result['checks'] if c['id'] == 'index-html-present')
        self.assertEqual(check['level'], 'pass')

    @patch('filemanager.utils.site_audit.network_storage')
    def test_root_absolute_assets_error(self, mock_storage):
        folder = _make_folder()
        html = b'<html><head><script src="/assets/main.js"></script><link href="/assets/style.css"></head></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'fail')
        check = next(c for c in result['checks'] if c['id'] == 'absolute-asset-paths')
        self.assertEqual(check['level'], 'error')
        self.assertIn('fix', check)
        self.assertIn('vite.config', check['fix'])
        self.assertIn('/assets/main.js', check['items'])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_missing_index_html_error(self, mock_storage):
        folder = _make_folder()
        mock_storage.listdir.return_value = ([], ['main.js', 'style.css'])

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'fail')
        check = next(c for c in result['checks'] if c['id'] == 'index-html-present')
        self.assertEqual(check['level'], 'error')
        self.assertEqual(check['detail'], '')

    @patch('filemanager.utils.site_audit.network_storage')
    def test_nested_index_html_hint(self, mock_storage):
        folder = _make_folder()

        def listdir_side(path):
            if path.endswith('build'):
                return ([], ['index.html'])
            return (['build'], [])

        mock_storage.listdir.side_effect = listdir_side

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'fail')
        check = next(c for c in result['checks'] if c['id'] == 'index-html-present')
        self.assertEqual(check['level'], 'error')
        self.assertIn('build', check['detail'])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_dangling_reference_error(self, mock_storage):
        folder = _make_folder()
        html = b'<html><head><script src="/qnstl/assets/missing.js"></script></head></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = False

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'fail')
        check = next(c for c in result['checks'] if c['id'] == 'dangling-references')
        self.assertEqual(check['level'], 'error')
        self.assertIn('/qnstl/assets/missing.js', check['items'])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_subdomain_mode_root_absolute_assets_pass(self, mock_storage):
        folder = _make_folder()
        folder.josh_shorturls.exists.return_value = True
        html = b'<html><head><script src="/assets/main.js"></script></head><body></body></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = True

        result = audit_folder(folder)
        self.assertEqual(result['deploy_mode'], 'subdomain')
        self.assertEqual(result['expected_base'], '/')
        self.assertEqual(result['status'], 'pass')

    @patch('filemanager.utils.site_audit.network_storage')
    def test_relative_asset_found_tracked_in_resolution(self, mock_storage):
        folder = _make_folder()
        html = b'<html><head><script src="assets/main.js"></script></head><body></body></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = True

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'pass')
        self.assertEqual(len(result['asset_resolution']), 1)
        entry = result['asset_resolution'][0]
        self.assertEqual(entry['referenced'], 'assets/main.js')
        self.assertTrue(entry['found_in_folder'])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_relative_asset_dangling(self, mock_storage):
        folder = _make_folder()
        html = b'<html><head><script src="./assets/missing.js"></script></head></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = False

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'fail')
        check = next(c for c in result['checks'] if c['id'] == 'dangling-references')
        self.assertIn('./assets/missing.js', check['items'])
        entry = result['asset_resolution'][0]
        self.assertEqual(entry['referenced'], './assets/missing.js')
        self.assertFalse(entry['found_in_folder'])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_href_pointing_to_site_root_skipped(self, mock_storage):
        folder = _make_folder()
        html = b'<html><head></head><body><a href="/qnstl/">Home</a></body></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'pass')
        self.assertEqual(result['asset_resolution'], [])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_tel_href_not_treated_as_asset(self, mock_storage):
        folder = _make_folder()
        html = b'<html><body><a href="tel:+911234567890">Call</a></body></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'pass')
        self.assertEqual(result['asset_resolution'], [])

    @patch('filemanager.utils.site_audit.network_storage')
    def test_spa_route_href_does_not_fail(self, mock_storage):
        folder = _make_folder()
        html = (
            b'<html><head><script src="/qnstl/assets/main.js"></script></head>'
            b'<body><div id="root"></div><a href="/qnstl/about">About</a></body></html>'
        )
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = True

        result = audit_folder(folder)
        self.assertEqual(result['status'], 'pass')
        ids = [c['id'] for c in result['checks']]
        self.assertNotIn('dangling-references', ids)

    @patch('filemanager.utils.site_audit.network_storage')
    def test_spa_routing_info_fires(self, mock_storage):
        folder = _make_folder()
        html = (
            b'<html><head><script src="/qnstl/assets/main.js"></script></head><body><div id="root"></div></body></html>'
        )
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = True

        result = audit_folder(folder)
        spa_check = next((c for c in result['checks'] if c['id'] == 'spa-routing'), None)
        self.assertIsNotNone(spa_check)
        self.assertEqual(spa_check['level'], 'info')

    @patch('filemanager.utils.site_audit.network_storage')
    def test_max_refs_truncation(self, mock_storage):
        folder = _make_folder()
        scripts = b''.join(f'<script src="/qnstl/assets/main{i}.js"></script>'.encode() for i in range(60))
        html = b'<html><head>' + scripts + b'</head><body></body></html>'
        mock_storage.listdir.return_value = ([], ['index.html'])
        mock_storage.open = mock_open(read_data=html)
        mock_storage.exists.return_value = True

        result = audit_folder(folder)
        self.assertTrue(result['truncated'])
        self.assertEqual(len(result['asset_resolution']), 50)


class VerifySiteViewTests(APITestCase):
    def setUp(self):
        self.owner = ChakraUser.objects.create_user(username='josh_owner', password='pw')
        self.other = ChakraUser.objects.create_user(username='other_user', password='pw')
        self.josh_root = Folder.objects.create(folder_name='JoshUsers', parent=None)
        self.folder = Folder.objects.create(folder_name='qnstl', parent=self.josh_root, is_website_uploadable=True)
        ct = ContentType.objects.get_for_model(Folder)
        Permission.objects.create(user=self.owner, role=JOSH_USER, content_type=ct, object_id=self.folder.pk)
        self.url = f'/filemanager/folder/{self.folder.pk}/verify_site/'

    def tearDown(self):
        if hasattr(settings, 'PERSONAL_ROOT') and '/tmp/' in settings.PERSONAL_ROOT:
            for item in os.listdir(settings.PERSONAL_ROOT):
                item_path = os.path.join(settings.PERSONAL_ROOT, item)
                if os.path.isdir(item_path):
                    shutil.rmtree(item_path)

    @patch('filemanager.views.folder.audit_folder')
    def test_valid_josh_folder_returns_200(self, mock_audit):
        mock_audit.return_value = {
            'folder_id': self.folder.pk,
            'folder_name': 'qnstl',
            'deploy_mode': 'path',
            'expected_base': '/qnstl/',
            'status': 'pass',
            'checks': [],
            'asset_resolution': [],
            'truncated': False,
        }
        self.client.force_authenticate(user=self.owner)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn('status', response.data)
        self.assertIn('checks', response.data)

    def test_unauthenticated_returns_403(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_non_owner_returns_403(self):
        self.client.force_authenticate(user=self.other)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_nonexistent_folder_returns_404(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.get('/filemanager/folder/99999/verify_site/')
        self.assertEqual(response.status_code, status.HTTP_404_NOT_FOUND)

    @patch('filemanager.views.folder.audit_folder')
    def test_non_website_folder_returns_400(self, mock_audit):
        Folder.objects.filter(pk=self.folder.pk).update(is_website_uploadable=False)
        self.client.force_authenticate(user=self.owner)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('detail', response.data)
        mock_audit.assert_not_called()


class ZipSafetyTests(SimpleTestCase):
    def test_safe_zip_member_path_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            self.assertIsNone(_get_safe_zip_member_path(temp_dir, '../escape.txt'))
            self.assertIsNone(_get_safe_zip_member_path(temp_dir, '/absolute/path.txt'))
            self.assertIsNone(_get_safe_zip_member_path(temp_dir, 'C:/windows/path.txt'))
            self.assertIsNone(_get_safe_zip_member_path(temp_dir, ''))
            self.assertEqual(
                _get_safe_zip_member_path(temp_dir, 'safe/nested.txt'),
                os.path.join(temp_dir, 'safe', 'nested.txt'),
            )

    def test_safe_zip_member_extraction_stays_inside_target_dir(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            extract_dir = os.path.join(temp_dir, 'extract')
            os.mkdir(extract_dir)
            outside_file = os.path.join(temp_dir, 'escape.txt')
            safe_file = os.path.join(extract_dir, 'safe', 'nested.txt')

            zip_path = os.path.join(temp_dir, 'payload.zip')
            with zipfile.ZipFile(zip_path, 'w') as zip_ref:
                zip_ref.writestr('../escape.txt', 'malicious')
                zip_ref.writestr('safe/nested.txt', 'safe')

            with zipfile.ZipFile(zip_path, 'r') as zip_ref:
                self.assertIsNone(_extract_safe_zip_member(zip_ref, zip_ref.getinfo('../escape.txt'), extract_dir))
                self.assertEqual(
                    _extract_safe_zip_member(zip_ref, zip_ref.getinfo('safe/nested.txt'), extract_dir),
                    safe_file,
                )

            self.assertFalse(os.path.exists(outside_file))
            self.assertFalse(os.path.exists(os.path.join(extract_dir, 'escape.txt')))
            self.assertTrue(os.path.exists(safe_file))
