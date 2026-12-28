from django.urls import path
from sunndari_apps.admin_panel.approvals_view import approvals_page, decide

urlpatterns = [
    path('', approvals_page, name='admin_approvals'),
    path('<str:type_key>/<int:record_id>/<str:action>/', decide, name='admin_approvals_decide'),
]
