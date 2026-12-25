from generator.management.commands._faculty_pages import FacultyPagesCommand
from generator.utils.write_meta import FACULTY_PROFILE_TEMPLATE_ID, find_components, get_new_json


class Command(FacultyPagesCommand):
    help = 'Create a draft profile page in People/Faculty of the department for every person in a CSV file'
    columns = ('department', 'employee_id', 'name', 'designation')

    def get_folder(self, row):
        department = super().get_folder(row)
        path = f'{department.relative_path}/People/Faculty'
        folder = department.descendents.filter(path_cache=path).first()
        if folder is None:
            raise ValueError(f'{department.relative_path} has no People/Faculty folder')
        return folder

    def get_name(self, row):
        # Channel i looks a profile up by this file name.
        if not row['employee_id'].isdecimal():
            raise ValueError(f'employee_id {row["employee_id"]} is not a number')
        return row['employee_id']

    def get_title(self, row):
        return row['name']

    def get_json(self, row, xml_page):
        page_json = get_new_json(row['designation'], xml_page, FACULTY_PROFILE_TEMPLATE_ID)
        for profile in find_components(page_json, 'FacultyProfile'):
            profile['employee_id'] = row['employee_id']
        return page_json
