import os

from django.utils.deconstruct import deconstructible


def upload_to(instance, filename):
    """
    Compute the location of where to store the file
    :param instance: the instance to which file is being uploaded
    :param filename: the original name of the file, unused because the instance has its own
    :return: the path to the uploaded file
    """
    return os.path.join(str(instance.folder.get_path()), instance.file_name)


@deconstructible
class UploadTo:
    """
    Kept because migrations up to 0009 import it. New code uses upload_to
    """

    def __init__(self, app_name, folder_name):
        pass

    def __call__(self, instance, filename):
        return upload_to(instance, filename)
