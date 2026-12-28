from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView, SpectacularRedocView

urlpatterns = [
    # Must come before admin.site.urls, which would otherwise answer every /admin/... path itself.
    path('admin/notifications/bell/', include('sunndari_apps.notifications.admin_bell_urls')),
    path('admin/approvals/', include('sunndari_apps.admin_panel.approvals_urls')),
    path('admin/', admin.site.urls),

    # API Docs
    path('api/schema/', SpectacularAPIView.as_view(), name='schema'),
    path('docs/', SpectacularSwaggerView.as_view(url_name='schema'), name='swagger-ui'),
    path('redoc/', SpectacularRedocView.as_view(url_name='schema'), name='redoc'),

    # Auth & Users
    path('auth/', include('sunndari_apps.authentication.urls')),
    path('users/', include('sunndari_apps.users.urls')),

    # Lookup / Master Data
    path('core/', include('sunndari_apps.core.urls')),
    path('helper/', include('sunndari_apps.helper_apis.urls')),

    # Business Modules
    path('artists/', include('sunndari_apps.artists.urls')),
    path('public/', include('sunndari_apps.artists.public_urls')),
    path('customers/', include('sunndari_apps.customers.urls')),
    path('customers/payments/', include('sunndari_apps.payments.urls')),
    path('customers/chatbot/', include('sunndari_apps.chatbot.customer_urls')),
    path('artists/chatbot/', include('sunndari_apps.chatbot.artist_urls')),
    path('customers/wallet/', include('sunndari_apps.wallet.urls')),
    path('notifications/', include('sunndari_apps.notifications.urls')),
    path('chat/', include('sunndari_apps.chat.urls')),
    path('help_center/', include('sunndari_apps.help_center.urls')),

    # Admin Panel
    path('admin-panel/', include('sunndari_apps.admin_panel.urls')),

    # Activity Log
    path('activity/', include('sunndari_apps.activity_log.urls')),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)
