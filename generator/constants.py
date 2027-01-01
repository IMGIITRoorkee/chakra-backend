JOSH_USER_FOLDER = 'JoshUsers'
HTML_FOLDER = 'HTML'
XML_FOLDER = 'XML'
HINDI_FOLDER = 'Hindi'
CACHE_PUBLISH_ALL_TIMEOUT = 24 * 60 * 60
CACHE_PREVIEW_TIMEOUT = 5 * 60
CACHE_HINDI_CONVERSION_TIMEOUT = 60 * 60
CACHE_HINDI_MENU_CREATION_TIMEOUT = 60 * 60
CSV_FETCH_TIMEOUT_SECONDS = 20
CSV_MAX_BYTES = 20 * 1024 * 1024
CSV_MAX_REDIRECTS = 5
HINDI_TRANSLATION_TIMEOUT = 10
LINK_MD_REGEX = r'\[.*?\]\(.*?\)'
LINK_TAG_REGEX = r'<a\shref.*?</a>'
LINK_TEXT_REGEX = '(?<=>).*?(?=</a>)'
LINK_MD_TEXT_REGEX = r'(?<=\[).*?(?=\])'
LINK_URL_REGEX = '(?<=a\\shref=").*?(?=">)'
LINK_MD_URL_REGEX = r'(?<=\().*?(?=\))'

# Default footer contact values (fallback when no custom config)
DEFAULT_FOOTER_CONFIG = {
    'contact_name': None,
    'contact_phone': '+91-1332-285311',
    'contact_email': 'registrar@iitr.ac.in',
}

# Default footer response for API (includes is_custom flag)
DEFAULT_FOOTER_RESPONSE = {
    **DEFAULT_FOOTER_CONFIG,
    'is_custom': False,
}

# Page history: versions kept per page, and how close together a user's saves count as one run.
MAX_PAGE_VERSIONS = 50
QUICK_SAVES_MINUTES = 5
