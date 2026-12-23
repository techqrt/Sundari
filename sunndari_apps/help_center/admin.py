from django.contrib import admin
from unfold.admin import ModelAdmin
from sunndari_apps.common.admin_private_files import PrivateFileAdminMixin
from sunndari_apps.common.admin_columns import related_column, preview_column
from sunndari_apps.help_center.models import (
    SupportConversation, SupportMessage, SupportTicket, SupportTicketAttachment,
)


@admin.register(SupportConversation)
class SupportConversationAdmin(ModelAdmin):
    list_display = ('conversation_id', 'customer', 'subject', 'status', 'created_at')
    search_fields = ('subject', 'customer__name', 'customer__phone_number')
    # The customer's subject is part of what they submitted; the status stays editable.
    readonly_fields = ('customer', 'subject', 'created_at', 'closed_at')




@admin.register(SupportMessage)
class SupportMessageAdmin(ModelAdmin):
    list_display = ('message_id', 'conversation', 'sender_name', 'content_preview', 'created_at')
    search_fields = ('content', 'sender__name', 'sender__phone_number')
    list_select_related = ('conversation', 'sender')
    sender_name = related_column('Sender', 'sender__name', 'sender__phone_number')
    content_preview = preview_column('Message', 'content')
    # Messages are a record of what was said. Replies are sent through the help-center API, so the admin only reads them:
    # nothing is editable, added or deleted here (a delete would also drop the history).
    readonly_fields = ('conversation', 'sender', 'content', 'created_at')

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(SupportTicket)
class SupportTicketAdmin(ModelAdmin):
    list_display = ('ticket_id', 'user_name', 'issue_type', 'subject', 'status', 'booking', 'created_at')
    list_filter = ('status', 'issue_type')
    search_fields = ('subject', 'description', 'user__name', 'user__phone_number')
    list_select_related = ('user', 'booking')
    date_hierarchy = 'created_at'
    user_name = related_column('User', 'user__name', 'user__phone_number')
    # What the user submitted is read-only; the admin can still move the status and write the resolution note.
    readonly_fields = ('user', 'booking', 'issue_type', 'subject', 'description', 'created_at', 'updated_at')

    def has_add_permission(self, request):
        return False


@admin.register(SupportTicketAttachment)
class SupportTicketAttachmentAdmin(PrivateFileAdminMixin, ModelAdmin):
    private_file_fields = ('file',)
    list_display = ('attachment_id', 'ticket_subject', 'user_name', 'created_at')
    search_fields = ('ticket__subject', 'ticket__user__name', 'ticket__user__phone_number')
    list_select_related = ('ticket__user',)
    ticket_subject = related_column('Ticket', 'ticket__subject')
    user_name = related_column('User', 'ticket__user__name', 'ticket__user__phone_number')
