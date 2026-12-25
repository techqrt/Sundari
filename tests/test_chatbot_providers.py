"""CHATBOT_PROVIDER: the same assistant, answered by Gemini or OpenAI, chosen in the environment. No test talks to either vendor: the
OpenAI SDK is replaced by a scripted stand-in that records what it was asked, so the real adapter code is exercised."""
import json
import logging
from contextlib import contextmanager
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase

from sunndari.config import Configurations
from sunndari_apps.chatbot.llm import (
    LLMBadResponse, LLMQuotaExceeded, LLMRateLimited, LLMTimeout, LLMUnavailable, get_llm_client,
)
from sunndari_apps.chatbot.llm.gemini import GeminiClient
from sunndari_apps.chatbot.llm.openai_client import OpenAIClient
from sunndari_apps.chatbot.models import ChatbotMessage
from tests.test_chatbot_conversations import Base, SEND
from tests.chatbot_fakes import FakeLLM, assistant_on


class _Item(SimpleNamespace):
    def model_dump(self, **_):
        return {k: v for k, v in vars(self).items() if v is not None}


def answer(text='Namaste!', status='completed', total=70, inp=50):
    return SimpleNamespace(status=status, output=[_Item(type='message', content=text)], output_text=text,
                           usage=SimpleNamespace(input_tokens=inp, output_tokens=total - inp, total_tokens=total))


def call(name='search_artists', arguments='{"city": "Pune"}', call_id='call_1'):
    return SimpleNamespace(status='completed', output=[_Item(type='function_call', name=name, arguments=arguments, call_id=call_id)],
                           output_text='', usage=SimpleNamespace(input_tokens=40, output_tokens=10, total_tokens=50))


class FakeSDK:
    """Stands in for openai.OpenAI(): answers the scripted responses in order, or raises, and records every request."""

    def __init__(self, *responses):
        self.responses_left = list(responses)
        self.requests = []
        self.responses = self                     # sdk.responses.create(...)

    def create(self, **request):
        self.requests.append(request)
        item = self.responses_left.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def sdk_error(name, status=None, code=None, text='the prompt: SECRET-PROMPT'):
    error = type(name, (Exception,), {})(text)
    error.status_code, error.code = status, code
    return error


@contextmanager
def openai_on(*responses, model='test-model', effort='', **settings):
    sdk = FakeSDK(*responses)
    patches = [patch.object(Configurations, 'chatbot_provider', 'openai'), patch.object(Configurations, 'openai_api_key', 'sk-test-KEY'),
               patch.object(Configurations, 'openai_model', model), patch.object(Configurations, 'openai_reasoning_effort', effort),
               patch('sunndari_apps.chatbot.llm.openai_client._sdk_client', return_value=sdk)]
    patches += [patch.object(Configurations, name, value) for name, value in settings.items()]
    for p in patches:
        p.start()
    try:
        yield sdk
    finally:
        for p in reversed(patches):
            p.stop()


class TheSwitchTest(SimpleTestCase):

    def test_gemini_is_the_default_provider(self):
        with patch.object(Configurations, 'chatbot_provider', 'gemini'):
            self.assertIsInstance(get_llm_client(), GeminiClient)

    def test_openai_is_chosen_by_the_setting_and_the_name_is_forgiving(self):
        for value in ('openai', ' OpenAI ', 'OPENAI'):
            with patch.object(Configurations, 'chatbot_provider', value):
                self.assertIsInstance(get_llm_client(), OpenAIClient)

    def test_an_unknown_or_empty_provider_is_refused_never_replaced_by_another(self):
        for value in ('claude', '', None, 'gemini,openai'):
            with patch.object(Configurations, 'chatbot_provider', value):
                with self.assertRaises(LLMUnavailable):
                    get_llm_client()

    def test_switching_back_needs_nothing_but_the_setting(self):
        with patch.object(Configurations, 'chatbot_provider', 'openai'):
            self.assertIsInstance(get_llm_client(), OpenAIClient)
        with patch.object(Configurations, 'chatbot_provider', 'gemini'):
            self.assertIsInstance(get_llm_client(), GeminiClient)


class TheOpenAIRequestTest(SimpleTestCase):

    def test_an_unconfigured_client_never_calls_the_vendor(self):
        for key, model in (('', 'm'), ('k', ''), ('', '')):
            with openai_on(answer(), model=model) as sdk, patch.object(Configurations, 'openai_api_key', key):
                with self.assertRaises(LLMUnavailable):
                    OpenAIClient().generate('rules', 'hi')
                self.assertEqual(sdk.requests, [])

    def test_the_request_is_stateless_and_carries_the_rules_history_and_message_in_order(self):
        with openai_on(answer('Hello')) as sdk:
            result = OpenAIClient().generate('THE RULES', 'now', [('user', 'q'), ('assistant', 'a')])
        request = sdk.requests[0]
        self.assertEqual(request['model'], 'test-model')
        self.assertEqual(request['instructions'], 'THE RULES')
        self.assertIs(request['store'], False)
        self.assertEqual(request['input'], [{'role': 'user', 'content': 'q'}, {'role': 'assistant', 'content': 'a'}, {'role': 'user', 'content': 'now'}])
        self.assertGreater(request['timeout'], 0)
        self.assertEqual(request['max_output_tokens'], Configurations.openai_max_output_tokens)
        self.assertNotIn('tools', request)
        self.assertNotIn('reasoning', request)
        self.assertEqual((result.text, result.model), ('Hello', 'test-model'))

    def test_reasoning_is_sent_only_when_asked_for(self):
        with openai_on(answer(), effort='low') as sdk:
            OpenAIClient().generate('r', 'hi')
        self.assertEqual(sdk.requests[0]['reasoning'], {'effort': 'low'})
        self.assertIn('reasoning.encrypted_content', sdk.requests[0]['include'])

    def test_hindi_gujarati_and_emoji_travel_untouched(self):
        with openai_on(answer('જી હા 💄')) as sdk:
            result = OpenAIClient().generate('r', 'कितना?', [('user', 'मुझे मेकअप चाहिए')])
        self.assertEqual(sdk.requests[0]['input'][0]['content'], 'मुझे मेकअप चाहिए')
        self.assertEqual(result.text, 'જી હા 💄')

    def test_tokens_are_what_the_vendor_reported(self):
        with openai_on(answer(total=170, inp=50)):
            result = OpenAIClient().generate('r', 'hi')
        self.assertEqual((result.input_tokens, result.output_tokens), (50, 120))


class TheToolRoundsTest(SimpleTestCase):
    TOOLS = [{'type': 'function', 'name': 'search_artists', 'description': 'd', 'parameters': {'type': 'object', 'properties': {}}}]

    def test_a_lookup_is_run_and_its_result_sent_back_before_the_answer(self):
        ran = []

        def run_tool(name, arguments):
            ran.append((name, arguments))
            return {'artists': [1, 2]}, False

        with openai_on(call(), answer('Found two.')) as sdk:
            result = OpenAIClient().generate('r', 'find', tools=self.TOOLS, run_tool=run_tool)
        self.assertEqual(ran, [('search_artists', {'city': 'Pune'})])
        self.assertEqual(result.text, 'Found two.')
        self.assertEqual(result.input_tokens, 40 + 50)                         # both calls are counted
        second = sdk.requests[1]['input']
        self.assertEqual(second[-1], {'type': 'function_call_output', 'call_id': 'call_1', 'output': '{"artists": [1, 2]}'})
        self.assertTrue(any(item.get('type') == 'function_call' for item in second))   # the model's own call goes back as received

    def test_tools_are_declared_non_strict_and_the_last_round_has_none(self):
        with openai_on(call(), call(call_id='c2'), call(call_id='c3')) as sdk, patch.object(Configurations, 'chatbot_max_model_rounds', 3):
            with self.assertRaises(LLMBadResponse):                            # the stand-in keeps asking; the last round has no tools to ask with
                OpenAIClient().generate('r', 'find', tools=self.TOOLS, run_tool=lambda n, a: ({}, False))
        self.assertEqual(sdk.requests[0]['tools'], [{**self.TOOLS[0], 'strict': False}])
        self.assertIn('tools', sdk.requests[1])
        self.assertNotIn('tools', sdk.requests[2])

    def test_a_lookup_with_unreadable_arguments_is_handed_to_the_runner_to_refuse(self):
        seen = []
        with openai_on(call(arguments='{not json'), answer('ok')):
            OpenAIClient().generate('r', 'find', tools=self.TOOLS, run_tool=lambda n, a: (seen.append(a) or {'error': 'bad'}, True))
        self.assertEqual(seen, [None])

    def test_no_tools_means_a_single_call(self):
        with openai_on(answer()) as sdk:
            OpenAIClient().generate('r', 'hi')
        self.assertEqual(len(sdk.requests), 1)


class TheFailuresTest(SimpleTestCase):

    def run_with(self, response):
        with openai_on(response):
            return OpenAIClient().generate('r', 'hi')

    def test_each_vendor_error_becomes_the_matching_controlled_error(self):
        cases = [
            (sdk_error('APITimeoutError'), LLMTimeout),
            (sdk_error('RateLimitError', 429, 'rate_limit_exceeded'), LLMRateLimited),
            (sdk_error('RateLimitError', 429, 'insufficient_quota'), LLMQuotaExceeded),
            (sdk_error('AuthenticationError', 401), LLMUnavailable),
            (sdk_error('InternalServerError', 500), LLMUnavailable),
            (sdk_error('APIConnectionError'), LLMUnavailable),
            (RuntimeError('anything else'), LLMUnavailable),
        ]
        for error, expected in cases:
            with self.assertRaises(expected, msg=repr(error)):
                self.run_with(error)

    def test_an_unfinished_or_empty_answer_is_a_bad_response(self):
        for response in (answer(status='incomplete'), answer(text='   '), answer(text='')):
            with self.assertRaises(LLMBadResponse):
                self.run_with(response)

    def test_neither_the_prompt_nor_the_key_reaches_the_logs_or_the_raised_error(self):
        with self.assertLogs('sunndari_apps.chatbot.llm.openai_client', level=logging.WARNING) as logs:
            with self.assertRaises(LLMUnavailable) as raised:
                self.run_with(sdk_error('AuthenticationError', 401, text='bad key sk-test-KEY while sending SECRET-PROMPT'))
        everything = ' '.join(logs.output) + str(raised.exception) + repr(raised.exception.__cause__)
        self.assertNotIn('SECRET-PROMPT', everything)
        self.assertNotIn('sk-test-KEY', everything)

    def test_a_timeout_budget_that_is_already_spent_is_not_sent(self):
        with openai_on(answer(), openai_timeout_seconds=0) as sdk:
            with self.assertRaises(LLMTimeout):
                OpenAIClient().generate('r', 'hi')
        self.assertEqual(sdk.requests, [])


class TheWholeAssistantOnOpenAITest(Base):
    """Through the real endpoint and service: the answer, its model and tokens are stored, and a conversation carries across a switch."""

    def test_a_message_is_answered_and_stored_with_the_openai_model_and_usage(self):
        with openai_on(answer('Namaste!', total=70, inp=50), model='gpt-test'), patch.object(Configurations, 'chatbot_enabled', True):
            resp = self.client_a.post(SEND, {'message': 'hello'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        stored = ChatbotMessage.objects.get(role='assistant')
        self.assertEqual((stored.text, stored.model, stored.input_tokens, stored.output_tokens), ('Namaste!', 'gpt-test', 50, 20))

    def test_a_conversation_started_on_gemini_continues_on_openai_and_back(self):
        with assistant_on(FakeLLM(text='first answer')):                        # the Gemini side (the fake stands in for it)
            conversation = self.convo('first question')
        with openai_on(answer('second answer'), model='gpt-test') as sdk, patch.object(Configurations, 'chatbot_enabled', True):
            resp = self.send('second question', conversation_id=conversation)
        self.assertEqual(resp.status_code, 200, resp.content)
        sent = sdk.requests[0]['input']
        self.assertEqual([m['content'] for m in sent], ['first question', 'first answer', 'second question'])
        with assistant_on(FakeLLM(text='third answer')) as fake:                # and back
            self.send('third question', conversation_id=conversation)
        self.assertEqual([t for _, t in fake.calls[0]['history']], ['first question', 'first answer', 'second question', 'second answer'])
        self.assertEqual(list(ChatbotMessage.objects.filter(role='assistant').order_by('message_id').values_list('model', flat=True)),
                         ['fake-model', 'gpt-test', 'fake-model'])

    def test_a_vendor_failure_is_a_controlled_answer_not_a_crash(self):
        with openai_on(sdk_error('RateLimitError', 429, 'rate_limit_exceeded')), patch.object(Configurations, 'chatbot_enabled', True):
            resp = self.client_a.post(SEND, {'message': 'hello'}, format='json')
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(ChatbotMessage.objects.get(role='user').error_code, 'rate_limited')

    def test_an_unknown_provider_refuses_the_message_with_the_usual_unavailable_answer(self):
        with patch.object(Configurations, 'chatbot_provider', 'nonsense'), patch.object(Configurations, 'chatbot_enabled', True):
            resp = self.client_a.post(SEND, {'message': 'hello'}, format='json')
        self.assertEqual(resp.status_code, 503)

    def test_an_unconfigured_openai_is_unavailable_and_never_falls_back_to_gemini(self):
        with openai_on(model='') as sdk, patch.object(Configurations, 'chatbot_enabled', True), \
                patch('sunndari_apps.chatbot.llm.gemini._sdk_client') as gemini_sdk:
            resp = self.client_a.post(SEND, {'message': 'hello'}, format='json')
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(sdk.requests, [])
        gemini_sdk.assert_not_called()


class TheEvaluationCommandTest(SimpleTestCase):

    def test_provider_openai_uses_the_openai_client_with_the_model_given_and_restores_it_afterwards(self):
        built = []

        def make_client():
            built.append(Configurations.openai_model)             # the model in force at the moment the run builds its client
            return SimpleNamespace(generate=None)

        with patch.object(Configurations, 'openai_api_key', 'k'), patch.object(Configurations, 'openai_model', 'configured'), \
                patch.object(Configurations, 'gemini_api_key', ''), \
                patch('sunndari_apps.chatbot.llm.openai_client.OpenAIClient', side_effect=make_client):
            with self.assertRaisesMessage(CommandError, 'No question matched'):      # reached the run: the client was built, nothing was asked
                call_command('evaluate_chatbot', '--provider', 'openai', '--model', 'eval-model', '--only', 'zzz-no-such-case', stdout=StringIO())
            self.assertEqual(Configurations.openai_model, 'configured')
        self.assertEqual(built, ['eval-model'])

    def test_it_refuses_without_the_chosen_vendors_key_or_a_model(self):
        with patch.object(Configurations, 'openai_api_key', ''), patch.object(Configurations, 'gemini_api_key', 'has-key'):
            with self.assertRaisesMessage(CommandError, 'OPENAI_API_KEY'):
                call_command('evaluate_chatbot', '--provider', 'openai', stdout=StringIO())
        with patch.object(Configurations, 'openai_api_key', 'k'), patch.object(Configurations, 'openai_model', ''):
            with self.assertRaisesMessage(CommandError, 'No model is set for openai'):
                call_command('evaluate_chatbot', '--provider', 'openai', stdout=StringIO())

    def test_it_follows_chatbot_provider_when_no_option_is_given(self):
        with patch.object(Configurations, 'chatbot_provider', 'openai'), patch.object(Configurations, 'openai_api_key', ''):
            with self.assertRaisesMessage(CommandError, 'OPENAI_API_KEY'):
                call_command('evaluate_chatbot', stdout=StringIO())
        with patch.object(Configurations, 'chatbot_provider', 'nonsense'):
            with self.assertRaisesMessage(CommandError, 'CHATBOT_PROVIDER'):
                call_command('evaluate_chatbot', stdout=StringIO())
