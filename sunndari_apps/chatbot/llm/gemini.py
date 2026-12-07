import json
import logging
import time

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


def _text_step(kind: str, text: str) -> dict:
    return {'type': kind, 'content': [{'type': 'text', 'text': text}]}


class GeminiClient:
    """Asks Gemini for one answer through the Interactions API, statelessly (store=False): our own database holds the
    conversation, Google keeps nothing for later. When tools are given, Gemini may ask for lookups; each is run by `run_tool` (which
    validates and may refuse) and its result is sent back, for at most `chatbot_max_model_rounds` calls inside one overall
    deadline. The last call is made without tools, so it has to answer with what it has. Nothing here logs a prompt, an answer
    or the key."""

    def generate(self, system_instruction: str, user_text: str, history=(), tools=(), run_tool=None) -> LLMResult:
        if not Configurations.gemini_api_key:
            raise LLMUnavailable('Gemini is not configured')
        model = Configurations.gemini_model
        deadline = time.monotonic() + Configurations.gemini_timeout_seconds
        turns = self._turns(user_text, history)
        steps = turns if isinstance(turns, list) else [_text_step('user_input', turns)]
        total_in = total_out = 0
        rounds = Configurations.chatbot_max_model_rounds if tools and run_tool else 1
        for round_number in range(1, rounds + 1):
            remaining = deadline - time.monotonic()
            if remaining < 1:
                raise LLMTimeout()
            request = {
                'model': model, 'system_instruction': system_instruction, 'store': False, 'timeout': remaining,
                'input': turns if rounds == 1 else steps,
                'generation_config': {'thinking_level': Configurations.gemini_thinking_level,
                                      'max_output_tokens': Configurations.gemini_max_output_tokens},
            }
            if tools and round_number < rounds:
                request['tools'] = list(tools)
            try:
                interaction = _sdk_client().interactions.create(**request)
            except Exception as error:                      # the SDK has two error families; both are sorted here
                raise self._classify(error) from None       # `from None`: the original can carry the prompt in its text
            used_in, used_out = self._usage(interaction)
            total_in += used_in
            total_out += used_out
            calls = self._function_calls(interaction) if request.get('tools') else []
            if not calls:
                return self._result(interaction, model, total_in, total_out)
            steps = steps + self._returned_steps(interaction) + [self._function_result(call, run_tool) for call in calls]
        raise LLMBadResponse()                              # cannot happen: the last round has no tools

    @staticmethod
    def _turns(user_text: str, history) -> object:
        """The new message alone as plain text, or, with earlier turns, every turn in order as a user step or a model step
        (history is [(role, text), ...], oldest first, and always starts with a user turn)."""
        if not history:
            return user_text
        steps = [_text_step('user_input' if role == 'user' else 'model_output', text) for role, text in history]
        steps.append(_text_step('user_input', user_text))
        return steps

    @staticmethod
    def _function_calls(interaction) -> list:
        return [step for step in (getattr(interaction, 'steps', None) or []) if getattr(step, 'type', None) == 'function_call']

    @staticmethod
    def _returned_steps(interaction) -> list:
        """What the model produced (its thinking, its calls), sent back exactly as received next round, as the API requires when
        nothing is stored on Google's side. Steps that only echo our own input are not sent twice."""
        returned = []
        for step in getattr(interaction, 'steps', None) or []:
            if getattr(step, 'type', None) in ('user_input', 'system_input'):
                continue
            returned.append(step.model_dump(mode='json', exclude_none=True, by_alias=True) if hasattr(step, 'model_dump') else step)
        return returned

    @staticmethod
    def _function_result(call, run_tool) -> dict:
        data, is_error = run_tool(call.name, call.arguments)
        return {'type': 'function_result', 'call_id': call.id, 'name': call.name, 'is_error': bool(is_error),
                'result': json.dumps(data, ensure_ascii=False, default=str)}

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
    def _usage(interaction) -> tuple:
        """(input tokens, everything billed after the prompt, thinking included) as Gemini reported them for one call."""
        usage = getattr(interaction, 'usage', None)
        input_tokens = int(getattr(usage, 'total_input_tokens', 0) or 0)
        total = int(getattr(usage, 'total_tokens', 0) or 0)
        if total and total >= input_tokens:
            return input_tokens, total - input_tokens
        return input_tokens, int(getattr(usage, 'total_output_tokens', 0) or 0) + int(getattr(usage, 'total_thought_tokens', 0) or 0)

    @staticmethod
    def _result(interaction, model: str, input_tokens: int, output_tokens: int) -> LLMResult:
        if getattr(interaction, 'status', None) != 'completed':
            logger.warning('Gemini answer not completed: %s', getattr(interaction, 'status', None))
            raise LLMBadResponse()
        text = (getattr(interaction, 'output_text', None) or '').strip()
        if not text:
            raise LLMBadResponse()
        return LLMResult(text=text, model=model, input_tokens=input_tokens, output_tokens=output_tokens)
