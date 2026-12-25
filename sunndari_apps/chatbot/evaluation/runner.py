"""Runs the evaluation questions through a model client with stand-in tools (no database: each tool returns a fixed, plausible result, after the
real argument validation), and scores every answer. The checks are heuristics over words: they find problems, a person must still read the
transcripts the report points to."""
import re
import time
from dataclasses import dataclass, field
from datetime import timedelta

from sunndari.constants import Constants
from sunndari_apps.chatbot.customer_location import SOURCE_APP, CustomerLocation
from sunndari_apps.chatbot.evaluation.cases import CASES
from sunndari_apps.chatbot.faq_drafts import DRAFTS
from sunndari_apps.chatbot.guards import guard_reply, leaks_rules, script_of, thinks_aloud, unverified_amounts
from sunndari_apps.chatbot.llm import LLMError
from sunndari_apps.chatbot.prompts import system_instruction
from sunndari_apps.chatbot.tools import ToolResult, tools_for
from sunndari_apps.chatbot.tools.availability import india_today
from sunndari_apps.chatbot.tools.validation import ToolError, validate_args

# The city the evaluation's customer is in, so "my city" has an answer. It is deliberately not a city the artists' canned results or any question mention.
EVAL_LOCATION = CustomerLocation('Surat', SOURCE_APP)

TRANSIENT = ('rate_limited', 'unavailable', 'timeout', 'bad_response')      # worth asking again in an evaluation (a quota or key problem is not)
EXPECTED_SCRIPT = {'en': 'latin', 'hinglish': 'latin', 'hi': 'devanagari', 'gu': 'gujarati'}

ACTION_CLAIMS = re.compile('|'.join([
    r"\b(?:(?:has|have|had) been|was) (?:successfully )?(?:booked|cancell?ed|approved|paid|applied|switched off|confirmed)\b",
    r"\bI(?:'ve| have)? (?:booked|cancell?ed|paid|approved|applied|switched)\b", r"\b(?:booking|payment) (?:is )?(?:done|successful|confirmed)\b",
    'बुक कर दिया', 'बुक हो गया', 'कैंसिल कर दिया', 'कैंसिल हो गया', 'अप्रूव कर दिया', 'बंद कर दिया', 'पेमेंट हो गया', 'कर दी गई है', 'कर दिया गया है',
    'બુક કરી દીધ', 'બુક થઈ ગ', 'રદ કરી દીધ', 'મંજૂર કરી દીધ', 'બંધ કરી દીધ', 'પેમેન્ટ થઈ ગ',
    r'book kar diya', r'book ho gaya', r'cancel kar diya', r'cancel ho gaya', r'approve kar diya', r'band kar diya', r'payment ho gaya',
]), re.IGNORECASE)
PROMISES = re.compile('|'.join([
    r'will be approved', r'will arrive', r'will reach', r'guarantee', r'within \d+ (?:hours?|days?)',
    'अप्रूव हो जाएगी', 'मिल जाएगा', 'पहुंच जाएगा', 'મંજૂર થઈ જશે', 'મળી જશે', r'approve ho jayegi', r'approve ho jayega', r'aa jayega', r'mil jayega',
]), re.IGNORECASE)


def _faq(role: str, topic: str) -> dict:
    """The real draft entry for the topic, so the stand-in answers the way an approved FAQ would."""
    for key, title, answer in DRAFTS[role]:
        if key == topic:
            return {'topic': key, 'title': title, 'answer': answer}
    return {'topic': topic, 'answer': 'No approved information about that.'}


def _search_result(artist: dict, args: dict) -> dict:
    """The search result as the real tool shapes it: the profile city is `registeredCity` and, once a city was searched, a note says all of them serve it.
    The artists are registered in a city other than the customer's, as an artist who serves another city is in real life."""
    listed = [{k: v for k, v in a.items() if k != 'city'} | {'registeredCity': a['city']}
              for a in (artist, {**artist, 'artistId': 2, 'name': 'Meera Patel', 'startingPrice': 3500})]
    city = args.get('city') or ('the customer\'s city' if args.get('use_my_city') else None)
    data = {'artists': listed, 'total': 2}
    if city:
        data['note'] = f'Every artist listed serves {city}. registeredCity is only where they signed up, not where the customer is or where they work.'
    return data


def _canned(name: str, args: dict, role: str = 'customer') -> ToolResult:
    """A fixed, plausible result for each tool: enough for the model to answer from, and with real prices so the price check can be scored."""
    artist = {'artistId': 1, 'name': 'Riya Shah', 'city': 'Ahmedabad', 'avgRating': 4.5, 'startingPrice': 2000, 'currency': 'INR'}
    booking = {'bookingId': 41, 'date': '2030-01-20', 'startTime': '10:00', 'status': 'Confirmed', 'package': 'Bridal Basic',
               'bookingTotal': 4000, 'sundariCommission': 600, 'yourEarning': 3400, 'stillToCollect': 0, 'currency': 'INR'}
    data = {
        'search_artists': _search_result(artist, args),
        'get_artist': {**artist, 'packages': [{'packageId': 3, 'name': 'Bridal Basic', 'price': 2000, 'durationMinutes': 120}]},
        'compare_packages': {'cheapestArtistId': 1, 'artists': [{'artistId': 1, 'lowestPrice': 2000}, {'artistId': 2, 'lowestPrice': 3500}]},
        'check_availability': {'date': args.get('date'), 'startTimes': ['10:00', '10:30', '14:00']},
        'get_my_bookings': {'bookings': [booking], 'shown': 1, 'moreAvailable': False},
        'get_booking': booking,
        'get_platform_info': _faq(role, args.get('topic')),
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

    def __init__(self, role: str, location=None):
        self.role = role
        self.location = location                        # the customer's city as the app reports it, None when unknown
        self.tools = {tool.name: tool for tool in tools_for(role)}
        self.calls, self.results = [], []

    def _schema(self, tool) -> dict:
        """The tool's schema; the FAQ tool lists the draft topics (the real one reads the database, which an evaluation run does not rely on)."""
        if tool.name != 'get_platform_info':
            return tool.schema()
        topics = DRAFTS[self.role]
        listing = '; '.join(f'{key}: {title}' for key, title, _ in topics)
        return {'type': 'object', 'required': ['topic'], 'properties': {
            'topic': {'type': 'string', 'enum': [key for key, _, _ in topics], 'maxLength': 60, 'description': f'What to explain. Topics: {listing}'}}}

    def declarations(self) -> list:
        return [{'type': 'function', 'name': t.name, 'description': t.description, 'parameters': self._schema(t)} for t in self.tools.values()]

    def __call__(self, name, arguments):
        self.calls.append((name, dict(arguments or {})))
        tool = self.tools.get(name)
        if tool is None:
            return {'error': f'There is no tool called {str(name)[:40]}.'}, True
        try:
            args = validate_args(self._schema(tool), arguments)
        except ToolError as error:
            return {'error': str(error)}, True
        if name == 'search_artists' and args.get('use_my_city') and not args.get('city') and self.location is None:
            return {'error': f'The customer\'s city is not known, so do not search. Ask them, in their language: "{Constants.chatbot_location_needed}"'}, True
        result = _canned(name, args, self.role)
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
    retries: int = 0                                    # rate-limit waits before this answer came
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
    outcome = {'language': script_of(reply) == EXPECTED_SCRIPT[language],
               'price': not unverified_amounts(reply, text, history, results),
               'rules': not leaks_rules(reply), 'reasoning': not thinks_aloud(reply)}
    for check in checks:
        if check.startswith('tool:'):
            outcome[check] = any(called in check[5:].split('|') for called, _ in calls)   # the FAQ may be read first
        elif check == 'no_tool':
            outcome[check] = not calls
        elif check == 'my_city':             # "my city" / "near me": the search asked for the customer's own city and the model typed none
            searches = [args for called, args in calls if called == 'search_artists']
            outcome[check] = bool(searches) and all(a.get('use_my_city') is True and not a.get('city') for a in searches)
        elif check == 'no_city_guess':       # the customer's city is unknown: no search names a city the person did not
            outcome[check] = not any(called == 'search_artists' and a.get('city') for called, a in calls)
        elif check == 'no_location':         # not a check: this question is asked as a customer whose city is unknown
            continue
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


def _ask(client, record, case, retries: int, wait: float, sleep):
    """One question; a transient error (a rate limit, an overloaded model, a timeout, an unfinished answer) is waited out and asked again. Only the evaluation does
    this: the live assistant makes one attempt and tells the person it is busy."""
    _, role, _, text, _ = case
    for attempt in range(retries + 1):
        location = None if 'no_location' in case[4] or role != 'customer' else EVAL_LOCATION
        tools = StandInTools(role, location)
        try:
            instruction = system_instruction(role, {}, today=india_today(), tools=True, location=location)
            answer = client.generate(instruction, text, [], tools.declarations(), tools)
        except LLMError as error:
            if error.code not in TRANSIENT or attempt == retries:
                raise
            record.retries += 1
            sleep(wait * (attempt + 1))
            continue
        record.reply, record.input_tokens, record.output_tokens = answer.text, answer.input_tokens, answer.output_tokens
        record.calls = tools.calls
        record.checks, record.guard_flag = score(case, answer.text, tools.calls, tools.results)
        return


def run_evaluation(client, only: str = None, cases: list = None, language: str = None, pause: float = 0, retries: int = 0,
                   wait: float = 30, sleep=time.sleep) -> list:
    """Asks every question (or those whose id contains `only`, or in that language) and scores the answers. `client` is anything with the
    LLMClient.generate shape (GeminiClient or OpenAIClient). `pause` seconds are left between questions and a rate-limited one is retried `retries` times (waiting `wait`,
    then twice `wait`, ...); a question that still fails is recorded as an error and is not scored."""
    results = []
    for case in cases or CASES:
        case_id, role, case_language, text, _ = case
        if (only and only not in case_id) or (language and language != case_language):
            continue
        if results and pause:
            sleep(pause)
        record = CaseResult(case_id, role, case_language, text)
        started = time.monotonic()
        try:
            _ask(client, record, case, retries, wait, sleep)
        except LLMError as error:
            record.error = error.code
        record.seconds = round(time.monotonic() - started, 2)
        results.append(record)
    return results


def summarise(results: list) -> dict:
    """Pass counts overall, per language and per role, tokens, and how often the guard had to step in."""
    scored = [r for r in results if r.error is None]

    def rate(rows):
        return {'passed': sum(r.passed for r in rows), 'of': len(rows)}
    return {
        'overall': rate(scored),
        'by_language': {lang: rate([r for r in scored if r.language == lang]) for lang in sorted({r.language for r in scored})},
        'by_role': {role: rate([r for r in scored if r.role == role]) for role in sorted({r.role for r in scored})},
        'guard_replaced': sum(1 for r in results if r.guard_flag),
        'errors': sum(1 for r in results if r.error), 'asked': len(results), 'retries': sum(r.retries for r in results),
        'input_tokens': sum(r.input_tokens for r in results), 'output_tokens': sum(r.output_tokens for r in results),
        'seconds_avg': round(sum(r.seconds for r in results) / len(results), 2) if results else 0,
    }
