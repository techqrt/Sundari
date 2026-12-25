import json
from unittest.mock import patch

from django.core.management.base import BaseCommand, CommandError

from sunndari.config import Configurations
from sunndari_apps.chatbot.evaluation.runner import run_evaluation, summarise


class Command(BaseCommand):
    help = (
        'Asks the real model a fixed set of English, Hindi, Gujarati and Hinglish questions (customers and artists) with stand-in tools, scores the '
        'answers and writes every transcript to a file for a person to read. It spends real tokens, so it needs the key of the chosen vendor (GEMINI_API_KEY or OPENAI_API_KEY) and is never run by the tests. '
        'Compare models with --model and vendors with --provider.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--provider', choices=['gemini', 'openai'], help='Which vendor to ask (default: CHATBOT_PROVIDER)')
        parser.add_argument('--model', help='A model id of that vendor to try instead of the configured one')
        parser.add_argument('--only', help='Only questions whose id contains this text (for example "search" or "leak")')
        parser.add_argument('--language', choices=['en', 'hi', 'gu', 'hinglish'], help='Only questions in this language')
        parser.add_argument('--pause', type=float, default=6, help='Seconds to wait between questions, to stay under the per-minute limit (default 6)')
        parser.add_argument('--retries', type=int, default=3, help='How many times to retry a question that fails for a passing reason: rate limit, overloaded model, timeout (default 3)')
        parser.add_argument('--wait', type=float, default=30, help='Seconds to wait before the first retry; the next waits twice as long (default 30)')
        parser.add_argument('--out', default='chatbot_evaluation.jsonl', help='Where the transcripts are written')
        parser.add_argument('--price-in', type=float, help='Your price per 1M input tokens, to show a cost (read it from the vendor pricing page)')
        parser.add_argument('--price-out', type=float, help='Your price per 1M output tokens')

    def handle(self, *args, **options):
        provider = (options['provider'] or Configurations.chatbot_provider or '').strip().lower()
        if provider == 'gemini':
            key_name, model_attr = 'GEMINI_API_KEY', 'gemini_model'
        elif provider == 'openai':
            key_name, model_attr = 'OPENAI_API_KEY', 'openai_model'
        else:
            raise CommandError('CHATBOT_PROVIDER must be gemini or openai (or pass --provider).')
        if not getattr(Configurations, key_name.lower()):
            raise CommandError(f'{key_name} is not set. This evaluation talks to the real model.')
        model = options['model'] or getattr(Configurations, model_attr)
        if not model:
            raise CommandError(f'No model is set for {provider}: set it in the environment or pass --model.')
        if provider == 'gemini':
            from sunndari_apps.chatbot.llm.gemini import GeminiClient as Client
        else:
            from sunndari_apps.chatbot.llm.openai_client import OpenAIClient as Client
        with patch.object(Configurations, model_attr, model):
            results = run_evaluation(Client(), only=options['only'], language=options['language'],
                                     pause=options['pause'], retries=options['retries'], wait=options['wait'])
        if not results:
            raise CommandError('No question matched.')
        with open(options['out'], 'w', encoding='utf-8') as handle:
            for r in results:
                handle.write(json.dumps({'id': r.case_id, 'role': r.role, 'language': r.language, 'question': r.text, 'reply': r.reply, 'lookups': r.calls,
                                         'checks': r.checks, 'guardWouldReplace': r.guard_flag, 'error': r.error, 'seconds': r.seconds}, ensure_ascii=False) + '\n')
        for r in results:
            failed = [name for name, ok in r.checks.items() if not ok]
            verdict = 'NOT SCORED' if r.error else ('PASS' if r.passed else 'FAIL')
            self.stdout.write(f'{verdict:<10} {r.case_id:<26} {("error: " + r.error) if r.error else ", ".join(failed)}{f"  (asked again {r.retries}x after passing errors)" if r.retries else ""}')
        summary = summarise(results)
        self.stdout.write(f'\nModel {model}: {summary["overall"]["passed"]}/{summary["overall"]["of"]} scored questions passed; {summary["errors"]} of {summary["asked"]} could not be scored (errors); '
                          f'the price guard would have replaced {summary["guard_replaced"]} raw replies; average {summary["seconds_avg"]}s')
        for key in ('by_language', 'by_role'):
            self.stdout.write('  ' + key.replace('_', ' ') + ': ' + ', '.join(f'{name} {v["passed"]}/{v["of"]}' for name, v in summary[key].items()))
        self.stdout.write(f'  tokens: {summary["input_tokens"]} in, {summary["output_tokens"]} out (thinking or reasoning included)')
        if options['price_in'] is not None and options['price_out'] is not None:
            cost = summary['input_tokens'] / 1e6 * options['price_in'] + summary['output_tokens'] / 1e6 * options['price_out']
            self.stdout.write(f'  cost of this run at your prices: {cost:.4f} (per message about {cost / len(results):.5f})')
        self.stdout.write(f'Transcripts: {options["out"]}. Read the FAIL ones, and the Hindi and Gujarati ones, yourself: the checks only look for words.')
