from django.db import models
from django.db.models import Count
from django.utils import timezone


class ChatbotConversation(models.Model):
    """One chat between a signed-in user (a customer or an artist) and the AI assistant. Private to that user. (The
    `chat` app is something else: customer-to-artist messages about one booking.)"""

    TITLE_CHARS = 60
    STATE_MAX_CHARS = 2000

    conversation_id = models.AutoField(primary_key=True)
    user = models.ForeignKey('authentication.User', on_delete=models.CASCADE, related_name='chatbot_conversations')
    # The first words of the first message, so a list of conversations is readable.
    title = models.CharField(max_length=80, blank=True, default='')
    # What the assistant should remember between messages beyond the words (later phases keep the last search filters and the
    # artists shown here, so "which of them is cheapest?" has something to point at). Values from the backend only.
    state = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chatbot_conversations'
        indexes = [models.Index(fields=['user', '-updated_at']), models.Index(fields=['updated_at'])]

    def __str__(self):
        return f"Assistant conversation #{self.conversation_id} (User #{self.user_id})"

    @staticmethod
    def owned_by(conversation_id: int, user_id: int) -> bool:
        return ChatbotConversation.objects.filter(conversation_id=conversation_id, user_id=user_id).exists()

    @staticmethod
    def start(user_id: int, first_message: str = '') -> int:
        title = ' '.join((first_message or '').split())[:ChatbotConversation.TITLE_CHARS]
        return ChatbotConversation.objects.create(user_id=user_id, title=title).conversation_id

    @staticmethod
    def touch(conversation_id: int) -> None:
        ChatbotConversation.objects.filter(conversation_id=conversation_id).update(updated_at=timezone.now())

    @staticmethod
    def get_state(conversation_id: int) -> dict:
        state = ChatbotConversation.objects.filter(conversation_id=conversation_id).values_list('state', flat=True).first()
        return state if isinstance(state, dict) else {}

    @staticmethod
    def set_state(conversation_id: int, state: dict) -> None:
        ChatbotConversation.objects.filter(conversation_id=conversation_id).update(state=state or {})

    @staticmethod
    def list_for_user(user_id: int) -> list:
        return list(
            ChatbotConversation.objects.filter(user_id=user_id).annotate(message_count=Count('messages'))
            .order_by('-updated_at', '-conversation_id').values('conversation_id', 'title', 'message_count', 'created_at', 'updated_at')
        )

    @staticmethod
    def delete_owned(conversation_id: int, user_id: int) -> bool:
        deleted, _ = ChatbotConversation.objects.filter(conversation_id=conversation_id, user_id=user_id).delete()
        return deleted > 0

    @staticmethod
    def delete_for_user(user_id: int) -> int:
        deleted, _ = ChatbotConversation.objects.filter(user_id=user_id).delete()
        return deleted

    @staticmethod
    def purge_unused_since(cutoff) -> int:
        deleted, _ = ChatbotConversation.objects.filter(updated_at__lt=cutoff).delete()
        return deleted
