from django.db import models
from django.utils import timezone


class ChatbotMessage(models.Model):
    """One message of an assistant conversation. A user message is 'pending' while its answer is being worked on, 'ok' once
    answered, and 'failed' (with the reason) when no answer could be produced, so the app can offer a retry."""

    ROLE_CHOICES = [('user', 'User'), ('assistant', 'Assistant')]
    STATUS_CHOICES = [('pending', 'Pending'), ('ok', 'OK'), ('failed', 'Failed')]
    # A pending message older than this was abandoned (the request died): it may be answered again.
    STALE_PENDING_SECONDS = 90

    message_id = models.AutoField(primary_key=True)
    conversation = models.ForeignKey('chatbot.ChatbotConversation', on_delete=models.CASCADE, related_name='messages')
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    text = models.TextField()
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default='ok')
    error_code = models.CharField(max_length=30, null=True, blank=True)
    # User messages: the id the app made up for this message, so sending it again (a lost reply, a double tap) never asks twice.
    client_message_id = models.CharField(max_length=64, null=True, blank=True)
    # Assistant messages: the user message this answers.
    reply_to = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='replies')
    # Assistant messages only: the model that answered and what Gemini reported using (output includes thinking).
    model = models.CharField(max_length=60, blank=True, default='')
    # Assistant messages: what the app shows besides the text. Built by the backend from the lookups that worked (see tools/), never
    # by the model: cards [{type, ...}] and actions [{type, ...}] from a fixed list.
    cards = models.JSONField(default=list, blank=True)
    actions = models.JSONField(default=list, blank=True)
    input_tokens = models.PositiveIntegerField(default=0)
    output_tokens = models.PositiveIntegerField(default=0)
    latency_ms = models.PositiveIntegerField(null=True, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    attempted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chatbot_messages'
        indexes = [models.Index(fields=['conversation', 'created_at'])]
        constraints = [models.UniqueConstraint(
            fields=['conversation', 'client_message_id'], condition=models.Q(client_message_id__isnull=False),
            name='chatbot_one_message_per_client_id',
        )]

    def __str__(self):
        return f"Assistant message #{self.message_id} ({self.role}, conversation #{self.conversation_id})"

    @property
    def is_stale_pending(self) -> bool:
        return self.status == 'pending' and (timezone.now() - self.attempted_at).total_seconds() > ChatbotMessage.STALE_PENDING_SECONDS

    @staticmethod
    def add_user_message(conversation_id: int, text: str, client_message_id: str = None) -> 'ChatbotMessage':
        return ChatbotMessage.objects.create(
            conversation_id=conversation_id, role='user', text=text, status='pending', client_message_id=client_message_id)

    @staticmethod
    def find_user_message(user_id: int, client_message_id: str):
        return ChatbotMessage.objects.filter(
            conversation__user_id=user_id, role='user', client_message_id=client_message_id).order_by('message_id').first()

    @staticmethod
    def answer_to(message_id: int):
        return ChatbotMessage.objects.filter(reply_to_id=message_id, role='assistant').order_by('message_id').first()

    @staticmethod
    def restart(message_id: int) -> None:
        ChatbotMessage.objects.filter(message_id=message_id).update(status='pending', error_code=None, attempted_at=timezone.now())

    @staticmethod
    def fail(message_id: int, error_code: str) -> None:
        ChatbotMessage.objects.filter(message_id=message_id).update(status='failed', error_code=error_code[:30])

    @staticmethod
    def add_answer(asked_id: int, conversation_id: int, text: str, model: str, input_tokens: int, output_tokens: int, latency_ms: int,
                   cards: list = None, actions: list = None) -> 'ChatbotMessage':
        answer = ChatbotMessage.objects.create(
            conversation_id=conversation_id, role='assistant', text=text, model=model[:60], reply_to_id=asked_id,
            input_tokens=input_tokens, output_tokens=output_tokens, latency_ms=latency_ms, cards=cards or [], actions=actions or [],
        )
        ChatbotMessage.objects.filter(message_id=asked_id).update(status='ok', error_code=None)
        return answer

    @staticmethod
    def answered_pairs(conversation_id: int, before_message_id: int, limit: int) -> list:
        """The newest answered question-and-answer pairs of a conversation, newest first, as (question text, answer text).
        Questions that failed or are still pending have no answer and so are never part of what the model is shown."""
        rows = ChatbotMessage.objects.filter(
            conversation_id=conversation_id, role='assistant', reply_to__isnull=False, reply_to__status='ok',
            reply_to_id__lt=before_message_id,
        ).order_by('-reply_to_id').values_list('reply_to__text', 'text')[:limit]
        return list(rows)

    @staticmethod
    def list_for_conversation(conversation_id: int, sort_order: str = 'asc') -> list:
        order = ('-' if sort_order == 'desc' else '') + 'message_id'
        return list(ChatbotMessage.objects.filter(conversation_id=conversation_id).order_by(order).values(
            'message_id', 'role', 'text', 'status', 'created_at', 'cards', 'actions'))
