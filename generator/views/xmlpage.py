import os
import shutil
from functools import partial
from hashlib import sha256

from celery.result import AsyncResult
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from lxml import etree as ET
from rest_framework import exceptions, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_auth.constants import MODIFIED, PAGE_MAINTAINER
from chakra_auth.models import (
    ChakraUser,
    Permission,
)
from chakra_auth.throttles import LimitBeforePermissionMixin
from chakra_backend.api_errors import Conflict, lookup, required_id
from chakra_backend.settings import PERSONAL_ROOT
from confman.serializers import ShortUrlRetrieveSerializer
from filemanager.models import Folder
from filemanager.utils.file import create_file
from filemanager.utils.folder import get_folder_from_path
from generator.constants import CACHE_HINDI_CONVERSION_TIMEOUT
from generator.models import (
    EditLog,
    XMLPage,
)
from generator.permissions.page import IsNodeMaintainer, IsNodeOrPageMaintainer, XMLPagePermission
from generator.permissions.publish import FacultyProfilePermission
from generator.serializers import EditLogSerializer
from generator.serializers.xmlpage import XMLPageSerializer
from generator.tasks import unindex_page, write_xml_hindi
from generator.utils.get_faculty_details import get_faculty_details
from generator.utils.head_component import get_head_component
from generator.utils.images import copy_page_images, page_images, rewrite_image_references
from generator.utils.parse_csv import SheetError
from generator.utils.parse_xml import json_from_file, parse_xml_file
from generator.utils.write_meta import get_breadcrumb_children, get_new_json
from generator.utils.write_xml import json_to_xml, write_xml

HINDI_VERSION_EXISTS = 'A Hindi version of this page already exists. Converting again will overwrite it.'


def title_used_in_folder(title, folder_pk, except_pk=None):
    """Whether a page in the folder already has this title or its file names.

    Titles only have to be unique inside a folder: most folders have an `index`.
    A page being renamed passes its own pk as `except_pk`.
    """
    # TODO: Conditional Aggregation in below query
    return (
        XMLPage.objects.filter(
            (Q(title=title) | Q(file__file_name=f'{title}.xml') | Q(draft_file__file_name=f'{title}.xml.draft'))
            & (Q(file__folder__pk=folder_pk) | Q(draft_file__folder__pk=folder_pk))
        )
        .exclude(pk=except_pk)
        .exists()
    )


class XMLPageViewset(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    Class Viewset to deal with CRUD for XML Page
    """

    queryset = XMLPage.objects.all()
    http_method_names = ['get', 'post', 'put', 'delete']
    permission_classes = (IsAuthenticated, XMLPagePermission)
    serializer_class = XMLPageSerializer
    # An id that isn't a number never reaches an action: the URL doesn't match.
    lookup_value_regex = r'\d+'

    def _get_page(self, pk):
        """The page with this id. Raises NotFound, which is answered with a 404."""
        return lookup(XMLPage, pk)

    def retrieve(self, request, pk):
        """
        Returns the JSON for XML Page
        """

        xml_page_obj = self._get_page(pk)

        self.check_object_permissions(request, xml_page_obj)

        # Prefer the draft file, then the published xml, else an empty json.

        if xml_page_obj.draft_file:
            xml_path = xml_page_obj.draft_file.path
            json_data, id = json_from_file(xml_path)
            return Response(
                data={'json': json_data, 'body_id': json_data['children'][1]['id'], 'max_id': id},
                status=status.HTTP_200_OK,
            )
        elif xml_page_obj.file:
            xml_path = xml_page_obj.file.path
            json_data, id = json_from_file(xml_path)
            return Response(
                data={'json': json_data, 'body_id': json_data['children'][1]['id'], 'max_id': id},
                status=status.HTTP_200_OK,
            )
        else:
            return Response({}, status=status.HTTP_200_OK)

    def create(self, request):
        """
        POST request body

        data = {
            "title": "index",
            "description": "This is the index page",
            "parent_node_pk" : pk,
            "page_maintainers":[1,2,3]
        }

        Creates a new XMLPage object and assign the page maintainers
        """

        parent_node_pk = request.data.get('parent_node_pk', None)
        title = request.data.get('title', None)
        description = request.data.get('description', '')
        page_maintainers = request.data.get('page_maintainers', [])
        template_id = request.data.get('template_id', None)
        try:
            template_id = int(template_id)
        except (TypeError, ValueError):
            template_id = None
        if parent_node_pk is None or not isinstance(title, str) or not title.strip():
            raise exceptions.ValidationError('title and parent_node_pk are required.')

        parent_node = lookup(Folder, required_id(parent_node_pk, 'parent_node_pk'))

        if title_used_in_folder(title, parent_node_pk):
            raise exceptions.ValidationError('XMLPage with Title already exists with the given name')

        if not isinstance(page_maintainers, list):
            raise exceptions.ValidationError('page_maintainers must be a list.')
        chakra_users = []
        for _pk in page_maintainers:
            chakra_user_obj = lookup(ChakraUser, required_id(_pk, 'user_id'))
            chakra_users.append(chakra_user_obj)
        try:
            # Make a draft file for the XMLPage

            with transaction.atomic():
                draft_file = create_file(parent_folder=parent_node, file_name=f'{title}.xml.draft', override=False)

                xml_page_obj = XMLPage.objects.create(title=title, draft_file=draft_file)
                permission_objs = []
                for chakra_user in chakra_users:
                    permission_objs.append(
                        Permission(user=chakra_user, content_object=xml_page_obj, role=PAGE_MAINTAINER)
                    )
                Permission.objects.bulk_create(permission_objs)
                json_result = get_new_json(description=description, xml_page=xml_page_obj, template_id=template_id)
                write_xml(json_result, xml_page_obj.draft_file.path)

        except SheetError as exc:
            raise exceptions.ValidationError(str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise exceptions.ValidationError('Invalid page data.') from exc

        serializer = XMLPageSerializer(xml_page_obj, many=False, context={'request': request})

        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def update(self, request, pk):
        """
        PUT request body

        data = {
            "page_data":{

                This structure similar to as
                mentioned in write_xml.py

            }
        }

        Save the XML for the Draft Page
        """

        xml_page_obj = self._get_page(pk)

        self.check_object_permissions(request, xml_page_obj)

        page_data = request.data.get('page_data', {})
        if not isinstance(page_data, dict) or not page_data:
            raise exceptions.ValidationError('Missing parameter page_data')

        try:
            with transaction.atomic():
                if not xml_page_obj.draft_file:
                    draft_file_name = f'{xml_page_obj.title}.xml.draft'
                    if xml_page_obj.file:
                        draft_file_name = f'{xml_page_obj.file.file_name}.draft'
                    draft_file = create_file(
                        parent_folder=xml_page_obj.get_folder, file_name=draft_file_name, override=False
                    )
                    xml_page_obj.draft_file = draft_file
                    xml_page_obj.save()
                write_xml(page_data, xml_page_obj.draft_file.path)
        except SheetError as exc:
            raise exceptions.ValidationError(str(exc)) from exc
        except (ValueError, TypeError) as exc:
            raise exceptions.ValidationError('Invalid page data.') from exc

        EditLog.objects.create(user=request.user, page=xml_page_obj, action=MODIFIED)

        json_data, id = json_from_file(xml_page_obj.draft_file.path)
        return Response(
            data={'json': json_data, 'body_id': json_data['children'][1]['id'], 'max_id': id}, status=status.HTTP_200_OK
        )

    def destroy(self, request, pk):
        xml_page_obj = self._get_page(pk)

        self.check_object_permissions(request, xml_page_obj)

        # Remove images from XML as well as HTML folder

        xml_node = xml_page_obj.get_folder.path
        xml_node_images = xml_node + '/assets/'

        for image in os.listdir(xml_node_images):
            if image.startswith(sha256(str(pk).encode('utf-8')).hexdigest()):
                image_path = os.path.join(xml_node_images, image)
                os.remove(image_path)

        if xml_page_obj.page:
            html_node = xml_page_obj.page.file.folder.path
            html_node_images = html_node + '/assets/'
            for image in os.listdir(html_node_images):
                if image.startswith(sha256(f'{str(pk)}'.encode('utf-8')).hexdigest()):
                    image_path = os.path.join(html_node_images, image)
                    os.remove(image_path)

            # Deleting the html file cascades to Page, but XMLPage.page is SET_NULL, so the
            # XMLPage row outlives its Page and has to be deleted explicitly below.
            if xml_page_obj.draft_file:
                draft_file = xml_page_obj.draft_file
                draft_file.delete()
            if xml_page_obj.file:
                file = xml_page_obj.file
                transaction.on_commit(partial(unindex_page.delay, xml_page_obj.pk))
                file.delete()
            page_file = xml_page_obj.page.file
            page_file.delete()
        else:
            if xml_page_obj.draft_file:
                draft_file = xml_page_obj.draft_file
                draft_file.delete()
            if xml_page_obj.file:
                file = xml_page_obj.file
                transaction.on_commit(partial(unindex_page.delay, xml_page_obj.pk))
                file.delete()

        # Leaving the row behind strands every maintainer permission on it; the GenericRelation
        # on XMLPage reaps those permissions along with the row.
        xml_page_obj.delete()

        return Response(
            {
                'msg': 'XMLPage deleted successfully',
            },
            status=status.HTTP_200_OK,
        )

    @action(methods=['get'], detail=True, name='get_logs')
    def get_logs(self, request, pk):
        xmlpage = self._get_page(pk)

        log_queryset = xmlpage.page_logs.all()
        self.check_object_permissions(request, xmlpage)
        serializer = EditLogSerializer(log_queryset, many=True)
        return Response(serializer.data, status.HTTP_200_OK)

    @action(methods=['get'], detail=True, name='get_logs')
    def get_shorturls(self, request, pk):
        xmlpage = self._get_page(pk)
        self.check_object_permissions(request, xmlpage)
        shorturls = xmlpage.shorturl.all().order_by('-id')
        serializer = ShortUrlRetrieveSerializer(shorturls, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True, name='get_page_maintainers')
    def get_page_maintainers(self, request, pk):
        xmlpage = self._get_page(pk)

        self.check_object_permissions(request, xmlpage)
        response = []
        page_maintainers = xmlpage.page_maintainers.all().values_list('user__pk', 'user__full_name')
        node_maintainers = xmlpage.get_node_maintainers_permissions.values_list(
            'user__pk', 'user__full_name'
        ).distinct()
        edit_logs = xmlpage.page_logs.all()
        for page_maintainer in page_maintainers:
            entry = {}
            entry['user_pk'] = page_maintainer[0]
            entry['user_name'] = page_maintainer[1]
            entry['permission'] = 'Page Maintianer'
            last_log = edit_logs.filter(page=xmlpage, user__pk=page_maintainer[0]).order_by('-time')
            if last_log:
                entry['last_log'] = last_log[0].time
            else:
                entry['last_log'] = None
            response.append(entry)
        for node_maintainer in node_maintainers:
            entry = {}
            entry['user_pk'] = node_maintainer[0]
            entry['user_name'] = node_maintainer[1]
            entry['permission'] = 'Node Maintianer'
            last_log = edit_logs.filter(page=xmlpage, user__pk=node_maintainer[0]).order_by('-time')
            if last_log:
                entry['last_log'] = last_log[0].time
            else:
                entry['last_log'] = None
            response.append(entry)

        return Response(response, status.HTTP_200_OK)

    @action(methods=['post'], detail=True, name='duplicate_page')
    def duplicate_page(self, request, pk):
        xmlpage = self._get_page(pk)

        node_maintainer = xmlpage.get_node_maintainers_permissions.filter(user=request.user).exists()
        if not node_maintainer and not request.user.is_chakra_admin:
            raise exceptions.PermissionDenied('You do not have permission to duplicate a page')

        title = request.data.get('title', None)

        if not isinstance(title, str) or not title.strip():
            raise exceptions.ValidationError('Missing parameter title')

        xml_file = xmlpage.file
        if xml_file is None:
            xml_file = xmlpage.draft_file

        # The copy goes into the source page's folder, so that's where the title must be free.
        if title_used_in_folder(title, xml_file.folder.pk):
            raise exceptions.ValidationError('Page with given name already exists')

        file = create_file(parent_folder=xml_file.folder, file_name=f'{title}.xml.draft', override=False)

        path_duplicate_file = os.path.join(PERSONAL_ROOT, file.relative_path)
        shutil.copy(xml_file.path, path_duplicate_file)

        if title is not None:
            duplicate_xmlpage = XMLPage.objects.create(title=title, draft_file=file)

        tree = parse_xml_file(path_duplicate_file)
        myroot = tree.getroot()
        for menu in myroot.iter('Menu'):
            menu.set('xml_page_id', str(duplicate_xmlpage.id))

        for meta in myroot.iter('Meta'):
            if meta.get('name') == 'title':
                meta.set('content', title)

        assets_dir = os.path.join(xml_file.folder.path, 'assets')
        copies = copy_page_images(xml_file.path, assets_dir, xmlpage.pk, duplicate_xmlpage.pk)
        rewrite_image_references(myroot, copies)

        tree.write(path_duplicate_file)

        return Response(
            {'message': 'Page duplicated successfully', 'duplicate_id': duplicate_xmlpage.id}, status.HTTP_201_CREATED
        )

    @action(methods=['get'], detail=True, name='get_link')
    def page_info(self, request, pk):
        xmlpage = self._get_page(pk)

        node_maintainer = xmlpage.get_node_maintainers_permissions.filter(user=request.user).exists()
        page_maintainer = xmlpage.page_maintainers.filter(user=request.user).exists()

        if page_maintainer | node_maintainer | request.user.is_chakra_admin:
            folder = xmlpage.get_folder
            link = xmlpage.link
            data = {
                'parents': folder.relative_path,
                'link': link,
                'title': xmlpage.title,
                'folder': folder.id if folder else None,
            }
            return Response(data, status.HTTP_200_OK)

        raise exceptions.PermissionDenied('You do not have permission to perform this action')

    @action(methods=['get'], detail=True, url_name='restore_publish', url_path='restore_publish')
    def restore_publish(self, request, pk):
        xmlpage = self._get_page(pk)

        self.check_object_permissions(request, xmlpage)

        if xmlpage.file is None:
            raise exceptions.ValidationError('Page has not been published yet')

        if xmlpage.draft_file is None:
            raise exceptions.ValidationError('Page is already at latest published version')
        xmlpage.draft_file.delete()
        xmlpage.draft_file = None

        return Response({'msg': 'Page restored to previous published version'}, status=status.HTTP_200_OK)

    @action(methods=['put'], detail=True, name='update_head')
    def update_head(self, request, pk):
        xml_page_obj = self._get_page(pk)

        self.check_object_permissions(request, xml_page_obj)

        page_title = request.data.get('title', '')
        page_description = request.data.get('description', '')
        page_search_keywords = request.data.get('search_keywords', '')

        # see if existing page title is different from new title, and if new title is not blank(or only whitespace)
        if xml_page_obj.title != page_title and len(page_title.replace(' ', '')) != 0:
            if title_used_in_folder(page_title, xml_page_obj.get_folder.pk, except_pk=xml_page_obj.pk):
                raise exceptions.ValidationError('Page with given name already exists')
            xml_page_obj.title = page_title
            xml_page_obj.save()

        head_json = get_head_component(page_title, page_description, page_search_keywords)

        tree = parse_xml_file((xml_page_obj.draft_file or xml_page_obj.file).path)

        root = tree.getroot()

        # sets head component of json file
        xml_head = json_to_xml(head_json)
        Head = root.find('.//Head')
        Head.getparent().replace(Head, xml_head)

        titlebox_json = {
            'label': 'TitleBox',
            'children': [
                {'label': 'Breadcrumb', 'children': get_breadcrumb_children(xml_page_obj)},
                {
                    'label': 'TypographyText',
                    'type': 'section-heading',
                    'innerText': page_title,
                },
                {
                    'label': 'TypographyText',
                    'type': 'one-liner-captions',
                    'innerText': page_description,
                },
            ],
        }

        TitleBox = root.find('.//TitleBox')
        if TitleBox is not None and TitleBox.find('Breadcrumb') is not None:
            xml_titlebox = json_to_xml(titlebox_json)
            TitleBox.getparent().replace(TitleBox, xml_titlebox)

        ET.indent(tree, space='    ')
        with transaction.atomic():
            if not xml_page_obj.draft_file:
                xml_page_obj.draft_file = create_file(
                    parent_folder=xml_page_obj.get_folder,
                    file_name=f'{xml_page_obj.file.file_name}.draft',
                    override=False,
                )
                xml_page_obj.save()
            tree.write(xml_page_obj.draft_file.path)
        EditLog.objects.create(user=request.user, page=xml_page_obj, action=MODIFIED)
        json_file, id = json_from_file(xml_page_obj.draft_file.path)
        return Response(data={'json': json_file, 'body_id': json_file['children'][1]['id']}, status=status.HTTP_200_OK)

    @action(detail=True, methods=['get'], url_path='eng', url_name='eng', permission_classes=[IsNodeOrPageMaintainer])
    def get_eng_json(self, request, pk):
        xmlpage = self._get_page(pk)

        self.check_object_permissions(request, xmlpage)

        folder = xmlpage.get_folder
        eng_folder_name = folder.path.replace('/Hindi', '')
        if xmlpage.file:
            title = list(xmlpage.file.file_name.split('.xml'))[0]
        else:
            title = list(xmlpage.draft_file.file_name.split('.xml'))[0]
        if os.path.exists(f'{eng_folder_name}/{title}.xml'):
            xml_path = f'{eng_folder_name}/{title}.xml'
        elif os.path.exists(f'{eng_folder_name}/{title}.xml.draft'):
            xml_path = f'{eng_folder_name}/{title}.xml.draft'
        else:
            # Hindi pages used to be named after the title, which a renamed English page doesn't share with its file.
            matches = [page for page in XMLPage.objects.filter(title=title) if page.get_folder.path == eng_folder_name]
            if len(matches) != 1:
                raise exceptions.NotFound('The English page was not found')
            xml_path = (matches[0].file or matches[0].draft_file).path

        json_data, id = json_from_file(xml_path)
        return Response(
            data={'json': json_data, 'body_id': json_data['children'][1]['id'], 'max_id': id}, status=status.HTTP_200_OK
        )

    @action(methods=['post'], detail=True, name='convert_to_hindi', permission_classes=[IsNodeMaintainer])
    def convert_hindi(self, request, pk):
        xmlpage = self._get_page(pk)

        self.check_object_permissions(request, xmlpage)

        page_data, _ = json_from_file(xmlpage.draft_file.path if xmlpage.draft_file else xmlpage.file.path)

        if not page_data:
            raise exceptions.ValidationError('Error reading xml file')

        hindi_folder = get_folder_from_path(
            xmlpage.draft_file.folder.path if xmlpage.draft_file else xmlpage.file.folder.path, True
        )
        # The two pages share a file name, not a title: renaming a page leaves its file and its address alone.
        draft_name = f'{xmlpage.file.file_name}.draft' if xmlpage.file else xmlpage.draft_file.file_name
        xml_page_hindi_obj = XMLPage.objects.filter(
            Q(draft_file__folder=hindi_folder, draft_file__file_name=draft_name)
            | Q(file__folder=hindi_folder, file__file_name=draft_name.removesuffix('.draft'))
        ).first()

        if cache.get(str(pk)):
            task = AsyncResult(cache.get(str(pk)))
            data = task.result or task.state
            if data == 'PENDING':
                return Response({'error': 'Page Conversion is already in Progress'}, status=status.HTTP_200_OK)

        if xml_page_hindi_obj is None:
            xml_page_hindi_obj = XMLPage.objects.create(title=f'{xmlpage.title}')
        elif str(request.data.get('force_overwrite')).lower() != 'true':
            raise Conflict(HINDI_VERSION_EXISTS)

        if not xml_page_hindi_obj.draft_file:
            draft_file = create_file(parent_folder=hindi_folder, file_name=draft_name, override=False)
            xml_page_hindi_obj.draft_file = draft_file
            xml_page_hindi_obj.save()
            xml_node = xmlpage.get_folder.path
            xml_node_images = os.path.join(xml_node, 'assets')
            xml_hindi_node_images = os.path.join(hindi_folder.path, 'assets')
            if not os.path.isdir(xml_hindi_node_images):
                os.makedirs(xml_hindi_node_images)

            xml_path = (xmlpage.draft_file or xmlpage.file).path
            for image in page_images(xml_path, xml_node_images, xmlpage.pk):
                source = os.path.join(xml_node_images, image)
                destination = os.path.join(xml_hindi_node_images, image)
                if os.path.isfile(source):
                    shutil.copyfile(source, destination)

        task = write_xml_hindi.delay(page_data, xml_page_hindi_obj.draft_file.path, str(pk))
        cache.set(str(pk), task.id, CACHE_HINDI_CONVERSION_TIMEOUT)

        EditLog.objects.create(user=request.user, page=xmlpage, action=MODIFIED)
        return Response({'msg': 'Page Conversion Initiated'}, status=status.HTTP_200_OK)


class KeyWordsFacultyProfileView(LimitBeforePermissionMixin, APIView):
    permission_classes = [FacultyProfilePermission]
    throttle_scope = 'shared_token'

    def post(self, request):
        emp_id = request.data.get('employee_id', None)
        dept = request.data.get('dept', None)
        fac_prof_xml, _ = get_faculty_details(dept=dept, emp_id=emp_id)

        action = request.data.get('action', None)
        file_path = fac_prof_xml.draft_file.path if fac_prof_xml.draft_file is not None else fac_prof_xml.file.path
        tree = parse_xml_file(file_path)
        myroot = tree.getroot()
        search_keywords = []
        for head in myroot.findall('Head'):
            for meta in head.findall('Meta'):
                for attr, value in meta.items():
                    if attr == 'name' and value == 'keywords':
                        keys = meta.attrib['content']
                        search_keywords = keys.split()

        if action == 'get':
            data = []
            keys = ' '.join(list(search_keywords))
            data.append({'keyword': keys, 'id': 1})
            return Response(data, status=status.HTTP_200_OK)

        if action == 'put':
            keys = request.data.get('keyword', None)

            if not isinstance(keys, str):
                raise exceptions.ValidationError('Keyword not found')

            search_keywords = keys.split()
            keys = ' '.join(list(search_keywords))
            for head in myroot.findall('Head'):
                for meta in head.findall('Meta'):
                    for attr, value in meta.items():
                        if attr == 'name' and value == 'keywords':
                            meta.set('content', keys)
            if not fac_prof_xml.draft_file:
                draft_file = create_file(
                    parent_folder=fac_prof_xml.get_folder,
                    file_name=f'{fac_prof_xml.file.file_name}.draft',
                    override=False,
                )
                fac_prof_xml.draft_file = draft_file
                fac_prof_xml.save()

            tree.write(fac_prof_xml.draft_file.path)
            data = {}
            data['keyword'] = keys
            data['id'] = 1
            return Response(data, status=status.HTTP_201_CREATED)

        raise exceptions.ValidationError('Action not supported')
