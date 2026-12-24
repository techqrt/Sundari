from django.urls import path
from sunndari_apps.notifications import admin_bell

urlpatterns = [
    path('', admin_bell.bell_list, name='admin_bell_list'),
    path('read/', admin_bell.bell_read, name='admin_bell_read'),
]
