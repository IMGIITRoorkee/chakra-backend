import logging

from chakra_backend.settings import IITR_BASE_WEBSITE
from generator.models import Template, XMLPage
from generator.utils.head_component import get_head_component
from generator.utils.parse_xml import json_from_file

logger = logging.getLogger(__name__)

# Faculty Profile template id on production
FACULTY_PROFILE_TEMPLATE_ID = 7


def find_components(node, label):
    found = [node] if node.get('label') == label else []
    for child in node.get('children') or []:
        if isinstance(child, dict):
            found += find_components(child, label)
    return found


def get_faculty_profile_sections(xml_page: XMLPage):
    """Body sections for a new faculty page.

    They come from the Faculty Profile template, but the page always gets a
    FacultyProfile section, even when the template file cannot be read:
    without it the page has nothing between the menu and the footer and the
    editor shows no Faculty Profile to fill in. Faculty pages are named after
    the employee number, so an empty employee_id is taken from the title.
    """
    sections = []
    try:
        template = Template.objects.get(id=FACULTY_PROFILE_TEMPLATE_ID)
        template_json, _ = json_from_file(template.path)
        sections = list(template_json['children'])
    except Exception:
        logger.exception(
            'Faculty Profile template %s could not be loaded; adding the FacultyProfile section without it',
            FACULTY_PROFILE_TEMPLATE_ID,
        )
        sections = []

    profiles = [found for section in sections for found in find_components(section, 'FacultyProfile')]
    if not profiles:
        profiles = [{'label': 'FacultyProfile', 'employee_id': ''}]
        sections.extend(profiles)

    title = (xml_page.title or '').strip()
    for profile in profiles:
        if not str(profile.get('employee_id') or '').strip() and title.isdigit():
            profile['employee_id'] = title
    return sections


def get_breadcrumb_children(xml_page: XMLPage):
    """Generates breadcrumb children

    Args:
        xml_page (XMLPage): XMLPage object for which the breacrumb is being generated
    """
    breadcrumb_children = []
    root_url = f'{IITR_BASE_WEBSITE}/'
    xml_file = xml_page.file if xml_page.file is not None else xml_page.draft_file

    filename = xml_file.file_name

    if 'index' not in filename.lower():
        breadcrumb_children.append({'label': 'TextLink', 'link': '#', 'innerText': xml_page.title})

    folder = xml_file.folder
    while folder.parent is not None:
        breadcrumb_children.insert(0, {'label': 'Icon', 'data-icon': 'right_arrow_breadcrumb'})
        relative_path = folder.relative_path
        relative_path = relative_path.replace('XML/', '')
        breadcrumb_children.insert(
            0, {'label': 'TextLink', 'innerText': folder.folder_name, 'link': f'{root_url}{relative_path}'}
        )
        folder = folder.parent
    return breadcrumb_children


def get_new_json(description: str, xml_page: XMLPage, template_id: None):
    """Generates Initial XML files

    Args:
        description (str): description of the xml page
        xml_page (XMLPage): XMLPage object for which the file is being generated
    """
    template_json = None

    draft_json = {
        'label': 'HTML',
        'children': [
            get_head_component(xml_page.title, description, ''),
            {
                'label': 'Body',
                'children': [
                    {'label': 'Header', 'children': []},
                    {'label': 'Menu'},
                    {
                        'label': 'FullWidthContainer',
                        'background-color': 'gradient-blue',
                        'children': [
                            {
                                'label': 'TitleBox',
                                'children': [
                                    {'label': 'Breadcrumb', 'children': get_breadcrumb_children(xml_page)},
                                    {
                                        'label': 'TypographyText',
                                        'type': 'section-heading',
                                        'innerText': xml_page.title,
                                    },
                                    {
                                        'label': 'TypographyText',
                                        'type': 'one-liner-captions',
                                        'innerText': description,
                                    },
                                ],
                            }
                        ],
                    },
                ],
            },
        ],
    }

    faculty_draft_json = {
        'label': 'HTML',
        'children': [
            get_head_component(xml_page.title, description, ''),
            {
                'label': 'Body',
                'children': [
                    {'label': 'Header', 'children': []},
                    {'label': 'Menu'},
                ],
            },
        ],
    }

    if template_id is not None:
        if template_id == FACULTY_PROFILE_TEMPLATE_ID:
            faculty_draft_json['children'][1]['children'] += get_faculty_profile_sections(xml_page)
            faculty_draft_json['children'][1]['children'].append({'label': 'Footer'})
            return faculty_draft_json

        try:
            template = Template.objects.get(id=template_id)
            template_json, _ = json_from_file(template.path)
            draft_json['children'][1]['children'] += template_json['children']
        except Template.DoesNotExist:
            pass
    draft_json['children'][1]['children'].append({'label': 'Footer'})
    return draft_json
