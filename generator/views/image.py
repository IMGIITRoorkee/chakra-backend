import os
from hashlib import sha256
from urllib.parse import quote, unquote

from django.conf import settings
from PIL import Image
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from generator.models import XMLPage
from generator.permissions.page import IsNodeOrPageMaintainer
from generator.utils.images import is_convertible, page_images, to_webp


class ImageView(APIView):
    """
    Class View to upload image
    """

    http_method_names = ['get', 'post', 'delete']
    permission_classes = (IsNodeOrPageMaintainer,)

    def _central_assets_dir(self):
        return settings.CENTRAL_IMAGE_STORAGE

    def _central_asset_url(self, filename):
        media_url = getattr(settings, 'MEDIA_URL', '/media/') or '/media/'
        if not media_url.startswith('/'):
            media_url = f'/{media_url}'
        media_url = media_url.rstrip('/')
        return f'{media_url}/assets/{quote(filename)}'

    def _image_prefix(self, xml_page_pk):
        return f'{sha256(str(xml_page_pk).encode("utf-8")).hexdigest()}_'

    def _image_name_from_request(self, image_name):
        return os.path.basename(unquote(image_name)).replace(' ', '_')

    def get(self, request):
        """
        Returns the image name and path of a page

        params = {
            "xml_page_pk" : pk of the XMLPage object
        }
        """

        xml_page_pk = request.query_params.get('xml_page_pk', None)
        if xml_page_pk is None:
            return Response({'msg': 'Missing Parameter'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            xml_page_obj = XMLPage.objects.get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        central_assets_dir = self._central_assets_dir()
        xml_path = (xml_page_obj.draft_file or xml_page_obj.file).path
        images_list = []

        for image in sorted(page_images(xml_path, central_assets_dir, xml_page_obj.pk)):
            source = os.path.join(central_assets_dir, image)
            if not os.path.isfile(source):
                continue

            name = image.split('_', 1)[-1]
            images_list.append({'value': self._central_asset_url(image), 'key': name, 'label': name})

        return Response(data={'images': images_list}, status=status.HTTP_200_OK)

    def post(self, request, format=None):
        """
        POST request body

        data = {
            "image": "image_data"
            "xml_page_pk": pk of the XMLPage object,
        }
        """

        image = None
        if 'image' in request.FILES:
            image = request.FILES['image']

        xml_page_pk = request.data.get('xml_page_pk', None)
        if image is None or xml_page_pk is None:
            return Response({'msg': 'Missing Parameter'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            xml_page_obj = XMLPage.objects.get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        try:
            Image.open(image).verify()
            image.seek(0)
        except Exception:
            return Response({'msg': 'Invalid Image'}, status=status.HTTP_400_BAD_REQUEST)

        original_name = os.path.basename(image.name)
        payload = None
        if is_convertible(original_name):
            try:
                payload = to_webp(image)
            except Exception:
                payload = None
            if payload is not None:
                original_name = os.path.splitext(original_name)[0] + '.webp'
        sanitized_name = original_name.replace(' ', '_')
        filename = f'{sha256(xml_page_pk.encode("utf-8")).hexdigest()}_{sanitized_name}'
        central_assets_dir = self._central_assets_dir()
        if not os.path.isdir(central_assets_dir):
            os.makedirs(central_assets_dir, exist_ok=True)
        image_path = os.path.join(central_assets_dir, filename)

        # Check if file already exists for this page and filename
        if os.path.exists(image_path):
            return Response(
                {'msg': 'Image with this name already exists for this page'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with open(image_path, 'wb') as f:
            if payload is not None:
                f.write(payload)
            else:
                image.seek(0)
                for chunk in image.chunks():
                    f.write(chunk)

        return Response(
            {
                'msg': 'Image uploaded successfully',
                'image': {
                    'value': self._central_asset_url(filename),
                    'key': sanitized_name,
                    'label': sanitized_name,
                },
            },
            status=status.HTTP_201_CREATED,
        )

    def delete(self, request):
        """
        Returns the image name and path of a page

        params = {
            "xml_page_pk" : pk of the XMLPage object
            "image_name" : name of the image
        }
        """

        xml_page_pk = request.query_params.get('xml_page_pk', None)
        image_name = request.query_params.get('image_name', None)

        if xml_page_pk is None or image_name is None:
            return Response({'msg': 'Missing Parameter'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            xml_page_obj = XMLPage.objects.get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        central_assets_dir = self._central_assets_dir()
        requested_name = self._image_name_from_request(image_name)
        prefix = self._image_prefix(xml_page_pk)

        if os.path.isdir(central_assets_dir):
            for stored_name in os.listdir(central_assets_dir):
                if not stored_name.startswith(prefix):
                    continue

                stored_key = stored_name.removeprefix(prefix)
                requested_matches_stored_key = requested_name == stored_key
                requested_matches_normalized_key = requested_name == stored_key.replace(' ', '_')
                requested_matches_full_name = requested_name == stored_name

                if not (
                    requested_matches_stored_key or requested_matches_normalized_key or requested_matches_full_name
                ):
                    continue

                source = os.path.join(central_assets_dir, stored_name)
                if os.path.isfile(source):
                    os.remove(source)
                    return Response(data={'message': 'Image deleted Sucessfully'}, status=status.HTTP_200_OK)

        return Response({'msg': 'Image does not exist'}, status=status.HTTP_404_NOT_FOUND)
