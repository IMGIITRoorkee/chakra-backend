from generator.management.commands._faculty_pages import FacultyPagesCommand
from generator.utils.write_meta import get_new_json


class Command(FacultyPagesCommand):
    help = 'Create a draft Faculties page, with the list of its faculty, in every department of a CSV file'
    columns = ('department', 'code')

    def get_name(self, row):
        return 'Faculties'

    def get_title(self, row):
        return 'Faculties'

    def get_json(self, row, xml_page):
        page_json = get_new_json(f'List of Faculties in {xml_page.get_folder.folder_name}', xml_page, None)
        faculty_list = {'label': 'FacultyList', 'department_code': row['code']}
        sections = page_json['children'][1]['children']
        # The last section is the footer.
        sections.insert(-1, {'label': 'FullWidthContainer', 'children': [faculty_list]})
        return page_json
