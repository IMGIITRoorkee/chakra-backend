from rest_framework.exceptions import NotFound, ValidationError

from filemanager.models import Folder
from filemanager.utils.folder import folder_is_hindi
from generator.models import XMLPage


def get_faculty_details(dept, emp_id, exclude_draft=False):
    """Return the faculty page and whether it requires republishing."""
    emp_id = str(emp_id or '').strip()
    if not emp_id or not dept:
        raise ValidationError('employee_id and dept are required.')

    republish = False
    # Channeli's department names can differ in case from the folder names, e.g. "for" vs "For".
    folder_qs = Folder.objects.get(folder_name='XML').descendents.filter(folder_name__iexact=dept)

    dept_folder = None
    for folder in sorted(folder_qs, key=lambda folder: folder.folder_name != dept):
        if folder_is_hindi(folder):
            continue
        dept_folder = folder
        break
    if dept_folder is None:
        raise NotFound('Department does not exist')

    try:
        fac_folder = dept_folder.descendents.get(folder_name='Faculty')
    except Folder.DoesNotExist:
        raise NotFound('Faculty Profile does not exist') from None

    # A substring match would hand employee 1234 the page of employee 12345.
    published = {'file__in': fac_folder.files.all(), 'file__file_name': f'{emp_id}.xml'}
    draft = {'draft_file__in': fac_folder.files.all(), 'draft_file__file_name': f'{emp_id}.xml.draft'}

    try:
        fac_prof_xml = XMLPage.objects.get(**(published if exclude_draft else draft))
    except XMLPage.DoesNotExist:
        try:
            fac_prof_xml = XMLPage.objects.get(**published)
            republish = True
        except XMLPage.DoesNotExist:
            raise NotFound('Faculty Profile does not exist') from None

    return fac_prof_xml, republish
