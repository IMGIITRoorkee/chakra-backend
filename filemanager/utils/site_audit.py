import os
from html.parser import HTMLParser

from filemanager.models import network_storage

MAX_REFS = 50


class _AssetRefParser(HTMLParser):
    _TAG_ATTR = {'script': 'src', 'link': 'href', 'img': 'src'}

    def __init__(self):
        super().__init__()
        self.refs = []
        self.has_spa_mount = False
        self.has_js_bundle = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        attr_key = self._TAG_ATTR.get(tag)
        if attr_key:
            val = attrs.get(attr_key, '').strip()
            if val:
                self.refs.append(val)
                if tag == 'script' and val.endswith('.js'):
                    self.has_js_bundle = True
        if tag == 'div' and attrs.get('id') in ('root', 'app'):
            self.has_spa_mount = True


def _is_external(ref):
    return ref.startswith(
        ('http://', 'https://', '//', 'data:', 'mailto:', 'tel:', '#', 'javascript:', 'blob:', 'ws://')
    )


def audit_folder(folder):
    rel_base = folder.relative_path
    folder_name = folder.folder_name

    if folder.josh_shorturls.exists():
        deploy_mode = 'subdomain'
        expected_base = '/'
    else:
        deploy_mode = 'path'
        expected_base = f'/{folder_name}/'

    checks = []
    asset_resolution = []

    try:
        dirs, root_files = network_storage.listdir(rel_base)
    except Exception:
        dirs, root_files = [], []

    actual_index = next((f for f in root_files if f.lower() == 'index.html'), None)

    if actual_index is None:
        nested_hint = ''
        for d in dirs:
            try:
                _, sub_files = network_storage.listdir(os.path.join(rel_base, d))
                if any(f.lower() == 'index.html' for f in sub_files):
                    nested_hint = d
                    break
            except Exception:
                pass

        detail = (
            f"index.html is inside `{nested_hint}/` — upload the build folder's contents, not the build folder itself."
            if nested_hint
            else ''
        )
        checks.append(
            {
                'id': 'index-html-present',
                'level': 'error',
                'title': 'index.html not found at site root',
                'detail': detail,
            }
        )
        return {
            'folder_id': folder.id,
            'folder_name': folder_name,
            'deploy_mode': deploy_mode,
            'expected_base': expected_base,
            'status': 'fail',
            'checks': checks,
            'asset_resolution': asset_resolution,
            'truncated': False,
        }

    checks.append({'id': 'index-html-present', 'level': 'pass', 'title': 'index.html found at site root', 'detail': ''})

    try:
        with network_storage.open(os.path.join(rel_base, actual_index)) as f:
            html = f.read().decode('utf-8', errors='replace')
    except Exception:
        html = ''

    parser = _AssetRefParser()
    try:
        parser.feed(html)
    except Exception:
        pass
    truncated = len(parser.refs) > MAX_REFS
    refs = parser.refs[:MAX_REFS]

    bad_abs = []
    dangling = []

    for ref in refs:
        if _is_external(ref):
            continue

        if ref.startswith('/'):
            if ref.startswith(expected_base):
                sub = ref[len(expected_base) :]
                if not sub:
                    continue
                found = network_storage.exists(os.path.join(rel_base, sub))
                asset_resolution.append(
                    {
                        'referenced': ref,
                        'resolves_to_base': expected_base,
                        'expected_base': expected_base,
                        'found_in_folder': found,
                    }
                )
                if not found:
                    dangling.append(ref)
            else:
                bad_abs.append(ref)
                asset_resolution.append(
                    {
                        'referenced': ref,
                        'resolves_to_base': '/',
                        'expected_base': expected_base,
                        'found_in_folder': False,
                    }
                )
        else:
            norm = ref[2:] if ref.startswith('./') else ref
            if norm.startswith('../') or norm == '..':
                continue
            found = network_storage.exists(os.path.join(rel_base, norm))
            asset_resolution.append(
                {
                    'referenced': ref,
                    'resolves_to_base': expected_base,
                    'expected_base': expected_base,
                    'found_in_folder': found,
                }
            )
            if not found:
                dangling.append(ref)

    if bad_abs:
        items_str = ' and '.join(bad_abs[:5])
        checks.append(
            {
                'id': 'absolute-asset-paths',
                'level': 'error',
                'title': f'{len(bad_abs)} asset(s) reference the domain root instead of {expected_base}',
                'detail': (
                    f'index.html references {items_str}. '
                    f'Served from {expected_base}, these resolve to the domain root and 404.'
                ),
                'items': bad_abs,
                'fix': (
                    f'Rebuild with the deploy subpath as the base. '
                    f"Vite: set `base: '{expected_base}'` in vite.config. "
                    f'CRA: set `"homepage": "/{folder_name}"` in package.json. '
                    f'Then delete the old folder contents and re-upload (uploads do not overwrite existing files).'
                ),
            }
        )
    else:
        checks.append(
            {
                'id': 'absolute-asset-paths',
                'level': 'pass',
                'title': 'No misconfigured absolute asset paths',
                'detail': '',
            }
        )

    if dangling:
        checks.append(
            {
                'id': 'dangling-references',
                'level': 'error',
                'title': f'{len(dangling)} referenced file(s) not found in folder',
                'detail': ', '.join(dangling[:10]),
                'items': dangling,
            }
        )

    html_count = sum(1 for f in root_files if f.lower().endswith('.html'))
    if parser.has_spa_mount and parser.has_js_bundle and html_count == 1:
        checks.append(
            {
                'id': 'spa-routing',
                'level': 'info',
                'title': 'Single-page app detected — deep links may 404',
                'detail': (
                    f'Deep links may 404 without an nginx SPA fallback. '
                    f'The client router should use basename `{expected_base}`.'
                ),
            }
        )

    levels = [c['level'] for c in checks]
    if 'error' in levels:
        overall = 'fail'
    elif 'warn' in levels:
        overall = 'warn'
    else:
        overall = 'pass'

    return {
        'folder_id': folder.id,
        'folder_name': folder_name,
        'deploy_mode': deploy_mode,
        'expected_base': expected_base,
        'status': overall,
        'checks': checks,
        'asset_resolution': asset_resolution,
        'truncated': truncated,
    }
