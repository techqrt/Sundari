import logging
import time
from datetime import timezone as dt_timezone

from django.utils import timezone

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.chatbot.llm import LLMError, LLMUnavailable, get_llm_client
from sunndari_apps.chatbot.models import ChatbotConversation, ChatbotMessage
from sunndari_apps.chatbot.prompts import system_instruction

logger = logging.getLogger(__name__)


class ChatbotRefused(Exception):
    """The message was not answered, for a reason to tell the person. `status` is the HTTP status to answer with."""

    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.message = message
        self.status = status


class ChatbotService:

    @staticmethod
    def _day_start():
        return timezone.now().astimezone(dt_timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)

    @staticmethod
    def _month_start():
        return ChatbotService._day_start().replace(day=1)

    @staticmethod
    def check_allowed(user_id: int) -> None:
        """Everything that can refuse a message before any money is spent or anything is stored."""
        if not Configurations.chatbot_enabled:
            raise ChatbotRefused(Constants.chatbot_unavailable, 503)
        if ChatbotMessage.user_messages_since(user_id, ChatbotService._day_start()) >= Configurations.chatbot_daily_messages:
            raise ChatbotRefused(Constants.chatbot_daily_limit, 429)
        if ChatbotMessage.tokens_used_since(ChatbotService._month_start()) >= Configurations.chatbot_monthly_token_cap:
            logger.warning('The assistant stopped: the monthly token cap was reached')
            raise ChatbotRefused(Constants.chatbot_unavailable, 503)

    @staticmethod
    def send(user_id: int, role: str, text: str, conversation_id: int = None) -> dict:
        ChatbotService.check_allowed(user_id)
        if conversation_id is not None and not ChatbotConversation.owned_by(conversation_id, user_id):
            raise ValueError(Constants.chatbot_conversation_not_found)      # someone else's looks exactly like none
        if conversation_id is None:
            conversation_id = ChatbotConversation.start(user_id)
        asked = ChatbotMessage.add_user_message(conversation_id, text)       # kept even when no answer comes back

        started = time.monotonic()
        try:
            result = get_llm_client().generate(system_instruction(role), text)
        except LLMError as error:
            ChatbotMessage.fail(asked.message_id, error.code)
            raise ChatbotRefused(Constants.chatbot_busy if error.code in ('timeout', 'rate_limited', 'bad_response') else Constants.chatbot_unavailable, 503)
        except Exception:
            logger.exception('The assistant failed unexpectedly')           # a bug on our side, not the model's
            ChatbotMessage.fail(asked.message_id, LLMUnavailable.code)
            raise ChatbotRefused(Constants.chatbot_unavailable, 503)
        answer = ChatbotMessage.add_answer(
            conversation_id, result.text, result.model, result.input_tokens, result.output_tokens,
            int((time.monotonic() - started) * 1000),
        )
        ChatbotConversation.touch(conversation_id)
        return {'conversation_id': conversation_id, 'asked': asked, 'answer': answer}
