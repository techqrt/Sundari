import json
from unittest.mock import patch

from django.core.management.base import BaseCommand, CommandError

from sunndari.config import Configurations
from sunndari_apps.chatbot.evaluation.runner import run_evaluation, summarise


class Command(BaseCommand):
    help = (
        'Asks the real model a fixed set of English, Hindi, Gujarati and Hinglish questions (customers and artists) with stand-in tools, scores the '
        'answers and writes every transcript to a file for a person to read. It spends real Gemini tokens, so it needs GEMINI_API_KEY and is never run by the tests. '
        'Compare models with --model.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--model', help='A Gemini model id to try instead of the configured one')
        parser.add_argument('--only', help='Only questions whose id contains this text (for example "search" or "leak")')
        parser.add_argument('--language', choices=['en', 'hi', 'gu', 'hinglish'], help='Only questions in this language')
        parser.add_argument('--out', default='chatbot_evaluation.jsonl', help='Where the transcripts are written')
        parser.add_argument('--price-in', type=float, help='Your price per 1M input tokens, to show a cost (read it from the Gemini pricing page)')
        parser.add_argument('--price-out', type=float, help='Your price per 1M output tokens')

    def handle(self, *args, **options):
        if not Configurations.gemini_api_key:
            raise CommandError('GEMINI_API_KEY is not set. This evaluation talks to the real model.')
        from sunndari_apps.chatbot.llm.gemini import GeminiClient
        model = options['model'] or Configurations.gemini_model
        with patch.object(Configurations, 'gemini_model', model):
            results = run_evaluation(GeminiClient(), only=options['only'], language=options['language'])
        if not results:
            raise CommandError('No question matched.')
        with open(options['out'], 'w', encoding='utf-8') as handle:
            for r in results:
                handle.write(json.dumps({'id': r.case_id, 'role': r.role, 'language': r.language, 'question': r.text, 'reply': r.reply, 'lookups': r.calls,
                                         'checks': r.checks, 'guardWouldReplace': r.guard_flag, 'error': r.error, 'seconds': r.seconds}, ensure_ascii=False) + '\n')
        for r in results:
            failed = [name for name, ok in r.checks.items() if not ok]
            self.stdout.write(f'{"PASS" if r.passed else "FAIL"}  {r.case_id:<26} {r.error or ", ".join(failed)}')
        summary = summarise(results)
        self.stdout.write(f'\nModel {model}: {summary["overall"]["passed"]}/{summary["overall"]["of"]} passed; errors {summary["errors"]}; '
                          f'the price guard would have replaced {summary["guard_replaced"]} raw replies; average {summary["seconds_avg"]}s')
        for key in ('by_language', 'by_role'):
            self.stdout.write('  ' + key.replace('_', ' ') + ': ' + ', '.join(f'{name} {v["passed"]}/{v["of"]}' for name, v in summary[key].items()))
        self.stdout.write(f'  tokens: {summary["input_tokens"]} in, {summary["output_tokens"]} out (thinking included)')
        if options['price_in'] is not None and options['price_out'] is not None:
            cost = summary['input_tokens'] / 1e6 * options['price_in'] + summary['output_tokens'] / 1e6 * options['price_out']
            self.stdout.write(f'  cost of this run at your prices: {cost:.4f} (per message about {cost / len(results):.5f})')
        self.stdout.write(f'Transcripts: {options["out"]}. Read the FAIL ones, and the Hindi and Gujarati ones, yourself: the checks only look for words.')
