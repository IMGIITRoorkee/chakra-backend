import hashlib
import json
import re
import shutil
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from lxml import etree as ET

LEGACY_IMAGE_NAME_RE = re.compile(r'^[0-9a-f]{64}_.+')
IMAGE_TAGS = {'Image', 'FluidImage'}
XML_REFERENCE_SUFFIXES = ('.xml', '.draft')
LEGACY_ASSET_PREFIXES = ('./assets/', 'assets/', '/assets/')


class Command(BaseCommand):
    help = 'Migrate legacy uploaded, preview, and published image copies into CENTRAL_IMAGE_STORAGE.'

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            '--dry-run',
            action='store_true',
            help='Print what would be copied without writing anything.',
        )
        parser.add_argument(
            '--report-file',
            type=str,
            default=None,
            help='Optional JSON report output path.',
        )
        parser.add_argument(
            '--source-root',
            action='append',
            default=None,
            help=(
                'Optional extra source root to scan. Can be passed multiple times. '
                'By default the command scans XML_ROOT_URL, HTML_ROOT_URL, and PREVIEW_IMAGE_PATH.'
            ),
        )
        parser.add_argument(
            '--reference-root',
            action='append',
            default=None,
            help=(
                'Optional XML root to rewrite image references in. Can be passed '
                'multiple times. By default the command rewrites XML_ROOT_URL.'
            ),
        )
        parser.add_argument(
            '--skip-reference-rewrite',
            action='store_true',
            help='Only copy image files; do not rewrite saved XML image references.',
        )
        parser.add_argument(
            '--asset-url-prefix',
            type=str,
            default=None,
            help=(
                'Public URL prefix for centralized images. Defaults to <MEDIA_URL>/assets, for example /media/assets.'
            ),
        )
        parser.add_argument(
            '--delete-copied-files',
            '--delete-source-files',
            action='store_true',
            dest='delete_copied_files',
            help=(
                'Delete legacy source files after they have been copied into '
                'CENTRAL_IMAGE_STORAGE, or after an identical central file is found. '
                'With --dry-run, only report what would be deleted.'
            ),
        )

    def handle(self, *args, **options) -> None:
        dry_run = options.get('dry_run', False)
        report_file = options.get('report_file')
        skip_reference_rewrite = options.get('skip_reference_rewrite', False)
        delete_copied_files = options.get('delete_copied_files', False)

        central_assets_dir = Path(settings.CENTRAL_IMAGE_STORAGE).resolve()

        source_roots = self._get_source_roots(options)
        source_files = self._collect_source_files(source_roots)
        source_delete_candidates = []

        report = []
        counters = {
            'scanned': 0,
            'copied': 0,
            'skipped_existing': 0,
            'skipped_name_pattern': 0,
            'conflicts': 0,
            'reference_files_scanned': 0,
            'reference_files_updated': 0,
            'references_scanned': 0,
            'references_updated': 0,
            'references_skipped_missing_asset': 0,
            'references_skipped_conflict': 0,
            'reference_parse_errors': 0,
            'sources_would_delete': 0,
            'sources_deleted': 0,
            'source_delete_errors': 0,
            'source_delete_skipped_destination': 0,
            'source_delete_skipped_conflicts': 0,
        }
        known_asset_names = self._collect_existing_central_names(central_assets_dir)
        conflict_asset_names = set()

        if not source_files:
            self.stdout.write(self.style.WARNING('No legacy image files were found.'))

        for source_path in source_files:
            counters['scanned'] += 1

            if not LEGACY_IMAGE_NAME_RE.match(source_path.name):
                counters['skipped_name_pattern'] += 1
                report.append(
                    {
                        'source': str(source_path),
                        'status': 'skipped_name_pattern',
                    }
                )
                continue

            destination_path = central_assets_dir / source_path.name
            source_hash = self._hash_file(source_path)

            if destination_path.exists():
                destination_hash = self._hash_file(destination_path)
                if destination_hash == source_hash:
                    counters['skipped_existing'] += 1
                    known_asset_names.add(source_path.name)
                    report.append(
                        {
                            'source': str(source_path),
                            'destination': str(destination_path),
                            'status': 'already_present',
                            'sha256': source_hash,
                        }
                    )
                    source_delete_candidates.append((source_path, destination_path))
                    continue

                counters['conflicts'] += 1
                conflict_asset_names.add(source_path.name)
                known_asset_names.discard(source_path.name)
                report.append(
                    {
                        'source': str(source_path),
                        'destination': str(destination_path),
                        'status': 'conflict',
                        'source_sha256': source_hash,
                        'destination_sha256': destination_hash,
                    }
                )
                continue

            if dry_run:
                counters['copied'] += 1
                known_asset_names.add(source_path.name)
                report.append(
                    {
                        'source': str(source_path),
                        'destination': str(destination_path),
                        'status': 'would_copy',
                        'sha256': source_hash,
                    }
                )
                source_delete_candidates.append((source_path, destination_path))
                continue

            central_assets_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_path, destination_path)
            counters['copied'] += 1
            known_asset_names.add(source_path.name)
            report.append(
                {
                    'source': str(source_path),
                    'destination': str(destination_path),
                    'status': 'copied',
                    'sha256': source_hash,
                }
            )
            source_delete_candidates.append((source_path, destination_path))

        if not skip_reference_rewrite:
            reference_roots = self._get_reference_roots(options)
            reference_files = self._collect_reference_files(reference_roots)
            asset_url_prefix = self._asset_url_prefix(options.get('asset_url_prefix'))
            reference_report = self._rewrite_reference_files(
                reference_files=reference_files,
                known_asset_names=known_asset_names,
                conflict_asset_names=conflict_asset_names,
                asset_url_prefix=asset_url_prefix,
                dry_run=dry_run,
                counters=counters,
            )
            report.extend(reference_report)

        if delete_copied_files:
            if counters['conflicts'] and not dry_run:
                counters['source_delete_skipped_conflicts'] += len(source_delete_candidates)
                for source_path, destination_path in source_delete_candidates:
                    report.append(
                        {
                            'source': str(source_path),
                            'destination': str(destination_path),
                            'status': 'source_delete_skipped_conflicts',
                        }
                    )
            else:
                for source_path, destination_path in source_delete_candidates:
                    report.append(
                        self._delete_source_file(
                            source_path=source_path,
                            destination_path=destination_path,
                            dry_run=dry_run,
                            counters=counters,
                        )
                    )

        self.stdout.write(
            self.style.SUCCESS(
                'Migration complete: scanned={scanned}, copied={copied}, '
                'skipped_existing={skipped_existing}, skipped_name_pattern={skipped_name_pattern}, '
                'conflicts={conflicts}, reference_files_scanned={reference_files_scanned}, '
                'reference_files_updated={reference_files_updated}, '
                'references_updated={references_updated}, sources_deleted={sources_deleted}, '
                'sources_would_delete={sources_would_delete}, '
                'source_delete_errors={source_delete_errors}'.format(**counters)
            )
        )

        if report_file:
            report_path = Path(report_file).expanduser().resolve()
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_payload = {
                'dry_run': dry_run,
                'delete_copied_files': delete_copied_files,
                'source_roots': [str(path) for path in source_roots],
                'reference_roots': ([str(path) for path in reference_roots] if not skip_reference_rewrite else []),
                'central_assets_dir': str(central_assets_dir),
                'asset_url_prefix': (
                    self._asset_url_prefix(options.get('asset_url_prefix')) if not skip_reference_rewrite else None
                ),
                'counters': counters,
                'entries': report,
            }
            report_path.write_text(json.dumps(report_payload, indent=2), encoding='utf-8')
            self.stdout.write(self.style.SUCCESS(f'Wrote report to {report_path}'))

        if counters['conflicts']:
            raise CommandError('Migration completed with filename conflicts. Check the JSON report for details.')
        if counters['source_delete_errors']:
            raise CommandError(
                'Migration completed but some source files could not be deleted. Check the JSON report for details.'
            )

    def _get_source_roots(self, options):
        source_roots = [
            Path(settings.XML_ROOT_URL),
            Path(settings.HTML_ROOT_URL),
            Path(settings.PREVIEW_IMAGE_PATH),
        ]

        for extra_root in options.get('source_root') or []:
            source_roots.append(Path(extra_root))

        resolved_roots = []
        for root in source_roots:
            root_path = root.expanduser().resolve()
            if root_path.exists():
                resolved_roots.append(root_path)
            else:
                self.stdout.write(self.style.WARNING(f'Skipping missing source root: {root_path}'))

        return resolved_roots

    def _collect_source_files(self, source_roots):
        source_files = []

        for root_path in source_roots:
            if root_path == Path(settings.PREVIEW_IMAGE_PATH).expanduser().resolve():
                candidates = root_path.glob('*')
            else:
                candidates = root_path.rglob('assets/*')

            for candidate in candidates:
                if candidate.is_file():
                    source_files.append(candidate)

        return sorted({path.resolve() for path in source_files}, key=str)

    def _get_reference_roots(self, options):
        reference_roots = [Path(settings.XML_ROOT_URL)]

        for extra_root in options.get('reference_root') or []:
            reference_roots.append(Path(extra_root))

        resolved_roots = []
        for root in reference_roots:
            root_path = root.expanduser().resolve()
            if root_path.exists():
                resolved_roots.append(root_path)
            else:
                self.stdout.write(self.style.WARNING(f'Skipping missing reference root: {root_path}'))

        return resolved_roots

    def _collect_reference_files(self, reference_roots):
        reference_files = []

        for root_path in reference_roots:
            candidates = root_path.rglob('*') if root_path.is_dir() else [root_path]
            for candidate in candidates:
                if candidate.is_file() and candidate.name.endswith(XML_REFERENCE_SUFFIXES):
                    reference_files.append(candidate)

        return sorted({path.resolve() for path in reference_files}, key=str)

    def _collect_existing_central_names(self, central_assets_dir: Path):
        if not central_assets_dir.is_dir():
            return set()

        return {
            candidate.name
            for candidate in central_assets_dir.iterdir()
            if candidate.is_file() and LEGACY_IMAGE_NAME_RE.match(candidate.name)
        }

    def _asset_url_prefix(self, asset_url_prefix):
        if asset_url_prefix:
            return asset_url_prefix.rstrip('/')

        media_url = getattr(settings, 'MEDIA_URL', '/media/') or '/media/'
        if media_url.startswith(('http://', 'https://')):
            normalized_media_url = media_url.rstrip('/')
        else:
            if not media_url.startswith('/'):
                media_url = f'/{media_url}'
            normalized_media_url = media_url.rstrip('/')

        return f'{normalized_media_url}/assets'

    def _delete_source_file(self, source_path, destination_path, dry_run, counters):
        if source_path.resolve() == destination_path.resolve():
            counters['source_delete_skipped_destination'] += 1
            return {
                'source': str(source_path),
                'destination': str(destination_path),
                'status': 'source_delete_skipped_destination',
            }

        if dry_run:
            counters['sources_would_delete'] += 1
            return {
                'source': str(source_path),
                'destination': str(destination_path),
                'status': 'source_would_delete',
            }

        try:
            source_path.unlink()
        except OSError as exc:
            counters['source_delete_errors'] += 1
            return {
                'source': str(source_path),
                'destination': str(destination_path),
                'status': 'source_delete_error',
                'error': str(exc),
            }

        counters['sources_deleted'] += 1
        return {
            'source': str(source_path),
            'destination': str(destination_path),
            'status': 'source_deleted',
        }

    def _rewrite_reference_files(
        self,
        reference_files,
        known_asset_names,
        conflict_asset_names,
        asset_url_prefix,
        dry_run,
        counters,
    ):
        report = []
        parser = ET.XMLParser(remove_blank_text=False, recover=False)

        for reference_path in reference_files:
            counters['reference_files_scanned'] += 1

            try:
                tree = ET.parse(str(reference_path), parser)
            except ET.XMLSyntaxError as exc:
                counters['reference_parse_errors'] += 1
                report.append(
                    {
                        'source': str(reference_path),
                        'status': 'reference_parse_error',
                        'error': str(exc),
                    }
                )
                continue

            rewrites = []
            for element in tree.iter():
                if element.tag not in IMAGE_TAGS:
                    continue

                src = element.get('src')
                if not src:
                    continue

                counters['references_scanned'] += 1
                filename = self._legacy_asset_filename(src)
                if filename is None:
                    continue

                if filename in conflict_asset_names:
                    counters['references_skipped_conflict'] += 1
                    report.append(
                        {
                            'source': str(reference_path),
                            'status': 'reference_skipped_conflict',
                            'old_src': src,
                            'filename': filename,
                        }
                    )
                    continue

                if filename not in known_asset_names:
                    counters['references_skipped_missing_asset'] += 1
                    report.append(
                        {
                            'source': str(reference_path),
                            'status': 'reference_skipped_missing_asset',
                            'old_src': src,
                            'filename': filename,
                        }
                    )
                    continue

                new_src = f'{asset_url_prefix}/{filename}'
                if new_src == src:
                    continue

                element.set('src', new_src)
                rewrites.append(
                    {
                        'old_src': src,
                        'new_src': new_src,
                        'filename': filename,
                    }
                )

            if not rewrites:
                continue

            counters['reference_files_updated'] += 1
            counters['references_updated'] += len(rewrites)

            if not dry_run:
                tree.write(
                    str(reference_path),
                    encoding='utf-8',
                    pretty_print=True,
                    xml_declaration=False,
                )

            report.append(
                {
                    'source': str(reference_path),
                    'status': 'references_would_update' if dry_run else 'references_updated',
                    'rewrites': rewrites,
                }
            )

        return report

    def _legacy_asset_filename(self, src):
        for prefix in LEGACY_ASSET_PREFIXES:
            if src.startswith(prefix):
                filename = src[len(prefix) :]
                if LEGACY_IMAGE_NAME_RE.match(filename):
                    return filename
                return None

        return None

    def _hash_file(self, file_path: Path) -> str:
        digest = hashlib.sha256()
        with file_path.open('rb') as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b''):
                digest.update(chunk)
        return digest.hexdigest()
