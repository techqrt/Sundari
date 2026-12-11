import os

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.urls import path, reverse
from django.utils.html import format_html

from sunndari_apps.common.uploads import SAFE_CONTENT_TYPES

EMPTY = '—'


class PrivateFileAdminMixin:
    """Admin pages for models whose files live in PrivateMediaStorage (KYC documents, ticket attachments, original
    portfolio uploads). That storage has no URL on purpose, so Django's normal file widget, which links the current file,
    raises ValueError and the whole edit page returns 500. Each field named in private_file_fields is therefore left out
    of the form and shown instead as a read-only link to a view inside the admin, which only a logged-in admin allowed to
    view the object can open.

        class ArtistDocumentAdmin(PrivateFileAdminMixin, ModelAdmin):
            private_file_fields = ('file', 'back_file')"""

    private_file_fields = ()

    def get_exclude(self, request, obj=None):
        return tuple(super().get_exclude(request, obj) or ()) + tuple(self.private_file_fields)

    def get_readonly_fields(self, request, obj=None):
        links = tuple(f'{field}_link' for field in self.private_file_fields)
        return tuple(super().get_readonly_fields(request, obj)) + links

    def __getattr__(self, name):
        # Supplies the '<field>_link' read-only columns named above, one per private file field.
        if name.endswith('_link') and name[:-len('_link')] in type(self).private_file_fields:
            field = name[:-len('_link')]
            label = self.model._meta.get_field(field).verbose_name

            def link(obj):
                stored = getattr(obj, field, None) if obj is not None and obj.pk else None
                if not stored:
                    return EMPTY
                info = self.model._meta.app_label, self.model._meta.model_name
                url = reverse(f'admin:{info[0]}_{info[1]}_private_file', args=[obj.pk, field])
                return format_html('<a href="{}" target="_blank" rel="noopener">Open {}</a>', url, os.path.basename(stored.name))
            return admin.display(description=str(label).capitalize())(link)
        raise AttributeError(name)

    def get_urls(self):
        info = self.model._meta.app_label, self.model._meta.model_name
        own = [path(
            '<path:object_id>/private-file/<str:field>/',
            self.admin_site.admin_view(self.private_file_view),
            name=f'{info[0]}_{info[1]}_private_file',
        )]
        return own + super().get_urls()

    def private_file_view(self, request, object_id, field):
        if field not in self.private_file_fields:
            raise Http404
        obj = self.get_object(request, object_id)
        if obj is None:
            raise Http404
        if not self.has_view_permission(request, obj):
            raise PermissionDenied
        stored = getattr(obj, field)
        if not stored:
            raise Http404
        try:
            handle = stored.storage.open(stored.name, 'rb')
        except (FileNotFoundError, ValueError):
            raise Http404
        extension = os.path.splitext(stored.name)[1].lower()
        safe_type = SAFE_CONTENT_TYPES.get(extension)
        response = FileResponse(handle, content_type=safe_type or 'application/octet-stream')
        # Same headers as the app's own document route: allow-listed types open in the tab, anything else downloads,
        # and the file can never run script or be cached.
        disposition = 'inline' if safe_type else 'attachment'
        response['Content-Disposition'] = f'{disposition}; filename="{self.model._meta.model_name}_{obj.pk}_{field}{extension}"'
        response['X-Content-Type-Options'] = 'nosniff'
        response['Content-Security-Policy'] = "sandbox; default-src 'none'"
        response['Cache-Control'] = 'private, no-store'
        return response
