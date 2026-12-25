from hashlib import sha256

from lxml import etree as ET

from generator.utils.parse_xml import xml_parser, xml_to_json


def page_source(xml_page):
    """The file the editor is given for a page: its draft, or else its published file. None if neither."""
    return xml_page.draft_file or xml_page.file


def page_bytes(xml_page):
    """The raw bytes of the page's file, or None when the page has no file at all. A missing file raises."""
    source = page_source(xml_page)
    if source is None:
        return None
    with open(source.path, 'rb') as handle:
        return handle.read()


def page_version(xml_page):
    """A fingerprint of the page's raw bytes, so a draft that is empty or cut off still has one.

    None when the page has no file, or its file is missing: a save without a `version` can still write it.
    """
    try:
        data = page_bytes(xml_page)
    except FileNotFoundError:
        return None
    return None if data is None else sha256(data).hexdigest()


def read_page(xml_page):
    """The page's JSON, body id, max id and version, all from one read of its file.

    The JSON is parsed from the same bytes the version is taken from, so the two always describe the same
    page. None when the page has no file; a missing file raises, as it always did.
    """
    data = page_bytes(xml_page)
    if data is None:
        return None
    counter = [0]
    json_data = xml_to_json(ET.fromstring(data, xml_parser()), counter)
    return {
        'json': json_data,
        'body_id': json_data['children'][1]['id'],
        'max_id': counter[0] + 1,
        'version': sha256(data).hexdigest(),
    }
