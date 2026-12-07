from django.db import models
from django.db.models import Sum
from django.utils import timezone


class ChatbotUsage(models.Model):
    """One row per attempt to get an answer (successful or not), with no message text. The daily and monthly limits count
    these, not the messages, so deleting a conversation (by the person or by the clean-up) never gives anyone their limit back."""

    usage_id = models.AutoField(primary_key=True)
    user = models.ForeignKey('authentication.User', on_delete=models.CASCADE, related_name='chatbot_usage')
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chatbot_usage'
        indexes = [models.Index(fields=['user', 'created_at']), models.Index(fields=['created_at'])]

    def __str__(self):
        return f"Assistant usage #{self.usage_id} (User #{self.user_id})"

    @staticmethod
    def begin(user_id: int) -> int:
        return ChatbotUsage.objects.create(user_id=user_id).usage_id

    @staticmethod
    def finish(usage_id: int, input_tokens: int, output_tokens: int) -> None:
        ChatbotUsage.objects.filter(usage_id=usage_id).update(input_tokens=input_tokens, output_tokens=output_tokens)

    @staticmethod
    def attempts_since(user_id: int, since) -> int:
        return ChatbotUsage.objects.filter(user_id=user_id, created_at__gte=since).count()

    @staticmethod
    def tokens_since(since) -> int:
        totals = ChatbotUsage.objects.filter(created_at__gte=since).aggregate(used_in=Sum('input_tokens'), used_out=Sum('output_tokens'))
        return (totals['used_in'] or 0) + (totals['used_out'] or 0)

    @staticmethod
    def purge_older_than(cutoff) -> int:
        deleted, _ = ChatbotUsage.objects.filter(created_at__lt=cutoff).delete()
        return deleted
