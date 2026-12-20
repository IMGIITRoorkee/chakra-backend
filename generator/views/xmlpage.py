import logging
import os
import shutil
from functools import partial
from hashlib import sha256

from celery.result import AsyncResult
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import Q
from lxml import etree as ET
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_auth.constants import MODIFIED, PAGE_MAINTAINER
from chakra_auth.models import (
    ChakraUser,
    Permission,
)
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
from generator.utils.images import page_images
from generator.utils.parse_xml import json_from_file
from generator.utils.write_meta import get_breadcrumb_children, get_new_json
from generator.utils.write_xml import json_to_xml, write_xml

logger = logging.getLogger(__name__)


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
    # Skip authentication in DEBUG mode for local development
    permission_classes = (AllowAny,) if settings.DEBUG else (IsAuthenticated, XMLPagePermission)
    serializer_class = XMLPageSerializer

    def retrieve(self, request, pk):
        """
        Returns the JSON for XML Page
        """

        if pk is None:
            return Response({'msg': 'Bad request'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            xml_page_obj = XMLPage.objects.get(pk=pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as ve:
            logger.warning('Invalid pk in XMLPageViewset.retrieve: %s', ve)
            return Response({'msg': 'Invalid page ID'}, status=status.HTTP_400_BAD_REQUEST)
        except AttributeError as ae:
            logger.warning('AttributeError in XMLPageViewset.retrieve: %s', ae)
            return Response({'msg': 'Invalid page ID'}, status=status.HTTP_400_BAD_REQUEST)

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
        except ValueError:
            template_id = None
        if parent_node_pk is None or title is None:
            return Response({'msg': 'Missing parameter filename or parent_node_pk'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            parent_node = Folder.objects.get(pk=parent_node_pk)
        except Folder.DoesNotExist:
            return Response({'msg': 'Parent node does not exist'}, status=status.HTTP_404_NOT_FOUND)

        # TODO: Conditional Aggregation in below query
        if XMLPage.objects.filter(
            (Q(title=title) | Q(file__file_name=f'{title}.xml') | Q(draft_file__file_name=f'{title}.xml.draft'))
            & (Q(file__folder__pk=parent_node_pk) | Q(draft_file__folder__pk=parent_node_pk))
        ).exists():
            return Response(
                {'msg': 'XMLPage with Title already exists with the given name'}, status=status.HTTP_400_BAD_REQUEST
            )

        chakra_users = []
        for _pk in page_maintainers:
            try:
                chakra_user_obj = ChakraUser.objects.get(pk=_pk)
            except ChakraUser.DoesNotExist:
                return Response({'msg': f'ChakraUser with id {_pk} does not exist'}, status=status.HTTP_404_NOT_FOUND)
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

        except Exception as e:
            logger.error('Failed to create XMLPage: %s', e)
            return Response({'msg': 'Failed to create page'}, status=status.HTTP_400_BAD_REQUEST)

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

        try:
            xml_page_obj = XMLPage.objects.get(pk=pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, xml_page_obj)

        page_data = request.data.get('page_data', {})
        if not page_data:
            return Response({'msg': 'Missing parameter page_data'}, status=status.HTTP_400_BAD_REQUEST)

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
        except Exception as e:
            logger.error('Failed to save page data for page %s: %s', pk, e)
            return Response({'msg': 'Failed to save page data'}, status=status.HTTP_400_BAD_REQUEST)

        EditLog.objects.create(user=request.user, page=xml_page_obj, action=MODIFIED)

        json_data, id = json_from_file(xml_page_obj.draft_file.path)
        return Response(
            data={'json': json_data, 'body_id': json_data['children'][1]['id'], 'max_id': id}, status=status.HTTP_200_OK
        )

    def destroy(self, request, pk):
        try:
            xml_page_obj = XMLPage.objects.get(pk=pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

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
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        log_queryset = xmlpage.page_logs.all()
        self.check_object_permissions(request, xmlpage)
        serializer = EditLogSerializer(log_queryset, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True, name='get_logs')
    def get_shorturls(self, request, pk):
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'Invalid XMLPage id'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xmlpage)
        shorturls = xmlpage.shorturl.all().order_by('-id')
        serializer = ShortUrlRetrieveSerializer(shorturls, many=True)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(methods=['get'], detail=True, name='get_page_maintainers')
    def get_page_maintainers(self, request, pk):
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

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

        return Response(response, status=status.HTTP_200_OK)

    @action(methods=['post'], detail=True, name='duplicate_page')
    def duplicate_page(self, request, pk):
        xmlpage = None
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        node_maintainer = xmlpage.get_node_maintainers_permissions.filter(user=request.user).exists()
        if not node_maintainer and not request.user.is_chakra_admin:
            return Response({'msg': 'You do not have permission to duplicate a page'}, status=status.HTTP_403_FORBIDDEN)

        title = request.data.get('title', None)

        if title is None:
            return Response({'msg': 'Missing parameter title'}, status=status.HTTP_400_BAD_REQUEST)

        if XMLPage.objects.filter(title=title).exists():
            return Response({'msg': 'Page with given name already exists'}, status=status.HTTP_400_BAD_REQUEST)

        xml_file = xmlpage.file
        if xml_file is None:
            xml_file = xmlpage.draft_file
        file = create_file(parent_folder=xml_file.folder, file_name=f'{title}.xml.draft', override=False)

        path_duplicate_file = os.path.join(PERSONAL_ROOT, file.relative_path)
        shutil.copy(xml_file.path, path_duplicate_file)

        if title is not None:
            duplicate_xmlpage = XMLPage.objects.create(title=title, draft_file=file)

        tree = ET.parse(path_duplicate_file)
        myroot = tree.getroot()
        for menu in myroot.iter('Menu'):
            menu.set('xml_page_id', str(duplicate_xmlpage.id))

        for meta in myroot.iter('Meta'):
            if meta.get('name') == 'title':
                meta.set('content', title)

        for image in myroot.iter('Image'):
            image.set('src', '')

        tree.write(path_duplicate_file)

        return Response(
            {'msg': 'Page duplicated successfully', 'duplicate_id': duplicate_xmlpage.id},
            status=status.HTTP_201_CREATED,
        )

    @action(methods=['get'], detail=True, name='get_link')
    def page_info(self, request, pk):
        xmlpage = None
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as ve:
            logger.warning('Invalid pk in page_info: %s', ve)
            return Response({'msg': 'Invalid page ID'}, status=status.HTTP_400_BAD_REQUEST)
        except AttributeError as ae:
            logger.warning('AttributeError in page_info: %s', ae)
            return Response({'msg': 'Invalid page ID'}, status=status.HTTP_400_BAD_REQUEST)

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
            return Response(data, status=status.HTTP_200_OK)

        return Response({'msg': 'You do not have permission to perform this action'}, status=status.HTTP_403_FORBIDDEN)

    @action(methods=['get'], detail=True, url_name='restore_publish', url_path='restore_publish')
    def restore_publish(self, request, pk):
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, xmlpage)

        if xmlpage.file is None:
            return Response({'msg': 'Page has not been published yet'}, status=status.HTTP_400_BAD_REQUEST)

        if xmlpage.draft_file is None:
            return Response({'msg': 'Page is already at latest published version'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            xmlpage.draft_file.delete()
            xmlpage.draft_file = None
        except Exception as e:
            logger.error('Failed to restore page %s: %s', pk, e)
            return Response({'msg': 'Page restoring failed'}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

        return Response({'msg': 'Page restored to previous published version'}, status=status.HTTP_200_OK)

    @action(methods=['put'], detail=True, name='update_head')
    def update_head(self, request, pk):
        xml_page_obj = None
        try:
            xml_page_obj = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, xml_page_obj)

        page_title = request.data.get('title', '')
        page_description = request.data.get('description', '')
        page_search_keywords = request.data.get('search_keywords', '')

        # see if existing page title is different from new title, and if new title is not blank(or only whitespace)
        if xml_page_obj.title != page_title and len(page_title.replace(' ', '')) != 0:
            xml_page_obj.title = page_title
            xml_page_obj.save()

        head_json = get_head_component(page_title, page_description, page_search_keywords)

        try:
            tree = ET.parse((xml_page_obj.draft_file or xml_page_obj.file).path)
        except Exception as e:
            logger.error('Failed to update head for page %s: %s', pk, e)
            return Response({'msg': 'Failed to update page head'}, status=status.HTTP_400_BAD_REQUEST)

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
        xmlpage = None
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        except ValueError as ve:
            logger.warning('Invalid pk in get_eng_json: %s', ve)
            return Response({'msg': 'Invalid page ID'}, status=status.HTTP_400_BAD_REQUEST)
        except AttributeError as ae:
            logger.warning('AttributeError in get_eng_json: %s', ae)
            return Response({'msg': 'Invalid page ID'}, status=status.HTTP_400_BAD_REQUEST)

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
            xml_eng = XMLPage.objects.get(title=title)
            if xml_eng.file:
                xml_path = xml_eng.file.path
            else:
                xml_path = xml_eng.draft_file.path

        json_data, id = json_from_file(xml_path)
        return Response(
            data={'json': json_data, 'body_id': json_data['children'][1]['id'], 'max_id': id}, status=status.HTTP_200_OK
        )

    @action(methods=['post'], detail=True, name='convert_to_hindi', permission_classes=[IsNodeMaintainer])
    def convert_hindi(self, request, pk):
        xmlpage = None
        try:
            xmlpage = XMLPage.objects.get(id=int(pk))
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, xmlpage)

        page_data, _ = json_from_file(xmlpage.draft_file.path if xmlpage.draft_file else xmlpage.file.path)

        if not page_data:
            return Response({'msg': 'Error reading xml file'}, status=status.HTTP_400_BAD_REQUEST)

        hindi_folder = get_folder_from_path(
            xmlpage.draft_file.folder.path if xmlpage.draft_file else xmlpage.file.folder.path, True
        )
        try:
            hindi_qs = XMLPage.objects.filter(
                (Q(draft_file__folder=hindi_folder) | Q(file__folder=hindi_folder)) & Q(title=xmlpage.title)
            )

            if hindi_qs.exists():
                xml_page_hindi_obj = hindi_qs.get()
            else:
                xml_page_hindi_obj = XMLPage.objects.create(title=f'{xmlpage.title}')
            if not xml_page_hindi_obj.draft_file:
                draft_file = create_file(
                    parent_folder=hindi_folder, file_name=f'{xmlpage.title}.xml.draft', override=False
                )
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

            if cache.get(str(pk)):
                task = AsyncResult(cache.get(str(pk)))
                data = task.result or task.state
                if data == 'PENDING':
                    return Response({'msg': 'Page conversion is already in progress'}, status=status.HTTP_200_OK)

            task = write_xml_hindi.delay(page_data, xml_page_hindi_obj.draft_file.path, str(pk))
            cache.set(str(pk), task.id, CACHE_HINDI_CONVERSION_TIMEOUT)

        except Exception as e:
            logger.error('Failed to start Hindi conversion for page %s: %s', pk, e)
            return Response({'msg': 'Failed to start page conversion'}, status=status.HTTP_400_BAD_REQUEST)

        EditLog.objects.create(user=request.user, page=xmlpage, action=MODIFIED)
        return Response({'msg': 'Page conversion initiated'}, status=status.HTTP_200_OK)


class KeyWordsFacultyProfileView(APIView):
    permission_classes = [FacultyProfilePermission]

    def post(self, request):
        emp_id = request.data.get('employee_id', None)
        dept = request.data.get('dept', None)
        (fac_prof_xml, _, error, response) = get_faculty_details(dept=dept, emp_id=emp_id)
        if error:
            return response

        action = request.data.get('action', None)
        file_path = fac_prof_xml.draft_file.path if fac_prof_xml.draft_file is not None else fac_prof_xml.file.path
        tree = ET.parse(file_path)
        myroot = tree.getroot()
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
            try:
                return Response(data, status=status.HTTP_200_OK)
            except Exception:
                return Response({'msg': 'Something went wrong. Try again'}, status=status.HTTP_400_BAD_REQUEST)

        if action == 'put':
            keys = request.data.get('keyword', None)

            if keys is None:
                return Response({'msg': 'Keyword not found'}, status=status.HTTP_400_BAD_REQUEST)

            search_keywords = keys.split()
            keys = ' '.join(list(search_keywords))
            for head in myroot.findall('Head'):
                for meta in head.findall('Meta'):
                    for attr, value in meta.items():
                        if attr == 'name' and value == 'keywords':
                            meta.set('content', keys)
            try:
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
            except Exception:
                return Response({'msg': 'Something went wrong. Try again'}, status=status.HTTP_400_BAD_REQUEST)

        return Response({'msg': 'Action not supported'}, status=status.HTTP_400_BAD_REQUEST)
