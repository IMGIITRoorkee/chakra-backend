from functools import lru_cache

from elasticsearch import Elasticsearch

from chakra_backend import settings
from generator.utils.parse_xml import get_description, get_xml_keywords

INDEX_CONFIG = {
    'settings': {
        'index': {'max_ngram_diff': '12'},
        'analysis': {
            'analyzer': {
                'my_analyzer': {'type': 'custom', 'tokenizer': 'standard', 'filter': ['lowercase']},
                'my_stop_analyzer': {
                    'type': 'custom',
                    'tokenizer': 'standard',
                    'filter': ['lowercase', 'english_stop'],
                },
                'my_tokenized_analyzer': {
                    'type': 'custom',
                    'tokenizer': 'standard',
                    'filter': ['lowercase', 'mynGram'],
                },
            },
            'filter': {
                'english_stop': {'type': 'stop', 'stopwords': '_english_'},
                'mynGram': {'type': 'ngram', 'min_gram': 3, 'max_gram': 15},
            },
        },
    },
    'mappings': {'properties': {'search_keywords': {'type': 'text', 'analyzer': 'my_tokenized_analyzer'}}},
}
INDEX_NAME = 'xmlpages'
INITIAL_INDEX = 'xmlpages-000001'
REQUEST_TIMEOUT_SECONDS = 3  # an unreachable cluster costs one task this long, not a worker 10s per retry


@lru_cache(maxsize=None)
def _client():
    """Connect on first use, not at import, so a dead cluster cannot stall process start."""
    client = Elasticsearch(
        [settings.ELASTIC_SEARCH_URL],
        basic_auth=(settings.ELASTIC_USER, settings.ELASTIC_PASS),
        request_timeout=REQUEST_TIMEOUT_SECONDS,
        max_retries=0,
    )
    if not client.indices.exists(index=INDEX_NAME):
        if client.indices.exists(index=INITIAL_INDEX):
            client.indices.put_alias(index=INITIAL_INDEX, name=INDEX_NAME)
        else:
            client.indices.create(index=INITIAL_INDEX, aliases={INDEX_NAME: {}}, **INDEX_CONFIG)
    return client


def add(xml_page, *, index=INDEX_NAME) -> None:
    search_keywords = ' '.join(set(get_xml_keywords(xml_page.file.path).split()))
    html = xml_page.page.file if xml_page.page else None
    link = f'{settings.IITR_BASE_WEBSITE}{html.relative_path.removeprefix("HTML")}' if html else xml_page.link
    doc = {
        'search_keywords': search_keywords,
        'page_link': link,
        'title': xml_page.title,
        'description': get_description(xml_page),
    }
    # A cached worker must never auto-create a concrete index in place of a lost alias.
    _client().index(index=index, id=xml_page.id, document=doc, require_alias=index == INDEX_NAME)


def remove(xml_page_id) -> None:
    _client().options(ignore_status=404).delete(index=INDEX_NAME, id=xml_page_id)
