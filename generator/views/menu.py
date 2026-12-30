import json

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.db.models import Q
from rest_framework import exceptions, status
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import Permission
from chakra_backend.api_errors import lookup, required_id
from filemanager.utils.folder import folder_is_hindi, get_folder_from_path
from generator.constants import CACHE_HINDI_MENU_CREATION_TIMEOUT
from generator.models import Menu, XMLPage
from generator.permissions import MenuPermission
from generator.serializers.menu import MenuDetailSerializer, MenuListSerializer
from generator.tasks import create_hindi_menu
from generator.utils.menu import read_menu


class MenuViewSet(ModelViewSet):
    serializer_class = MenuDetailSerializer
    permission_classes = (MenuPermission,)
    queryset = Menu.objects.all()
    http_method_names = ['get', 'put']

    def retrieve(self, request, pk):
        menu = lookup(Menu, pk)

        self.check_object_permissions(request, menu)

        data = MenuDetailSerializer(menu).data
        data['menu'] = read_menu(data['menu'])

        return Response(data=data, status=status.HTTP_200_OK)

    def update(self, request, pk):
        menu = request.data.get('menu', None)
        if menu is None:
            raise exceptions.ValidationError('Menu not given')

        menu = json.dumps(menu)
        instance = lookup(Menu, pk)

        self.check_object_permissions(request, instance)

        is_hindi_folder = folder_is_hindi(instance.folder)

        serializer = MenuDetailSerializer(data={'menu': menu}, instance=instance)
        serializer.is_valid(raise_exception=True)
        menu_updated = serializer.validated_data
        response = {'id': pk, 'menu': read_menu(menu_updated.get('menu'))}

        hindi_menu_exists = False
        if not is_hindi_folder:
            hindi_folder = get_folder_from_path(instance.folder.path, True)
            hindi_menu_exists = Menu.objects.filter(folder=hindi_folder).exists()

        if not hindi_menu_exists and not is_hindi_folder and not cache.get(hindi_folder.id):
            task = create_hindi_menu.delay(**{'instance': menu_updated, 'hindi_folder': hindi_folder.id})
            cache.set(hindi_folder.id, task.id, CACHE_HINDI_MENU_CREATION_TIMEOUT)

        serializer.save()
        return Response(response, status=status.HTTP_200_OK)

    def list(self, request):
        """
        List API to return the List of Menus accessible
        to the User.
        :param: request - Request to be server
        :return: List of Menus
        """
        user = request.user
        ct_folder = ContentType.objects.get(model='folder')
        folder_permissions = Permission.objects.filter(
            Q(user=user) & Q(content_type=ct_folder) & Q(role=NODE_MAINTAINER)
        )
        if user.is_chakra_admin:
            menus = Menu.objects.all()
        else:
            menus = Menu.objects.filter(folder__id__in=folder_permissions.values_list('object_id', flat=True))
        return Response(MenuListSerializer(menus, many=True).data, status=status.HTTP_200_OK)

    @action(detail=False, methods=['get'], url_path='core', url_name='core', permission_classes=[IsAuthenticated])
    def get_menu(self, request):
        """
        parameter : /generator/menu/core/?xml_page={xml_page_id}
        Returns menu corresponding to given xml_page
        {
          "menu": [
              {
                  "Main-Key" : {
                      "link" : "#",
                      "sub_menu" : [
                          {..}, {..}
                      ]
                  }
              },
              {

              },
              .
              .
              .
          ]
        }
        """
        xml_page_id = request.GET.get('xml_page', None)
        if xml_page_id is None:
            raise exceptions.ValidationError('Missing parameter xml Page ID')

        xml_obj = lookup(XMLPage, required_id(xml_page_id, 'xml_page'))

        menu = xml_obj.get_menu_for_page
        if menu is None:
            raise exceptions.NotFound('Menu not found')
        data = MenuDetailSerializer(menu).data
        menu = read_menu(data['menu'])
        data['menu'] = json.dumps(menu)
        return Response(data, status=status.HTTP_200_OK)
