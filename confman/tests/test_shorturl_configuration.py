import os
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.test import TestCase

from chakra_backend.testing import TemporaryRootMixin
from confman.constants import APPROVED_STATUS, FACULTY_SHORT_URL
from confman.models import Shorturl, Subdomain
from confman.signals.short_url import create_shorturl_configuration
from filemanager.models import File, Folder
from generator.models import Page, XMLPage

REJECTED_VALUES = (
    'two words',
    'semi;colon',
    'double"quote',
    "single'quote",
    'open{brace',
    'line\nbreak',
    'tail\n',
    '',
    '/lead',
    'a/../b',
)
ACCEPTED_VALUES = (
    '~AB/name',
    'dept.name',
    'cse/emp-101_a',
    'pages/People+Faculty+A_B.html',
    'https://example.org/~AB/x',
)


class ShorturlConfigurationTests(TemporaryRootMixin, TestCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch('confman.signals.short_url.SHORT_URL_DIR', self.personal_root)
        patcher.start()
        self.addCleanup(patcher.stop)
        delay = mock.patch.object(create_shorturl_configuration, 'delay')
        delay.start()
        self.addCleanup(delay.stop)

        self.folder = Folder.objects.create(folder_name='Dept')
        self.published = self.make_page('published.xml', 'dept-published', publish=True)
        self.unpublished = self.make_page('unpublished.xml', 'dept-unpublished', publish=False)
        with mock.patch('confman.models.subdomain.create_subdomain_configuration'):
            self.subdomain = Subdomain.objects.create(
                folder=self.folder,
                shortname='dept',
                homepage=self.published,
                approval_status=APPROVED_STATUS,
                requesting_person=None,
            )
        for page in (self.published, self.unpublished):
            self.subdomain.subdomain_shorturls.add(*page.shorturl.all())

    def make_file(self, name):
        file = File(file_name=name, folder=self.folder)
        file.upload.save(name, ContentFile(b'<page/>'), save=False)
        file.save(overide=True)
        return file

    def make_page(self, name, shorturl, publish):
        page = XMLPage.objects.create(title=name, file=self.make_file(name))
        if publish:
            page.page = Page.objects.create(file=self.make_file(name.replace('.xml', '.html')))
            page.save()
        Shorturl.objects.create(
            object_id=page.pk,
            content_type=ContentType.objects.get_for_model(XMLPage),
            url_type=FACULTY_SHORT_URL,
            shorturl=shorturl,
            approval_status=APPROVED_STATUS,
        )
        return page

    def test_unpublished_page_is_skipped(self):
        create_shorturl_configuration()
        with open(os.path.join(self.personal_root, 'dept.conf')) as f:
            configuration = f.read()
        self.assertIn('dept-published', configuration)
        self.assertNotIn('dept-unpublished', configuration)

    def add_page(self):
        other = self.make_page('other.xml', 'dept-other', publish=True)
        self.subdomain.subdomain_shorturls.add(*other.shorturl.all())
        return other

    def read_configuration(self):
        with self.assertLogs('confman.signals.short_url', level='WARNING'):
            create_shorturl_configuration()
        with open(os.path.join(self.personal_root, 'dept.conf')) as f:
            return f.read()

    def test_shorturl_outside_supported_format_is_skipped(self):
        other = self.add_page()
        for value in REJECTED_VALUES:
            with self.subTest(value=value):
                other.shorturl.update(shorturl=value)
                configuration = self.read_configuration()
                self.assertIn('dept-published', configuration)
                self.assertEqual(configuration.count('alias'), 1)

    def test_page_path_with_unsupported_character_is_skipped(self):
        other = self.add_page()
        for name in ('double"quote', "single'quote", 'semi;colon', 'open{brace', 'close}brace', 'line\nbreak', 'a$b'):
            with self.subTest(name=name):
                File.objects.filter(pk=other.page.file.pk).update(file_name=name)
                configuration = self.read_configuration()
                self.assertIn('dept-published', configuration)
                self.assertNotIn('dept-other', configuration)

    def test_page_path_with_a_space_is_kept(self):
        other = self.add_page()
        File.objects.filter(pk=other.page.file.pk).update(file_name='two words.html')
        create_shorturl_configuration()
        with open(os.path.join(self.personal_root, 'dept.conf')) as f:
            self.assertIn("two words.html'", f.read())

    def test_shorturl_in_supported_format_is_written(self):
        other = self.add_page()
        for value in ACCEPTED_VALUES:
            with self.subTest(value=value):
                other.shorturl.update(shorturl=value)
                create_shorturl_configuration()
                with open(os.path.join(self.personal_root, 'dept.conf')) as f:
                    self.assertIn(f'location = "/{value}" {{', f.read())
