import os
from hashlib import sha256

from PIL import Image
from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import APIView

from chakra_backend.api_errors import lookup, required_id
from generator.models import XMLPage
from generator.permissions.page import IsNodeOrPageMaintainer
from generator.utils.images import is_convertible, page_images, stored_image_name, to_webp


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
        xml_page_obj = lookup(XMLPage, required_id(xml_page_pk, 'xml_page_pk'))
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
        xml_page_obj = lookup(XMLPage, required_id(xml_page_pk, 'xml_page_pk'))
        self.check_object_permissions(request, xml_page_obj)

        if image is None:
            raise exceptions.ValidationError('Missing Parameter')

        try:
            img = Image.open(image)
            img.verify()
        except Exception:
            raise exceptions.ValidationError('Invalid Image')

        # The stored suffix follows the decoded format, not the uploaded name.
        stored_name = stored_image_name(image.name, img.format)
        if stored_name is None:
            raise exceptions.ValidationError('Unsupported image type')

        # verify() consumes the file object; to_webp reopens it.
        payload = None
        if is_convertible(stored_name):
            try:
                payload = to_webp(image)
            except Exception:
                payload = None
            if payload is not None:
                stored_name = os.path.splitext(stored_name)[0] + '.webp'

        filename = f'{sha256(str(xml_page_obj.pk).encode("utf-8")).hexdigest()}_{stored_name}'
        image_path = f'{xml_page_obj.get_folder.path}/assets/{filename}'

        if os.path.exists(image_path):
            raise exceptions.ValidationError('Image with this name already exists')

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

        xml_page_obj = lookup(XMLPage, required_id(xml_page_pk, 'xml_page_pk'))
        self.check_object_permissions(request, xml_page_obj)

        if not image_name:
            raise exceptions.ValidationError('image_name is required.')

        xml_node = xml_page_obj.get_folder.path
        xml_node_images = xml_node + '/assets/'
        image_name = f'{sha256(str(xml_page_obj.pk).encode("utf-8")).hexdigest()}_{image_name}'

        if not os.path.isdir(xml_node_images):
            raise exceptions.NotFound('Image does not exist')
        for image in os.listdir(xml_node_images):
            if image == image_name:
                source = os.path.join(xml_node_images, image)
                if os.path.isfile(source):
                    os.remove(source)

                    return Response(data={'message': 'Image deleted Sucessfully'}, status=status.HTTP_200_OK)

        raise exceptions.NotFound('Image does not exist')
