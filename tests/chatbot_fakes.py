"""Test doubles for the assistant: no test ever talks to Gemini."""
from contextlib import contextmanager
from unittest.mock import patch

from sunndari.config import Configurations
from sunndari_apps.chatbot.llm import LLMResult


class FakeLLM:
    """Stands in for the Gemini client. Records every call; answers with `text`, or raises `error` when given.

    `script` is a list of (tool name, arguments) the pretend model asks for, in order, whenever tools are available: each is run
    through the real tool runner (so validation, limits and the real views are all exercised) and the outcomes are kept in
    `tool_results`. `text` may be a function of those outcomes."""

    def __init__(self, text='Namaste! How can I help?', input_tokens=50, output_tokens=20, error=None, script=None):
        self.text, self.input_tokens, self.output_tokens, self.error, self.script = text, input_tokens, output_tokens, error, script or []
        self.calls = []
        self.tool_results = []

    def generate(self, system_instruction, user_text, history=(), tools=(), run_tool=None):
        self.calls.append({'system': system_instruction, 'user': user_text, 'history': list(history), 'tools': list(tools)})
        if self.error is not None:
            raise self.error
        if tools and run_tool is not None:
            for name, arguments in self.script:
                self.tool_results.append(run_tool(name, arguments))
        text = self.text(self.tool_results) if callable(self.text) else self.text
        return LLMResult(text=text, model='fake-model', input_tokens=self.input_tokens, output_tokens=self.output_tokens)


@contextmanager
def assistant_on(fake=None, **settings):
    """The assistant switched on with a fake model (and any Configurations values given, e.g. chatbot_daily_messages=3)."""
    fake = fake or FakeLLM()
    patches = [patch.object(Configurations, 'chatbot_enabled', True),
               patch('sunndari_apps.chatbot.service.get_llm_client', return_value=fake)]
    patches += [patch.object(Configurations, name, value) for name, value in settings.items()]
    for p in patches:
        p.start()
    try:
        yield fake
    finally:
        for p in reversed(patches):
            p.stop()
