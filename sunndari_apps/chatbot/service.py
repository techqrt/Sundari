import logging
import time
from datetime import timezone as dt_timezone

from django.db import IntegrityError
from django.utils import timezone

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.chatbot.customer_location import resolve_customer_location
from sunndari_apps.chatbot.guards import guard_reply
from sunndari_apps.chatbot.llm import LLMError, LLMUnavailable, get_llm_client
from sunndari_apps.chatbot.models import ChatbotConversation, ChatbotMessage, ChatbotUsage
from sunndari_apps.chatbot.prompts import system_instruction
from sunndari_apps.chatbot.tools import ToolContext, ToolRunner, merge_state
from sunndari_apps.chatbot.tools.availability import india_today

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
    def check_limits(user_id: int) -> None:
        """What can refuse a message before any money is spent or anything is stored. The limits count the usage log, which
        deleting a conversation never touches."""
        if ChatbotUsage.attempts_since(user_id, ChatbotService._day_start()) >= Configurations.chatbot_daily_messages:
            raise ChatbotRefused(Constants.chatbot_daily_limit, 429)
        if ChatbotUsage.tokens_since(ChatbotService._month_start()) >= Configurations.chatbot_monthly_token_cap:
            logger.warning('The assistant stopped: the monthly token cap was reached')
            raise ChatbotRefused(Constants.chatbot_unavailable, 503)

    @staticmethod
    def build_history(conversation_id: int, before_message_id: int) -> list:
        """What the model is shown of the conversation so far: the newest answered pairs that fit the configured limits, oldest
        first as [('user', text), ('assistant', text), ...]. A pair is in whole or not at all, and an answer is cut short."""
        kept, used = [], 0
        for asked, answered in ChatbotMessage.answered_pairs(conversation_id, before_message_id, Configurations.chatbot_history_max_pairs):
            answered = answered[:Configurations.chatbot_history_answer_chars]
            size = len(asked) + len(answered)
            if used + size > Configurations.chatbot_history_max_chars:
                break
            kept.append((asked, answered))
            used += size
        history = []
        for asked, answered in reversed(kept):
            history += [('user', asked), ('assistant', answered)]
        return history

    @staticmethod
    def _repeat_of(user_id: int, text: str, conversation_id, client_message_id):
        """The earlier user message with this client_message_id (None when it is new), refused when this is not the same message."""
        earlier = ChatbotMessage.find_user_message(user_id, client_message_id)
        if earlier is None:
            return None
        if earlier.text != text or (conversation_id is not None and conversation_id != earlier.conversation_id):
            raise ValueError(Constants.chatbot_duplicate_conflict)
        return earlier

    @staticmethod
    def send(user_id: int, role: str, text: str, conversation_id: int = None, client_message_id: str = None, present_url: str = None,
             current_city: str = None) -> dict:
        if not Configurations.chatbot_enabled:
            raise ChatbotRefused(Constants.chatbot_unavailable, 503)

        asked = None
        if client_message_id:
            asked = ChatbotService._repeat_of(user_id, text, conversation_id, client_message_id)
            if asked is not None:
                answer = ChatbotMessage.answer_to(asked.message_id)
                if answer is not None:                                 # already answered: give the same answer, ask nothing
                    return {'conversation_id': asked.conversation_id, 'asked': asked, 'answer': answer}
                if asked.status == 'pending' and not asked.is_stale_pending:
                    raise ChatbotRefused(Constants.chatbot_in_progress, 409)

        ChatbotService.check_limits(user_id)

        if asked is None:
            if conversation_id is not None and not ChatbotConversation.owned_by(conversation_id, user_id):
                raise ValueError(Constants.chatbot_conversation_not_found)      # someone else's looks exactly like none
            if conversation_id is None:
                conversation_id = ChatbotConversation.start(user_id, text)
            try:
                asked = ChatbotMessage.add_user_message(conversation_id, text, client_message_id)
            except IntegrityError:                                     # the same message arrived twice at the same moment
                raise ChatbotRefused(Constants.chatbot_in_progress, 409)
        else:
            conversation_id = asked.conversation_id
            ChatbotMessage.restart(asked.message_id)                   # failed (or abandoned) earlier: answer it now

        usage_id = ChatbotUsage.begin(user_id)
        history = ChatbotService.build_history(conversation_id, asked.message_id)
        saved_state = ChatbotConversation.get_state(conversation_id)
        location = resolve_customer_location(user_id, current_city) if role == 'customer' else None
        runner = ToolRunner(role, ToolContext(user_id=user_id, role=role, present_url=present_url, location=location))
        declarations = runner.declarations()
        instruction = system_instruction(role, saved_state, today=india_today(), tools=bool(declarations), location=location)
        started = time.monotonic()
        try:
            result = get_llm_client().generate(instruction, text, history, declarations, runner if declarations else None)
        except LLMError as error:
            ChatbotMessage.fail(asked.message_id, error.code)
            raise ChatbotRefused(Constants.chatbot_busy if error.code in ('timeout', 'rate_limited', 'bad_response') else Constants.chatbot_unavailable, 503)
        except Exception:
            logger.exception('The assistant failed unexpectedly')           # a bug on our side, not the model's
            ChatbotMessage.fail(asked.message_id, LLMUnavailable.code)
            raise ChatbotRefused(Constants.chatbot_unavailable, 503)
        ChatbotUsage.finish(usage_id, result.input_tokens, result.output_tokens)      # the tokens were spent even if nobody is left to read the answer
        cards, actions, state_changes = runner.collected()
        reply = guard_reply(result.text, text, history, runner.results).text      # a price no tool returned never reaches the person
        try:
            if not ChatbotMessage.objects.filter(message_id=asked.message_id).exists():
                raise IntegrityError('the conversation was deleted while the answer was being written')
            answer = ChatbotMessage.add_answer(
                asked.message_id, conversation_id, reply, result.model, result.input_tokens, result.output_tokens,
                int((time.monotonic() - started) * 1000), cards, actions,
            )
        except IntegrityError:                                         # deleted (the conversation or the account) while the model was answering
            logger.info('The assistant answer was dropped: its conversation was deleted meanwhile')
            raise ValueError(Constants.chatbot_conversation_not_found)
        if state_changes:
            ChatbotConversation.set_state(conversation_id, merge_state(saved_state, state_changes))
        ChatbotConversation.touch(conversation_id)
        asked.refresh_from_db()
        return {'conversation_id': conversation_id, 'asked': asked, 'answer': answer}

    @staticmethod
    def require_conversation(user_id: int, conversation_id: int) -> None:
        if not ChatbotConversation.owned_by(conversation_id, user_id):
            raise ValueError(Constants.chatbot_conversation_not_found)
