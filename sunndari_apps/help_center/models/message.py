from django.db import models
from django.utils import timezone


class SupportMessage(models.Model):
    message_id = models.AutoField(primary_key=True)
    conversation = models.ForeignKey(
        'help_center.SupportConversation',
        on_delete=models.CASCADE,
        related_name='messages',
    )
    sender = models.ForeignKey(
        'authentication.User',
        on_delete=models.CASCADE,
        related_name='support_messages',
    )
    content = models.TextField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'support_messages'
        indexes = [
            models.Index(fields=['conversation', 'created_at']),
        ]

    def __str__(self):
        return f"Support Message #{self.message_id} (Conversation #{self.conversation_id})"

    # What the sender wrote is a record: once saved it never changes, whoever asks (Django admin included).
    IMMUTABLE_FIELDS = ('conversation_id', 'sender_id', 'content')

    def save(self, *args, **kwargs):
        if not self._state.adding and self.pk:
            stored = SupportMessage.objects.filter(pk=self.pk).values(*self.IMMUTABLE_FIELDS).first()
            if stored and any(stored[field] != getattr(self, field) for field in self.IMMUTABLE_FIELDS):
                raise ValueError('A support message cannot be edited after it is sent')
        super().save(*args, **kwargs)

    VALUES_FIELDS = ('message_id', 'conversation_id', 'sender_id', 'content', 'created_at')

    def create(self, conversation_id: int, sender_id: int, content: str) -> int:
        self.conversation_id = conversation_id
        self.sender_id = sender_id
        self.content = content
        self.save()
        return self.message_id

    @staticmethod
    def get_all(conversation_id: int, sort_order: str = 'asc') -> list:
        data = SupportMessage.objects.filter(conversation_id=conversation_id)
        data = data.order_by(('-' if sort_order == 'desc' else '') + 'created_at', 'message_id')
        return list(data.values(*SupportMessage.VALUES_FIELDS))
