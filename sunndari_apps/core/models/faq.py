from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.functions import Lower
from django.utils import timezone


class Faq(models.Model):
    """A question and answer shown in the Customer or the Artist app. Written and kept in Django admin; the apps read the active ones of
    their own type. (The AI assistant has its own, separate table: ChatbotFaq.)"""

    USER_TYPES = [('customer', 'Customer'), ('artist', 'Artist')]

    faq_id = models.AutoField(primary_key=True)
    user_type = models.CharField(max_length=10, choices=USER_TYPES)
    category = models.CharField(max_length=60, blank=True, default='', help_text='The heading the question is shown under, e.g. Bookings.')
    question = models.CharField(max_length=500)
    answer = models.TextField()
    display_order = models.PositiveIntegerField(default=0, help_text='Smaller numbers come first.')
    is_active = models.BooleanField(default=True, help_text='Only active entries are shown in the apps.')
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'faqs'
        ordering = ['user_type', 'display_order', 'faq_id']
        indexes = [models.Index(fields=['user_type', 'is_active', 'display_order'], name='faq_app_list_idx')]
        constraints = [models.UniqueConstraint('user_type', Lower('question'), name='unique_faq_question_ci_per_type')]

    def _tidy(self):
        """Browsers send line breaks as \\r\\n and editors paste stray spaces: store one clean form, so the apps, the importer and the duplicate rule agree."""
        self.question = self.question.strip() if self.question else self.question
        if self.answer:
            self.answer = self.answer.replace('\r\n', '\n').replace('\r', '\n').strip()
        if self.category:
            self.category = self.category.strip()

    def clean(self):
        self._tidy()                     # runs before the duplicate-question check, so ' Question B? ' is caught as a duplicate
        super().clean()
        # Django skips a constraint that uses a field the form leaves out, and the admin makes `user_type` read-only on saved entries: check here
        if self.user_type and self.question and Faq.objects.filter(user_type=self.user_type, question__iexact=self.question).exclude(pk=self.pk).exists():
            raise ValidationError('This question already exists for this app.')

    def save(self, *args, **kwargs):
        self._tidy()
        super().save(*args, **kwargs)

    def __str__(self):
        return f'{self.user_type}: {self.question[:60]}'

    @staticmethod
    def active_for(user_type: str):
        """What an app shows: the active entries of one type, in display order."""
        return Faq.objects.filter(user_type=user_type, is_active=True).order_by('display_order', 'faq_id')

    @staticmethod
    def get_active(user_type: str, faq_id: int):
        """One active entry of one type, or None (another type's id looks the same as a missing one)."""
        return Faq.active_for(user_type).filter(faq_id=faq_id).first()
