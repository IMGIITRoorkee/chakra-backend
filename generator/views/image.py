import os
from hashlib import sha256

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

        # Only XML assets are listed: publish() rebuilds the HTML assets
        # from them, so an image missing here would break on next publish.

        xml_node = xml_page_obj.get_folder.path
        xml_node_images = xml_node + '/assets/'
        xml_path = (xml_page_obj.draft_file or xml_page_obj.file).path

        images_list = list()

        for image in sorted(page_images(xml_path, xml_node_images, xml_page_obj.pk)):
            name = image.split('_', 1)[-1]
            source = os.path.join(xml_node_images, image)
            if os.path.isfile(source):
                images_list.append({'value': os.path.join('./assets/', image), 'key': name, 'label': name})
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
            return Response({'msg': 'Invalid image'}, status=status.HTTP_400_BAD_REQUEST)

        # verify() consumes the file object; to_webp reopens it.
        payload = None
        stored_name = image.name
        if is_convertible(image.name):
            try:
                payload = to_webp(image)
            except Exception:
                payload = None
            if payload is not None:
                stored_name = os.path.splitext(image.name)[0] + '.webp'

        filename = f'{sha256(xml_page_pk.encode("utf-8")).hexdigest()}_{stored_name}'
        image_path = f'{xml_page_obj.get_folder.path}/assets/{filename}'

        if os.path.exists(image_path):
            return Response({'msg': 'Image with this name already exists'}, status=status.HTTP_400_BAD_REQUEST)

        with open(image_path, 'wb') as f:
            if payload is not None:
                f.write(payload)
            else:
                image.seek(0)
                for chunk in image.chunks():
                    f.write(chunk)

        # value must carry the hash prefix, matching the stored filename.
        return Response(
            {
                'msg': 'Image uploaded successfully',
                'image': {
                    'value': os.path.join('./assets/', filename),
                    'key': stored_name,
                    'label': stored_name,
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

        try:
            xml_page_obj = XMLPage.objects.get(pk=xml_page_pk)
        except XMLPage.DoesNotExist:
            return Response({'msg': 'XMLPage does not exist'}, status=status.HTTP_404_NOT_FOUND)
        self.check_object_permissions(request, xml_page_obj)

        # Retrieve Images from XML page and HTML page

        xml_node = xml_page_obj.get_folder.path
        xml_node_images = xml_node + '/assets/'
        image_name = f'{sha256(xml_page_pk.encode("utf-8")).hexdigest()}_{image_name}'

        for image in os.listdir(xml_node_images):
            if image == image_name:
                source = os.path.join(xml_node_images, image)
                if os.path.isfile(source):
                    os.remove(source)

                    return Response({'msg': 'Image deleted successfully'}, status=status.HTTP_200_OK)

        return Response({'msg': 'Image does not exist'}, status=status.HTTP_404_NOT_FOUND)
