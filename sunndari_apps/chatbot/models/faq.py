from django.db import models
from django.utils import timezone


class ChatbotFaq(models.Model):
    """What the assistant may say about how Sundari works (rules, payments, cancelling...). Written and approved by people in Django
    admin, in English: the assistant translates. A new entry is a draft (not active) until an admin switches it on, and the assistant
    only ever reads active ones. It says it does not know when there is no entry, so it never invents a rule."""

    AUDIENCES = [('customer', 'Customer'), ('artist', 'Artist')]

    faq_id = models.AutoField(primary_key=True)
    audience = models.CharField(max_length=10, choices=AUDIENCES)
    topic = models.SlugField(max_length=60, help_text='A short unchanging word the assistant asks for, e.g. cancel-booking')
    title = models.CharField(max_length=150)
    answer = models.TextField(help_text='Plain, short and exactly right: this is what the assistant relies on.')
    is_active = models.BooleanField(default=False, help_text='Only active entries are used by the assistant.')
    sort_order = models.PositiveIntegerField(default=0)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        db_table = 'chatbot_faqs'
        ordering = ['audience', 'sort_order', 'topic']
        constraints = [models.UniqueConstraint(fields=['audience', 'topic'], name='chatbot_one_faq_per_topic')]

    def __str__(self):
        return f"{self.audience}: {self.topic}"

    def save(self, *args, **kwargs):
        self.updated_at = timezone.now()
        super().save(*args, **kwargs)

    @staticmethod
    def active_topics(audience: str) -> list:
        """[(topic, title)] of what the assistant may talk about, in the admin's order."""
        return list(ChatbotFaq.objects.filter(audience=audience, is_active=True).values_list('topic', 'title'))

    @staticmethod
    def get_active(audience: str, topic: str):
        return ChatbotFaq.objects.filter(audience=audience, topic=topic, is_active=True).values('topic', 'title', 'answer').first()
