import os
import shutil
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage

# LocMem so the assertions do not depend on a running memcached.
LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}


class PreviewTestMixin:
    """Shared fixture. Not a TestCase, so these do not run twice."""

    def setUp(self):
        cache.clear()
        self.user = ChakraUser.objects.create(username='editor', email='editor@iitr.ac.in')
        root = Folder.objects.create(folder_name='XML', parent=None)
        self.node = Folder.objects.create(folder_name='CSE', parent=root)

        self.assets = os.path.join(self.node.path, 'assets')
        os.makedirs(self.assets, exist_ok=True)

        self.page = self.make_page('index.xml')
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        cache.clear()
        if os.path.isdir(settings.PERSONAL_ROOT):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                shutil.rmtree(path, ignore_errors=True) if os.path.isdir(path) else os.remove(path)

    def make_page(self, filename):
        """create_file only writes the DB row, so the file is created here too."""
        xml_file = create_file(self.node, filename)
        os.makedirs(os.path.dirname(xml_file.path), exist_ok=True)
        with open(xml_file.path, 'w') as handle:
            handle.write('<HTML></HTML>')

        page = XMLPage.objects.create(title=os.path.splitext(filename)[0], file=xml_file)
        Permission.objects.create(
            user=self.user,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=page.pk,
            role=PAGE_MAINTAINER,
        )
        return page

    def preview(self, page=None):
        return self.client.get('/generator/preview/', {'xml_page_pk': (page or self.page).pk})

    def touch_draft(self, nanos):
        os.utime(self.page.file.path, ns=(nanos, nanos))


@override_settings(CACHES=LOCMEM)
class PreviewCacheTests(PreviewTestMixin, APITestCase):
    @patch('generator.views.preview.generate_html', return_value=b'<html>hi</html>')
    def test_first_request_transpiles(self, generate):
        response = self.preview()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.content, b'<html>hi</html>')
        self.assertEqual(generate.call_count, 1)

    @patch('generator.views.preview.generate_html', return_value=b'<html>hi</html>')
    def test_second_request_is_served_from_cache(self, generate):
        self.preview()
        second = self.preview()
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(second.content, b'<html>hi</html>')
        self.assertEqual(generate.call_count, 1)

    @patch('generator.views.preview.generate_html', return_value=b'<html>hi</html>')
    def test_editing_the_draft_busts_the_cache(self, generate):
        self.touch_draft(1_000_000_000_000_000_000)
        self.preview()
        self.touch_draft(2_000_000_000_000_000_000)
        self.preview()
        self.assertEqual(generate.call_count, 2)

    @patch('generator.views.preview.generate_html', return_value=b'<html>hi</html>')
    def test_pages_do_not_share_a_cache_entry(self, generate):
        other = self.make_page('other.xml')
        self.preview()
        self.preview(other)
        self.assertEqual(generate.call_count, 2)

    @patch('generator.views.preview.generate_html', side_effect=Exception('transpiler exploded'))
    def test_failures_are_not_cached(self, generate):
        self.assertEqual(self.preview().status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(self.preview().status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(generate.call_count, 2)


@override_settings(CACHES=LOCMEM)
class PreviewImageTests(PreviewTestMixin, APITestCase):
    @patch('generator.views.preview.generate_html', return_value=b'<img src="/media/assets/a.webp">')
    def test_preview_and_cache_hit_do_not_scan_or_copy_images(self, generate):
        with patch('shutil.copyfile') as copy, patch('os.listdir') as scan:
            for _ in range(2):
                self.assertContains(self.preview(), '/media/assets/a.webp')
        copy.assert_not_called()
        scan.assert_not_called()
        generate.assert_called_once()
