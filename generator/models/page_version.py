from django.db import models

from chakra_auth.constants import ACTIONS
from chakra_auth.models import ChakraUser
from generator.models.page import XMLPage


class PageVersion(models.Model):
    """
    What a page contained after a save or a publish. See generator/utils/page_history.py for when
    versions are made and removed.
    """

    page = models.ForeignKey(XMLPage, on_delete=models.CASCADE, related_name='versions')
    # Null when no Chakra user is known, such as for the faculty app.
    user = models.ForeignKey(ChakraUser, on_delete=models.SET_NULL, null=True, related_name='page_versions')
    time = models.DateTimeField()
    action = models.CharField(max_length=1, choices=ACTIONS)
    # The exact bytes of the XML file, because the file names its own encoding.
    content = models.BinaryField()

    class Meta:
        app_label = 'generator'
        ordering = ['-time', '-id']
        indexes = [models.Index(fields=['page', '-time', '-id'], name='page_version_newest')]

    def __str__(self):
        return f'{self.id}:{self.action}|{self.page_id}'
