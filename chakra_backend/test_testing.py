import os
import re
from pathlib import Path
from unittest import TestResult

from django.conf import settings
from django.test import SimpleTestCase, TestCase

from chakra_backend.testing import PERSONAL_ROOT_COPIES, TemporaryRootMixin
from filemanager.models import Folder
from filemanager.models.file import network_storage

IMPORT = re.compile(r'^from chakra_backend\.settings import (\([^)]*\)|.*)', re.MULTILINE)


class TemporaryRootTests(TemporaryRootMixin, TestCase):
    def test_folders_and_uploads_use_the_temporary_root(self):
        folder = Folder.objects.create(folder_name='XML')

        self.assertEqual(folder.path, os.path.join(self.personal_root, 'XML'))
        self.assertTrue(os.path.isdir(folder.path))
        self.assertEqual(network_storage.path('XML'), folder.path)

        folder.delete()
        self.assertFalse(os.path.exists(folder.path))


class TemporaryRootCleanupTests(SimpleTestCase):
    def test_only_the_temporary_root_is_removed(self):
        configured, storage = settings.PERSONAL_ROOT, network_storage.location
        used = []

        class Inner(TemporaryRootMixin, SimpleTestCase):
            def runTest(self):
                used.append(settings.PERSONAL_ROOT)
                Path(settings.PERSONAL_ROOT, 'file').touch()

        result = TestResult()
        Inner().run(result)
        Inner().run(result)

        self.assertTrue(result.wasSuccessful(), result.errors + result.failures)
        self.assertEqual(len({configured, *used}), 3)
        self.assertFalse(any(os.path.exists(root) for root in used))
        self.assertTrue(os.path.isdir(configured))
        self.assertEqual((settings.PERSONAL_ROOT, network_storage.location), (configured, storage))

    def test_every_imported_copy_is_listed(self):
        base = Path(__file__).resolve().parent.parent
        copies = [
            '.'.join(path.relative_to(base).with_suffix('').parts)
            for app in ('chakra_auth', 'confman', 'filemanager', 'generator')
            for path in (base / app).rglob('*.py')
            if any('PERSONAL_ROOT' in names for names in IMPORT.findall(path.read_text(encoding='utf-8')))
        ]
        self.assertCountEqual(copies, (*PERSONAL_ROOT_COPIES, 'generator.scripts.node_gen_util'))
