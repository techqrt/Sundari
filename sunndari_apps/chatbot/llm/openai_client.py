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
        import openai
        # One attempt: a retry would silently double the wait, and the person is looking at a spinner.
        _client = openai.OpenAI(api_key=Configurations.openai_api_key, max_retries=0)
    return _client


class OpenAIClient:
    """Asks OpenAI for one answer through the Responses API, statelessly (store=False): our own database holds the conversation,
    OpenAI keeps nothing for later. Same contract as GeminiClient, so the rest of the assistant cannot tell them apart. When tools
    are given, the model may ask for lookups; each is run by `run_tool` (which validates and may refuse) and its result is sent
    back, for at most `chatbot_max_model_rounds` calls inside one overall deadline. The last call is made without tools, so it has
    to answer with what it has. Nothing here logs a prompt, an answer or the key."""

    def generate(self, system_instruction: str, user_text: str, history=(), tools=(), run_tool=None) -> LLMResult:
        if not Configurations.openai_api_key or not Configurations.openai_model:
            raise LLMUnavailable('OpenAI is not configured')
        model = Configurations.openai_model
        deadline = time.monotonic() + Configurations.openai_timeout_seconds
        items = self._messages(user_text, history)
        total_in = total_out = 0
        rounds = Configurations.chatbot_max_model_rounds if tools and run_tool else 1
        for round_number in range(1, rounds + 1):
            remaining = deadline - time.monotonic()
            if remaining < 1:
                raise LLMTimeout()
            request = {
                'model': model, 'instructions': system_instruction, 'input': items, 'store': False, 'timeout': remaining,
                'max_output_tokens': Configurations.openai_max_output_tokens,
            }
            if Configurations.openai_reasoning_effort:
                request['reasoning'] = {'effort': Configurations.openai_reasoning_effort}
                request['include'] = ['reasoning.encrypted_content']     # nothing is stored, so the model's reasoning travels with us
            if tools and round_number < rounds:
                # strict=False: our tool schemas have optional arguments, which OpenAI's strict mode does not allow. Every argument
                # is checked by validate_args before any of Sundari's code runs.
                request['tools'] = [{**tool, 'strict': False} for tool in tools]
            try:
                response = _sdk_client().responses.create(**request)
            except Exception as error:                      # the SDK has several error families; all are sorted here
                raise self._classify(error) from None       # `from None`: the original can carry the prompt in its text
            used_in, used_out = self._usage(response)
            total_in += used_in
            total_out += used_out
            calls = self._function_calls(response) if request.get('tools') else []
            if not calls:
                return self._result(response, model, total_in, total_out)
            items = items + self._returned_items(response) + [self._function_result(call, run_tool) for call in calls]
        raise LLMBadResponse()                              # cannot happen: the last round has no tools

    @staticmethod
    def _messages(user_text: str, history) -> list:
        """Every earlier turn in order as a user or assistant message, then the new one (history is [(role, text), ...], oldest first)."""
        messages = [{'role': 'assistant' if role == 'assistant' else 'user', 'content': text} for role, text in history]
        messages.append({'role': 'user', 'content': user_text})
        return messages

    @staticmethod
    def _function_calls(response) -> list:
        return [item for item in (getattr(response, 'output', None) or []) if getattr(item, 'type', None) == 'function_call']

    @staticmethod
    def _returned_items(response) -> list:
        """What the model produced (its reasoning, its calls), sent back exactly as received next round, as the API requires when
        nothing is stored on OpenAI's side."""
        returned = []
        for item in getattr(response, 'output', None) or []:
            returned.append(item.model_dump(mode='json', exclude_none=True) if hasattr(item, 'model_dump') else item)
        return returned

    @staticmethod
    def _function_result(call, run_tool) -> dict:
        try:
            arguments = json.loads(call.arguments) if isinstance(call.arguments, str) else (call.arguments or {})
        except ValueError:
            arguments = None                                # the runner refuses it as a bad request the model can act on
        data, _ = run_tool(call.name, arguments)
        return {'type': 'function_call_output', 'call_id': call.call_id, 'output': json.dumps(data, ensure_ascii=False, default=str)}

    @staticmethod
    def _classify(error: Exception):
        name = type(error).__name__
        code = getattr(error, 'status_code', None)
        logger.warning('OpenAI call failed: %s (status %s)', name, code)        # the class and status only, never the text
        if 'Timeout' in name or code == 408:
            return LLMTimeout()
        if code == 429:
            # OpenAI uses 429 both for "too fast" and for "out of credit"; the error code tells them apart.
            return LLMQuotaExceeded() if getattr(error, 'code', None) == 'insufficient_quota' else LLMRateLimited()
        if code == 402:
            return LLMQuotaExceeded()
        return LLMUnavailable()

    @staticmethod
    def _usage(response) -> tuple:
        """(input tokens, everything billed after the prompt, reasoning included) as OpenAI reported them for one call."""
        usage = getattr(response, 'usage', None)
        input_tokens = int(getattr(usage, 'input_tokens', 0) or 0)
        total = int(getattr(usage, 'total_tokens', 0) or 0)
        if total and total >= input_tokens:
            return input_tokens, total - input_tokens
        return input_tokens, int(getattr(usage, 'output_tokens', 0) or 0)

    @staticmethod
    def _result(response, model: str, input_tokens: int, output_tokens: int) -> LLMResult:
        if getattr(response, 'status', None) != 'completed':
            logger.warning('OpenAI answer not completed: %s', getattr(response, 'status', None))
            raise LLMBadResponse()
        text = (getattr(response, 'output_text', None) or '').strip()
        if not text:
            raise LLMBadResponse()
        return LLMResult(text=text, model=model, input_tokens=input_tokens, output_tokens=output_tokens)
