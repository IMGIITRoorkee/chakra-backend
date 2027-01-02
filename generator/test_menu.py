import json
import shutil
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Menu, XMLPage
from generator.tasks import create_hindi_menu

DAM_TOOLS = {'link': '#', 'hidden': 'False', 'sub_menu': [{'Chat': {'link': 'https://iitr.ac.in/chat'}}]}


def tab(title, link='#', hidden='False', sub_menu=None):
    return {title: {'link': link, 'hidden': hidden, 'sub_menu': sub_menu or []}}


class MenuUpdateTests(APITestCase):
    def setUp(self):
        xml = Folder.objects.create(folder_name='XML')
        self.addCleanup(shutil.rmtree, xml.path, ignore_errors=True)
        self.folder = Folder.objects.create(folder_name='ICED', parent=xml)
        hindi = Folder.objects.create(folder_name='Hindi', parent=xml)
        self.hindi_folder = Folder.objects.create(folder_name='ICED', parent=hindi)
        self.initial = [tab('Home'), {'Dam Chat': DAM_TOOLS}]
        self.menu = Menu.objects.create(folder=self.folder, menu=json.dumps(self.initial))
        self.hindi_menu = Menu.objects.create(folder=self.hindi_folder, menu=json.dumps([tab('होम')]))
        self.maintainer = self.create_maintainer('maintainer', self.folder)
        self.client.force_authenticate(self.maintainer)

    def create_maintainer(self, username, folder):
        user = ChakraUser.objects.create_user(username=username, password='x')
        Permission.objects.create(
            user=user,
            role=NODE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(Folder),
            object_id=folder.pk,
        )
        return user

    def put(self, tabs):
        return self.client.put(f'/generator/menu/{self.menu.pk}/', {'menu': tabs}, format='json')

    def saved(self):
        self.menu.refresh_from_db()
        return json.loads(self.menu.menu)

    def assert_saved(self, tabs):
        response = self.put(tabs)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.data)
        self.assertEqual(response.data['menu'], tabs)
        self.assertEqual(self.saved(), tabs)

    def assert_rejected(self, tabs, message):
        response = self.put(tabs)
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(response.data['code'], 'validation_error')
        self.assertIn(message, response.data['msg'])
        self.assertIn(message, response.json()['menu'][0])
        self.assertEqual(self.saved(), self.initial)

    def test_duplicate_tab_reason_is_available_to_the_menu_editor(self):
        response = self.put([tab('Home'), tab('Home')])
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        data = response.json()
        self.assertEqual(data['menu'][0], 'There are two tabs named "Home"')
        self.assertEqual(data['msg'], f'menu: {data["menu"][0]}')
        self.assertEqual(data['code'], 'validation_error')
        self.assertEqual(self.saved(), self.initial)

    def test_rename_a_tab_keeps_its_sub_menu(self):
        self.assert_saved([tab('Home'), {'Tools': DAM_TOOLS}])

    def test_add_a_tab(self):
        self.assert_saved([tab('Home'), tab('Talks & Seminars', 'https://ph.iitr.ac.in/'), {'Dam Chat': DAM_TOOLS}])

    def test_reorder_tabs(self):
        self.assert_saved(self.initial[::-1])

    def test_delete_a_tab(self):
        self.assert_saved([tab('Home')])

    def test_edit_inside_a_tab(self):
        self.assert_saved([tab('Home', sub_menu=[{'News': {'link': '#'}}]), {'Dam Chat': DAM_TOOLS}])

    def test_missing_hidden_and_sub_menu_are_filled_in(self):
        response = self.put([{'Home': {'link': '#'}}])
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(self.saved(), [tab('Home')])

    def test_bad_tabs_are_rejected_and_nothing_is_saved(self):
        cases = [
            ('Home', 'list of tabs'),
            ([{'Home': {'link': '#'}, 'About': {'link': '#'}}], 'list of tabs'),
            ([tab('  ')], 'cannot be empty'),
            ([tab('Home'), tab('Home ')], 'two tabs named "Home"'),
            ([{'Home': '#'}], 'needs a link'),
            ([{'Home': {'hidden': 'False'}}], 'needs a link'),
            ([tab('Home', hidden='no')], 'hidden'),
            ([{'Home': {'link': '#', 'sub_menu': {}}}], 'sub menu'),
        ]
        for tabs, message in cases:
            with self.subTest(tabs=tabs):
                self.assert_rejected(tabs, message)

    def test_saved_menu_can_be_opened_again(self):
        self.put([tab('Tools', "https://iitr.ac.in/?a='b'&c=1")])
        response = self.client.get(f'/generator/menu/{self.menu.pk}/')
        self.assertEqual(response.data['menu'], [tab('Tools', "https://iitr.ac.in/?a='b'&c=1")])

    def test_other_maintainers_cannot_change_tabs(self):
        self.client.force_authenticate(self.create_maintainer('other', self.hindi_folder))
        self.assertEqual(self.put([tab('Home')]).status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.saved(), self.initial)

    def test_renaming_a_tab_leaves_an_existing_hindi_menu_alone(self):
        with patch('generator.views.menu.create_hindi_menu.delay') as create_hindi_menu:
            self.put([tab('Start'), {'Dam Chat': DAM_TOOLS}])
        create_hindi_menu.assert_not_called()
        self.hindi_menu.refresh_from_db()
        self.assertEqual(json.loads(self.hindi_menu.menu), [tab('होम')])

    def test_true_false_and_null_in_a_sub_menu_are_saved_and_read_back(self):
        people = {'People': {'link': '/p', 'new_tab': True, 'pinned': False, 'note': None}}
        tabs = [tab('Home', sub_menu=[people])]
        self.assert_saved(tabs)

        response = self.client.get(f'/generator/menu/{self.menu.pk}/')
        self.assertEqual(response.data['menu'], tabs)

        page = XMLPage.objects.create(title='index', file=create_file(self.folder, 'index.xml'))
        response = self.client.get(f'/generator/menu/core/?xml_page={page.pk}')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(json.loads(response.data['menu']), tabs)

    def test_hindi_menu_is_made_from_a_menu_with_true_in_it(self):
        self.hindi_menu.delete()
        people = {'People': {'link': '/p', 'new_tab': True}}
        with patch('generator.models.menu.to_hindi', side_effect=str.upper):
            create_hindi_menu({'menu': json.dumps([tab('Home', sub_menu=[people])])}, hindi_folder=self.hindi_folder.pk)
        made = Menu.objects.get(folder=self.hindi_folder)
        self.assertEqual(json.loads(made.menu), [tab('HOME', sub_menu=[{'PEOPLE': {'link': '/p'}}])])

    def test_menu_stored_as_a_python_literal_is_still_read(self):
        Menu.objects.filter(pk=self.menu.pk).update(menu=str(self.initial))
        response = self.client.get(f'/generator/menu/{self.menu.pk}/')
        self.assertEqual(response.data['menu'], self.initial)

    def test_bad_sub_menu_items_are_rejected_and_nothing_is_saved(self):
        cases = [
            (['People'], 'list of items'),
            ([{'People': {'link': '/p'}, 'Labs': {'link': '/l'}}], 'list of items'),
            ([{' ': {'link': '/p'}}], 'has no name'),
            ([{'People': '/p'}], 'needs a link'),
            ([{'People': {'link': None}}], 'needs a link'),
            ([{'People': {'link': '/p', 'hidden': True}}], 'hidden'),
            ([{'People': {'link': '/p', 'sub_menu': None}}], 'sub menu'),
            ([{'People': {'link': '/p', 'sub_menu': [{'Staff': {'link': False}}]}}], 'needs a link'),
        ]
        for sub_menu, message in cases:
            with self.subTest(sub_menu=sub_menu):
                self.assert_rejected([tab('Home', sub_menu=sub_menu)], message)
