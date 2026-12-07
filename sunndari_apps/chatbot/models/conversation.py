from django.db import models
from django.utils import timezone


class ChatbotConversation(models.Model):
    """One chat between a signed-in user (a customer or an artist) and the AI assistant. Private to that user. (The
    `chat` app is something else: customer-to-artist messages about one booking.)"""

    conversation_id = models.AutoField(primary_key=True)
    user = models.ForeignKey('authentication.User', on_delete=models.CASCADE, related_name='chatbot_conversations')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chatbot_conversations'
        indexes = [models.Index(fields=['user', '-updated_at'])]

    def __str__(self):
        return f"Assistant conversation #{self.conversation_id} (User #{self.user_id})"

    @staticmethod
    def owned_by(conversation_id: int, user_id: int) -> bool:
        return ChatbotConversation.objects.filter(conversation_id=conversation_id, user_id=user_id).exists()

    @staticmethod
    def start(user_id: int) -> int:
        return ChatbotConversation.objects.create(user_id=user_id).conversation_id

    @staticmethod
    def touch(conversation_id: int) -> None:
        ChatbotConversation.objects.filter(conversation_id=conversation_id).update(updated_at=timezone.now())
