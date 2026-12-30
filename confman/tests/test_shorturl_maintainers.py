from unittest import mock

from django.contrib.contenttypes.models import ContentType
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from confman.constants import (
    APPROVED_STATUS,
    DECLINED_STATUS,
    FACULTY_SHORT_URL,
    FOLDER_SHORT_URL,
    IITR_SHORTNAME,
    PENDING_STATUS,
)
from confman.models import Shorturl, Subdomain
from confman.tests.test_decline_after_approval import use_temporary_root
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage


@mock.patch('confman.views.shorturl.ShorturlViewSet.generate_email_template')
@mock.patch('confman.views.shorturl._send_mail')
class ShorturlMaintainerTests(APITestCase):
    """Who may edit and delete a short URL, whatever its approval status."""

    def setUp(self):
        use_temporary_root(self)
        regenerate = mock.patch('confman.signals.short_url.create_shorturl_configuration.delay')
        regenerate.start()
        self.addCleanup(regenerate.stop)
        xml = Folder.objects.create(folder_name='XML')
        departments = Folder.objects.create(folder_name='Departments', parent=xml)
        self.folder = Folder.objects.create(folder_name='CSE', parent=departments)
        html = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='HTML'))
        self.page = XMLPage.objects.create(
            title='HOD',
            file=create_file(parent_folder=self.folder, file_name='hod.xml'),
            page=Page.objects.create(file=create_file(parent_folder=html, file_name='hod.html')),
        )
        # Saving a whole short URL adds the institute's own domain, which every install has.
        with mock.patch('confman.models.subdomain.create_subdomain_configuration'):
            Subdomain.objects.create(folder=xml, shortname=IITR_SHORTNAME, approval_status=APPROVED_STATUS)
        self.shorturl = self.short('cse-hod', self.page, FACULTY_SHORT_URL)
        self.page_maintainer = self.user('page', PAGE_MAINTAINER, self.page)
        self.node_maintainer = self.user('node', NODE_MAINTAINER, departments)
        self.outsider = self.user('outsider')
        # A failure is asserted on the response, not raised into the test.
        self.client.raise_request_exception = False

    def short(self, name, target, url_type, approval_status=APPROVED_STATUS):
        return Shorturl.objects.create(
            content_type=ContentType.objects.get_for_model(target),
            object_id=target.pk,
            shorturl=name,
            url_type=url_type,
            approval_status=approval_status,
        )

    def user(self, name, role=None, on=None, **flags):
        user = ChakraUser.objects.create(username=name, email=f'{name}@iitr.ac.in', **flags)
        if role:
            Permission.objects.create(
                user=user, role=role, content_type=ContentType.objects.get_for_model(on), object_id=on.pk
            )
        return user

    def request(self, method, user, data=None, shorturl=None):
        self.client.force_authenticate(user=user)
        pk = (shorturl or self.shorturl).pk
        return getattr(self.client, method)(f'/confman/shorturls/{pk}/', data, format='json')

    def row(self, shorturl=None):
        shorturl = shorturl or self.shorturl
        shorturl.refresh_from_db()
        return shorturl.shorturl, shorturl.approval_status

    def test_page_and_node_maintainers_rename_a_short_url_of_their_page(self, *_mocks):
        for user, name in ((self.page_maintainer, 'cse-head'), (self.node_maintainer, 'cse-chair')):
            with self.subTest(user=user.username):
                response = self.request('patch', user, {'shorturl': name})

                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.row(), (name, PENDING_STATUS))

    def test_a_user_with_no_rights_on_the_page_is_refused(self, *_mocks):
        for method, data in (('patch', {'shorturl': 'cse-head'}), ('put', {'shorturl': 'cse-head'}), ('delete', None)):
            with self.subTest(method=method):
                self.assertEqual(self.request(method, self.outsider, data).status_code, 403)
                self.assertEqual(self.row(), ('cse-hod', APPROVED_STATUS))

    def test_a_short_url_is_edited_whatever_its_status(self, *_mocks):
        data = {'shorturl': 'cse-hod', 'url_type': FACULTY_SHORT_URL, 'object_id': self.page.pk, 'subdomains': []}
        for approval_status in (APPROVED_STATUS, DECLINED_STATUS, PENDING_STATUS):
            Shorturl.objects.filter(pk=self.shorturl.pk).update(approval_status=approval_status)
            for method, body in (
                ('patch', {'rejection_reason': 'typo'}),
                ('patch', {'shorturl': 'cse-hod'}),
                ('put', data),
            ):
                with self.subTest(approval_status=approval_status, method=method, body=body):
                    self.assertEqual(self.request(method, self.page_maintainer, body).status_code, 200)

    def test_a_maintainer_cannot_set_the_approval_status(self, *_mocks):
        for was in (DECLINED_STATUS, PENDING_STATUS):
            Shorturl.objects.filter(pk=self.shorturl.pk).update(approval_status=was)
            for body in (
                {'approval_status': APPROVED_STATUS},
                {'approval_status': APPROVED_STATUS, 'shorturl': 'cse-hod'},
            ):
                with self.subTest(was=was, body=body):
                    response = self.request('patch', self.page_maintainer, body)

                    self.assertEqual(response.status_code, 200)
                    self.assertEqual(response.data['approval_status'], was)
                    self.assertEqual(self.row(), ('cse-hod', was))

    def test_a_rename_with_an_approval_status_still_waits_for_a_conf_admin(self, *_mocks):
        body = {'shorturl': 'cse-head', 'approval_status': APPROVED_STATUS}

        self.assertEqual(self.request('patch', self.page_maintainer, body).status_code, 200)
        self.assertEqual(self.row(), ('cse-head', PENDING_STATUS))

    def test_a_maintainer_cannot_point_a_short_url_at_something_else(self, *_mocks):
        other = XMLPage.objects.create(title='Dean', file=create_file(parent_folder=self.folder, file_name='dean.xml'))
        with mock.patch('confman.models.subdomain.create_subdomain_configuration'):
            cse = Subdomain.objects.create(folder=self.folder, shortname='cse', approval_status=APPROVED_STATUS)
        for body in (
            {'object_id': other.pk},
            {'url_type': FOLDER_SHORT_URL, 'object_id': self.folder.pk},
            {'subdomains': [{'id': cse.pk, 'subdomain': 'cse.iitr.ac.in'}]},
        ):
            with self.subTest(body=body):
                self.assertEqual(self.request('patch', self.page_maintainer, body).status_code, 200)

                self.shorturl.refresh_from_db()
                self.assertEqual(self.shorturl.content_object, self.page)
                self.assertEqual(self.shorturl.url_type, FACULTY_SHORT_URL)
                self.assertFalse(self.shorturl.subdomains.exists())
                self.assertEqual(self.shorturl.approval_status, APPROVED_STATUS)

    def test_a_folder_short_url_is_edited_by_a_maintainer_of_the_folder(self, *_mocks):
        shorturl = self.short('cse', self.folder, FOLDER_SHORT_URL)
        note = {'rejection_reason': 'typo'}

        self.assertEqual(self.request('patch', self.outsider, note, shorturl).status_code, 403)
        self.assertEqual(self.request('patch', self.page_maintainer, note, shorturl).status_code, 403)
        self.assertEqual(self.request('patch', self.node_maintainer, note, shorturl).status_code, 200)

    def test_a_short_url_that_points_at_nothing_is_left_to_chakra_admins(self, *_mocks):
        Shorturl.objects.filter(pk=self.shorturl.pk).update(object_id=None, content_type=None)

        self.assertEqual(self.request('patch', self.page_maintainer, {'shorturl': 'cse-head'}).status_code, 403)
        self.assertEqual(self.request('delete', self.user('admin', is_chakra_admin=True)).status_code, 204)

    def test_maintainers_and_conf_admins_delete_a_short_url(self, *_mocks):
        users = (self.page_maintainer, self.node_maintainer, self.user('conf', is_conf_admin=True))
        for user in users:
            with self.subTest(user=user.username):
                shorturl = self.short(f'by-{user.username}', self.page, FACULTY_SHORT_URL)

                self.assertEqual(self.request('delete', user, shorturl=shorturl).status_code, 204)
                self.assertFalse(Shorturl.objects.filter(pk=shorturl.pk).exists())

    def test_a_short_url_that_does_not_exist_is_not_found(self, *_mocks):
        self.client.force_authenticate(user=self.page_maintainer)
        for method in ('patch', 'put', 'delete'):
            with self.subTest(method=method):
                response = getattr(self.client, method)('/confman/shorturls/999999/', {'shorturl': 'x'}, format='json')

                self.assertEqual(response.status_code, 404)

    def test_the_list_still_holds_only_pending_requests(self, *_mocks):
        pending = self.short('cse-new', self.page, FACULTY_SHORT_URL, approval_status=PENDING_STATUS)
        self.client.force_authenticate(user=self.user('conf', is_conf_admin=True))

        response = self.client.get('/confman/shorturls/')

        self.assertEqual([listed['id'] for listed in response.data], [pending.pk])
