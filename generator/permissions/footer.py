from django.db.models import Q
from rest_framework.permissions import IsAuthenticated

from chakra_auth.constants import NODE_MAINTAINER
from filemanager.models import Folder
from generator.models import Footer


def maintains_folder(user, folder):
    """Whether the user is a node maintainer of this folder or of a folder above it."""
    return folder.ancestors().filter(permissions__role=NODE_MAINTAINER, permissions__user=user).exists()


def footers_maintained_by(user):
    """The footers of every folder the user maintains, and of the folders inside them."""
    maintained = Folder.objects.filter(permissions__role=NODE_MAINTAINER, permissions__user=user)
    within = Q(folder__in=maintained)
    for folder in maintained:
        within |= Q(folder__path_cache__startswith=folder.get_path() + '/')
    return Footer.objects.filter(within)


class FooterPermission(IsAuthenticated):
    """
    Check permissions for Footer configuration.
    Only Node Maintainers of a folder can modify its footer config.
    """

    valid_roles = [NODE_MAINTAINER]

    def has_permission(self, request, view):
        """
        Check if user is authenticated for list/create operations
        """
        if not super().has_permission(request, view):
            return False

        user = request.user
        if user.is_chakra_admin:
            return True

        # For POST requests, check if user has permission on the folder
        if request.method == 'POST':
            try:
                folder = Folder.objects.get(id=request.data.get('folder'))
            except (Folder.DoesNotExist, TypeError, ValueError):
                return False
            return maintains_folder(user, folder)

        return True

    def has_object_permission(self, request, view, obj):
        """
        Check if the user has access to the specific footer config
        """
        user = request.user
        if user.is_chakra_admin:
            return True

        if request.method in ['GET', 'PUT', 'PATCH', 'DELETE']:
            return maintains_folder(user, obj.folder)
        return False
