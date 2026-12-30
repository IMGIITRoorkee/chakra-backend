from tempfile import TemporaryDirectory

from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase

from filemanager.models import File, Folder


class MigrationStateTests(TestCase):
    def test_no_model_change_is_missing_a_migration(self):
        """
        PERSONAL_ROOT is a new temporary folder on every test run, so this also fails if a migration stores it
        """
        call_command('makemigrations', check=True, dry_run=True, verbosity=0)

    def test_old_migrations_and_the_model_store_a_file_in_the_same_place(self):
        folder = Folder(folder_name='XML')
        file = File(folder=folder, file_name='page.xml')
        loader = MigrationExecutor(connection).loader
        old_apps = loader.project_state(('filemanager', '0009_alter_file_upload')).apps
        old_field = old_apps.get_model('filemanager', 'File')._meta.get_field('upload')
        new_field = File._meta.get_field('upload')
        self.assertEqual(old_field.generate_filename(file, 'other.xml'), 'XML/page.xml')
        self.assertEqual(new_field.generate_filename(file, 'other.xml'), 'XML/page.xml')


class ReverseMigrationTests(TransactionTestCase):
    def test_folders_survive_going_back_to_0002_and_forward_again(self):
        self.enterContext(self.settings(PERSONAL_ROOT=self.enterContext(TemporaryDirectory())))
        root = Folder.objects.create(folder_name='XML')
        folder = Folder.objects.create(parent=root, folder_name='CS')
        executor = MigrationExecutor(connection)
        latest = executor.loader.graph.leaf_nodes()
        try:
            old_apps = executor.migrate([('filemanager', '0002_alter_file_upload')]).apps
            old_folder = old_apps.get_model('filemanager', 'Folder').objects.get(pk=folder.pk)
            self.assertFalse(hasattr(old_folder, 'is_website_uploadable'))
        finally:
            MigrationExecutor(connection).migrate(latest)
        folder.refresh_from_db()
        self.assertTrue(folder.is_website_uploadable)
        self.assertEqual(folder.path_cache, 'XML/CS')
