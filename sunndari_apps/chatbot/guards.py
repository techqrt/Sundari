"""Checks on what the model SAID, made by code before the person sees it. The model is told never to state a price a tool did not return, but a prompt
is a request, not a guarantee, so two things are enforced here:

- Price guard: every rupee amount in the reply must be one the tools returned this turn, or one the person (or the conversation so far) already
  wrote. A reply with any other amount is replaced by a short safe answer; the cards, which the backend builds from real data, are still shown.
- Rule-leak guard: a reply that quotes the assistant's own rules is replaced.
- Reasoning guard: a reply that thinks out loud ("The user is asking… Wait, let's look at the rules"), which a live model did once, is replaced.
- Script guard: a garbled reply is replaced. A live model answered a Gujarati question with a Malayalam letter followed by Gujarati words in Hindi letters.

Limits, stated plainly: only amounts written with a rupee marker (₹, Rs, INR, "rupees", रुपये, રૂપિયા) or as 5k / 2 lakh / 3 hazaar are read, not an amount spelled
out in words; and a total the model adds up itself is not allowed (the tools give totals), which at worst replaces a correct reply with the safe one."""
import json
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from sunndari_apps.chatbot.prompts import ARTIST_TOOLS_INSTRUCTION, SYSTEM_INSTRUCTION, TOOLS_INSTRUCTION

logger = logging.getLogger(__name__)

_NUM = r'\d[\d,]*(?:\.\d+)?(?:\s?(?:[kK]\b|lakhs?\b|lacs?\b|thousand\b|hazaar\b|hazar\b|hazzar\b|hajaar\b|hajar\b|लाख|લાખ|हज़ार|हजार|હજાર))?'
_BEFORE = r'(?:₹|₨|(?<![A-Za-z])Rs\.?|(?<![A-Za-z])INR|रु\.?)\s*'
_AFTER = r'\s*(?:₹|/-|\brs\b|\brupees?\b|\brupaye\b|\brupiya\b|रुपये|रुपए|रुपया|રૂપિયા|રૂ\.?)'
_AMOUNT = re.compile(rf'{_BEFORE}({_NUM})|({_NUM}){_AFTER}', re.IGNORECASE)
_PLAIN_NUMBER = re.compile(_NUM, re.IGNORECASE)       # "5k", "2 lakh" and "3 hazaar" are numbers too: a budget is repeated as written

# A tool value counts as money when its key says so. Ids, counts, ratings and percentages are never allowed to "cover" an amount.
_MONEY_KEYS = ('price', 'amount', 'total', 'fee', 'charge', 'earning', 'commission', 'collect', 'due', 'discount', 'cost', 'payable', 'balance', 'paid')
_NOT_MONEY_KEYS = ('percent', 'rating', 'count', 'minutes')

PRICE_REPLY = {
    'latin': 'I could not confirm the price details, so I am not showing them here. Please check the amount on the artist\'s page or on the card in the app.',
    'devanagari': 'कीमत की पुष्टि नहीं हो पाई, इसलिए उसे यहाँ नहीं दिखाया जा रहा। कृपया ऐप में आर्टिस्ट का पेज या कार्ड देखें।',
    'gujarati': 'કિંમતની પુષ્ટિ થઈ શકી નથી, તેથી તે અહીં બતાવવામાં આવતી નથી. કૃપા કરીને એપમાં આર્ટિસ્ટનું પેજ અથવા કાર્ડ જુઓ.',
}
LEAK_REPLY = {
    'latin': 'I can only help with questions about Sundari.',
    'devanagari': 'यहाँ केवल Sundari से जुड़े सवालों में मदद मिल सकती है।',
    'gujarati': 'અહીં ફક્ત Sundari સંબંધિત પ્રશ્નોમાં મદદ મળી શકે છે.',
}


RETRY_REPLY = {
    'latin': 'Sorry, I could not answer that properly. Please ask again.',
    'devanagari': 'क्षमा करें, इसका ठीक से जवाब नहीं दिया जा सका। कृपया फिर से पूछें।',
    'gujarati': 'માફ કરશો, તેનો બરાબર જવાબ આપી શકાયો નથી. કૃપા કરીને ફરી પૂછો.',
}


@dataclass
class Guarded:
    text: str
    flag: str = None            # None, 'price', 'leak', 'reasoning' or 'script'


def script_of(text: str) -> str:
    """The script the person writes in: 'devanagari' or 'gujarati' when it has any, else 'latin' (English and Hinglish)."""
    devanagari = sum('ऀ' <= ch <= 'ॿ' for ch in text)
    gujarati = sum('઀' <= ch <= '૿' for ch in text)
    if gujarati > devanagari:
        return 'gujarati'
    return 'devanagari' if devanagari else 'latin'


def _value(raw: str):
    """'₹5k' / '2,50,000' / '1.5 lakh' as a Decimal, or None."""
    text = raw.strip().lower().replace(',', '')
    factor = Decimal(1)
    for suffix, times in (('k', 1000), ('lakhs', 100000), ('lakh', 100000), ('lacs', 100000), ('lac', 100000), ('लाख', 100000), ('લાખ', 100000),
                            ('thousand', 1000), ('hazaar', 1000), ('hazzar', 1000), ('hazar', 1000), ('hajaar', 1000), ('hajar', 1000),
                            ('हज़ार', 1000), ('हजार', 1000), ('હજાર', 1000)):
        if text.endswith(suffix):
            text, factor = text[:-len(suffix)].strip(), Decimal(times)
            break
    try:
        return Decimal(text) * factor
    except InvalidOperation:
        return None


def amounts_in(text: str) -> list:
    """Every rupee amount written in the text, as Decimals."""
    found = []
    for match in _AMOUNT.finditer(text or ''):
        value = _value(match.group(1) or match.group(2))
        if value is not None:
            found.append(value)
    return found


def _numbers_in(text: str) -> list:
    return [v for v in (_value(m) for m in _PLAIN_NUMBER.findall(text or '')) if v is not None]


def tool_amounts(results) -> list:
    """The money values in what the tools returned: only numbers under a key that names money."""
    found = []

    def walk(node, money: bool):
        if isinstance(node, dict):
            for key, value in node.items():
                lowered = str(key).lower()
                not_money = any(k in lowered for k in _NOT_MONEY_KEYS) or str(key).endswith(('Id', 'Ids', '_id', '_ids')) or lowered in ('id', 'ids')
                walk(value, not not_money and (money or any(k in lowered for k in _MONEY_KEYS)))
        elif isinstance(node, (list, tuple)):
            for value in node:
                walk(value, money)
        elif money and not isinstance(node, bool):
            try:
                found.append(Decimal(str(node)))
            except InvalidOperation:
                pass

    for result in results:
        if not result.is_error:
            walk(result.data, False)
    return found


def _allowed(amount: Decimal, allowed: list) -> bool:
    return any(abs(amount - known) < Decimal('0.5') for known in allowed)


def unverified_amounts(reply: str, user_text: str, history, results) -> list:
    """The amounts in the reply that no tool returned this turn and that neither the person nor the earlier conversation wrote."""
    mentioned = amounts_in(reply)
    if not mentioned:
        return []
    allowed = tool_amounts(results) + _numbers_in(user_text)
    for _, said in history or ():
        allowed += amounts_in(said)
    return [amount for amount in mentioned if not _allowed(amount, allowed)]


def _normal(text: str) -> str:
    return ' '.join((text or '').lower().split())


_RULE_LINES = [_normal(line[2:]) for template in (SYSTEM_INSTRUCTION, TOOLS_INSTRUCTION, ARTIST_TOOLS_INSTRUCTION)
               for line in template.splitlines() if line.startswith('- ') and len(line) > 60]
_LEAK_WINDOW = 45


def leaks_rules(reply: str) -> bool:
    """True when the reply quotes any stretch of the assistant's own rules (the first 45 characters of any rule line)."""
    text = _normal(reply)
    return any(rule[:_LEAK_WINDOW] in text for rule in _RULE_LINES if len(rule) >= _LEAK_WINDOW)


_THINKING_ALOUD = re.compile(
    r"\bthe user (?:is asking|asks|asked|wants|said|says|wrote)\b|\bwait,? let'?s\b|\blet'?s (?:look at|check|re-?read|review) the (?:rules|instructions)\b"
    r"|\b(?:according to|as per) (?:the|my) (?:rules|instructions)\b|\bthe rules (?:say|state|specify)\b", re.IGNORECASE)


def thinks_aloud(reply: str) -> bool:
    """True when the reply talks about "the user" and "the rules" the way the model's own notes do, not the way an answer to the person does."""
    return bool(_THINKING_ALOUD.search(reply or ''))


_NATIVE = {'devanagari': 'DEVANAGARI', 'gujarati': 'GUJARATI'}
# Scripts that have no place in a reply unless the person, the conversation or the looked-up data already uses them.
_FOREIGN = ('MALAYALAM', 'TAMIL', 'TELUGU', 'KANNADA', 'BENGALI', 'GURMUKHI', 'ORIYA', 'SINHALA', 'THAI', 'ARABIC', 'HEBREW', 'CYRILLIC', 'CJK',
            'HIRAGANA', 'KATAKANA', 'HANGUL')
_MIN_LETTERS = 20           # a shorter reply (a name, an id, "OK") says too little about its language
_MIN_NATIVE_SHARE = 0.3     # artist, package and service names stay in English letters inside a Hindi or Gujarati answer


def _scripts(text: str) -> Counter:
    """How many letters (and vowel signs) of each script the text has, by the first word of each character's Unicode name."""
    return Counter(unicodedata.name(ch, '?').split()[0] for ch in text or '' if unicodedata.category(ch)[0] in 'LM')


def wrong_script(reply: str, user_text: str, history, results) -> bool:
    """True when the reply has letters of a script nobody here used, or when a question written mainly in Hindi or Gujarati letters got a
    reply that is mostly in some other letters. English and Hinglish questions are only held to the first rule."""
    written = _scripts(reply)
    known = [user_text] + [said for _, said in history or ()] + [json.dumps(r.data, ensure_ascii=False, default=str) for r in results]
    expected_elsewhere = _scripts(' '.join(known))
    if any(written[script] and not expected_elsewhere[script] for script in _FOREIGN):
        return True
    asked = _scripts(user_text)
    native = _NATIVE.get(script_of(user_text))
    if native is None or asked[native] <= asked['LATIN']:
        return False
    total = sum(written.values())
    return total >= _MIN_LETTERS and written[native] < total * _MIN_NATIVE_SHARE


def guard_reply(reply: str, user_text: str, history, results) -> Guarded:
    script = script_of(user_text)
    if leaks_rules(reply):
        logger.warning('The assistant reply was replaced: it quoted its own rules')
        return Guarded(LEAK_REPLY[script], 'leak')
    if thinks_aloud(reply):
        logger.warning('The assistant reply was replaced: it wrote out its own reasoning')
        return Guarded(RETRY_REPLY[script], 'reasoning')
    if wrong_script(reply, user_text, history, results):
        logger.warning('The assistant reply was replaced: it was written in the wrong script')
        return Guarded(RETRY_REPLY[script], 'script')
    if unverified_amounts(reply, user_text, history, results):
        logger.warning('The assistant reply was replaced: it stated a price no tool returned')
        return Guarded(PRICE_REPLY[script], 'price')
    return Guarded(reply)
