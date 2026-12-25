from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import redirect
from django.urls import path, reverse
from unfold.admin import ModelAdmin

from sunndari_apps.authentication.models import User
from sunndari_apps.common.admin_private_files import PrivateFileAdminMixin
from sunndari_apps.common.admin_columns import related_column, preview_column
from sunndari_apps.help_center.models import (
    SupportConversation, SupportMessage, SupportTicket, SupportTicketAttachment,
)
from sunndari_apps.help_center.services import SupportChatService
from sunndari.config import Configurations


def sundari_admin_for(staff_user):
    """The Sundari admin user a Django staff member writes as: the one with the same email; or, when none has it, the only active admin
    there is. None when it cannot be told (then no reply is sent, rather than one under the wrong name)."""
    admins = User.objects.filter(role=SupportChatService.ADMIN_ROLE, is_active=True)
    if getattr(staff_user, 'email', None):
        match = admins.filter(email__iexact=staff_user.email).first()
        if match:
            return match
    only = list(admins[:2])
    return only[0] if len(only) == 1 else None


class ConversationThreadMixin:
    """Shows a conversation's messages under the form and lets an admin reply from the same page. A reply is always a NEW message sent
    through SupportChatService.send_admin_message (same rules, same notification to the customer as the help-center chat); nothing
    already written is ever edited."""
    change_form_after_template = 'help_center/admin/thread_panel.html'

    def conversation_for(self, obj):
        raise NotImplementedError

    def get_urls(self):
        info = (self.model._meta.app_label, self.model._meta.model_name)
        return [path('<path:object_id>/reply/', self.admin_site.admin_view(self.reply_view), name='%s_%s_reply' % info)] + super().get_urls()

    def render_change_form(self, request, context, add=False, change=False, form_url='', obj=None):
        conversation = self.conversation_for(obj) if obj is not None and change else None
        if conversation is not None:
            info = (self.model._meta.app_label, self.model._meta.model_name)
            rows = []
            for message in SupportMessage.objects.filter(conversation=conversation).select_related('sender').order_by('created_at', 'message_id'):
                rows.append({
                    'sender_name': message.sender.name or message.sender.phone_number or f'User #{message.sender_id}',
                    'role_label': (message.sender.role or '').title(), 'is_admin': message.sender.role == SupportChatService.ADMIN_ROLE,
                    'content': message.content, 'created_at': message.created_at,
                })
            context.update({
                'thread_ready': True, 'thread': rows, 'can_reply': conversation.status != 'closed' and self.has_change_permission(request, obj),
                'reply_url': reverse('admin:%s_%s_reply' % info, args=[obj.pk]), 'reply_max_length': SupportChatService.MESSAGE_MAX_LENGTH,
            })
        return super().render_change_form(request, context, add=add, change=change, form_url=form_url, obj=obj)

    def reply_view(self, request, object_id):
        obj = self.get_object(request, object_id)
        if obj is None:
            raise Http404
        if request.method != 'POST' or not self.has_change_permission(request, obj):
            raise PermissionDenied
        back = redirect(reverse('admin:%s_%s_change' % (self.model._meta.app_label, self.model._meta.model_name), args=[obj.pk]) + '#support-thread')
        conversation = self.conversation_for(obj)
        sender = sundari_admin_for(request.user)
        if conversation is None:
            messages.error(request, 'This has no conversation to reply in.')
        elif sender is None:
            messages.error(request, 'Your login is not linked to a Sundari admin user (no active admin has your email), so the reply was not sent.')
        else:
            try:
                SupportChatService.send_admin_message(
                    conversation_id=conversation.conversation_id, admin_user_id=sender.user_id, content=request.POST.get('content', ''),
                )
            except ValueError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, 'Reply sent. The customer has been notified.')
        return back


@admin.register(SupportConversation)
class SupportConversationAdmin(ConversationThreadMixin, ModelAdmin):
    list_display = ('conversation_id', 'customer', 'subject', 'ticket', 'status', 'created_at')
    search_fields = ('subject', 'customer__name', 'customer__phone_number')
    # The customer's subject is part of what they submitted; the status stays editable.
    readonly_fields = ('customer', 'subject', 'ticket', 'created_at', 'closed_at')

    def conversation_for(self, obj):
        return obj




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
class SupportTicketAdmin(ConversationThreadMixin, ModelAdmin):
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

    def conversation_for(self, obj):
        return SupportConversation.objects.filter(ticket=obj).first()


@admin.register(SupportTicketAttachment)
class SupportTicketAttachmentAdmin(PrivateFileAdminMixin, ModelAdmin):
    private_file_fields = ('file',)
    list_display = ('attachment_id', 'ticket_subject', 'user_name', 'created_at')
    search_fields = ('ticket__subject', 'ticket__user__name', 'ticket__user__phone_number')
    list_select_related = ('ticket__user',)
    ticket_subject = related_column('Ticket', 'ticket__subject')
    user_name = related_column('User', 'ticket__user__name', 'ticket__user__phone_number')
