from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase

from generator.constants import HINDI_TRANSLATION_TIMEOUT
from generator.models.menu import build_hindi_menu
from generator.utils.write_xml import json_to_xml, to_hindi


class HindiTranslationTimeoutTests(SimpleTestCase):
    def test_request_carries_the_shared_timeout(self):
        reply = Mock()
        reply.json.return_value = {'translatedText': 'namaste'}
        with patch('generator.utils.write_xml.requests.post', return_value=reply) as post:
            self.assertEqual(to_hindi('hello'), 'namaste')
        self.assertEqual(post.call_args.kwargs['timeout'], HINDI_TRANSLATION_TIMEOUT)

    def test_unreachable_service_keeps_the_english_text(self):
        with patch('generator.utils.write_xml.requests.post', side_effect=requests.Timeout):
            node = json_to_xml({'label': 'Para', 'innerText': 'Hello'}, is_hindi=True)
        self.assertEqual(node.text, 'Hello')


def reply(body):
    return Mock(**{'json.return_value': body})


def echo(url, data, timeout):
    """A service that sends back the text it was given, with href in double quotes as the reader expects."""
    return reply({'translatedText': data['q'].replace("'", '"')})


@patch('generator.utils.write_xml.requests.post')
class HindiErrorReplyTests(SimpleTestCase):
    """A reply that carries an error, or no translation, leaves the English text in place."""

    REPLIES = [{'error': 'rate limited'}, {'error': {'code': 403}, 'translatedText': ''}, {}, {'translatedText': None}]

    def test_a_page_keeps_the_english_text(self, post):
        for body in self.REPLIES:
            with self.subTest(reply=body):
                post.return_value = reply(body)

                node = json_to_xml({'label': 'Paragraph', 'innerText': 'Hello'}, is_hindi=True)

                self.assertEqual(node.text, 'Hello')

    def test_a_menu_keeps_its_english_tabs(self, post):
        post.return_value = reply({'error': 'rate limited'})
        menu = [{'Home': {'link': '#'}}, {'People': {'link': '#', 'sub_menu': [{'Faculty': {'link': '#'}}]}}]

        self.assertEqual(build_hindi_menu(menu), menu)

    def test_a_reply_without_an_error_is_still_used(self, post):
        post.return_value = reply({'error': False, 'translatedText': 'namaste'})

        self.assertEqual(to_hindi('hello'), 'namaste')


@patch('generator.utils.write_xml.requests.post', side_effect=echo)
class HindiLinkTests(SimpleTestCase):
    """The text is sent in lower case, but a URL in it is sent, and comes back, as it was typed."""

    def sent(self, post):
        return post.call_args.kwargs['data']['q']

    def test_a_link_keeps_the_capital_letters_of_its_url(self, post):
        text = 'Fill [The Form](https://iitr.ac.in/Departments/CSE/Form.pdf) Today'

        translated = to_hindi(text)

        self.assertEqual(
            self.sent(post), "fill <a href='https://iitr.ac.in/Departments/CSE/Form.pdf'>the form</a> today"
        )
        self.assertIn('https://iitr.ac.in/Departments/CSE/Form.pdf', translated)

    def test_urls_of_every_kind_are_sent_as_typed(self, post):
        texts = {
            'See HTTPS://IITR.AC.IN/Admissions or https://iitr.ac.in/Departments/CSE.': (
                'see HTTPS://IITR.AC.IN/Admissions or https://iitr.ac.in/Departments/CSE.'
            ),
            'Mail [Us](mailto:Head@CSE.iitr.ac.in), [Or Here](/Departments/CSE/Form.pdf)': (
                "mail <a href='mailto:Head@CSE.iitr.ac.in'>us</a>, <a href='/Departments/CSE/Form.pdf'>or here</a>"
            ),
            'NO LINK Here': 'no link here',
        }
        for text, sent in texts.items():
            with self.subTest(text=text):
                to_hindi(text)

                self.assertEqual(self.sent(post), sent)
