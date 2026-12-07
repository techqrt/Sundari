from django.db import models
from django.db.models import Sum
from django.utils import timezone


class ChatbotMessage(models.Model):
    """One message of an assistant conversation. A user message whose answer could not be produced stays, marked
    'failed' with the reason, so every attempt counts toward the daily limit and can be told apart from answered ones."""

    ROLE_CHOICES = [('user', 'User'), ('assistant', 'Assistant')]
    STATUS_CHOICES = [('ok', 'OK'), ('failed', 'Failed')]

    message_id = models.AutoField(primary_key=True)
    conversation = models.ForeignKey('chatbot.ChatbotConversation', on_delete=models.CASCADE, related_name='messages')
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    text = models.TextField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='ok')
    error_code = models.CharField(max_length=30, null=True, blank=True)
    # Assistant messages only: the model that answered and what Gemini reported using (output includes thinking).
    model = models.CharField(max_length=60, blank=True, default='')
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chatbot_messages'
        indexes = [models.Index(fields=['conversation', 'created_at']), models.Index(fields=['role', 'created_at'])]

    def __str__(self):
        return f"Assistant message #{self.message_id} ({self.role}, conversation #{self.conversation_id})"

    @staticmethod
    def add_user_message(conversation_id: int, text: str) -> 'ChatbotMessage':
        return ChatbotMessage.objects.create(conversation_id=conversation_id, role='user', text=text)

    @staticmethod
    def fail(message_id: int, error_code: str) -> None:
        ChatbotMessage.objects.filter(message_id=message_id).update(status='failed', error_code=error_code[:30])

    @staticmethod
    def add_answer(conversation_id: int, text: str, model: str, input_tokens: int, output_tokens: int, latency_ms: int) -> 'ChatbotMessage':
        return ChatbotMessage.objects.create(
            conversation_id=conversation_id, role='assistant', text=text, model=model[:60],
            input_tokens=input_tokens, output_tokens=output_tokens, latency_ms=latency_ms,
        )

    @staticmethod
    def user_messages_since(user_id: int, since) -> int:
        return ChatbotMessage.objects.filter(conversation__user_id=user_id, role='user', created_at__gte=since).count()

    @staticmethod
    def tokens_used_since(since) -> int:
        totals = ChatbotMessage.objects.filter(role='assistant', created_at__gte=since).aggregate(
            used_in=Sum('input_tokens'), used_out=Sum('output_tokens'))
        return (totals['used_in'] or 0) + (totals['used_out'] or 0)
