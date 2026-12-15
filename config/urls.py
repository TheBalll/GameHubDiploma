"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.1/topics/http/urls/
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
from django.contrib import admin
from django.templatetags.static import static as static_url
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from django.views.decorators.http import require_GET
from django.views.generic import RedirectView
from games.community_views import asset, protected
from games.presentation import continue_presentation, social_page

handler403 = 'config.error_views.forbidden'
handler404 = 'config.error_views.not_found'
handler500 = 'config.error_views.server_error'

urlpatterns = [
    path('favicon.ico', RedirectView.as_view(url=static_url('games/favicon.svg'))),
    path('presentation/<path:page>', continue_presentation, name='presentation_continue'),
    path('demo/<path:page>', social_page, {"sandbox": False}, name='demo_page'),
    path('sandbox/<path:page>', social_page, {"sandbox": True}, name='sandbox_page'),
    path('admin/', admin.site.urls),
    path('communities/', include('games.community_urls')),
    path('teammates/', include('games.teammate_urls')),
    path('games-demo-assets/<str:filename>', protected(require_GET(asset)), name='community_demo_asset'),
    path('', include('games.urls')),
]

if settings.DEBUG:
    urlpatterns += static(
        settings.MEDIA_URL,
        document_root=settings.MEDIA_ROOT
    )
