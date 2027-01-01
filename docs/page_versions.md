# Page versions

Every draft save and every publish of a page adds a `PageVersion` with the page's XML, so an earlier one can be put back. `generator/utils/page_history.py` has the rules.

## Endpoints

All three need the same permission as editing the page. Others get 403.

| Request | Answer |
|---|---|
| `GET /generator/xml_pages/<id>/versions/` | `count`, `next`, `previous` and `results`, newest first, 20 at a time (`?page=2`). Each has `id`, `time`, `action` (`Modified` or `Published`) and `user`, which is null if it isn't known |
| `GET /generator/xml_pages/<id>/versions/<vid>/` | `json`, `body_id` and `max_id` of that version, as `GET /generator/xml_pages/<id>/` gives them |
| `POST /generator/xml_pages/<id>/versions/<vid>/restore/` | Puts the version in the draft and answers like `GET /generator/xml_pages/<id>/`, with the `version` to send with the next save. The published page stays the same until the draft is published |

A restore is a save, so it adds a version and an edit log entry, and can be undone.

## What is kept

- The last 50 versions added to each page (`MAX_PAGE_VERSIONS`).
- A run of saves by one user within 5 minutes (`QUICK_SAVES_MINUTES`) keeps its first and its last save. The first one stays so that a mistake saved right after a long edit doesn't replace that edit.
- A save that changes nothing, or publishing again without a draft, adds nothing.
- Before a draft or a published file is replaced or discarded, its content is added if the history doesn't have it. This covers pages from before there was a history, and drafts written by the Hindi conversion or a script. The time is when the file was last written, and `user` is null. It counts as just added, so a full history doesn't drop it for being old.
- If the history already has it, the save or publish that replaces it doesn't remove that version to make room, even if it's the oldest. The next oldest goes instead.

Versions hold the page's XML and not its images. If an image was deleted, restoring an old version doesn't bring it back.
