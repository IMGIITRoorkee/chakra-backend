import os
import shutil
from hashlib import sha256
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.test import override_settings
from rest_framework.test import APITestCase

from chakra_auth.constants import NODE_MAINTAINER, PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from chakra_backend.testing import TemporaryRootMixin
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Page, XMLPage
from generator.utils.images import page_images
from generator.utils.parse_xml import parse_xml_file

LOCMEM = {'default': {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'}}
OLD_PREFIX = sha256(b'6776').hexdigest()  # images saved while the page had another pk


def grant(target, role, model):
    user = ChakraUser.objects.create(username='editor', email='editor@iitr.ac.in')
    Permission.objects.create(
        user=user, content_type=ContentType.objects.get_for_model(model), object_id=target.pk, role=role
    )
    return user


class PageImagesTestMixin(TemporaryRootMixin):
    """A published page whose XML references an image saved under an older pk."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.xml_folder = Folder.objects.create(folder_name='ECE', parent=Folder.objects.create(folder_name='XML'))
        self.html_folder = Folder.objects.create(folder_name='ECE', parent=Folder.objects.create(folder_name='HTML'))
        self.xml_assets = os.path.join(self.xml_folder.path, 'assets')
        self.html_assets = os.path.join(self.html_folder.path, 'assets')
        self.preview_dir = os.path.join(self.personal_root, 'preview')
        for path in (self.xml_assets, self.html_assets, self.preview_dir):
            os.makedirs(path, exist_ok=True)

        self.page = XMLPage.objects.create(
            title='Home',
            file=create_file(parent_folder=self.xml_folder, file_name='Home.xml'),
            page=Page.objects.create(file=create_file(parent_folder=self.html_folder, file_name='Home.html')),
        )
        self.own = sha256(str(self.page.pk).encode()).hexdigest() + '_new.webp'
        self.old = OLD_PREFIX + '_head image.jpg'
        for name in (self.own, self.old, 'unrelated.png'):
            self.write(os.path.join(self.xml_assets, name), b'img')
        body = f'<Image src="./assets/{self.old}"/><Image src="./assets/../../secret.txt"/>'
        self.write(self.page.file.path, f'<HTML><Body>{body}</Body></HTML>'.encode())

    def tearDown(self):
        cache.clear()

    @staticmethod
    def write(path, data):
        with open(path, 'wb') as handle:
            handle.write(data)

    @staticmethod
    def read(path):
        with open(path, 'rb') as handle:
            return handle.read()


class PageImagesHelperTests(PageImagesTestMixin, APITestCase):
    def test_lists_own_and_referenced_images_only(self):
        self.assertEqual(page_images(self.page.file.path, self.xml_assets, self.page.pk), {self.own, self.old})

    def test_unreadable_xml_falls_back_to_own_images(self):
        self.write(self.page.file.path, b'<HTML>')
        self.assertEqual(page_images(self.page.file.path, self.xml_assets, self.page.pk), {self.own})

    def test_missing_assets_folder_lists_nothing(self):
        shutil.rmtree(self.xml_assets)
        self.assertEqual(page_images(self.page.file.path, self.xml_assets, self.page.pk), set())


@override_settings(CACHES=LOCMEM)
class PreviewReferencedImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        patcher = patch('generator.views.preview.PREVIEW_IMAGE_PATH', self.preview_dir)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.client.force_authenticate(user=grant(self.page, PAGE_MAINTAINER, XMLPage))

    @patch('generator.views.preview.generate_html', return_value=b'<html>hi</html>')
    def test_preview_copies_images_saved_under_an_older_pk(self, _generate):
        self.client.get('/generator/preview/', {'xml_page_pk': self.page.pk})

        self.assertEqual(sorted(os.listdir(self.preview_dir)), sorted([self.own, self.old]))


class ImageListReferencedImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.client.force_authenticate(user=grant(self.page, PAGE_MAINTAINER, XMLPage))

    def listed(self):
        response = self.client.get('/generator/image/', {'xml_page_pk': self.page.pk})
        return sorted(image['value'] for image in response.data['images'])

    def test_editor_lists_images_saved_under_an_older_pk(self):
        self.assertEqual(self.listed(), sorted(f'./assets/{name}' for name in (self.own, self.old)))

    def test_editor_labels_a_referenced_image_without_a_pk_prefix(self):
        self.write(self.page.file.path, b'<HTML><Body><Image src="./assets/unrelated.png"/></Body></HTML>')
        response = self.client.get('/generator/image/', {'xml_page_pk': self.page.pk})

        self.assertIn('unrelated.png', [image['label'] for image in response.data['images']])

    def test_editor_lists_images_referenced_by_the_draft(self):
        self.page.draft_file = create_file(parent_folder=self.xml_folder, file_name='Home.xml.draft')
        self.page.save()
        self.write(self.page.draft_file.path, b'<HTML><Body/></HTML>')

        self.assertEqual(self.listed(), [f'./assets/{self.own}'])


class HindiCopyReferencedImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        hindi = Folder.objects.create(folder_name='Hindi', parent=self.xml_folder.parent)
        self.hindi_assets = os.path.join(Folder.objects.create(folder_name='ECE', parent=hindi).path, 'assets')
        self.client.force_authenticate(user=grant(self.xml_folder, NODE_MAINTAINER, Folder))

    @patch('generator.views.xmlpage.write_xml_hindi')
    def test_hindi_copy_takes_images_saved_under_an_older_pk(self, _write):
        self.client.post(f'/generator/xml_pages/{self.page.pk}/convert_hindi/')

        self.assertEqual(sorted(os.listdir(self.hindi_assets)), sorted([self.own, self.old]))

    @patch('generator.models.page.generate_html')
    @patch.object(XMLPage, '_queue_search_indexing')
    @patch('generator.views.xmlpage.write_xml_hindi')
    def test_converting_again_leaves_the_published_hindi_image_alone(self, _write, _index, _generate):
        html = Folder.objects.create(folder_name='Hindi', parent=self.html_folder.parent)
        published = os.path.join(Folder.objects.create(folder_name='ECE', parent=html).path, 'assets', self.own)
        self.client.post(f'/generator/xml_pages/{self.page.pk}/convert_hindi/')
        hindi = XMLPage.objects.exclude(pk=self.page.pk).get()
        self.write(hindi.draft_file.path, f'<HTML><Image src="./assets/{self.own}"/></HTML>'.encode())
        ok, msg = hindi.publish(republish=False)
        self.assertTrue(ok, msg)
        self.write(os.path.join(self.xml_assets, self.own), b'replaced')
        cache.clear()

        self.client.post(f'/generator/xml_pages/{self.page.pk}/convert_hindi/', {'force_overwrite': 'true'})

        self.assertEqual(self.read(os.path.join(self.hindi_assets, self.own)), b'replaced')
        self.assertEqual(self.read(published), b'img')


class PublishReferencedImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(patch('generator.models.page.generate_html'))
        self.enterContext(patch.object(XMLPage, '_queue_search_indexing'))

    def publish(self):
        ok, msg = self.page.publish(republish=True)
        self.assertTrue(ok, msg)

    def assert_linked(self, name):
        source, published = (os.stat(os.path.join(folder, name)) for folder in (self.xml_assets, self.html_assets))
        self.assertEqual(published.st_ino, source.st_ino)
        self.assertEqual(published.st_nlink, 2)

    def test_publish_includes_images_saved_under_an_older_pk(self):
        self.publish()

        self.assertEqual(sorted(os.listdir(self.html_assets)), sorted([self.own, self.old]))

    def test_published_images_are_hardlinks_after_every_publish(self):
        for _ in range(2):
            self.publish()
            self.assert_linked(self.own)
            self.assert_linked(self.old)

    def test_publish_replaces_copies_left_by_earlier_publishes(self):
        for name in (self.own, self.old):
            self.write(os.path.join(self.html_assets, name), b'copy')

        self.publish()

        self.assert_linked(self.own)
        self.assert_linked(self.old)

    def test_publish_copies_images_when_they_cannot_be_linked(self):
        self.publish()
        with patch('generator.utils.images.os.link', side_effect=OSError) as link:
            self.publish()

        self.assertEqual(link.call_count, 2)
        for name in (self.own, self.old):
            published = os.path.join(self.html_assets, name)
            self.assertEqual(self.read(published), b'img')
            self.assertEqual(os.stat(published).st_nlink, 1)

    def test_republish_shows_a_replaced_image_and_drops_a_removed_one(self):
        other = self.own.replace('new', 'other')
        self.write(os.path.join(self.xml_assets, other), b'other')
        self.publish()
        os.remove(os.path.join(self.xml_assets, other))
        os.remove(os.path.join(self.xml_assets, self.own))
        self.write(os.path.join(self.xml_assets, self.own), b'replaced')
        self.assertEqual(self.read(os.path.join(self.html_assets, self.own)), b'img')

        self.publish()

        self.assertEqual(self.read(os.path.join(self.html_assets, self.own)), b'replaced')
        self.assertEqual(sorted(os.listdir(self.html_assets)), sorted([self.own, self.old]))


class DuplicatePageImageTests(PageImagesTestMixin, APITestCase):
    def setUp(self):
        super().setUp()
        self.write_image(self.own, b'own')
        self.write_image(self.old, b'old')
        self.client.force_authenticate(user=grant(self.xml_folder, NODE_MAINTAINER, Folder))

    def write_image(self, name, data):
        self.write(os.path.join(self.xml_assets, name), data)

    def write_body(self, body):
        self.write(self.page.file.path, f'<HTML><Body>{body}</Body></HTML>'.encode())

    def duplicate(self):
        response = self.client.post(f'/generator/xml_pages/{self.page.pk}/duplicate_page/', {'title': 'Copy'})
        self.assertEqual(response.status_code, 201, response.data)
        copy = XMLPage.objects.get(pk=response.data['duplicate_id'])
        self.prefix = sha256(str(copy.pk).encode()).hexdigest()
        return copy

    def sources(self, page):
        return [element.get('src') for element in parse_xml_file(page.draft_file.path).iter('Image', 'FluidImage')]

    def contents(self, sources):
        data = []
        for source in sources:
            with open(os.path.join(self.xml_folder.path, source), 'rb') as handle:
                data.append(handle.read())
        return data

    def test_copy_shows_the_same_images_under_its_own_prefix(self):
        self.write_body(f'<Image src="./assets/{self.own}"/><FluidImage src="./assets/{self.old}"/>')

        sources = self.sources(self.duplicate())

        self.assertEqual(sources, [f'./assets/{self.prefix}_new.webp', f'./assets/{self.prefix}_head image.jpg'])
        self.assertEqual(self.contents(sources), [b'own', b'old'])

    def test_deleting_the_original_keeps_the_images_of_the_copy(self):
        self.write_body(f'<Image src="./assets/{self.own}"/>')
        copy = self.duplicate()

        response = self.client.delete(f'/generator/xml_pages/{self.page.pk}/')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(os.path.exists(os.path.join(self.xml_assets, self.own)))
        self.assertEqual(self.contents(self.sources(copy)), [b'own'])

    def test_deleting_the_copy_keeps_the_images_of_the_original(self):
        copy = self.duplicate()

        response = self.client.delete(f'/generator/xml_pages/{copy.pk}/')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(sorted(os.listdir(self.xml_assets)), sorted([self.own, self.old, 'unrelated.png']))

    def test_only_a_missing_image_is_blanked(self):
        self.write_body(
            f'<Image src="./assets/gone.png"/><Image src="./assets/{self.own}"/>'
            '<Image src="https://iitr.ac.in/logo.png"/>'
        )

        self.assertEqual(
            self.sources(self.duplicate()),
            ['', f'./assets/{self.prefix}_new.webp', 'https://iitr.ac.in/logo.png'],
        )

    def test_images_with_the_same_name_stay_apart(self):
        older = OLD_PREFIX + '_new.webp'
        self.write_image(older, b'older')
        self.write_body(f'<Image src="./assets/{older}"/><Image src="./assets/{self.own}"/>')

        sources = self.sources(self.duplicate())

        self.assertEqual(sources, [f'./assets/{self.prefix}_new_2.webp', f'./assets/{self.prefix}_new.webp'])
        self.assertEqual(self.contents(sources), [b'older', b'own'])
