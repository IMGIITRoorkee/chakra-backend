import os

from django.core.files.base import ContentFile
from django.db import transaction
from PIL import Image
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from generator.models import Asset, XMLPage
from generator.permissions.page import IsNodeOrPageMaintainer
from generator.utils.images import is_convertible, stored_image_name, to_webp
from generator.utils.page_assets import image_in_use


class ImageView(APIView):
    """
    Class View to upload image
    """

    http_method_names = ['get', 'post', 'delete']
    permission_classes = (IsNodeOrPageMaintainer,)

    def get(self, request):
        """
        Returns the image name and path of a page

        params = {
            "xml_page_pk" : pk of the XMLPage object
        }
        """

        xml_page_pk = request.query_params.get('xml_page_pk', None)
        try:
            xml_page_obj = XMLPage.objects.get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        images = xml_page_obj.images.select_related('asset').order_by('name')
        return Response({'images': [image.as_option() for image in images]})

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
        try:
            xml_page_obj = XMLPage.objects.get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        if image is None or xml_page_pk is None:
            return Response({'msg': 'Missing Parameter'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            img = Image.open(image)
            img.verify()
        except Exception:
            return Response({'msg': 'Invalid Image'}, status=status.HTTP_400_BAD_REQUEST)

        # The stored suffix follows the decoded format, not the uploaded name.
        stored_name = stored_image_name(image.name, img.format)
        if stored_name is None:
            return Response({'msg': 'Unsupported image type'}, status=status.HTTP_400_BAD_REQUEST)

        # verify() consumes the file object; to_webp reopens it.
        payload = None
        if is_convertible(stored_name):
            try:
                payload = to_webp(image)
            except Exception:
                payload = None
            if payload is not None:
                stored_name = os.path.splitext(stored_name)[0] + '.webp'

        with transaction.atomic():
            page = XMLPage.objects.select_for_update().get(pk=xml_page_obj.pk)
            if page.images.filter(name=stored_name).exists():
                return Response({'msg': 'Image with this name already exists'}, status=status.HTTP_400_BAD_REQUEST)
            content = ContentFile(payload) if payload is not None else image
            asset = Asset.store(content, stored_name)
            link = page.images.create(asset=asset, name=stored_name, uploaded=True)
        return Response(
            {'msg': 'Image uploaded successfully', 'image': link.as_option()}, status=status.HTTP_201_CREATED
        )

    @transaction.atomic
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

        try:
            xml_page_obj = XMLPage.objects.select_for_update().get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        link = xml_page_obj.images.select_related('asset').filter(name=image_name).first()
        if not link:
            return Response({'msg': 'Image does not exist'}, status=status.HTTP_404_NOT_FOUND)

        if image_in_use(link):
            return Response(
                {'msg': 'Remove this image from the page before deleting it'}, status=status.HTTP_409_CONFLICT
            )
        link.delete()
        return Response({'message': 'Image deleted successfully'})
