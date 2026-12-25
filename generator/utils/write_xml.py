import re
import urllib.parse
from urllib.parse import urlparse, urlunparse

import requests
from django.core.validators import URLValidator
from lxml import etree as ET

from chakra_backend.settings import CMSREDESIGN_BASE_URL, HINDI_SUPPORT_API_URL, IITR_BASE_WEBSITE
from generator.constants import *

from .parse_csv import parse_csv

"""
JSON Format Reference
label is the tag, innerText and children are self-explanatory
and all else are attributes
data = {
    'label': 'FullWidth',
    'innerText': 'something',
    'pos': '1',
    'children': [
        {
            'label': 'FullWidth',
            'innerText': 'something',
            'pos': '1_1'
        },
        {
            'label': 'FullWidth',
            'innerText': 'something',
            'pos': '1_2'},
        {
            'label': 'FullWidth',
            'innerText': 'something',
            'pos': '1_2'},
        {
            'label': 'FullWidth',
            'innerText': 'something',
            'pos': '1_2'}
    ]
}
"""
validator = URLValidator()


def bold_italic_md_to_tag(text: str, markdown: str):
    txt = ''
    if markdown == '**':
        open_tag = '<b>'
        closing_tag = '</b>'
    if markdown == '*':
        open_tag = '<i>'
        closing_tag = '</i>'
    open = False
    i = 0
    md_length = len(markdown)
    while i < len(text):
        if i != len(text) - (md_length - 1) and text[i : i + md_length] == markdown:
            if open:
                txt += closing_tag
                i += md_length - 1
                open = not open
            elif text.find(markdown, i + md_length) != -1:
                txt += open_tag
                i += md_length - 1
                open = not open
            else:
                txt += text[i]
        else:
            txt += text[i]
        i += 1
    return txt


def link_md_to_tag(text: str):
    while re.search(LINK_MD_REGEX, text):
        link_obj = re.search(LINK_MD_REGEX, text)
        link_obj_str = link_obj.group()
        link_text = re.search(LINK_MD_TEXT_REGEX, link_obj_str)
        link_url = re.search(LINK_MD_URL_REGEX, link_obj_str)
        text = "{}<a href='{}'>{}</a>{}".format(
            text[0 : link_obj.start()], link_url.group(), link_text.group(), text[link_obj.end() :]
        )
    return text


def link_tag_to_md(text: str):
    while re.search(LINK_TAG_REGEX, text):
        link_obj = re.search(LINK_TAG_REGEX, text)
        link_obj_str = link_obj.group()
        link_text = re.search(LINK_TEXT_REGEX, link_obj_str)
        link_url = re.search(LINK_URL_REGEX, link_obj_str)
        text = '{}[{}]({}){}'.format(
            text[0 : link_obj.start()], link_text.group(), link_url.group(), text[link_obj.end() :]
        )
    return text


def markdown_to_html(text: str):
    text = bold_italic_md_to_tag(text, '**')
    text = bold_italic_md_to_tag(text, '*')
    text = link_md_to_tag(text)
    text = text.replace(' \\', '<br/>')
    return text


def html_to_markdown(text: str):
    text = re.sub('<\\/{0,1}b>', '**', text)
    text = re.sub('<\\/{0,1}i>', '*', text)
    text = re.sub('<br/>', ' \\\\', text)
    text = link_tag_to_md(text)
    return text


def generate_post_hindiconversion_data(text: str) -> dict:
    txt = markdown_to_html(text)
    return {'q': txt, 'format': 'html', 'source': 'en', 'target': 'hi'}


def get_hindi_link(link):
    if link == '#':
        return link
    scheme, netloc, path, params, query, fragment = urlparse(link)
    base_website = urlparse(IITR_BASE_WEBSITE)
    cmsredesign_website = urlparse(CMSREDESIGN_BASE_URL)
    if netloc in [base_website.netloc, cmsredesign_website.netloc]:
        path = f'/{HINDI_FOLDER}{path}'
    return urlunparse((scheme, netloc, path, params, query, fragment))


def validate_link(url):
    if url in ('', '#'):
        return url

    url = urllib.parse.quote(url, safe='/%?:=')
    out = validator(url)
    if out is None:
        return url


# The URL of a markdown link, and a URL written out in the text.
URL_IN_TEXT = re.compile(r'(?<=\]\()[^)]*(?=\))|https?://[^\s<>()\[\]]+', re.IGNORECASE)


def lower_but_urls(text: str) -> str:
    """The text in lower case, as the translation service is sent it, with every URL as typed."""
    parts, end = [], 0
    for url in URL_IN_TEXT.finditer(text):
        parts += [text[end : url.start()].lower(), url.group()]
        end = url.end()
    return ''.join(parts) + text[end:].lower()


def to_hindi(innerText: str) -> str:
    """The text in Hindi, or the text itself when the service answers with an error."""
    response = requests.post(
        HINDI_SUPPORT_API_URL,
        data=generate_post_hindiconversion_data(lower_but_urls(innerText.strip())),
        timeout=HINDI_TRANSLATION_TIMEOUT,
    )
    json_response = response.json()
    if json_response.get('error', False) or not json_response.get('translatedText'):
        return innerText
    return html_to_markdown(json_response['translatedText'])


def json_to_xml(data: dict, is_hindi=False):
    """Converts JSON dict into xml_element recursively with top down parsing

    Args:
        data (dict): JSON dict to convert

    Returns:
        etree._Element: XMLElement object parsed from JSON
    """
    label = data.get('label', None)
    if label is None:
        raise ValueError('Label none of an element!')
    if label == 'Table' and data.get('src', '') != '':
        data = parse_csv(data.get('src'))

    root = ET.Element(label)
    for key in data.keys():
        if key in ['children', 'label', 'innerText', 'id']:
            continue
        key_value = data.get(key, None)

        if key == 'link':
            key_value = validate_link(data.get(key, None))

        if is_hindi and key == 'header-url':
            key_value = validate_link(data.get(key, None))
            key_value = get_hindi_link(key_value)

        root.set(key, key_value)

    innerText = data.get('innerText', None)

    try:
        if is_hindi and innerText is not None and innerText.strip().lower() != '':
            root.text = to_hindi(innerText=innerText)
        else:
            root.text = innerText
    except Exception as e:
        print(e)
        root.text = innerText

    for child in data.get('children', []):
        root.append(json_to_xml(child, is_hindi))

    return root


def write_xml(data: dict, path: str, is_hindi=False):
    """Converts data into XML and writes in file at path

    Args:
        data (dict): JSON data dictionary
        path (str): path to store the XMLFile
    """
    xml_tree = json_to_xml(data, is_hindi)

    ET.indent(xml_tree, space='    ')
    with open(path, 'wb') as file:
        file.write(ET.tostring(xml_tree))
