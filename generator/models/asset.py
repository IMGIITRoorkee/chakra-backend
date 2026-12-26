from functools import partial
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from django.db import models, transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver


class Asset(models.Model):
    """One stored file per distinct payload, independent of its editor labels."""

    digest = models.CharField(max_length=64, unique=True)
    file = models.FileField(upload_to='assets/', db_index=True)

    @classmethod
    @transaction.atomic
    def store(cls, content, name):
        digest = sha256()
        for chunk in content.chunks():
            digest.update(chunk)
        asset, created = cls.objects.select_for_update().get_or_create(digest=digest.hexdigest())
        if created:
            content.seek(0)
            asset.file.save(f'{uuid4().hex}{Path(name).suffix.lower()}', content)
        return asset


class PageImage(models.Model):
    """Uploads stay in the picker even before the editor inserts them into XML."""

    page = models.ForeignKey('XMLPage', on_delete=models.CASCADE, related_name='images')
    asset = models.ForeignKey(Asset, on_delete=models.PROTECT, related_name='images')
    name = models.TextField()
    uploaded = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['page', 'name'], name='unique_page_image_name')]

    def as_option(self):
        return {'value': self.asset.file.url, 'key': self.name, 'label': self.name}


def _delete_if_unused(asset_id):
    with transaction.atomic():
        asset = Asset.objects.select_for_update().filter(pk=asset_id).first()
        if asset and not asset.images.exists():
            asset.delete()
            transaction.on_commit(partial(asset.file.delete, save=False))


@receiver(post_delete, sender=PageImage)
def release_asset(sender, instance, **kwargs):
    # A cascade can remove several links, or the outer transaction may roll back.
    transaction.on_commit(partial(_delete_if_unused, instance.asset_id))
