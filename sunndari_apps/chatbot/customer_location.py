"""Which city "my city" and "near me" mean for a customer. The answer comes from the backend, never from the model: the model
only ever says "use the customer's city", and this decides which one that is.

In order: the city the app sends with the message (the one the customer selected, or the one their GPS resolved to), then the city
of their default saved address, otherwise nothing (the assistant then asks). The customer's own city is never taken from an
artist's registered city, the server's location or an earlier search."""
import re
import unicodedata
from dataclasses import dataclass

from sunndari_apps.users.models.customer_address import CustomerAddress

SOURCE_APP = 'app'                          # sent with the message: the selected city, or the city the phone's location resolved to
SOURCE_DEFAULT_ADDRESS = 'default_address'

MAX_CITY_CHARS = 50
MAX_CITY_WORDS = 3                          # "Navi Mumbai", "Greater Noida": a longer run of words is a sentence, not a city
_ALLOWED_PUNCTUATION = set(" .'-")


@dataclass(frozen=True)
class CustomerLocation:
    city: str
    source: str


def _is_name_char(ch: str) -> bool:
    # Letters of any script plus the combining vowel signs Hindi, Gujarati and the like are written with (their category is M, not L).
    return unicodedata.category(ch)[0] in ('L', 'M') or ch in _ALLOWED_PUNCTUATION


def clean_city(value) -> str:
    """A city name that is safe to search with and to show the model, or None. Letters (any script), single spaces, dots,
    apostrophes and hyphens only, at most a few words: this text ends up in the model's instructions, so a line break, a digit, a
    symbol or a whole sentence never gets through."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > MAX_CITY_CHARS or not all(_is_name_char(ch) for ch in text):    # a line break or tab is not allowed inside
        return None
    if not any(unicodedata.category(ch)[0] == 'L' for ch in text) or len(text.split()) > MAX_CITY_WORDS:
        return None
    return re.sub(r' {2,}', ' ', text)


def resolve_customer_location(user_id: int, current_city: str = None) -> CustomerLocation:
    """The customer's location for this message, or None when it cannot be told."""
    city = clean_city(current_city)
    if city:
        return CustomerLocation(city, SOURCE_APP)
    saved = CustomerAddress.objects.filter(user_id=user_id, is_default=True).order_by('-updated_at').values_list('city', flat=True).first()
    city = clean_city(saved)
    return CustomerLocation(city, SOURCE_DEFAULT_ADDRESS) if city else None
