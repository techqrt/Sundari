from datetime import timedelta

from celery import shared_task
from django.utils import timezone

from sunndari.config import Configurations
from sunndari_apps.chatbot.models import ChatbotConversation, ChatbotUsage


@shared_task
def purge_old_chatbot_data() -> dict:
    """Runs once a day: deletes conversations (with their messages) not used for CHATBOT_RETENTION_DAYS, and the usage log
    after a little over a month, which is as long as the monthly limit needs it. Safe to run twice."""
    now = timezone.now()
    return {
        'conversations': ChatbotConversation.purge_unused_since(now - timedelta(days=Configurations.chatbot_retention_days)),
        'usage': ChatbotUsage.purge_older_than(now - timedelta(days=Configurations.chatbot_usage_log_days)),
    }
