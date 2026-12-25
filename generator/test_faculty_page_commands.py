import io
import os
import shutil
import tempfile
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from lxml import etree as ET

from filemanager.models import File, Folder
from generator.models import XMLPage

PHYSICS = 'Physics Department'
LISTS_HEADER = 'department,code\n'
PROFILES_HEADER = 'department,employee_id,name,designation\n'


class FacultyPageCommandTestCase(TestCase):
    command = None

    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        settings = override_settings(PERSONAL_ROOT=self.root)
        settings.enable()
        self.addCleanup(settings.disable)

        # The Faculty Profile template is missing here, which write_meta logs for every page.
        logger = mock.patch('generator.utils.write_meta.logger')
        logger.start()
        self.addCleanup(logger.stop)

        xml = Folder.objects.create(folder_name='XML')
        # Created first, so that picking the first folder with the name would pick the Hindi one.
        self.hindi = self.add_department(Folder.objects.create(folder_name='Hindi', parent=xml))
        self.department = self.add_department(xml)

    def add_department(self, root):
        folder = Folder.objects.create(folder_name='Departments', parent=root)
        folder = department = Folder.objects.create(folder_name=PHYSICS, parent=folder)
        for name in ('People', 'Faculty'):
            folder = Folder.objects.create(folder_name=name, parent=folder)
        return department

    def write_csv(self, content, encoding='utf-8'):
        path = os.path.join(self.root, 'input.csv')
        with open(path, 'w', encoding=encoding) as handle:
            handle.write(content)
        return path

    def run_command(self, content, encoding='utf-8', **options):
        out = io.StringIO()
        call_command(self.command, self.write_csv(content, encoding), stdout=out, **options)
        return out.getvalue()

    def assert_refused(self, content, *messages, **options):
        with self.assertRaises(CommandError) as raised:
            self.run_command(content, **options)
        for message in messages:
            self.assertIn(message, str(raised.exception))
        self.assertEqual(XMLPage.objects.count(), 0)
        self.assertEqual(File.objects.count(), 0)

    def body(self, page):
        return ET.parse(page.draft_file.path).getroot().find('Body')


class GenerateFacultyListsTests(FacultyPageCommandTestCase):
    command = 'generate_faculty_lists'

    def test_creates_a_draft_with_the_faculty_list(self):
        output = self.run_command(f'{LISTS_HEADER}{PHYSICS},ph\n')

        page = XMLPage.objects.get()
        self.assertEqual(page.title, 'Faculties')
        self.assertIsNone(page.file)
        self.assertEqual(page.draft_file.relative_path, f'XML/Departments/{PHYSICS}/Faculties.xml.draft')
        body = self.body(page)
        self.assertEqual(
            [section.tag for section in body], ['Header', 'Menu', 'FullWidthContainer', 'FullWidthContainer', 'Footer']
        )
        self.assertEqual(body[3].find('FacultyList').get('department_code'), 'ph')
        texts = [text.text for text in body.iter('TypographyText')]
        self.assertEqual(texts, ['Faculties', f'List of Faculties in {PHYSICS}'])
        self.assertIn('Created 1 draft pages, skipped 0', output)

    def test_dry_run_creates_nothing(self):
        output = self.run_command(f'{LISTS_HEADER}{PHYSICS},ph\n', dry_run=True)

        self.assertIn(f'Would create: XML/Departments/{PHYSICS}/Faculties', output)
        self.assertIn('Would create 1 draft pages, skipped 0', output)
        self.assertEqual(XMLPage.objects.count(), 0)
        self.assertEqual(os.listdir(self.department.path), ['People'])

    def test_second_run_leaves_the_page_alone(self):
        self.run_command(f'{LISTS_HEADER}{PHYSICS},ph\n')

        output = self.run_command(f'{LISTS_HEADER}{PHYSICS},changed\n')

        self.assertIn('Created 0 draft pages, skipped 1', output)
        self.assertEqual(self.body(XMLPage.objects.get()).find('.//FacultyList').get('department_code'), 'ph')

    def test_file_on_disk_without_a_row_is_skipped(self):
        with open(os.path.join(self.department.path, 'Faculties.xml'), 'w') as handle:
            handle.write('<HTML/>')

        self.assertIn('Created 0 draft pages, skipped 1', self.run_command(f'{LISTS_HEADER}{PHYSICS},ph\n'))

    def test_excel_file_with_blank_rows(self):
        self.run_command(f'{LISTS_HEADER}{PHYSICS}, ph \n,\n', encoding='utf-8-sig')

        self.assertEqual(self.body(XMLPage.objects.get()).find('.//FacultyList').get('department_code'), 'ph')

    def test_one_bad_row_stops_the_whole_file(self):
        self.assert_refused(
            f'{LISTS_HEADER}{PHYSICS},ph\nNowhere,no\n{PHYSICS},\n{PHYSICS},ph\n{PHYSICS},ph,extra\n',
            'line 3: no folder named Nowhere',
            'line 4: code is empty',
            'line 5: Faculties is already in the file for this department',
            'line 6: more cells than columns',
        )

    def test_shared_folder_name_needs_the_full_path(self):
        centres = Folder.objects.create(folder_name='Centres', parent=Folder.objects.get(path_cache='XML'))
        Folder.objects.create(folder_name=PHYSICS, parent=centres)

        self.assert_refused(f'{LISTS_HEADER}{PHYSICS},ph\n', f'XML/Centres/{PHYSICS}, XML/Departments/{PHYSICS}')
        self.run_command(f'{LISTS_HEADER}XML/Departments/{PHYSICS},ph\n')

        self.assertEqual(XMLPage.objects.get().get_folder, self.department)

    def test_missing_column(self):
        self.assert_refused(f'department\n{PHYSICS}\n', 'no column named code')

    def test_unreadable_files(self):
        self.assert_refused(f'{LISTS_HEADER}Département,ph\n', 'Cannot read', encoding='latin-1')
        with self.assertRaisesMessage(CommandError, 'Cannot read'):
            call_command(self.command, os.path.join(self.root, 'missing.csv'))


class GenerateFacultyProfilesTests(FacultyPageCommandTestCase):
    command = 'generate_faculty_profiles'

    def test_creates_one_draft_per_person(self):
        self.run_command(
            f'{PROFILES_HEADER}{PHYSICS},900001,Asha Example,Professor\n'
            f'{PHYSICS},900002,Ravi Example,"Professor, Head"\n'
        )

        folder = f'XML/Departments/{PHYSICS}/People/Faculty'
        pages = XMLPage.objects.order_by('title')
        self.assertEqual(
            [(page.title, page.draft_file.relative_path) for page in pages],
            [('Asha Example', f'{folder}/900001.xml.draft'), ('Ravi Example', f'{folder}/900002.xml.draft')],
        )
        body = self.body(pages[1])
        self.assertEqual([section.tag for section in body], ['Header', 'Menu', 'FacultyProfile', 'Footer'])
        self.assertEqual(body.find('FacultyProfile').get('employee_id'), '900002')
        head = body.getparent().find('Head')
        self.assertEqual(head.find('Meta[@name="description"]').get('content'), 'Professor, Head')

    def test_employee_id_must_be_a_number(self):
        self.assert_refused(
            f'{PROFILES_HEADER}{PHYSICS},../900001,Asha Example,Professor\n',
            'line 2: employee_id ../900001 is not a number',
        )

    def test_department_without_a_faculty_folder(self):
        Folder.objects.get(path_cache=f'XML/Departments/{PHYSICS}/People/Faculty').delete()

        self.assert_refused(
            f'{PROFILES_HEADER}{PHYSICS},900001,Asha Example,Professor\n',
            f'XML/Departments/{PHYSICS} has no People/Faculty folder',
        )
