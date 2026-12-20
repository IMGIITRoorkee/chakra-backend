# Centralized Image Storage

This document is the working reference for the centralized image storage change and the `migrate_central_images` management command.

## What Changed

Chakra image uploads now use one central asset directory instead of writing new images into each XML node's local `assets` folder.

- `CENTRAL_IMAGE_STORAGE` stores the canonical image files.
- `MEDIA_URL/assets/<filename>` is the public URL shape returned by the image API.
- Uploaded filenames keep the existing page hash prefix format: `<sha256(xml_page_pk)>_<filename>`.
- The image API lists files by page hash prefix.
- The image API deletes from the central store.
- Preview renders HTML only; it no longer copies images into `PREVIEW_IMAGE_PATH`.
- Publish refreshes the published HTML node `assets` folder from central storage for the page being published.

The setting is defined in `chakra_backend/settings.py`:

```python
CENTRAL_IMAGE_STORAGE = env(
    'CENTRAL_IMAGE_STORAGE',
    default=os.path.join(MEDIA_ROOT, 'assets')
)
```

The deployment stencil includes:

```bash
export CENTRAL_IMAGE_STORAGE=/media_files/assets
```

## Runtime Flow

Upload:

1. `POST /generator/image/` receives `image` and `xml_page_pk`.
2. The backend validates the uploaded file with Pillow.
3. The file is saved to `CENTRAL_IMAGE_STORAGE`.
4. The response returns a public URL such as `/media/assets/<page_hash>_<filename>`.

List:

1. `GET /generator/image/?xml_page_pk=<id>` scans `CENTRAL_IMAGE_STORAGE`.
2. Files starting with the page hash are returned.
3. Each response item includes `value`, `key`, and `label`.

Delete:

1. `DELETE /generator/image/?xml_page_pk=<id>&image_name=<name>` checks permissions.
2. The backend matches the requested name against central storage files for that page.
3. The matching central file is removed.

Preview:

1. `GET /generator/preview/?xml_page_pk=<id>` resolves the draft or published XML file.
2. The backend calls `generate_html(..., write_stdout=True)`.
3. HTML is returned directly; no preview image copy is performed.

Publish:

1. The XML page is rendered into the published HTML file.
2. Existing page-prefixed files in the published HTML `assets` folder are removed.
3. Matching page-prefixed files are copied from `CENTRAL_IMAGE_STORAGE` into the published HTML `assets` folder.

## Migration Command

The command is:

```bash
python manage.py migrate_central_images
```

It migrates old image files into `CENTRAL_IMAGE_STORAGE` and can rewrite saved XML references to the new public central URL.
By default it is non-destructive: legacy source files are left in place.

By default it scans:

- `XML_ROOT_URL` recursively for `assets/*`
- `HTML_ROOT_URL` recursively for `assets/*`
- `PREVIEW_IMAGE_PATH` for direct files

It only migrates filenames matching the existing page-hash convention:

```text
<64 hex chars>_<filename>
```

## What The Migration Does

For files:

- Collects legacy image files from the configured source roots.
- Skips files that do not match the page-hash filename pattern.
- Copies matching files into `CENTRAL_IMAGE_STORAGE`.
- Does not delete or move legacy source files unless `--delete-copied-files` is passed.
- If a destination file already exists with the same checksum, it is treated as already migrated.
- If a destination file exists with the same name but different content, it records a conflict and exits with an error after writing the report.

For XML references:

- Scans `.xml` and `.draft` files under `XML_ROOT_URL` by default.
- Looks at `Image` and `FluidImage` tags.
- Rewrites legacy `src` values that start with:
  - `./assets/`
  - `assets/`
  - `/assets/`
- Rewrites only when the referenced filename exists in central storage and is not conflicted.
- Produces new references like `/media/assets/<filename>` unless `--asset-url-prefix` is supplied.

## Recommended Usage

Start with a dry run and a report:

```bash
python manage.py migrate_central_images \
  --dry-run \
  --report-file /tmp/central-image-migration-dry-run.json
```

Review the report:

- `would_copy`: file would be copied to central storage.
- `already_present`: central copy already exists with matching checksum.
- `conflict`: same filename exists in central storage but content differs.
- `skipped_name_pattern`: file does not match `<page_hash>_<filename>`.
- `references_would_update`: XML references would be rewritten.
- `reference_skipped_missing_asset`: XML reference points to a file not found in central storage.
- `reference_skipped_conflict`: XML reference points to a conflicted filename.
- `reference_parse_error`: XML file could not be parsed.
- `source_would_delete`: source file would be deleted if `--delete-copied-files` was run without `--dry-run`.
- `source_deleted`: source file was deleted after a successful copy or matching existing central file.
- `source_delete_error`: source file could not be deleted.
- `source_delete_skipped_conflicts`: source deletion was skipped because filename conflicts were found.
- `source_delete_skipped_destination`: source and destination were the same path, so deletion was skipped.

Run the real migration after the dry run looks clean:

```bash
python manage.py migrate_central_images \
  --report-file /tmp/central-image-migration.json
```

Run copy-only migration when you do not want XML files changed:

```bash
python manage.py migrate_central_images \
  --skip-reference-rewrite \
  --report-file /tmp/central-image-copy-only.json
```

Run a dry run that also reports which legacy files would be deleted:

```bash
python manage.py migrate_central_images \
  --dry-run \
  --delete-copied-files \
  --report-file /tmp/central-image-delete-dry-run.json
```

Delete legacy source files after a real migration:

```bash
python manage.py migrate_central_images \
  --delete-copied-files \
  --report-file /tmp/central-image-migration-delete-sources.json
```

`--delete-source-files` is also accepted as an alias for `--delete-copied-files`.

Deletion only applies to legacy source files that were copied into central storage, or files whose matching central copy already exists with the same checksum. Files with conflicts, files skipped by name pattern, and missing files are not deleted. If conflicts are found during a real run, source deletion is skipped and recorded in the report.

Use custom scan roots when validating a subset:

```bash
python manage.py migrate_central_images \
  --source-root /website/XML/Departments/CSE \
  --reference-root /website/XML/Departments/CSE \
  --report-file /tmp/central-image-cse.json
```

Use a custom public URL prefix if the deployment does not serve images from `/media/assets`:

```bash
python manage.py migrate_central_images \
  --asset-url-prefix https://example.com/media/assets \
  --report-file /tmp/central-image-migration.json
```

## Before Running In Production

- Confirm `CENTRAL_IMAGE_STORAGE` exists or that the process can create it.
- Confirm the web server serves the central directory at the public media URL.
- Confirm the backend process can read legacy `XML_ROOT_URL`, `HTML_ROOT_URL`, and `PREVIEW_IMAGE_PATH`.
- Run a dry run and inspect conflicts before writing anything.
- Run a second dry run with `--delete-copied-files` before deleting legacy source files.
- Back up XML content before allowing reference rewrites.
- Back up legacy asset folders before running with `--delete-copied-files`.
- Keep the JSON report from the real migration.

## After Running

- Confirm the command summary reports no conflicts.
- Check that expected files exist in `CENTRAL_IMAGE_STORAGE`.
- Open a few migrated XML pages and confirm image `src` values point to `/media/assets/...`.
- Upload a new image and verify it appears in `CENTRAL_IMAGE_STORAGE`.
- Preview a page and confirm image URLs load.
- Publish a page and confirm page-prefixed images are refreshed in the published HTML `assets` folder.

## Notes And Limits

- The command does not delete old files from XML, HTML, or preview folders unless `--delete-copied-files` is passed.
- The command does not migrate unprefixed image filenames.
- XML rewriting is limited to `Image` and `FluidImage` tags.
- The command raises an error if filename conflicts are found, even after writing the report.
- If image filenames contain spaces from older uploads, the API can still list and delete them, while new uploads use space-to-underscore sanitized names.
