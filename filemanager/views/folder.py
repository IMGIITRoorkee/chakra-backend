import os
import shutil
import tempfile

from django.db import transaction
from django.http import FileResponse
from rest_framework import exceptions, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from chakra_auth.constants import JOSH_USER
from chakra_auth.permissions.is_chakra_admin import IsChakraAdmin
from chakra_backend.api_errors import lookup, required_id
from chakra_backend.settings import PERSONAL_ROOT
from filemanager.models import Folder, network_storage
from filemanager.permissions.folder import HasFolderMoveCopyPermission, HasFolderOwnerPermission
from filemanager.serializers import FolderSerializer, RootFolderSerializer, SubFolderSerializer
from filemanager.utils.check_permission import check_permission
from filemanager.utils.file import create_file
from filemanager.utils.folder import create_folder, get_folder_from_path
from filemanager.utils.request_params import BAD_DESTINATION, NO_NEW_NAME, read_destination, read_new_name
from filemanager.utils.sanitize_filename import sanitize
from generator.utils.search_pages import queue_folder_indexing
from generator.utils.transpiler import get_html_folder_from_xml_folder


class FolderViewSet(
    mixins.CreateModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """
    This view gets all the files in a folder corresponding
    to the logged in user
    """

    serializer_class = FolderSerializer
    permission_classes = [IsAuthenticated]
    permission_classes_by_action = {
        'default': [IsAuthenticated],
        'retrieve': [HasFolderOwnerPermission],
        'create': [HasFolderOwnerPermission],
        'get_root_folders': [IsAuthenticated],
        'get_parent_folders': [HasFolderOwnerPermission],
        'copy': [HasFolderOwnerPermission],
        'move': [HasFolderOwnerPermission],
        'rename': [HasFolderOwnerPermission],
        'create_node': [IsChakraAdmin],
        'create_static': [IsChakraAdmin],
        'download': [HasFolderOwnerPermission],
        'update': [HasFolderOwnerPermission],
        'partial_update': [HasFolderOwnerPermission],
        'destroy': [HasFolderOwnerPermission],
    }

    def get_permissions(self):
        try:
            return [permission() for permission in self.permission_classes_by_action[self.action]]
        except KeyError:
            return [permission() for permission in self.permission_classes_by_action['default']]

    def get_queryset(self):
        queryset = Folder.objects.all()
        return queryset

    def create(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        parent = serializer.validated_data.get('parent')
        self.check_object_permissions(request, parent)
        path = os.path.join(parent.get_path(), serializer.validated_data.get('folder_name'))
        if network_storage.exists(path):
            raise exceptions.ValidationError('A folder with same name already exists')
        folder = Folder(**serializer.validated_data)
        folder.is_website_uploadable = parent.is_website_uploadable
        folder.save()
        res = SubFolderSerializer(folder)
        return Response(res.data, status=status.HTTP_201_CREATED)

    @action(detail=False, methods=['get'])
    def get_root_folders(self, request):
        person = self.request.user
        folders = Folder.objects.filter(permissions__user=person, permissions__role=JOSH_USER)
        serializer = RootFolderSerializer(folders, many=True)
        return Response(serializer.data)

    @action(methods=['get'], detail=True, url_name='parents', url_path='parents')
    def get_parent_folders(self, request, pk):
        folder = lookup(Folder, pk)
        self.check_object_permissions(self.request, folder)
        user = request.user
        parents = []
        while folder is not None:
            parents.insert(0, folder)
            if folder.permissions.filter(role=JOSH_USER, user=user).exists():
                break
            folder = folder.parent

        serializer = SubFolderSerializer(parents, many=True)
        return Response(serializer.data)

    @action(methods=['post'], detail=True, url_name='copy_folder', url_path='copy_folder')
    def copy(self, request, pk):
        destination_id = read_destination(request)
        if destination_id is None:
            raise exceptions.ValidationError(BAD_DESTINATION)
        folder = lookup(Folder, pk)
        self.check_object_permissions(self.request, folder)
        destination = lookup(Folder, destination_id)
        self.check_object_permissions(request, destination)
        check_permission(self.request, self, HasFolderMoveCopyPermission, folder, destination)
        folder_path = folder.get_path()
        folder_name = folder.folder_name
        initial_destination_path = os.path.join(PERSONAL_ROOT, folder_path)
        final_destination_path = os.path.join(PERSONAL_ROOT, destination.get_path(), folder_name)
        if not network_storage.exists(final_destination_path):
            new_folder = create_folder(destination, folder_name)
            self.create_folders_recursively(new_folder, initial_destination_path)
            if os.path.exists(final_destination_path):
                shutil.rmtree(final_destination_path)
            shutil.copytree(initial_destination_path, final_destination_path)
            serializer = self.get_serializer(new_folder)
            return Response(serializer.data, status=status.HTTP_200_OK)
        else:
            raise exceptions.ValidationError('Folder with same name already exists')

    def create_folders_recursively(self, parent_folder, source_folder_path):
        folder_batch = []
        for _, dirnames, filenames in os.walk(source_folder_path):
            for filename in filenames:
                create_file(parent_folder, filename)
            for foldername in dirnames:
                new_folder = create_folder(parent_folder, foldername)
                folder_batch.append(new_folder)
            break

        for folder in folder_batch:
            self.create_folders_recursively(folder, str(os.path.join(source_folder_path, folder.folder_name)))

    @action(methods=['post'], detail=True, url_name='move_folder', url_path='move_folder')
    def move(self, request, pk):
        destination_id = read_destination(request)
        if destination_id is None:
            raise exceptions.ValidationError(BAD_DESTINATION)
        folder = lookup(Folder, pk)
        self.check_object_permissions(self.request, folder)
        destination = lookup(Folder, destination_id)
        self.check_object_permissions(request, destination)
        check_permission(self.request, self, HasFolderMoveCopyPermission, folder, destination)
        folder_name = folder.folder_name
        initial_destination_path = os.path.join(PERSONAL_ROOT, folder.get_path())
        final_destination_path = os.path.join(PERSONAL_ROOT, destination.get_path(), folder_name)
        if not os.path.exists(final_destination_path):
            os.rename(initial_destination_path, final_destination_path)
            folder.parent = destination
            folder.save(overide=True)
            queue_folder_indexing(folder)
            serializer = self.get_serializer(folder)
            return Response(serializer.data, status=status.HTTP_200_OK)
        else:
            raise exceptions.ValidationError('Folder with same name already exists')

    @action(methods=['post'], detail=True, url_name='rename_folder', url_path='rename_folder')
    def rename(self, request, pk):
        new_name = read_new_name(request)
        if new_name is None:
            raise exceptions.ValidationError(NO_NEW_NAME)
        new_name = sanitize(new_name)
        folder = lookup(Folder, pk)
        self.check_object_permissions(self.request, folder)
        old_name = folder.folder_name

        if old_name and new_name and old_name != new_name:
            folder_path = str(folder.get_path())
            if folder.parent:
                parent_folder_path = folder.parent.get_path()
            else:
                parent_folder_path = ''
            updated_foldername = new_name

            initial_destination = os.path.join(PERSONAL_ROOT, folder_path)
            final_destination = os.path.join(
                PERSONAL_ROOT,
                parent_folder_path,
                updated_foldername,
            )
            if not os.path.exists(final_destination):
                os.rename(initial_destination, final_destination)
                folder.folder_name = new_name
                folder.save(update_fields=['folder_name'], overide=True)
                queue_folder_indexing(folder)
                serializer = self.get_serializer(folder)
                return Response(serializer.data, status=status.HTTP_200_OK)
            else:
                raise exceptions.ValidationError('Folder with same name already exists')
        else:
            raise exceptions.ValidationError('New name should be different than old name')

    @action(methods=['post'], detail=False, url_name='create_node', url_path='create_node')
    @transaction.atomic
    def create_node(self, request):
        data = request.data
        parent_node_pk = data.get('parent_node_pk', None)
        if parent_node_pk is None:
            raise exceptions.ValidationError('parent_node_pk is required')
        folder_name = data.get('folder_name', None)
        if not isinstance(folder_name, str) or not folder_name.strip():
            raise exceptions.ValidationError('Missing parameter folder_name')
        folder_name = sanitize(folder_name)
        parent_folder = lookup(Folder, required_id(parent_node_pk, 'parent_node_pk'))

        try:
            hindi_parent_folder = get_folder_from_path(parent_folder.relative_path, True)
        except Folder.DoesNotExist:
            raise exceptions.NotFound('Hindi folder does not exist') from None
        html_parent_folder = get_html_folder_from_xml_folder(parent_folder)

        xml_path = os.path.join(parent_folder.path, folder_name)
        html_path = os.path.join(html_parent_folder.path, folder_name)
        is_xml_folder = os.path.isdir(xml_path)
        is_html_folder = os.path.isdir(html_path)

        if is_xml_folder or is_html_folder:
            raise exceptions.ValidationError('Folder with name already exist')
        Folder.objects.create(folder_name=folder_name, parent=parent_folder)
        Folder.objects.create(folder_name=folder_name, parent=html_parent_folder)
        Folder.objects.create(folder_name=folder_name, parent=hindi_parent_folder)

        os.makedirs(os.path.join(xml_path, 'assets'), exist_ok=True)
        os.makedirs(os.path.join(html_path, 'assets'), exist_ok=True)

        return Response({'msg': 'Node created succesfully'}, status=status.HTTP_201_CREATED)

    @action(methods=['get'], detail=True, url_name='create_static', url_path='create_static')
    def create_static(self, request, pk):
        parent_folder = lookup(Folder, pk)

        html_parent_folder = get_html_folder_from_xml_folder(parent_folder)

        static_folder_name = 'static'
        html_path = os.path.join(html_parent_folder.path, static_folder_name)
        is_html_folder = os.path.isdir(html_path)

        if is_html_folder:
            raise exceptions.ValidationError('Static Folder already exists')

        Folder.objects.create(folder_name=static_folder_name, parent=html_parent_folder, is_website_uploadable=False)

        return Response({'msg': 'Static Folder Created Succesfully'}, status=status.HTTP_201_CREATED)

    @action(methods=['get'], detail=True, url_name='download', url_path='download')
    def download(self, request, pk):
        folder = lookup(Folder, pk)
        self.check_object_permissions(request, folder)

        temp_dir = tempfile.TemporaryDirectory(prefix='chakra_download_')
        try:
            filepath = shutil.make_archive(os.path.join(temp_dir.name, folder.folder_name), 'zip', folder.path)
            file_handle = open(filepath, 'rb')
        except Exception:
            temp_dir.cleanup()
            raise

        def cleanup():
            try:
                file_handle.close()
            finally:
                temp_dir.cleanup()

        class _CleanupOnClose:
            def __init__(self, wrapped_file, close_callback):
                self._wrapped_file = wrapped_file
                self._close_callback = close_callback

            def close(self):
                self._close_callback()

            def __getattr__(self, item):
                return getattr(self._wrapped_file, item)

        return FileResponse(
            _CleanupOnClose(file_handle, cleanup),
            content_type='application/zip',
            as_attachment=True,
            filename=f'{folder.folder_name}.zip',
        )
