"""The version history of a page: what is kept, and for how long. See docs/page_versions.md."""

import os
from datetime import datetime, timedelta, timezone

from django.db import transaction
from django.utils.timezone import now

from chakra_auth.constants import MODIFIED
from generator.constants import MAX_PAGE_VERSIONS, QUICK_SAVES_MINUTES
from generator.models.page import XMLPage
from generator.models.page_version import PageVersion


def record_version(xml_page, file, action, user=None, separate=False, replaced=None):
    """Add what `file` contains now to the page's history, as the result of `action`.

    A run of quick saves by one user keeps its first and its last save. The first one stays so that a
    mistake saved right after a long edit doesn't replace that edit. `separate` turns this off.

    `replaced` is what `keep_current` gave for the content this replaces. It isn't removed to make room.
    """
    content = _read(file)
    if content is None:
        return
    with transaction.atomic():
        _lock(xml_page)
        newest = list(xml_page.versions.all()[:2])
        if newest and newest[0].action == action and bytes(newest[0].content) == content:
            return
        if not separate and _is_quick_save(newest, action, user):
            newest[0].content = content
            newest[0].time = now()
            newest[0].save(update_fields=['content', 'time'])
            return
        PageVersion.objects.create(page=xml_page, user=user, action=action, content=content, time=now())
        _remove_old_versions(xml_page, replaced)


def keep_current(xml_page, file, action=MODIFIED):
    """Call before `file` is overwritten or deleted. Adds its content if the history doesn't have it.

    That's the case for pages from before there was a history, and for drafts written by a task or a script.
    Gives the version that has the content, to pass to `record_version` as `replaced`.
    """
    content = _read(file)
    if content is None:
        return None
    with transaction.atomic():
        _lock(xml_page)
        version = xml_page.versions.filter(content=content).order_by('-pk').first()
        if version:
            return version
        written = datetime.fromtimestamp(os.path.getmtime(file.path), tz=timezone.utc)
        version = PageVersion.objects.create(page=xml_page, action=action, content=content, time=written)
        _remove_old_versions(xml_page)
        return version


def _read(file):
    if file is None:
        return None
    try:
        with open(file.path, 'rb') as handle:
            return handle.read()
    except FileNotFoundError:
        return None


def _lock(xml_page):
    """Two saves at once would otherwise both compare themselves with the same newest version."""
    XMLPage.objects.select_for_update().filter(pk=xml_page.pk).first()


def _is_quick_save(newest, action, user):
    if user is None or action != MODIFIED or len(newest) < 2:
        return False
    if any(version.action != MODIFIED or version.user_id != user.pk for version in newest):
        return False
    return now() - newest[1].time <= timedelta(minutes=QUICK_SAVES_MINUTES)


def _remove_old_versions(xml_page, replaced=None):
    # By when they were added, not by `time`: `keep_current` gives a version the time its file was written, so by
    # `time` it would often be the oldest, and removed again straight away.
    kept = list(xml_page.versions.order_by('-pk').values_list('pk', flat=True)[:MAX_PAGE_VERSIONS])
    if replaced and replaced.pk not in kept:
        kept[-1] = replaced.pk
    xml_page.versions.exclude(pk__in=kept).delete()
