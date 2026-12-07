"""The only place that knows which AI vendor answers. The rest of the assistant asks for an answer through LLMClient and
handles LLMError; changing the vendor or the SDK style means changing this folder only."""
from dataclasses import dataclass


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int          # everything Gemini billed after the prompt, thinking included


class LLMError(Exception):
    """The model could not give an answer. `code` is a short stable word stored with the failed message; the text of the
    underlying error is never kept (it can echo a prompt)."""
    code = 'unavailable'


class LLMUnavailable(LLMError):
    code = 'unavailable'        # not configured, a refused key, a vendor outage


class LLMTimeout(LLMError):
    code = 'timeout'


class LLMRateLimited(LLMError):
    code = 'rate_limited'


class LLMQuotaExceeded(LLMError):
    code = 'quota'              # the prepaid balance or a spend cap is used up


class LLMBadResponse(LLMError):
    code = 'bad_response'       # blocked, empty or unfinished


def get_llm_client():
    from sunndari_apps.chatbot.llm.gemini import GeminiClient
    return GeminiClient()
