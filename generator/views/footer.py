from django.contrib.contenttypes.models import ContentType
from django.db.models import Q
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import Permission
from filemanager.models import Folder
from generator.constants import DEFAULT_FOOTER_RESPONSE
from generator.models import Footer
from generator.permissions import FooterPermission
from generator.serializers.footer import (
    FooterListSerializer,
    FooterSerializer,
)


class FooterViewSet(ModelViewSet):
    """
    ViewSet for managing Footer configurations.
    Supports CRUD operations on footer configs per folder.
    """

    serializer_class = FooterSerializer
    permission_classes = (FooterPermission,)
    queryset = Footer.objects.all()
    http_method_names = ['get', 'post', 'put', 'patch', 'delete']

    def get_serializer_class(self):
        if self.action == 'list':
            return FooterListSerializer
        return FooterSerializer

    def list(self, request):
        """
        List API to return the List of Footer configs accessible to the User.
        """
        user = request.user
        ct_folder = ContentType.objects.get(model='folder')

        if user.is_chakra_admin:
            footers = Footer.objects.all()
        else:
            folder_permissions = Permission.objects.filter(
                Q(user=user) & Q(content_type=ct_folder) & Q(role=NODE_MAINTAINER)
            )
            footers = Footer.objects.filter(folder__id__in=folder_permissions.values_list('object_id', flat=True))

        return Response(FooterListSerializer(footers, many=True).data, status=status.HTTP_200_OK)

    def retrieve(self, request, pk=None):
        """
        Get a specific footer config by ID.
        """
        if pk is None:
            return Response({'msg': 'Footer ID not given'}, status=status.HTTP_400_BAD_REQUEST)

        try:
            footer = Footer.objects.get(id=pk)
        except Footer.DoesNotExist:
            return Response({'msg': 'Footer config does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, footer)
        return Response(FooterSerializer(footer).data, status=status.HTTP_200_OK)

    def create(self, request):
        """
        Create a new footer config for a folder.
        """
        folder_id = request.data.get('folder')

        if not folder_id:
            return Response({'msg': 'Folder ID is required'}, status=status.HTTP_400_BAD_REQUEST)

        # Check if folder exists
        try:
            folder = Folder.objects.get(id=folder_id)
        except Folder.DoesNotExist:
            return Response({'msg': 'Folder does not exist'}, status=status.HTTP_404_NOT_FOUND)

        # Check if footer config already exists for this folder
        if Footer.objects.filter(folder=folder).exists():
            return Response(
                {'msg': 'Footer config already exists for this folder. Use PUT to update.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = FooterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def update(self, request, pk=None):
        """
        Update an existing footer config.
        """
        try:
            footer = Footer.objects.get(id=pk)
        except Footer.DoesNotExist:
            return Response({'msg': 'Footer config does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, footer)

        serializer = FooterSerializer(footer, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()

        return Response(serializer.data, status=status.HTTP_200_OK)

    def destroy(self, request, pk=None):
        """
        Delete a footer config (reverts folder to default footer).
        """
        try:
            footer = Footer.objects.get(id=pk)
        except Footer.DoesNotExist:
            return Response({'msg': 'Footer config does not exist'}, status=status.HTTP_404_NOT_FOUND)

        self.check_object_permissions(request, footer)
        footer.delete()

        return Response({'msg': 'Footer config deleted. Folder will use default footer.'}, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='by-folder/(?P<folder_id>[^/.]+)')
    def by_folder(self, request, folder_id=None):
        """
        Get footer config for a specific folder (walking up hierarchy).
        GET /generator/footer/by-folder/{folder_id}/
        """
        if not folder_id:
            return Response({'msg': 'Folder ID is required'}, status=status.HTTP_400_BAD_REQUEST)

        config = Footer.get_footer_config_by_folder(folder_id)

        if config:
            config['is_custom'] = True
            return Response(config, status=status.HTTP_200_OK)

        return Response(DEFAULT_FOOTER_RESPONSE, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='by-page/(?P<page_id>[^/.]+)')
    def by_page(self, request, page_id=None):
        """
        Get footer config for a specific XML page (walking up folder hierarchy).
        GET /generator/footer/by-page/{page_id}/
        """
        if not page_id:
            return Response({'msg': 'Page ID is required'}, status=status.HTTP_400_BAD_REQUEST)

        config = Footer.get_footer_config(page_id)

        if config:
            config['is_custom'] = True
            return Response(config, status=status.HTTP_200_OK)

        return Response(DEFAULT_FOOTER_RESPONSE, status=status.HTTP_200_OK)
