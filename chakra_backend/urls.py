"""chakra_backend URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

from chakra_backend.views import health_check, readiness_check

handler404 = 'chakra_backend.api_errors.route_not_found'

urlpatterns = [
    path('admin/', admin.site.urls),
    path('chakra_auth/', include('chakra_auth.urls')),
    path('generator/', include('generator.urls')),
    path('filemanager/', include('filemanager.urls')),
    path('confman/', include('confman.urls')),
    path('health/', health_check, name='health-check'),
    path('ready/', readiness_check, name='readiness-check'),
]

if settings.DEBUG:
    urlpatterns.append(path('__debug__/', include('debug_toolbar.urls')))
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
