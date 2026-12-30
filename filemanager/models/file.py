import os

from django.conf import settings
from django.contrib.contenttypes.fields import GenericRelation
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.db.models import Model
from django.db.models.signals import post_save, pre_delete
from django.utils.translation import gettext_lazy as _

from chakra_auth.models import Permission
from chakra_backend.settings import BASE_PROTECTED_URL
from filemanager.models.folder import Folder
from filemanager.utils.upload_to import upload_to

network_storage = FileSystemStorage(
    location=settings.PERSONAL_ROOT,
    base_url=BASE_PROTECTED_URL,
)


def get_network_storage():
    """
    Give migrations a name to record, so they don't pick up this machine's PERSONAL_ROOT and base URL
    """
    return network_storage


class File(Model):
    """
    This Model holds information about a file
    """

    file_name = models.CharField(
        max_length=500,
        default='undefined file',
    )
    upload = models.FileField(upload_to=upload_to, storage=get_network_storage, max_length=1000000)
    folder = models.ForeignKey(
        to=Folder,
        related_name='files',
        on_delete=models.CASCADE,
    )

    permissions = GenericRelation(Permission, related_query_name='files')

    class Meta:
        unique_together = ('file_name', 'folder')

    @property
    def path(self):
        return os.path.join(settings.PERSONAL_ROOT, self.folder.get_path(), self.file_name)

    @property
    def relative_path(self):
        return os.path.join(self.folder.get_path(), self.file_name)

    @property
    def file_url(self):
        return os.path.join(BASE_PROTECTED_URL, self.upload.name)

    def __str__(self):
        """
        Return the string representation of the model
        """
        file_name = self.file_name
        return f'{self.id}: {file_name}--{self.relative_path}'

    def clean(self):
        if os.path.exists(self.path):
            raise ValidationError(_('file with same name already exists'))

    def save(self, *args, **kwargs):
        if kwargs.get('overide') is None:
            self.clean()
            super(File, self).save(*args, **kwargs)
        else:
            kwargs.pop('overide', None)
            super(File, self).save(*args, **kwargs)


def remove_file(sender, instance, **kwargs):
    path = instance.path
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError:
        pass


def correct_name(sender, instance, **kwargs):
    created = kwargs.get('created', True)
    if created:
        os_file_name = os.path.basename(instance.upload.name)
        if os_file_name != instance.file_name:
            instance.file_name = os_file_name
            instance.save(overide=True)


pre_delete.connect(remove_file, sender=File)
post_save.connect(correct_name, sender=File)
