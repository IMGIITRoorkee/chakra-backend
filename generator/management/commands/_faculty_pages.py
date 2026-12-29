import csv
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q

from filemanager.models import Folder
from filemanager.utils.file import create_file
from filemanager.utils.folder import folder_is_hindi
from generator.constants import XML_FOLDER
from generator.models import XMLPage
from generator.utils.write_xml import write_xml


class FacultyPagesCommand(BaseCommand):
    """Creates one draft page per row of a CSV file. Subclasses say which columns it has and what a page holds."""

    columns = ()

    def get_folder(self, row):
        return find_department(row['department'])

    def get_name(self, row):
        """The page's file name, without the extension."""
        raise NotImplementedError

    def get_title(self, row):
        raise NotImplementedError

    def get_json(self, row, xml_page):
        raise NotImplementedError

    def add_arguments(self, parser):
        parser.add_argument('csv_file', help=f'UTF-8 CSV file with the columns {", ".join(self.columns)}')
        parser.add_argument('--dry-run', action='store_true', help='List the pages without creating them')

    def handle(self, *args, **options):
        pages = self.plan(self.read_rows(options['csv_file']))
        dry_run = options['dry_run']

        created = skipped = 0
        for folder, name, row in pages:
            path = os.path.join(folder.relative_path, name)
            if page_exists(folder, name):
                self.stdout.write(f'Exists: {path}')
                skipped += 1
                continue
            if not dry_run:
                self.create_page(folder, name, row)
            self.stdout.write(f'{"Would create" if dry_run else "Created"}: {path}')
            created += 1

        summary = f'{"Would create" if dry_run else "Created"} {created} draft pages, skipped {skipped}'
        self.stdout.write(self.style.SUCCESS(summary))

    def read_rows(self, csv_file):
        """The (line number, row) pairs of the file, without its empty rows."""
        try:
            # Excel starts a UTF-8 CSV with a byte order mark, which utf-8-sig drops.
            with open(csv_file, encoding='utf-8-sig', newline='') as handle:
                reader = csv.DictReader(handle, restkey='extra', restval='')
                missing = [column for column in self.columns if column not in (reader.fieldnames or [])]
                if missing:
                    raise CommandError(f'{csv_file} has no column named {", ".join(missing)}')
                return [(reader.line_num, row) for row in reader if any(row.values())]
        except (OSError, UnicodeDecodeError, csv.Error) as e:
            raise CommandError(f'Cannot read {csv_file}: {e}')

    def plan(self, rows):
        """The (folder, name, row) of every page. Raises a CommandError listing every bad row."""
        pages, problems, seen = [], [], set()
        for line, row in rows:
            try:
                if row.get('extra'):
                    raise ValueError('more cells than columns; put quotes around a value that has a comma')
                row = {column: row[column].strip() for column in self.columns}
                empty = [column for column in self.columns if not row[column]]
                if empty:
                    raise ValueError(f'{", ".join(empty)} is empty')
                folder, name = self.get_folder(row), self.get_name(row)
                if (folder.pk, name) in seen:
                    raise ValueError(f'{name} is already in the file for this department')
            except ValueError as e:
                problems.append(f'line {line}: {e}')
                continue
            seen.add((folder.pk, name))
            pages.append((folder, name, row))

        if problems:
            raise CommandError('No pages were created. Fix these rows first:\n' + '\n'.join(problems))
        return pages

    @transaction.atomic
    def create_page(self, folder, name, row):
        draft_file = create_file(parent_folder=folder, file_name=f'{name}.xml.draft', override=False)
        xml_page = XMLPage.objects.create(title=self.get_title(row), draft_file=draft_file)
        write_xml(self.get_json(row, xml_page), draft_file.path)


def page_exists(folder, name):
    names = (f'{name}.xml', f'{name}.xml.draft')
    return folder.files.filter(file_name__in=names).exists() or any(
        os.path.exists(os.path.join(folder.path, file_name)) for file_name in names
    )


def find_department(department):
    """The English XML folder with this name or full path."""
    matches = Folder.objects.filter(
        Q(folder_name=department) | Q(path_cache=department), path_cache__startswith=f'{XML_FOLDER}/'
    )
    folders = [folder for folder in matches if not folder_is_hindi(folder)]
    if not folders:
        raise ValueError(f'no folder named {department}')
    if len(folders) > 1:
        paths = ', '.join(sorted(folder.relative_path for folder in folders))
        raise ValueError(f'several folders are named {department}, use the full path of one: {paths}')
    return folders[0]
