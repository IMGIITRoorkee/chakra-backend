from unittest.mock import patch

from rest_framework.test import APITestCase

from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import XMLPage
from generator.utils.get_faculty_details import get_faculty_details

TOKEN = 'facapp-test-token'  # stands in for FACULTY_PROFILE_TOKEN
PAGE_XML = '<Page><Head><Meta name="keywords" content="energy storage"/></Head><Body/></Page>'


class FacultyLookupTestCase(TemporaryRootMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.centres = Folder.objects.create(folder_name='Centres', parent=Folder.objects.create(folder_name='XML'))

    def faculty_folder(self, dept):
        dept_folder = Folder.objects.create(folder_name=dept, parent=self.centres)
        return Folder.objects.create(folder_name='Faculty', parent=dept_folder)

    def faculty_page(self, faculty, emp_id, draft=False):
        file = create_file(parent_folder=faculty, file_name=f'{emp_id}.xml.draft' if draft else f'{emp_id}.xml')
        with open(file.path, 'w') as handle:
            handle.write(PAGE_XML)
        return XMLPage.objects.create(title=emp_id, **{'draft_file' if draft else 'file': file})


@patch('generator.permissions.publish.FACULTY_PROFILE_TOKEN', TOKEN)
class FacultyDepartmentLookupTests(FacultyLookupTestCase):
    """Channeli sends department names whose capitalisation can differ from the folder name."""

    def setUp(self):
        super().setUp()
        self.page = self.faculty_page(self.faculty_folder('Centre For Sustainable Energy'), '800176')

    def test_keywords_found_when_department_case_differs(self):
        response = self.client.post(
            '/generator/keywords/',
            {'token': TOKEN, 'dept': 'Centre for Sustainable Energy', 'employee_id': '800176', 'action': 'get'},
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data[0]['keyword'], 'energy storage')

    def test_exact_case_folder_wins_over_a_case_variant(self):
        exact = self.faculty_page(self.faculty_folder('Centre for Sustainable Energy'), '800176')

        page, _, error, _ = get_faculty_details(dept='Centre for Sustainable Energy', emp_id='800176')

        self.assertFalse(error)
        self.assertEqual(page, exact)

    def test_unknown_department_is_still_rejected(self):
        _, _, error, response = get_faculty_details(dept='Centre for Nowhere', emp_id='800176')

        self.assertTrue(error)
        self.assertEqual(response.data, 'Incorrect dept name')


@patch('generator.permissions.publish.FACULTY_PROFILE_TOKEN', TOKEN)
class FacultyEmployeeLookupTests(FacultyLookupTestCase):
    """An employee ID must match a whole file name, never part of a longer one."""

    DEPT = 'Centre for Sustainable Energy'

    def setUp(self):
        super().setUp()
        self.faculty = self.faculty_folder(self.DEPT)

    def assert_no_profile(self, result):
        page, _, error, response = result
        self.assertIsNone(page)
        self.assertTrue(error)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, 'Faculty Profile does not exist')

    def test_shorter_id_does_not_match_a_longer_draft(self):
        self.faculty_page(self.faculty, '12345', draft=True)

        self.assert_no_profile(get_faculty_details(dept=self.DEPT, emp_id='1234'))

    def test_shorter_id_does_not_match_a_longer_published_page(self):
        self.faculty_page(self.faculty, '12345')

        self.assert_no_profile(get_faculty_details(dept=self.DEPT, emp_id='1234'))
        self.assert_no_profile(get_faculty_details(dept=self.DEPT, emp_id='1234', exclude_draft=True))

    def test_each_id_finds_its_own_draft_when_one_contains_the_other(self):
        short = self.faculty_page(self.faculty, '1234', draft=True)
        long = self.faculty_page(self.faculty, '12345', draft=True)

        self.assertEqual(get_faculty_details(dept=self.DEPT, emp_id='1234')[0], short)
        self.assertEqual(get_faculty_details(dept=self.DEPT, emp_id='12345')[0], long)

    def test_each_id_finds_its_own_published_page_when_one_contains_the_other(self):
        short = self.faculty_page(self.faculty, '1234')
        long = self.faculty_page(self.faculty, '12345')

        self.assertEqual(get_faculty_details(dept=self.DEPT, emp_id='1234', exclude_draft=True)[0], short)
        self.assertEqual(get_faculty_details(dept=self.DEPT, emp_id='12345', exclude_draft=True)[0], long)

    def test_published_page_without_a_draft_is_found_and_marked_for_republish(self):
        page = self.faculty_page(self.faculty, '1234')

        found, republish, error, _ = get_faculty_details(dept=self.DEPT, emp_id='1234')

        self.assertFalse(error)
        self.assertEqual(found, page)
        self.assertTrue(republish)

    def test_numeric_id_matches_like_its_string(self):
        page = self.faculty_page(self.faculty, '1234', draft=True)

        self.assertEqual(get_faculty_details(dept=self.DEPT, emp_id=1234)[0], page)

    def test_department_without_a_faculty_folder_is_rejected(self):
        Folder.objects.create(folder_name='Centre for Nanotechnology', parent=self.centres)

        self.assert_no_profile(get_faculty_details(dept='Centre for Nanotechnology', emp_id='1234'))

    def test_empty_id_is_rejected(self):
        self.faculty_page(self.faculty, '12345', draft=True)

        for emp_id in (None, '', '   '):
            with self.subTest(emp_id=emp_id):
                self.assert_no_profile(get_faculty_details(dept=self.DEPT, emp_id=emp_id))

    def test_keywords_endpoint_rejects_a_partial_id(self):
        self.faculty_page(self.faculty, '12345', draft=True)

        response = self.client.post(
            '/generator/keywords/', {'token': TOKEN, 'dept': self.DEPT, 'employee_id': '1234', 'action': 'get'}
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data, 'Faculty Profile does not exist')

    def test_publish_endpoint_rejects_a_missing_employee_id(self):
        self.faculty_page(self.faculty, '12345', draft=True)

        response = self.client.post('/generator/publish_faculty_profile/', {'token': TOKEN, 'dept': self.DEPT})

        self.assertEqual(response.status_code, 400, response.data)
