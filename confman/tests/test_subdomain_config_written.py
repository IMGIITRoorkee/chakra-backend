import os
from unittest import mock

from django.db import DatabaseError
from django.test import TestCase

from chakra_auth.models import ChakraUser
from confman import config_defaults
from confman.constants import APPROVED_STATUS, PENDING_STATUS
from confman.models import Subdomain
from confman.tests.test_decline_after_approval import use_temporary_root
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage


@mock.patch('confman.views.subdomain.SubdomainViewset.generate_email_template')
@mock.patch('confman.views.subdomain._send_mail')
class SubdomainConfigWrittenTests(TestCase):
    """Approving writes the config from the template in the repo, or says that it couldn't."""

    def setUp(self):
        root = use_temporary_root(self)
        self.subdomain_dir = os.path.join(root, 'subdomains')
        self.shorturl_dir = os.path.join(root, 'shorturls')
        os.makedirs(self.shorturl_dir)
        self.use(SUBDOMAIN_DIR=self.subdomain_dir, SHORT_URL_DIR=self.shorturl_dir)
        self.folder = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='XML'))
        self.client.force_login(
            ChakraUser.objects.create(username='admin', email='admin@iitr.ac.in', is_conf_admin=True)
        )

    def use(self, **settings):
        for name, value in settings.items():
            patcher = mock.patch(f'confman.signals.subdomain.{name}', value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def conf(self, shortname, directory=None):
        return os.path.join(directory or self.subdomain_dir, f'{shortname}.conf')

    def pending(self, shortname='cse', **fields):
        return Subdomain.objects.create(
            folder=self.folder, shortname=shortname, approval_status=PENDING_STATUS, **fields
        )

    def approve(self, subdomain):
        response = self.client.get(f'/confman/subdomains/{subdomain.pk}/approve/')
        subdomain.refresh_from_db()
        return response

    def renamed(self):
        """An approved subdomain cse, with its configs, asked to become cs."""
        subdomain = Subdomain.objects.create(folder=self.folder, shortname='cse', approval_status=APPROVED_STATUS)
        with open(self.conf('cse', self.shorturl_dir), 'w') as handle:
            handle.write('location = "/cse-hod" {}\n')
        Subdomain.objects.filter(pk=subdomain.pk).update(
            shortname='cs', prev_shortname='cse', approval_status=PENDING_STATUS
        )
        return subdomain

    def test_the_default_template_is_in_the_repo(self, *_mocks):
        self.assertTrue(os.path.isfile(config_defaults.SUBDOMAIN_TEMPLATE), config_defaults.SUBDOMAIN_TEMPLATE)

    def test_the_templates_turn_ssl_on_with_listen_only(self, *_mocks):
        # nginx 1.25.1 removed the `ssl on;` directive and refuses a config that has it.
        folder = os.path.dirname(config_defaults.SUBDOMAIN_TEMPLATE)
        for name in ('subdomain_template.txt', 'josh-subdomain_template.txt'):
            with self.subTest(template=name), open(os.path.join(folder, name)) as handle:
                template = handle.read()
                self.assertNotIn('ssl on;', template)
                self.assertIn('listen      443 ssl;', template)

    def test_approving_writes_the_config_from_the_template_in_the_repo(self, send_mail, _template):
        self.use(SUBDOMAIN_TEMPLATE=config_defaults.SUBDOMAIN_TEMPLATE, BASE_WEBSITE_PATH='/website/')
        subdomain = self.pending()

        response = self.approve(subdomain)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(subdomain.approval_status, APPROVED_STATUS)
        with open(self.conf('cse')) as handle:
            written = handle.read()
        self.assertIn('server_name .cse.iitr.ac.in;', written)
        self.assertIn("root '/website/CSE';", written)
        self.assertIn('zone=cse_zone:16m', written)
        self.assertIn("index 'index.html';", written)
        self.assertIn('include conf.d/includes/cse[.]conf;', written)
        self.assertNotIn('department-faculty-shorturls', written)
        self.assertNotIn('$', written.replace('$binary_remote_addr', ''))
        send_mail.delay.assert_called_once()

    def test_a_home_page_with_a_space_in_its_name_is_one_file_for_nginx(self, send_mail, _template):
        self.use(SUBDOMAIN_TEMPLATE=config_defaults.SUBDOMAIN_TEMPLATE)
        html = Folder.objects.create(folder_name='CSE', parent=Folder.objects.create(folder_name='HTML'))
        page = XMLPage.objects.create(
            title='Home Page',
            file=create_file(self.folder, 'Home Page.xml'),
            page=Page.objects.create(file=create_file(html, 'Home Page.html')),
        )
        subdomain = self.pending(homepage=page)

        self.assertEqual(self.approve(subdomain).status_code, 200)

        with open(self.conf('cse')) as handle:
            self.assertIn("index 'Home Page.html';", handle.read())

    def test_an_unpublished_home_page_falls_back_to_index(self, send_mail, _template):
        self.use(SUBDOMAIN_TEMPLATE=config_defaults.SUBDOMAIN_TEMPLATE)
        page = XMLPage.objects.create(title='Home', draft_file=create_file(self.folder, 'Home.xml.draft'))

        self.assertEqual(self.approve(self.pending(homepage=page)).status_code, 200)

        with open(self.conf('cse')) as handle:
            self.assertIn("index 'index.html';", handle.read())

    def test_a_database_error_does_not_swap_the_home_page_for_index(self, send_mail, _template):
        self.use(SUBDOMAIN_TEMPLATE=config_defaults.SUBDOMAIN_TEMPLATE)
        page = XMLPage.objects.create(title='Home', draft_file=create_file(self.folder, 'Home.xml.draft'))
        subdomain = self.pending(homepage=page)

        with mock.patch.object(XMLPage, 'page', new_callable=mock.PropertyMock, side_effect=DatabaseError('lost')):
            with self.assertRaises(DatabaseError):
                self.approve(subdomain)

        subdomain.refresh_from_db()
        self.assertEqual(subdomain.approval_status, PENDING_STATUS)
        self.assertFalse(os.path.exists(self.conf('cse')))

    def test_an_approval_that_cannot_read_the_template_is_reported(self, send_mail, _template):
        self.use(SUBDOMAIN_TEMPLATE=os.path.join(self.subdomain_dir, 'missing_template.txt'))
        subdomain = self.pending()

        response = self.approve(subdomain)

        self.assertEqual(response.status_code, 500)
        self.assertIn('missing_template.txt could not be read', response.json()['error'])
        self.assertEqual(subdomain.approval_status, PENDING_STATUS)
        self.assertFalse(os.path.exists(self.conf('cse')))
        send_mail.delay.assert_not_called()

    def test_an_approval_that_cannot_write_the_config_is_reported(self, send_mail, _template):
        # A file where the config folder should be: the folder can't be made, nor a file put in it.
        with open(self.subdomain_dir, 'w') as handle:
            handle.write('not a folder')
        subdomain = self.pending()

        response = self.approve(subdomain)

        self.assertEqual(response.status_code, 500)
        self.assertIn('cse.conf could not be written', response.json()['error'])
        self.assertEqual(subdomain.approval_status, PENDING_STATUS)
        send_mail.delay.assert_not_called()

    def test_a_rename_that_cannot_be_written_keeps_the_old_config(self, send_mail, _template):
        subdomain = self.renamed()
        self.use(SUBDOMAIN_TEMPLATE=os.path.join(self.subdomain_dir, 'missing_template.txt'))

        response = self.approve(subdomain)

        self.assertEqual(response.status_code, 500)
        self.assertEqual(subdomain.approval_status, PENDING_STATUS)
        self.assertTrue(os.path.exists(self.conf('cse')))
        self.assertTrue(os.path.exists(self.conf('cse', self.shorturl_dir)))
        self.assertFalse(os.path.exists(self.conf('cs')))

    def test_an_edit_whose_write_fails_leaves_the_working_config_as_it_was(self, send_mail, _template):
        self.use(SUBDOMAIN_TEMPLATE=config_defaults.SUBDOMAIN_TEMPLATE)
        subdomain = self.pending()
        self.assertEqual(self.approve(subdomain).status_code, 200)
        with open(self.conf('cse')) as handle:
            working = handle.read()
        self.assertIn('server_name .cse.iitr.ac.in;', working)

        self.client.force_login(
            ChakraUser.objects.create(username='chakra', email='chakra@iitr.ac.in', is_chakra_admin=True)
        )
        with mock.patch('confman.signals.subdomain.os.replace', side_effect=OSError('disk full')):
            with self.assertLogs('confman.signals.subdomain', level='ERROR'):
                response = self.client.patch(
                    f'/confman/subdomains/{subdomain.pk}/',
                    {'rejection_reason': 'note'},
                    content_type='application/json',
                )

        self.assertEqual(response.status_code, 500)
        with open(self.conf('cse')) as handle:
            self.assertEqual(handle.read(), working)
        self.assertEqual(os.listdir(self.subdomain_dir), ['cse.conf'])

    def test_a_rename_that_is_written_replaces_the_old_config(self, send_mail, _template):
        subdomain = self.renamed()

        response = self.approve(subdomain)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(os.listdir(self.subdomain_dir)), ['cs.conf'])
        self.assertEqual(sorted(os.listdir(self.shorturl_dir)), ['cs.conf'])

    def test_an_update_that_cannot_write_the_config_changes_nothing(self, *_mocks):
        subdomain = Subdomain.objects.create(folder=self.folder, shortname='cse', approval_status=APPROVED_STATUS)
        self.use(SUBDOMAIN_TEMPLATE=os.path.join(self.subdomain_dir, 'missing_template.txt'))
        self.client.force_login(
            ChakraUser.objects.create(username='chakra', email='chakra@iitr.ac.in', is_chakra_admin=True)
        )

        response = self.client.patch(
            f'/confman/subdomains/{subdomain.pk}/', {'rejection_reason': 'note'}, content_type='application/json'
        )

        self.assertEqual(response.status_code, 500)
        self.assertIn('Nothing was changed', response.json()['error'])
        subdomain.refresh_from_db()
        self.assertIsNone(subdomain.rejection_reason)
