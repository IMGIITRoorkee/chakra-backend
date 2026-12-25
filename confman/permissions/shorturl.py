from rest_framework.permissions import IsAuthenticated

from confman.models import Shorturl


class MaintainsShorturlTarget(IsAuthenticated):
    """Whoever maintains the page or folder a short URL points to, and every chakra admin."""

    def has_object_permission(self, request, view, obj):
        if request.user.is_chakra_admin:
            return True
        # Creating passes the page or folder itself; the detail routes pass the Shorturl row.
        target = obj.content_object if isinstance(obj, Shorturl) else obj
        maintainers = getattr(target, 'maintainers', None)
        return maintainers is not None and maintainers.filter(user=request.user).exists()
