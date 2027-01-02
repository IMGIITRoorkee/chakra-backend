"""WebP conversion for uploaded and existing images."""

import contextlib
import io
import os
import re
import shutil
from hashlib import sha256

from lxml import etree as ET
from PIL import Image, ImageOps

from generator.utils.parse_xml import parse_xml_file

MAX_WIDTH = 1920
WEBP_QUALITY = 82
CONVERTIBLE_SUFFIXES = {'.png', '.jpg', '.jpeg'}
ALPHA_MODES = {'RGBA', 'LA', 'PA'}
ASSET_REF_PREFIX = './assets/'  # how page XML points at its uploaded images
PAGE_PREFIX = re.compile(r'^[0-9a-f]{64}_')  # sha256 of the pk of the page an image was uploaded to

# Suffixes an upload may be stored under, by detected format. The first is the default.
FORMAT_SUFFIXES = {
    'JPEG': ('.jpg', '.jpeg'),
    'MPO': ('.jpg', '.jpeg'),
    'PNG': ('.png',),
    'GIF': ('.gif',),
    'WEBP': ('.webp',),
    'BMP': ('.bmp',),
    'ICO': ('.ico',),
    'AVIF': ('.avif',),
    'TIFF': ('.tif', '.tiff'),
}


def is_convertible(filename):
    return os.path.splitext(filename)[1].lower() in CONVERTIBLE_SUFFIXES


def stored_image_name(filename, image_format):
    """Return filename with a suffix that matches image_format, or None if the format is not accepted."""
    suffixes = FORMAT_SUFFIXES.get(image_format)
    if suffixes is None:
        return None
    stem, suffix = os.path.splitext(filename)
    if suffix.lower() in suffixes:
        return filename
    return stem + suffixes[0]


def to_webp(source, max_width=MAX_WIDTH, quality=WEBP_QUALITY):
    """Return WebP bytes, or None for animated images."""
    if hasattr(source, 'seek'):
        source.seek(0)

    with Image.open(source) as img:
        if getattr(img, 'n_frames', 1) > 1:
            return None

        # Apply EXIF rotation.
        img = ImageOps.exif_transpose(img)

        # WebP accepts only RGB and RGBA.
        target = 'RGBA' if img.mode in ALPHA_MODES or 'transparency' in img.info else 'RGB'
        if img.mode != target:
            img = img.convert(target)

        # thumbnail preserves aspect ratio and never upscales.
        img.thumbnail((max_width, img.height), Image.LANCZOS)

        buffer = io.BytesIO()
        img.save(buffer, format='WEBP', quality=quality, method=6)
        return buffer.getvalue()


def page_images(xml_path, assets_dir, pk):
    """Names in assets_dir saved under this pk or referenced by the page XML.

    A page whose row was recreated keeps images named after its previous pk.
    """
    if not os.path.isdir(assets_dir):
        return set()
    stored = set(os.listdir(assets_dir))
    prefix = sha256(str(pk).encode('utf-8')).hexdigest()
    return {name for name in stored if name.startswith(prefix)} | (_referenced_assets(xml_path) & stored)


def _referenced_assets(xml_path):
    try:
        tree = parse_xml_file(xml_path)
    except (OSError, ET.XMLSyntaxError):
        return set()
    return {
        value[len(ASSET_REF_PREFIX) :]
        for element in tree.iter()
        for value in element.attrib.values()
        if value.startswith(ASSET_REF_PREFIX)
    }


def publish_image(source, destination):
    """Hardlink source at destination, or copy it where the filesystem cannot link."""
    # An image saved under an older pk is still there from the last publish.
    with contextlib.suppress(FileNotFoundError):
        os.remove(destination)
    try:
        os.link(source, destination)
    except OSError:
        shutil.copyfile(source, destination)


def copy_page_images(xml_path, assets_dir, source_pk, target_pk):
    """Copy a page's images inside assets_dir under another page's prefix. Returns {old name: new name}."""
    own_prefix = sha256(str(source_pk).encode('utf-8')).hexdigest()
    copies = {}
    # Own images go first, so on a name clash the one saved under an older pk gets the number.
    names = page_images(xml_path, assets_dir, source_pk)
    for name in sorted(names, key=lambda name: (not name.startswith(own_prefix), name)):
        source = os.path.join(assets_dir, name)
        if os.path.isfile(source):
            copies[name] = _free_image_name(assets_dir, PAGE_PREFIX.sub('', name), target_pk)
            shutil.copyfile(source, os.path.join(assets_dir, copies[name]))
    return copies


def _free_image_name(assets_dir, name, pk):
    prefix = sha256(str(pk).encode('utf-8')).hexdigest()
    stem, suffix = os.path.splitext(name)
    candidate, number = f'{prefix}_{name}', 2
    while os.path.exists(os.path.join(assets_dir, candidate)):
        candidate, number = f'{prefix}_{stem}_{number}{suffix}', number + 1
    return candidate


def rewrite_image_references(root, copies):
    """Point every asset reference under root at its copy, and blank a src whose file was not copied."""
    for element in root.iter():
        for key, value in element.attrib.items():
            if not value.startswith(ASSET_REF_PREFIX):
                continue
            copy = copies.get(value[len(ASSET_REF_PREFIX) :])
            if copy is not None:
                element.set(key, ASSET_REF_PREFIX + copy)
            elif key == 'src':
                element.set(key, '')
