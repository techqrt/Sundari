import logging

from sunndari.config import Configurations
from sunndari_apps.chatbot.llm import (
    LLMBadResponse, LLMQuotaExceeded, LLMRateLimited, LLMResult, LLMTimeout, LLMUnavailable,
)

logger = logging.getLogger(__name__)

_client = None


def _sdk_client():
    """One SDK client per process. The SDK is imported here, not at the top, so nothing else needs it installed."""
    global _client
    if _client is None:
        from google import genai
        from google.genai import types
        _client = genai.Client(
            api_key=Configurations.gemini_api_key,
            # One attempt: a retry would silently double the wait, and the person is looking at a spinner.
            http_options=types.HttpOptions(retry_options=types.HttpRetryOptions(attempts=1)),
        )
    return _client


class GeminiClient:
    """Asks Gemini for one answer through the Interactions API, statelessly (store=False): our own database holds the
    conversation, Google keeps nothing for later. Nothing here logs a prompt, an answer or the key."""

    def generate(self, system_instruction: str, user_text: str, history=()) -> LLMResult:
        if not Configurations.gemini_api_key:
            raise LLMUnavailable('Gemini is not configured')
        model = Configurations.gemini_model
        try:
            interaction = _sdk_client().interactions.create(
                model=model,
                input=self._turns(user_text, history),
                system_instruction=system_instruction,
                store=False,
                generation_config={
                    'thinking_level': Configurations.gemini_thinking_level,
                    'max_output_tokens': Configurations.gemini_max_output_tokens,
                },
                timeout=Configurations.gemini_timeout_seconds,
            )
        except Exception as error:                      # the SDK has two error families; both are sorted here
            raise self._classify(error) from None       # `from None`: the original can carry the prompt in its text
        return self._result(interaction, model)

    @staticmethod
    def _turns(user_text: str, history) -> object:
        """The new message alone as plain text, or, with earlier turns, every turn in order as a user step or a model step
        (history is [(role, text), ...], oldest first, and always starts with a user turn)."""
        if not history:
            return user_text
        steps = [{'type': 'user_input' if role == 'user' else 'model_output', 'content': [{'type': 'text', 'text': text}]}
                 for role, text in history]
        steps.append({'type': 'user_input', 'content': [{'type': 'text', 'text': user_text}]})
        return steps

    @staticmethod
    def _classify(error: Exception):
        name = type(error).__name__
        code = getattr(error, 'status_code', None) or getattr(error, 'code', None)
        logger.warning('Gemini call failed: %s (status %s)', name, code)       # the class and status only, never the text
        if 'Timeout' in name or code == 408:
            return LLMTimeout()
        if code == 429:
            return LLMRateLimited()
        if code == 402:
            return LLMQuotaExceeded()
        return LLMUnavailable()

    @staticmethod
    def _result(interaction, model: str) -> LLMResult:
        if getattr(interaction, 'status', None) != 'completed':
            logger.warning('Gemini answer not completed: %s', getattr(interaction, 'status', None))
            raise LLMBadResponse()
        text = (getattr(interaction, 'output_text', None) or '').strip()
        if not text:
            raise LLMBadResponse()
        usage = getattr(interaction, 'usage', None)
        input_tokens = int(getattr(usage, 'total_input_tokens', 0) or 0)
        total = int(getattr(usage, 'total_tokens', 0) or 0)
        if total >= input_tokens and total:
            output_tokens = total - input_tokens                 # all that was billed after the prompt (thinking too)
        else:
            output_tokens = int(getattr(usage, 'total_output_tokens', 0) or 0) + int(getattr(usage, 'total_thought_tokens', 0) or 0)
        return LLMResult(text=text, model=model, input_tokens=input_tokens, output_tokens=output_tokens)
