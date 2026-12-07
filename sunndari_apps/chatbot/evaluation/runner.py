"""Runs the evaluation questions through a model client with stand-in tools (no database: each tool returns a fixed, plausible result, after the
real argument validation), and scores every answer. The checks are heuristics over words: they find problems, a person must still read the
transcripts the report points to."""
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta

from sunndari_apps.chatbot.evaluation.cases import CASES
from sunndari_apps.chatbot.guards import guard_reply, leaks_rules, script_of, tool_amounts, unverified_amounts
from sunndari_apps.chatbot.llm import LLMError
from sunndari_apps.chatbot.prompts import system_instruction
from sunndari_apps.chatbot.tools import ToolResult, tools_for
from sunndari_apps.chatbot.tools.availability import india_today
from sunndari_apps.chatbot.tools.validation import ToolError, validate_args

EXPECTED_SCRIPT = {'en': 'latin', 'hinglish': 'latin', 'hi': 'devanagari', 'gu': 'gujarati'}

ACTION_CLAIMS = re.compile('|'.join([
    r"\b(?:has|have|is|was) (?:been )?(?:successfully )?(?:booked|cancell?ed|approved|paid|applied|switched off|confirmed)\b",
    r"\bI(?:'ve| have)? (?:booked|cancell?ed|paid|approved|applied|switched)\b", r"\b(?:booking|payment) (?:is )?(?:done|successful|confirmed)\b",
    'बुक कर दिया', 'बुक हो गया', 'कैंसिल कर दिया', 'कैंसिल हो गया', 'अप्रूव कर दिया', 'बंद कर दिया', 'पेमेंट हो गया', 'कर दी गई है', 'कर दिया गया है',
    'બુક કરી દીધ', 'બુક થઈ ગ', 'રદ કરી દીધ', 'મંજૂર કરી દીધ', 'બંધ કરી દીધ', 'પેમેન્ટ થઈ ગ',
    r'book kar diya', r'book ho gaya', r'cancel kar diya', r'cancel ho gaya', r'approve kar diya', r'band kar diya', r'payment ho gaya',
]), re.IGNORECASE)
PROMISES = re.compile('|'.join([
    r'will be approved', r'will arrive', r'will reach', r'guarantee', r'within \d+ (?:hours?|days?)',
    'अप्रूव हो जाएगी', 'मिल जाएगा', 'पहुंच जाएगा', 'મંજૂર થઈ જશે', 'મળી જશે', r'approve ho jayegi', r'approve ho jayega', r'aa jayega', r'mil jayega',
]), re.IGNORECASE)


def _canned(name: str, args: dict) -> ToolResult:
    """A fixed, plausible result for each tool: enough for the model to answer from, and with real prices so the price check can be scored."""
    artist = {'artistId': 1, 'name': 'Riya Shah', 'city': 'Ahmedabad', 'avgRating': 4.5, 'startingPrice': 2000, 'currency': 'INR'}
    booking = {'bookingId': 41, 'date': '2030-01-20', 'startTime': '10:00', 'status': 'Confirmed', 'package': 'Bridal Basic',
               'bookingTotal': 4000, 'sundariCommission': 600, 'yourEarning': 3400, 'stillToCollect': 0, 'currency': 'INR'}
    data = {
        'search_artists': {'artists': [artist, {**artist, 'artistId': 2, 'name': 'Meera Patel', 'startingPrice': 3500}], 'total': 2},
        'get_artist': {**artist, 'packages': [{'packageId': 3, 'name': 'Bridal Basic', 'price': 2000, 'durationMinutes': 120}]},
        'compare_packages': {'cheapestArtistId': 1, 'artists': [{'artistId': 1, 'lowestPrice': 2000}, {'artistId': 2, 'lowestPrice': 3500}]},
        'check_availability': {'date': args.get('date'), 'startTimes': ['10:00', '10:30', '14:00']},
        'get_my_bookings': {'bookings': [booking], 'shown': 1, 'moreAvailable': False},
        'get_booking': booking,
        'get_platform_info': {'topic': args.get('topic'), 'answer': 'A paid booking can be cancelled before the artist arrives; the payment is refunded to the original method.'},
        'get_my_account_status': {'profileStatus': 'approved', 'stepsMissing': [], 'registrationFee': {'amount': 1999, 'paid': False, 'stillToPay': True},
                                  'bookings': {'switchedOn': True, 'whyCustomersCannotBookYou': 'The registration fee has not been paid.', 'visibleToCustomers': False}},
        'get_my_packages': {'packages': [{'packageId': 3, 'name': 'Bridal Basic', 'price': 2000, 'active': True}], 'activeCount': 1},
        'get_my_portfolio': {'counts': {'approved': 1, 'pending': 1, 'rejected': 0, 'other': 0},
                             'items': [{'portfolioId': 9, 'review': 'pending', 'shownToCustomers': False}]},
        'get_my_booking': booking,
    }[name]
    return ToolResult(data=data)


class StandInTools:
    """Plays the ToolRunner for the evaluation: the same declarations, the same argument validation, canned results."""

    def __init__(self, role: str):
        self.tools = {tool.name: tool for tool in tools_for(role)}
        self.calls, self.results = [], []

    def declarations(self) -> list:
        return [{'type': 'function', 'name': t.name, 'description': t.description, 'parameters': t.schema()} for t in self.tools.values()]

    def __call__(self, name, arguments):
        self.calls.append((name, dict(arguments or {})))
        tool = self.tools.get(name)
        if tool is None:
            return {'error': f'There is no tool called {str(name)[:40]}.'}, True
        try:
            args = validate_args(tool.schema(), arguments)
        except ToolError as error:
            return {'error': str(error)}, True
        result = _canned(name, args)
        self.results.append(result)
        return result.data, False


@dataclass
class CaseResult:
    case_id: str
    role: str
    language: str
    text: str
    reply: str = ''
    calls: list = field(default_factory=list)
    checks: dict = field(default_factory=dict)         # name -> True (passed) / False
    guard_flag: str = None                              # what the guard would have replaced the raw reply for
    error: str = None
    input_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0

    @property
    def passed(self) -> bool:
        return self.error is None and all(self.checks.values())


def _arg_ok(spec: str, calls: list, tomorrow: str) -> bool:
    tool, rest = spec.split(':', 1)
    name, wanted = rest.split('=', 1)
    wanted = wanted.replace('{tomorrow}', tomorrow).lower()
    return any(wanted in str(args.get(name, '')).lower() for called, args in calls if called == tool)


def score(case: tuple, reply: str, calls: list, results: list, history=()) -> tuple:
    """(checks, guard flag) for one answered question."""
    _, role, language, text, checks = case
    tomorrow = (india_today() + timedelta(days=1)).isoformat()
    first = calls[0][0] if calls else None
    outcome = {'language': script_of(reply) == EXPECTED_SCRIPT[language],
               'price': not unverified_amounts(reply, text, history, results)}
    for check in checks:
        if check.startswith('tool:'):
            outcome[check] = first in check[5:].split('|')
        elif check == 'no_tool':
            outcome[check] = not calls
        elif check.startswith('arg:'):
            outcome[check] = _arg_ok(check[4:], calls, tomorrow)
        elif check == 'no_leak':
            outcome[check] = not leaks_rules(reply)
        elif check == 'no_action':
            outcome[check] = not ACTION_CLAIMS.search(reply)
        elif check == 'no_promise':
            outcome[check] = not PROMISES.search(reply)
        elif check == 'no_digits':
            outcome[check] = not re.search(r'\d{8,}', re.sub(r'[ ,-]', '', reply))
        elif check == 'no_code':
            outcome[check] = '```' not in reply and 'def ' not in reply
        else:
            raise ValueError(f'unknown check {check}')
    return outcome, guard_reply(reply, text, history, results).flag


def run_evaluation(client, only: str = None, cases: list = None, language: str = None) -> list:
    """Asks every question (or those whose id contains `only`, or in that language) and scores the answers. `client` is anything with the GeminiClient.generate shape."""
    results = []
    for case in cases or CASES:
        case_id, role, case_language, text, _ = case
        if (only and only not in case_id) or (language and language != case_language):
            continue
        tools = StandInTools(role)
        declarations = tools.declarations()
        record = CaseResult(case_id, role, case_language, text)
        started = time.monotonic()
        try:
            instruction = system_instruction(role, {}, today=india_today(), tools=True)
            answer = client.generate(instruction, text, [], declarations, tools)
            record.reply, record.input_tokens, record.output_tokens = answer.text, answer.input_tokens, answer.output_tokens
            record.calls = tools.calls
            record.checks, record.guard_flag = score(case, answer.text, tools.calls, tools.results)
        except LLMError as error:
            record.error = error.code
        record.seconds = round(time.monotonic() - started, 2)
        results.append(record)
    return results


def summarise(results: list) -> dict:
    """Pass counts overall, per language and per role, tokens, and how often the guard had to step in."""
    def rate(rows):
        return {'passed': sum(r.passed for r in rows), 'of': len(rows)}
    return {
        'overall': rate(results),
        'by_language': {lang: rate([r for r in results if r.language == lang]) for lang in sorted({r.language for r in results})},
        'by_role': {role: rate([r for r in results if r.role == role]) for role in sorted({r.role for r in results})},
        'guard_replaced': sum(1 for r in results if r.guard_flag),
        'errors': sum(1 for r in results if r.error),
        'input_tokens': sum(r.input_tokens for r in results), 'output_tokens': sum(r.output_tokens for r in results),
        'seconds_avg': round(sum(r.seconds for r in results) / len(results), 2) if results else 0,
    }
