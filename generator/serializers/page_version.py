from rest_framework import serializers

from chakra_auth.serializers.users import ChakraUserSerializer
from generator.models import PageVersion


class PageVersionSerializer(serializers.ModelSerializer):
    """
    One entry in the list of a page's versions, without its content. `user` is null if it isn't known.
    """

    user = ChakraUserSerializer(read_only=True)
    action = serializers.CharField(source='get_action_display')

    class Meta:
        model = PageVersion
        fields = ['id', 'time', 'action', 'user']
