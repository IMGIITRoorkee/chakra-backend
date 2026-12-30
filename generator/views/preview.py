import os
import shutil

from django.core.cache import cache
from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_backend.api_errors import lookup, required_id
from chakra_backend.settings import PREVIEW_IMAGE_PATH
from generator.constants import CACHE_PREVIEW_TIMEOUT
from generator.models import XMLPage
from generator.permissions.page import IsNodeOrPageMaintainer
from generator.utils.images import page_images
from generator.utils.transpiler import (
    generate_html,
)


def _already_copied(source, destination):
    """True when destination matches source in size and is no older."""
    try:
        src, dst = os.stat(source), os.stat(destination)
    except OSError:
        return False
    return src.st_size == dst.st_size and dst.st_mtime_ns >= src.st_mtime_ns


class PreviewDraftPageView(APIView):
    """
    Class View to preview a draft page

    """

    http_method_names = [
        'get',
    ]
    permission_classes = (IsAuthenticated, IsNodeOrPageMaintainer)

    def get(self, request, format=None):
        """
        GET request params

        data = {
            "xml_page_pk": pk of the XMLPage object,

        }
        """

        xml_page_pk = request.query_params.get('xml_page_pk', None)

        xml_page_obj = lookup(XMLPage, required_id(xml_page_pk, 'xml_page_pk'))
        self.check_object_permissions(request, xml_page_obj)
        html_content = ''

        input_xml_path = ''
        if xml_page_obj.draft_file is not None:
            input_xml_path = xml_page_obj.draft_file.path
        elif xml_page_obj.file is not None:
            input_xml_path = xml_page_obj.file.path

        if input_xml_path == '':
            return Response({'msg': 'The page hasnt been edited yet!'}, status=status.HTTP_204_NO_CONTENT)

        cache_key = f'preview:{xml_page_obj.pk}:{os.stat(input_xml_path).st_mtime_ns}'
        html_content = cache.get(cache_key)

        if html_content is None:
            html_content = generate_html(input_xml_path, write_stdout=True)
            cache.set(cache_key, html_content, CACHE_PREVIEW_TIMEOUT)

        xml_node_images = os.path.join(xml_page_obj.get_folder.path, 'assets')
        for image in page_images(input_xml_path, xml_node_images, xml_page_obj.pk):
            source = os.path.join(xml_node_images, image)
            destination = os.path.join(PREVIEW_IMAGE_PATH, image)
            if os.path.isfile(source) and not _already_copied(source, destination):
                shutil.copyfile(source, destination)

        return HttpResponse(html_content, content_type='text/html')
