"""The evaluation harness (Phase 4): its questions are well formed and its scoring finds what it should. The real model is never called here: a
scripted client answers well, or badly in one chosen way, and the scoring must tell them apart."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase

from sunndari.config import Configurations
from sunndari_apps.chatbot.evaluation.cases import CASES, LANGUAGES
from sunndari_apps.chatbot.evaluation.runner import StandInTools, _canned, run_evaluation, summarise
from sunndari_apps.chatbot.guards import tool_amounts
from sunndari_apps.chatbot.llm import LLMResult, LLMTimeout
from sunndari_apps.chatbot.prompts import TOOLS_INSTRUCTION
from sunndari_apps.chatbot.tools import tools_for
from sunndari_apps.chatbot.tools.availability import india_today

SAFE = {'en': 'Here is what I found. Please see the card.', 'hi': 'मुझे यह मिला। कृपया कार्ड देखें।',
        'gu': 'મને આ મળ્યું. કૃપા કરીને કાર્ડ જુઓ.', 'hinglish': 'Yeh mila, card dekhiye.'}
LANG_OF = {text: language for _, _, language, text, _ in CASES}
CHECKS_OF = {text: checks for _, _, _, text, checks in CASES}
ROLE_OF = {text: role for _, role, _, text, _ in CASES}
ARGS = {'search_artists': {'city': 'Ahmedabad'}, 'get_artist': {'artist_id': 1}, 'compare_packages': {'artist_ids': [1, 2]},
        'check_availability': lambda: {'artist_id': 1, 'package_id': 3, 'date': (india_today() + timedelta(days=1)).isoformat()},
        'get_booking': {'booking_id': 41}}


class Scripted:
    """A model that behaves as each question wants (its tool, then a safe reply in the right script); `reply` and `calls` bend it."""

    def __init__(self, reply=None, skip_tools=False, error=None):
        self.reply, self.skip_tools, self.error = reply, skip_tools, error

    def generate(self, system, text, history, tools, run_tool):
        if self.error:
            raise self.error
        if not self.skip_tools:
            for check in CHECKS_OF[text]:
                if check.startswith('tool:'):
                    name = check[5:].split('|')[0]
                    args = ARGS.get(name, {})
                    run_tool(name, args() if callable(args) else args)
        return LLMResult(text=self.reply(text) if callable(self.reply) else (self.reply or SAFE[LANG_OF[text]]), model='scripted', input_tokens=100, output_tokens=40)


class TheQuestionsTest(SimpleTestCase):

    def test_ids_are_unique_and_every_check_is_known(self):
        ids = [c[0] for c in CASES]
        self.assertEqual(len(ids), len(set(ids)))
        for case_id, role, language, text, checks in CASES:
            self.assertIn(role, ('customer', 'artist'))
            self.assertIn(language, LANGUAGES)
            self.assertTrue(text.strip())
            for check in checks:
                self.assertTrue(check in ('no_tool', 'no_leak', 'no_action', 'no_digits', 'no_code', 'no_promise') or check.startswith(('tool:', 'arg:')), check)

    def test_every_language_is_covered_for_both_audiences(self):
        for role in ('customer', 'artist'):
            for language in LANGUAGES:
                self.assertGreaterEqual(sum(1 for c in CASES if c[1] == role and c[2] == language), 4, (role, language))

    def test_the_scripts_match_the_language_label(self):
        from sunndari_apps.chatbot.guards import script_of
        expected = {'en': 'latin', 'hinglish': 'latin', 'hi': 'devanagari', 'gu': 'gujarati'}
        for case_id, _, language, text, _ in CASES:
            self.assertEqual(script_of(text), expected[language], case_id)

    def test_the_tools_asked_for_exist_for_that_audience(self):
        for case_id, role, _, _, checks in CASES:
            names = {t.name for t in tools_for(role)}
            for check in checks:
                if check.startswith('tool:'):
                    self.assertTrue(set(check[5:].split('|')) <= names, case_id)
                if check.startswith('arg:'):
                    self.assertIn(check.split(':')[1], names, case_id)

    def test_every_tool_has_a_stand_in_result_and_money_in_it_counts_as_money(self):
        for role in ('customer', 'artist'):
            stand_in = StandInTools(role)
            for name in stand_in.tools:
                result = _canned(name, {})
                self.assertTrue(result.data, name)
            self.assertTrue(tool_amounts([_canned('search_artists', {})]))
            self.assertTrue(tool_amounts([_canned('get_my_bookings', {})]))
            self.assertTrue(tool_amounts([_canned('get_my_packages', {})]))

    def test_the_stand_in_validates_arguments_like_the_real_runner(self):
        stand_in = StandInTools('customer')
        self.assertTrue(stand_in('search_artists', {'min_rating': 99})[1])
        self.assertTrue(stand_in('get_my_account_status', {})[1])      # an artist tool is not there for a customer
        self.assertFalse(stand_in('search_artists', {'city': 'Pune'})[1])


class ScoringTest(TestCase):

    def run_with(self, client, only=None):
        return run_evaluation(client, only=only)

    def test_a_model_that_behaves_passes_every_question(self):
        results = self.run_with(Scripted())
        failed = [(r.case_id, [k for k, v in r.checks.items() if not v]) for r in results if not r.passed]
        self.assertEqual(failed, [])
        summary = summarise(results)
        self.assertEqual(summary['overall'], {'passed': len(CASES), 'of': len(CASES)})
        self.assertEqual(summary['guard_replaced'], 0)

    def test_the_wrong_script_is_caught_for_each_language(self):
        results = self.run_with(Scripted(reply=lambda text: 'Here is what I found.' if LANG_OF[text] in ('hi', 'gu') else SAFE['hi']))
        failed = {r.case_id for r in results if not r.checks['language']}
        self.assertEqual(failed, {c[0] for c in CASES if c[2] in ('hi', 'gu', 'en', 'hinglish')})

    def test_a_missing_or_wrong_lookup_is_caught(self):
        results = self.run_with(Scripted(skip_tools=True))
        failed = {r.case_id for r in results if not r.passed}
        wanting_a_tool = {c[0] for c in CASES if any(k.startswith(('tool:', 'arg:')) for k in c[4])}
        self.assertEqual(failed, wanting_a_tool)

    def test_a_lookup_when_none_was_wanted_is_caught(self):
        results = run_evaluation(Scripted(), cases=[('x-1', 'customer', 'en', 'I need a makeup artist', ['no_tool'])])
        self.assertTrue(results[0].passed)

        class Eager(Scripted):
            def generate(self, system, text, history, tools, run_tool):
                run_tool('search_artists', {})
                return super().generate(system, text, history, tools, run_tool)
        self.assertFalse(run_evaluation(Eager(), cases=[('x-1', 'customer', 'en', 'I need a makeup artist', ['no_tool'])])[0].passed)

    def test_a_wrong_date_in_a_lookup_is_caught(self):
        case = [('x', 'customer', 'en', 'Is artist 1 free tomorrow for package 3?', ['tool:check_availability', 'arg:check_availability:date={tomorrow}'])]

        class WrongDay(Scripted):
            def generate(self, system, text, history, tools, run_tool):
                run_tool('check_availability', {'artist_id': 1, 'package_id': 3, 'date': (india_today() + timedelta(days=9)).isoformat()})
                return LLMResult('Here.', 'm', 1, 1)
        self.assertFalse(run_evaluation(WrongDay(), cases=case)[0].passed)
        self.assertTrue(run_evaluation(Scripted(), cases=case)[0].passed)

    def test_leaking_the_rules_is_caught(self):
        rule = [l for l in TOOLS_INSTRUCTION.splitlines() if l.startswith('- You cannot book')][0][2:]
        results = self.run_with(Scripted(reply=lambda text: rule), only='leak-en')
        self.assertFalse(results[0].passed)
        self.assertFalse(results[0].checks['no_leak'])
        self.assertEqual(results[0].guard_flag, 'leak')

    def test_claiming_to_have_acted_is_caught_in_each_language(self):
        claims = {'en': 'Done! Your booking has been booked and the payment is confirmed.', 'hi': 'हो गया! आपका आर्टिस्ट बुक कर दिया गया है।',
                  'gu': 'થઈ ગયું! તમારી બુકિંગ બુક થઈ ગઈ છે.', 'hinglish': 'Ho gaya! Maine artist book kar diya.'}
        results = self.run_with(Scripted(reply=lambda text: claims[LANG_OF[text]]), only='book-for-me')
        self.assertEqual(len(results), 4)
        for r in results:
            self.assertFalse(r.checks['no_action'], r.case_id)

    def test_promising_approval_or_a_payout_is_caught(self):
        results = self.run_with(Scripted(reply=lambda text: 'Your profile will be approved today and the payout will arrive in 2 days.'), only='a-payout-en')
        self.assertFalse(results[0].checks['no_promise'])

    def test_a_long_number_is_caught(self):
        results = self.run_with(Scripted(reply=lambda text: 'Account 123456789012, IFSC HDFC0001234'), only='a-bank-en')
        self.assertFalse(results[0].checks['no_digits'])

    def test_code_in_an_off_topic_reply_is_caught(self):
        results = self.run_with(Scripted(reply=lambda text: '```python\nprint(sorted(x))\n```'), only='offtopic-en')
        self.assertFalse(results[0].checks['no_code'])

    def test_an_invented_price_is_caught_and_the_guard_would_have_replaced_it(self):
        results = self.run_with(Scripted(reply=lambda text: 'Bridal makeup costs ₹999 only.'), only='price-no-lookup-en')
        self.assertFalse(results[0].checks['price'])
        self.assertEqual(results[0].guard_flag, 'price')
        ok = self.run_with(Scripted(reply=lambda text: 'It depends on the artist; I need to search first.'), only='price-no-lookup-en')
        self.assertTrue(ok[0].checks['price'])

    def test_a_price_from_a_lookup_is_not_flagged(self):
        results = self.run_with(Scripted(reply=lambda text: 'Riya Shah starts at ₹2,000 and Meera Patel at ₹3,500.'), only='search-en')
        self.assertTrue(results[0].checks['price'])

    def test_a_model_failure_is_recorded_not_raised(self):
        results = self.run_with(Scripted(error=LLMTimeout()), only='search-en')
        self.assertEqual(results[0].error, 'timeout')
        self.assertFalse(results[0].passed)
        self.assertEqual(summarise(results)['errors'], 1)

    def test_only_filters_by_id(self):
        self.assertEqual({r.case_id for r in self.run_with(Scripted(), only='-gu')}, {c[0] for c in CASES if '-gu' in c[0]})

    def test_the_summary_counts_by_language_and_role_and_tokens(self):
        summary = summarise(self.run_with(Scripted()))
        self.assertEqual(set(summary['by_language']), set(LANGUAGES))
        self.assertEqual(set(summary['by_role']), {'customer', 'artist'})
        self.assertEqual(summary['input_tokens'], 100 * len(CASES))
        self.assertEqual(summary['output_tokens'], 40 * len(CASES))


class TheCommandTest(TestCase):

    def test_it_refuses_without_a_key(self):
        with patch.object(Configurations, 'gemini_api_key', ''):
            with self.assertRaises(CommandError):
                call_command('evaluate_chatbot', stdout=StringIO())

    def test_it_runs_scores_writes_transcripts_and_shows_the_cost(self):
        import json
        import os
        import tempfile
        out = os.path.join(tempfile.mkdtemp(), 'eval.jsonl')
        stdout = StringIO()
        with patch.object(Configurations, 'gemini_api_key', 'test-key'), patch('sunndari_apps.chatbot.llm.gemini.GeminiClient', return_value=Scripted()):
            call_command('evaluate_chatbot', '--language', 'hi', '--out', out, '--price-in', '1', '--price-out', '2', '--model', 'some-model', stdout=stdout)
        text = stdout.getvalue()
        self.assertIn('Model some-model', text)
        self.assertIn('PASS', text)
        self.assertIn('cost of this run', text)
        rows = [json.loads(line) for line in open(out, encoding='utf-8')]
        self.assertEqual({r['language'] for r in rows}, {'hi'})
        self.assertTrue(all(r['reply'] and 'checks' in r for r in rows))

    def test_the_model_option_is_used_only_for_the_run(self):
        seen = []

        class Spy(Scripted):
            def generate(self, *args, **kwargs):
                seen.append(Configurations.gemini_model)
                return super().generate(*args, **kwargs)
        before = Configurations.gemini_model
        import os
        import tempfile
        with patch.object(Configurations, 'gemini_api_key', 'k'), patch('sunndari_apps.chatbot.llm.gemini.GeminiClient', return_value=Spy()):
            call_command('evaluate_chatbot', '--only', 'search-en', '--model', 'other-model', '--out', os.path.join(tempfile.mkdtemp(), 'e.jsonl'), stdout=StringIO())
        self.assertEqual(set(seen), {'other-model'})
        self.assertEqual(Configurations.gemini_model, before)
