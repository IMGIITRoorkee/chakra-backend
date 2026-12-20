import re
import urllib.parse
from urllib.parse import urlparse, urlunparse

import requests
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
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


def to_hindi(innerText: str) -> str:
    response = requests.post(HINDI_SUPPORT_API_URL, data=generate_post_hindiconversion_data(innerText.strip().lower()))
    json_response = response.json()
    err = json_response.get('error', False)
    if not err:
        translated_response = html_to_markdown(json_response['translatedText'])
        return translated_response


processed_nodes = 0


def track_progress(user_id, total_nodes: int):
    global processed_nodes
    processed_nodes += 1
    progress = {'done': processed_nodes, 'total': total_nodes}
    channel_layer = get_channel_layer()
    async_to_sync(channel_layer.group_send)(str(user_id), {'type': 'send_progress', 'message': progress})


def json_to_xml(data: dict, is_hindi=False, user_id=None, total_nodes=None):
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
    except Exception:
        root.text = innerText

    if user_id is not None:
        track_progress(user_id, total_nodes)
    for child in data.get('children', []):
        root.append(json_to_xml(child, is_hindi, user_id, total_nodes))
    return root


def count_nodes(data: dict):
    nodes = 0
    children = data.get('children', [])
    for child in children:
        nodes += count_nodes(child)
    return nodes + 1


def write_xml(data: dict, path: str, is_hindi=False, user_id=None):
    """Converts data into XML and writes in file at path

    Args:
        data (dict): JSON data dictionary
        path (str): path to store the XMLFile
    """
    if user_id is None:
        xml_tree = json_to_xml(data, is_hindi)
    else:
        total_nodes = count_nodes(data)
        global processed_nodes
        processed_nodes = 0

        xml_tree = json_to_xml(data, is_hindi, user_id, total_nodes)

        channel_layer = get_channel_layer()
        async_to_sync(channel_layer.group_send)(str(user_id), {'type': 'disconnect'})

    ET.indent(xml_tree, space='    ')
    with open(path, 'wb') as file:
        file.write(ET.tostring(xml_tree))
