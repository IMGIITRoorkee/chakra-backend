import os
import shutil
import tempfile
from unittest.mock import patch

from django.test import override_settings

from filemanager.models.file import network_storage

# Modules that import PERSONAL_ROOT by name, so override_settings cannot reach their copy.
# generator.scripts.node_gen_util is left out: importing it creates the whole website tree.
PERSONAL_ROOT_COPIES = (
    'filemanager.models.folder',
    'filemanager.scripts.create_new_node',
    'filemanager.utils.copy_folder',
    'filemanager.views.file',
    'filemanager.views.folder',
    'generator.management.commands.generate_webp_sidecars',
    'generator.models.page',
    'generator.views.xmlpage',
)


class TemporaryRootMixin:
    """Give every test its own PERSONAL_ROOT, and delete only that directory afterwards.

    Put it before the TestCase class, and call super().setUp() before creating any folder.
    """

    def setUp(self):
        super().setUp()
        self.personal_root = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.personal_root, ignore_errors=True)
        self.enterContext(
            override_settings(
                PERSONAL_ROOT=self.personal_root,
                MEDIA_ROOT=os.path.join(self.personal_root, 'media'),
                PREVIEW_IMAGE_PATH=os.path.join(self.personal_root, 'preview'),
            )
        )
        self.enterContext(
            patch.multiple(network_storage, base_location=self.personal_root, location=self.personal_root)
        )
        for module in PERSONAL_ROOT_COPIES:
            self.enterContext(patch(f'{module}.PERSONAL_ROOT', self.personal_root))
