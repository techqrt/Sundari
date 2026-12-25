from django.db import transaction
from sunndari_apps.authentication.models import User
from sunndari_apps.help_center.models.conversation import SupportConversation
from sunndari_apps.help_center.models.message import SupportMessage
from sunndari_apps.help_center.models.ticket import SupportTicket
from sunndari_apps.notifications.utils import NotificationService
from sunndari.constants import Constants


class SupportChatService:
    """Single source of truth for Help Center chat eligibility, participant
    authorization, and conversation lifecycle — mirrors chat.services.ChatService
    for the Customer <-> Admin support context."""

    ADMIN_ROLE = 'admin'
    MESSAGE_MAX_LENGTH = 2000

    @staticmethod
    def is_admin(user_id: int) -> bool:
        return User.objects.filter(user_id=user_id, role=SupportChatService.ADMIN_ROLE).exists()

    @staticmethod
    def assert_admin(user_id: int) -> None:
        if not SupportChatService.is_admin(user_id=user_id):
            raise ValueError(Constants.forbidden_resource)

    @staticmethod
    def get_conversation_for_customer(customer_id: int) -> dict:
        """Returns None, not an error, when the customer/artist has never started a
        support chat — that's a normal empty state (nothing to show yet), not a failure.
        Callers render it as their own appropriate empty shape."""
        return SupportConversation.get_open_for_customer(customer_id=customer_id)

    @staticmethod
    def get_conversation_for_admin(conversation_id: int, user_id: int) -> dict:
        SupportChatService.assert_admin(user_id=user_id)
        conversation = SupportConversation.get(conversation_id=conversation_id)
        if not conversation:
            raise ValueError(Constants.conversation_not_found)
        return conversation

    @staticmethod
    def _validate_content(content: str) -> str:
        content = (content or '').strip()
        if not content:
            raise ValueError(Constants.message_empty)
        if len(content) > SupportChatService.MESSAGE_MAX_LENGTH:
            raise ValueError(f'Message content exceeds the {SupportChatService.MESSAGE_MAX_LENGTH} character limit')
        return content

    @staticmethod
    def send_customer_message(customer_id: int, content: str, subject: str = None) -> dict:
        content = SupportChatService._validate_content(content=content)
        # Only used when this message starts a new conversation; an open one keeps its subject.
        subject = (subject or '').strip() or None

        with transaction.atomic():
            conversation = SupportConversation.get_or_create_for_customer(customer_id=customer_id, subject=subject)
            if conversation['status'] == 'closed':
                raise ValueError(Constants.conversation_closed)
            message_id = SupportMessage().create(
                conversation_id=conversation['conversation_id'], sender_id=customer_id, content=content,
            )
        message = SupportMessage.objects.filter(message_id=message_id).values(*SupportMessage.VALUES_FIELDS).first()

        SupportChatService.notify_admins(role=conversation.get('customer__role'), content=content)
        return message

    @staticmethod
    def notify_admins(role: str, content: str) -> None:
        """Every active admin hears that a customer or an artist wrote to support (the existing notification, unchanged)."""
        notification_type = 'help_center_artist_message' if role == 'artist' else 'help_center_customer_message'
        admin_ids = User.objects.filter(role=SupportChatService.ADMIN_ROLE, is_active=True).values_list('user_id', flat=True)
        for admin_id in admin_ids:
            NotificationService.notify(
                user_id=admin_id,
                title='New Help Center message',
                message=content[:150],
                type=notification_type,
            )

    @staticmethod
    def open_ticket_thread(ticket: SupportTicket) -> int:
        """The ticket's own conversation, with what the user wrote as its first message. Called inside the transaction that creates the
        ticket. Returns the conversation id."""
        conversation_id = SupportConversation().create(customer_id=ticket.user_id, subject=ticket.subject[:150])
        SupportConversation.objects.filter(conversation_id=conversation_id).update(ticket=ticket)
        SupportMessage().create(conversation_id=conversation_id, sender_id=ticket.user_id, content=ticket.description)
        return conversation_id

    @staticmethod
    def send_ticket_message(user_id: int, ticket_id: int, content: str) -> dict:
        """A follow-up from the ticket's owner (customer or artist) in that ticket's thread. A closed ticket takes no message. A resolved
        one is opened again, so a late follow-up is not lost."""
        content = SupportChatService._validate_content(content=content)
        with transaction.atomic():
            ticket = SupportTicket.objects.select_for_update().filter(ticket_id=ticket_id).first()
            if ticket is None or ticket.user_id != user_id:
                raise ValueError(Constants.forbidden_resource)              # someone else's looks exactly like none
            if ticket.status == 'closed':
                raise ValueError(Constants.conversation_closed)
            conversation = SupportConversation.objects.filter(ticket_id=ticket.ticket_id).first()
            if conversation is None:                                         # a ticket made just before threads existed, never reached by the backfill
                conversation_id = SupportChatService.open_ticket_thread(ticket)
            else:
                conversation_id = conversation.conversation_id
            message_id = SupportMessage().create(conversation_id=conversation_id, sender_id=user_id, content=content)
            if ticket.status in ('resolved',):
                ticket.status = 'open'
                ticket.save()
        message = SupportMessage.objects.filter(message_id=message_id).values(*SupportMessage.VALUES_FIELDS).first()
        SupportChatService.notify_admins(role=User.objects.filter(user_id=user_id).values_list('role', flat=True).first(), content=content)
        return message

    @staticmethod
    def send_admin_message(conversation_id: int, admin_user_id: int, content: str) -> dict:
        content = SupportChatService._validate_content(content=content)
        SupportChatService.assert_admin(user_id=admin_user_id)

        with transaction.atomic():
            conversation = SupportConversation.get(conversation_id=conversation_id)
            if not conversation:
                raise ValueError(Constants.conversation_not_found)
            if conversation['status'] == 'closed':
                raise ValueError(Constants.conversation_closed)
            message_id = SupportMessage().create(
                conversation_id=conversation_id, sender_id=admin_user_id, content=content,
            )
            ticket_id = SupportConversation.objects.filter(conversation_id=conversation_id).values_list('ticket_id', flat=True).first()
            if ticket_id:
                ticket = SupportTicket.objects.select_for_update().get(ticket_id=ticket_id)
                if ticket.status == 'open':
                    ticket.status = 'in_progress'                            # the thread follows the ticket (see SupportTicket.save)
                    ticket.save()
            elif conversation['status'] == 'open':
                SupportConversation.mark_running(conversation_id=conversation_id)
        message = SupportMessage.objects.filter(message_id=message_id).values(*SupportMessage.VALUES_FIELDS).first()

        NotificationService.notify(
            user_id=conversation['customer_id'],
            title='Support replied to your message',
            message=content[:150],
            type='help_center_admin_reply',
        )
        return message

    @staticmethod
    def close_conversation(conversation_id: int, admin_user_id: int) -> None:
        SupportChatService.assert_admin(user_id=admin_user_id)
        conversation = SupportConversation.get(conversation_id=conversation_id)
        if not conversation:
            raise ValueError(Constants.conversation_not_found)
        SupportConversation.close(conversation_id=conversation_id)
