from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage

EXTRA_PAGES = 5


class NodeViewTests(TemporaryRootMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.admin = ChakraUser.objects.create_user(username='admin', password='x', is_chakra_admin=True)
        self.maintainer = ChakraUser.objects.create_user(username='maintainer', password='x')
        self.page_maintainer = ChakraUser.objects.create_user(username='page_maintainer', password='x')
        xml = Folder.objects.create(folder_name='XML')
        html = Folder.objects.create(folder_name='HTML')
        dept = Folder.objects.create(
            folder_name='CSE', parent=Folder.objects.create(folder_name='Departments', parent=xml)
        )
        self.node = Folder.objects.create(folder_name='Labs', parent=dept)
        self.html_node = Folder.objects.create(
            folder_name='Labs',
            parent=Folder.objects.create(
                folder_name='CSE', parent=Folder.objects.create(folder_name='Departments', parent=html)
            ),
        )
        self.child = Folder.objects.create(folder_name='Robotics', parent=self.node)
        Folder.objects.create(folder_name='Private', parent=self.node)
        ct_folder = ContentType.objects.get_for_model(Folder)
        Permission.objects.create(user=self.maintainer, role=NODE_MAINTAINER, content_type=ct_folder, object_id=dept.pk)
        Permission.objects.create(
            user=self.page_maintainer, role=NODE_MAINTAINER, content_type=ct_folder, object_id=self.child.pk
        )
        self.published = self.add_page('published', published=True, draft=False)
        self.edited = self.add_page('edited', published=True, draft=True)
        self.draft_only = self.add_page('draft-only', published=False, draft=True)
        Permission.objects.create(
            user=self.page_maintainer,
            role=PAGE_MAINTAINER,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=self.edited.pk,
        )

    def add_page(self, name, published, draft):
        file = create_file(parent_folder=self.node, file_name=f'{name}.xml') if published else None
        draft_file = create_file(parent_folder=self.node, file_name=f'{name}.xml.draft') if draft else None
        page = Page.objects.create(file=create_file(parent_folder=self.html_node, file_name=f'{name}.html'))
        return XMLPage.objects.create(title=name, file=file, draft_file=draft_file, page=page if published else None)

    def get_node(self, user):
        self.client.force_authenticate(user=user)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(f'/generator/node/{self.node.pk}/')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data, len(queries)

    def queries_added_by_pages(self, user):
        _, before = self.get_node(user)
        for i in range(EXTRA_PAGES):
            self.add_page(f'extra-{i}', published=True, draft=bool(i % 2))
        _, after = self.get_node(user)
        return after - before

    def pages_by_title(self, data):
        return {page['title']: page for page in data['pages']}

    def test_admin_sees_every_page_with_its_state(self):
        data, _ = self.get_node(self.admin)
        pages = self.pages_by_title(data)
        self.assertEqual(set(pages), {'published', 'edited', 'draft-only'})
        self.assertEqual(pages['published']['status'], 'published')
        self.assertEqual(pages['edited']['status'], 'draft')
        self.assertEqual(pages['draft-only']['status'], 'draft')
        self.assertEqual(
            pages['published']['link'], f'{settings.IITR_BASE_WEBSITE}/Departments/CSE/Labs/published.html'
        )
        self.assertIsNone(pages['draft-only']['link'])
        self.assertTrue(all(page['parent_folder_id'] == self.node.pk for page in pages.values()))
        self.assertTrue(all(page['can_duplicate'] for page in pages.values()))
        self.assertEqual({f['folder_name'] for f in data['folders']}, {'Robotics', 'Private'})

    def test_node_maintainer_inherits_every_page_and_folder(self):
        data, _ = self.get_node(self.maintainer)
        pages = self.pages_by_title(data)
        self.assertEqual(set(pages), {'published', 'edited', 'draft-only'})
        self.assertTrue(all(page['can_duplicate'] for page in pages.values()))
        self.assertEqual({f['folder_name'] for f in data['folders']}, {'Robotics', 'Private'})

    def test_page_maintainer_sees_only_granted_pages_and_folders(self):
        data, _ = self.get_node(self.page_maintainer)
        pages = self.pages_by_title(data)
        self.assertEqual(set(pages), {'edited'})
        self.assertFalse(pages['edited']['can_duplicate'])
        self.assertEqual([f['folder_name'] for f in data['folders']], ['Robotics'])

    def test_admin_query_count_does_not_grow_with_pages(self):
        self.assertEqual(self.queries_added_by_pages(self.admin), 0)

    def test_node_maintainer_pays_at_most_two_queries_per_page(self):
        self.assertLessEqual(self.queries_added_by_pages(self.maintainer), 2 * EXTRA_PAGES)

    def test_page_with_a_draft_in_another_folder_keeps_that_folder(self):
        page = self.add_page('split', published=True, draft=False)
        page.draft_file = create_file(parent_folder=self.child, file_name='split.xml.draft')
        page.save()
        data, _ = self.get_node(self.admin)
        self.assertEqual(self.pages_by_title(data)['split']['parent_folder_id'], self.child.pk)
