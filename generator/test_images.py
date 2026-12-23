import io
import os
import shutil
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase
from PIL import Image
from rest_framework import status
from rest_framework.test import APITestCase

from chakra_auth.constants import PAGE_MAINTAINER
from chakra_auth.models import ChakraUser, Permission
from filemanager.models import Folder
from filemanager.utils.file import create_file
from generator.models import Asset, XMLPage
from generator.utils.images import MAX_WIDTH, is_convertible, stored_image_name, to_webp


def make_image(mode='RGB', size=(400, 300), fmt='PNG', colour=(200, 30, 30)):
    """Return the encoded bytes of a generated test image."""
    if mode == 'P':
        img = Image.new('RGB', size, colour).convert('P', palette=Image.ADAPTIVE)
    elif mode == 'RGBA':
        img = Image.new('RGBA', size, colour + (128,))
    elif mode == 'CMYK':
        img = Image.new('CMYK', size, (10, 20, 30, 5))
    else:
        img = Image.new(mode, size, colour)
    buffer = io.BytesIO()
    img.save(buffer, format=fmt)
    return buffer.getvalue()


def make_animated_gif(frames=3, size=(40, 30)):
    images = [Image.new('RGB', size, (i * 80, 20, 20)).convert('P', palette=Image.ADAPTIVE) for i in range(frames)]
    buffer = io.BytesIO()
    images[0].save(buffer, format='GIF', save_all=True, append_images=images[1:], duration=100)
    return buffer.getvalue()


def make_photo(size=(1200, 600)):
    """A smooth gradient over every pixel, which compresses like a photograph."""
    width, height = size
    img = Image.new('RGB', size)
    pixels = img.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = ((x * 255) // width, (y * 255) // height, ((x + y) * 255) // (width + height))
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    return buffer.getvalue()


def decode(payload):
    return Image.open(io.BytesIO(payload))


class IsConvertibleTests(SimpleTestCase):
    def test_accepts_supported_suffixes_case_insensitively(self):
        for name in ('a.png', 'a.PNG', 'a.jpg', 'a.JPG', 'a.jpeg', 'photo.final.png'):
            self.assertTrue(is_convertible(name), name)

    def test_rejects_everything_else(self):
        for name in ('a.gif', 'a.webp', 'a.svg', 'a.pdf', 'a', 'a.png.txt', ''):
            self.assertFalse(is_convertible(name), name)


class StoredImageNameTests(SimpleTestCase):
    def test_keeps_a_suffix_that_matches_the_format(self):
        for name, fmt in (('a.png', 'PNG'), ('a.JPG', 'JPEG'), ('a.jpeg', 'MPO'), ('a.tiff', 'TIFF'), ('a.ico', 'ICO')):
            self.assertEqual(stored_image_name(name, fmt), name)

    def test_replaces_a_suffix_that_does_not_match_the_format(self):
        self.assertEqual(stored_image_name('a.html', 'PNG'), 'a.png')
        self.assertEqual(stored_image_name('a.png', 'JPEG'), 'a.jpg')
        self.assertEqual(stored_image_name('a.tar.svg', 'GIF'), 'a.tar.gif')
        self.assertEqual(stored_image_name('a', 'WEBP'), 'a.webp')

    def test_returns_none_for_other_formats(self):
        for fmt in ('PPM', 'EPS', 'PDF', None):
            self.assertIsNone(stored_image_name('a.png', fmt))


class ToWebpTests(SimpleTestCase):
    def test_returns_decodable_webp(self):
        out = to_webp(io.BytesIO(make_image()))
        self.assertIsNotNone(out)
        self.assertEqual(decode(out).format, 'WEBP')

    def test_accepts_a_filesystem_path(self):
        path = os.path.join(settings.PERSONAL_ROOT, 'from_path.png')
        with open(path, 'wb') as handle:
            handle.write(make_image())
        try:
            self.assertEqual(decode(to_webp(path)).format, 'WEBP')
        finally:
            os.remove(path)

    def test_reads_from_a_non_zero_stream_position(self):
        stream = io.BytesIO(make_image())
        stream.read(10)
        self.assertEqual(decode(to_webp(stream)).format, 'WEBP')

    def test_downscales_images_wider_than_the_limit(self):
        out = to_webp(io.BytesIO(make_image(size=(MAX_WIDTH * 2, MAX_WIDTH))))
        self.assertEqual(decode(out).width, MAX_WIDTH)

    def test_preserves_aspect_ratio_when_downscaling(self):
        out = to_webp(io.BytesIO(make_image(size=(4000, 1000))))
        result = decode(out)
        self.assertEqual(result.width, MAX_WIDTH)
        self.assertEqual(result.height, round(1000 * MAX_WIDTH / 4000))

    def test_does_not_upscale_small_images(self):
        out = to_webp(io.BytesIO(make_image(size=(320, 240))))
        self.assertEqual(decode(out).size, (320, 240))

    def test_keeps_alpha_channel(self):
        out = to_webp(io.BytesIO(make_image(mode='RGBA')))
        self.assertIn(decode(out).mode, ('RGBA', 'LA'))

    def test_keeps_alpha_on_greyscale_images(self):
        img = Image.new('LA', (60, 40))
        img.putpixel((0, 0), (128, 0))
        buffer = io.BytesIO()
        img.save(buffer, format='PNG')
        self.assertEqual(decode(to_webp(buffer)).mode, 'RGBA')

    def test_converts_palette_without_transparency_to_rgb(self):
        out = to_webp(io.BytesIO(make_image(mode='P')))
        self.assertEqual(decode(out).mode, 'RGB')

    def test_keeps_transparency_on_palette_images(self):
        img = Image.new('P', (60, 40))
        img.info['transparency'] = 0
        buffer = io.BytesIO()
        img.save(buffer, format='PNG', transparency=0)
        self.assertEqual(decode(to_webp(buffer)).mode, 'RGBA')

    def test_greyscale_without_alpha_becomes_rgb(self):
        buffer = io.BytesIO()
        Image.new('L', (60, 40), 128).save(buffer, format='PNG')
        self.assertEqual(decode(to_webp(buffer)).mode, 'RGB')

    def test_converts_cmyk_to_rgb(self):
        out = to_webp(io.BytesIO(make_image(mode='CMYK', fmt='JPEG')))
        self.assertEqual(decode(out).mode, 'RGB')

    def test_converts_jpeg_input(self):
        out = to_webp(io.BytesIO(make_image(fmt='JPEG')))
        self.assertEqual(decode(out).format, 'WEBP')

    def test_returns_none_for_animated_images(self):
        self.assertIsNone(to_webp(io.BytesIO(make_animated_gif())))

    def test_max_width_is_overridable(self):
        out = to_webp(io.BytesIO(make_image(size=(1000, 500))), max_width=200)
        self.assertEqual(decode(out).width, 200)

    def test_lower_quality_produces_smaller_output(self):
        source = make_photo()
        low = to_webp(io.BytesIO(source), quality=10)
        high = to_webp(io.BytesIO(source), quality=95)
        self.assertLess(len(low), len(high))

    def test_shrinks_a_photographic_png(self):
        original = make_photo()
        out = to_webp(io.BytesIO(original))
        self.assertLess(len(out), len(original))

    def test_downscales_an_oversized_photo(self):
        out = to_webp(io.BytesIO(make_photo(size=(MAX_WIDTH * 2, 800))))
        self.assertEqual(decode(out).width, MAX_WIDTH)

    def test_raises_on_data_that_is_not_an_image(self):
        with self.assertRaises(Exception):
            to_webp(io.BytesIO(b'this is not an image'))


class ImageUploadTests(APITestCase):
    """The POST path in generator.views.image.ImageView."""

    def setUp(self):
        self.user = ChakraUser.objects.create(username='editor', email='editor@iitr.ac.in')
        self.root = Folder.objects.create(folder_name='XML', parent=None)
        self.node = Folder.objects.create(folder_name='CSE', parent=self.root)

        self.assets = os.path.join(settings.MEDIA_ROOT, 'assets')
        os.makedirs(self.assets, exist_ok=True)

        xml_file = create_file(self.node, 'index.xml')
        Path(xml_file.path).write_text('<HTML/>')
        self.page = XMLPage.objects.create(title='index', file=xml_file)
        Permission.objects.create(
            user=self.user,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=self.page.pk,
            role=PAGE_MAINTAINER,
        )
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)

    def upload(self, name, payload, content_type='image/png'):
        return self.client.post(
            '/generator/image/',
            {'image': SimpleUploadedFile(name, payload, content_type=content_type), 'xml_page_pk': str(self.page.pk)},
            format='multipart',
        )

    def test_png_is_stored_as_webp(self):
        response = self.upload('photo.png', make_image())
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        stored = os.listdir(self.assets)
        self.assertEqual(len(stored), 1)
        self.assertTrue(stored[0].endswith('.webp'), stored[0])
        with open(os.path.join(self.assets, stored[0]), 'rb') as handle:
            self.assertEqual(Image.open(handle).format, 'WEBP')

    def test_response_value_matches_the_stored_filename(self):
        response = self.upload('photo.png', make_image())
        value = response.data['image']['value']
        stored = os.listdir(self.assets)[0]
        self.assertEqual(value, os.path.join(settings.MEDIA_URL, 'assets', stored))

    def test_unconvertible_type_is_stored_unchanged(self):
        payload = make_animated_gif()
        response = self.upload('anim.gif', payload, content_type='image/gif')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        stored = os.listdir(self.assets)[0]
        self.assertTrue(stored.endswith('.gif'), stored)
        with open(os.path.join(self.assets, stored), 'rb') as handle:
            self.assertEqual(handle.read(), payload)

    def test_oversized_upload_is_downscaled(self):
        self.upload('big.png', make_image(size=(MAX_WIDTH * 2, 600)))
        stored = os.listdir(self.assets)[0]
        with open(os.path.join(self.assets, stored), 'rb') as handle:
            self.assertEqual(Image.open(handle).width, MAX_WIDTH)

    def test_non_image_is_rejected(self):
        response = self.upload('evil.png', b'not an image at all')
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(os.listdir(self.assets), [])

    def test_duplicate_name_is_rejected(self):
        self.upload('photo.png', make_image())
        response = self.upload('photo.png', make_image())
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(len(os.listdir(self.assets)), 1)

    def test_stored_suffix_follows_the_content_for_converted_images(self):
        response = self.upload('page.html', make_image(), content_type='text/html')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        stored = os.listdir(self.assets)
        self.assertEqual(len(stored), 1)
        self.assertTrue(stored[0].endswith('.webp'), stored[0])
        self.assertEqual(response.data['image']['label'], 'page.webp')

    def test_stored_suffix_follows_the_content_for_unconverted_images(self):
        payload = make_animated_gif()
        for name in ('anim.html', 'anim.svg', 'anim.png', 'anim'):
            response = self.upload(name, payload, content_type='text/html')
            self.assertEqual(response.status_code, status.HTTP_201_CREATED, name)
            stored = os.listdir(self.assets)
            self.assertEqual(len(stored), 1)
            self.assertTrue(stored[0].endswith('.gif'), stored[0])
            self.assertEqual(response.data['image']['value'], os.path.join(settings.MEDIA_URL, 'assets', stored[0]))
            with self.captureOnCommitCallbacks(execute=True):
                deleted = self.client.delete(f'/generator/image/?xml_page_pk={self.page.pk}&image_name=anim.gif')
            self.assertEqual(deleted.status_code, status.HTTP_200_OK)
            self.assertEqual(os.listdir(self.assets), [])

    def test_stored_suffix_follows_the_content_when_conversion_fails(self):
        with patch('generator.views.image.to_webp', side_effect=ValueError):
            response = self.upload('photo.js', make_image(fmt='JPEG'), content_type='text/javascript')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        stored = os.listdir(self.assets)[0]
        self.assertTrue(stored.endswith('.jpg'), stored)

    def test_matching_suffix_is_kept(self):
        response = self.upload('icon.bmp', make_image(fmt='BMP'), content_type='image/bmp')
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(os.listdir(self.assets)[0].endswith('.bmp'))

    def test_image_format_outside_the_accepted_list_is_rejected(self):
        response = self.upload('photo.png', make_image(fmt='PPM'))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(os.listdir(self.assets), [])

    def test_same_payload_with_two_labels_is_stored_once(self):
        first = self.upload('first.png', make_image()).data['image']
        second = self.upload('second.png', make_image()).data['image']
        self.assertEqual(first['value'], second['value'])
        self.assertEqual(self.page.images.count(), 2)
        self.assertEqual(Asset.objects.count(), 1)
        self.assertEqual(len(os.listdir(self.assets)), 1)
        self.assertFalse(Path(self.node.path, 'assets').exists())

    def test_same_label_on_another_page_can_have_different_bytes(self):
        first = self.upload('photo.png', make_image()).data['image']
        other = XMLPage.objects.create(title='other', file=create_file(self.node, 'other.xml'))
        Permission.objects.create(user=self.user, content_object=other, role=PAGE_MAINTAINER)
        self.page = other
        second = self.upload('photo.png', make_image(colour=(0, 0, 0))).data['image']
        self.assertNotEqual(first['value'], second['value'])
        self.assertEqual(len(os.listdir(self.assets)), 2)


class ImageListTests(APITestCase):
    """The GET path in generator.views.image.ImageView."""

    def setUp(self):
        self.user = ChakraUser.objects.create(username='editor', email='editor@iitr.ac.in')
        xml_root = Folder.objects.create(folder_name='XML', parent=None)
        Folder.objects.create(folder_name='HTML', parent=None)
        self.node = Folder.objects.create(folder_name='CSE', parent=xml_root)

        self.assets = os.path.join(settings.MEDIA_ROOT, 'assets')
        os.makedirs(self.assets, exist_ok=True)

        draft = create_file(self.node, 'index.xml.draft')
        with open(draft.path, 'w') as handle:
            handle.write('<page></page>')
        self.page = XMLPage.objects.create(title='index', draft_file=draft)
        Permission.objects.create(
            user=self.user,
            content_type=ContentType.objects.get_for_model(XMLPage),
            object_id=self.page.pk,
            role=PAGE_MAINTAINER,
        )
        self.client.force_authenticate(user=self.user)

    def tearDown(self):
        if '/tmp/' in settings.PERSONAL_ROOT or settings.PERSONAL_ROOT.startswith('/var/folders'):
            for item in os.listdir(settings.PERSONAL_ROOT):
                path = os.path.join(settings.PERSONAL_ROOT, item)
                if os.path.isdir(path):
                    shutil.rmtree(path, ignore_errors=True)

    def add(self, name, page=None):
        payload = make_image(size=(4, 4), fmt='JPEG' if name.endswith('.jpg') else 'PNG')
        asset = Asset.store(ContentFile(payload), name)
        return (page or self.page).images.create(asset=asset, name=name, uploaded=True)

    def publish(self):
        # Same choice as PublishView: publish the draft if any, else republish.
        with patch('generator.models.page.generate_html'):
            published, message = self.page.publish(republish=self.page.draft_file is None)
        self.assertTrue(published, message)
        self.page.refresh_from_db()

    @property
    def html_assets(self):
        return os.path.join(self.page.page.get_folder.path, 'assets')

    def images(self, pk=None):
        return self.client.get('/generator/image/', {'xml_page_pk': pk or self.page.pk})

    def labels(self):
        response = self.images()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return sorted(image['label'] for image in response.data['images'])

    def test_draft_page_lists_each_image_once(self):
        self.add('logo.png')
        self.add('banner.jpg')
        self.assertEqual(self.labels(), ['banner.jpg', 'logo.png'])

    def test_published_page_lists_each_image_once(self):
        self.add('logo.png')
        self.add('banner.jpg')
        self.publish()
        self.assertFalse(os.path.exists(self.html_assets))
        self.assertEqual(self.labels(), ['banner.jpg', 'logo.png'])

    def test_republished_page_lists_each_image_once(self):
        self.add('logo.png')
        self.publish()
        self.add('banner.jpg')
        self.publish()
        self.assertEqual(self.labels(), ['banner.jpg', 'logo.png'])

    def test_image_deleted_after_publish_is_not_listed(self):
        self.add('logo.png')
        self.add('banner.jpg')
        self.publish()
        response = self.client.delete(f'/generator/image/?xml_page_pk={self.page.pk}&image_name=logo.png')
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(os.path.exists(self.html_assets))
        self.assertEqual(self.labels(), ['banner.jpg'])

    def test_uploaded_image_is_listed_once_after_publish(self):
        upload = SimpleUploadedFile('logo.png', make_image(), content_type='image/png')
        response = self.client.post(
            '/generator/image/', {'image': upload, 'xml_page_pk': str(self.page.pk)}, format='multipart'
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.publish()
        self.assertEqual(self.labels(), ['logo.webp'])

    def test_entry_value_carries_the_stored_filename(self):
        image = self.add('logo.png')
        self.publish()
        entry = {'value': image.asset.file.url, 'key': 'logo.png', 'label': 'logo.png'}
        self.assertEqual(self.images().data['images'], [entry])

    def test_underscores_in_the_name_are_kept(self):
        self.add('my_logo_v2.png')
        self.assertEqual(self.labels(), ['my_logo_v2.png'])

    def test_images_for_other_pages_are_ignored(self):
        self.add('logo.png')
        self.add('other.png', page=XMLPage.objects.create(title='other'))
        self.assertEqual(self.labels(), ['logo.png'])

    def test_directories_are_ignored(self):
        self.add('logo.png')
        os.makedirs(os.path.join(self.assets, 'folder'))
        self.assertEqual(self.labels(), ['logo.png'])

    def test_page_without_images_returns_an_empty_list(self):
        self.assertEqual(self.labels(), [])

    def test_unknown_page_returns_404(self):
        self.assertEqual(self.images(pk=self.page.pk + 1000).status_code, status.HTTP_404_NOT_FOUND)

    def test_anonymous_user_is_rejected(self):
        self.client.force_authenticate(user=None)
        self.assertEqual(self.images().status_code, status.HTTP_403_FORBIDDEN)

    def test_user_without_a_role_is_forbidden(self):
        self.client.force_authenticate(user=ChakraUser.objects.create(username='outsider'))
        self.assertEqual(self.images().status_code, status.HTTP_403_FORBIDDEN)
