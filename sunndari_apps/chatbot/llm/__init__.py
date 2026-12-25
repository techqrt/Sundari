"""The only place that knows which AI vendor answers. The rest of the assistant asks for an answer through LLMClient and
handles LLMError; changing the vendor or the SDK style means changing this folder only."""
from dataclasses import dataclass


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int          # everything the vendor billed after the prompt, thinking included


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


PROVIDERS = ('gemini', 'openai')


def get_llm_client():
    """The vendor named by CHATBOT_PROVIDER. Each vendor's SDK is imported only when that vendor is chosen. An unknown name raises
    LLMUnavailable (the message is then refused as 'unavailable'): it never quietly falls back to another vendor."""
    from sunndari.config import Configurations
    provider = (Configurations.chatbot_provider or '').strip().lower()
    if provider == 'gemini':
        from sunndari_apps.chatbot.llm.gemini import GeminiClient
        return GeminiClient()
    if provider == 'openai':
        from sunndari_apps.chatbot.llm.openai_client import OpenAIClient
        return OpenAIClient()
    raise LLMUnavailable(f'CHATBOT_PROVIDER must be one of {", ".join(PROVIDERS)}')
