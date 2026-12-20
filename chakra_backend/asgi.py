"""
ASGI config for chakra_backend project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.0/howto/deployment/asgi/
"""

import os

from django.core.asgi import get_asgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'chakra_backend.settings')

# Build the Django app first so the app registry is ready before URL modules import models.
django_asgi_app = get_asgi_application()

from channels.auth import AuthMiddlewareStack  # noqa: E402
from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from django.urls import path  # noqa: E402

from generator.consumers import ProgressConsumer  # noqa: E402

websocket_urlpatterns = [
    path('ws/progress/', ProgressConsumer.as_asgi(), name='progress'),
]

application = ProtocolTypeRouter(
    {'http': django_asgi_app, 'websocket': AuthMiddlewareStack(URLRouter(websocket_urlpatterns))}
)
