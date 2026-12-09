"""Records the real request and response of the assistant endpoints (both apps, every card, every refusal) into
docs/tools/chatbot_examples.json, which build_chatbot_guide.py turns into the Flutter guide.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_chatbot_examples
The model is a scripted fake: its tool calls run through the real validation and Sundari's own views, so cards and actions are real."""
import json
import os

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from sunndari_apps.artists.models import Portfolio
from sunndari_apps.chatbot.models import ChatbotConversation, ChatbotFaq, ChatbotMessage
from sunndari_apps.core.models.approval_status import ApprovalStatus
from tests import collect_round_examples as recorder
from tests.chatbot_fakes import FakeLLM, assistant_on
from tests.test_chatbot_tools import ARTIST_SEND, SEND, ToolsBase, future_day
from tests.test_chatbot_tools import BookingToolsTest
from tests.test_customers import make_customer, make_schedule

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'chatbot_examples.json')


def setUpModule():
    recorder.CALLS.clear()
    for method in ('get', 'post', 'put', 'delete'):
        recorder._record(method)


def tearDownModule():
    for method, original in recorder._ORIGINALS.items():
        setattr(APIClient, method, original)
    with open(OUT, 'w', encoding='utf-8') as handle:
        json.dump(recorder.CALLS, handle, indent=1, ensure_ascii=False, default=str)
    print(f'RECORDED {len(recorder.CALLS)} calls -> {OUT}')


class CollectCatalogCards(ToolsBase):

    def say(self, client, url, text, script, reply, **extra):
        with assistant_on(FakeLLM(script=script, text=reply)):
            return client.post(url, {'message': text, **extra}, format='json')

    def test_collect(self):
        call_command('seed_chatbot_faq')
        ChatbotFaq.objects.filter(audience='customer', topic__in=['cancel-booking', 'refund']).update(is_active=True)
        ChatbotFaq.objects.filter(audience='artist', topic='going-live').update(is_active=True)
        Portfolio.objects.create(artist=self.profile, file='portfolios/a.webp', media_type='image', sub_category=self.sub,
                                 approval_status=ApprovalStatus.objects.get(name='approved'), caption='Bridal look')
        Portfolio.objects.create(artist=self.profile, file='portfolios/b.webp', media_type='image', sub_category=self.sub,
                                 approval_status=ApprovalStatus.objects.get(name='pending'), caption='New look')
        pid, aid = self.cheap.package_id, self.profile.artist_id
        make_schedule(self.profile, day_of_week=future_day().weekday())
        # customer: a first message that starts a conversation, then one that continues it
        first = self.say(self.client_, SEND, 'Bridal makeup artists in Ahmedabad under 5000?', [('search_artists', {'city': 'Ahmedabad', 'max_price': 5000})],
                         'Mujhe ek artist mila jo aapke budget me hai. Card me dekhiye.', client_message_id='9b1d6c1e-0001')
        conversation = first.data['data']['conversationId']
        self.say(self.client_, SEND, 'Tell me about her', [('get_artist', {'artist_id': aid})],
                 'She is a bridal specialist in Ahmedabad. See her card.', conversation_id=conversation, client_message_id='9b1d6c1e-0000')
        self.say(self.client_, SEND, 'Tell me about her packages', [('get_artist', {'artist_id': aid, 'focus': 'packages'})],
                 'Here are the packages. See the card for what each includes.', conversation_id=conversation, client_message_id='9b1d6c1e-0002')
        self.say(self.client_, SEND, 'Show her work', [('get_artist', {'artist_id': aid, 'focus': 'portfolio'})],
                 'Here are some approved photos from her portfolio.', conversation_id=conversation, client_message_id='9b1d6c1e-0003')
        self.say(self.client_, SEND, 'Compare the two artists', [('compare_packages', {'artist_ids': [aid, self.other.artist_id]})],
                 'The comparison is on the card.', conversation_id=conversation, client_message_id='9b1d6c1e-0004')
        self.say(self.client_, SEND, 'Is she free in 3 days?', [('check_availability', {'artist_id': aid, 'package_id': pid, 'date': future_day().isoformat()})],
                 'These start times are free. Pick one on the card.', conversation_id=conversation, client_message_id='9b1d6c1e-0005')
        self.say(self.client_, SEND, 'How do I cancel a booking?', [('get_platform_info', {'topic': 'cancel-booking'})],
                 'You can cancel any time before the artist has arrived or started the service. A paid booking is refunded.',
                 conversation_id=conversation, client_message_id='9b1d6c1e-0006')
        # the same message again after a lost reply: the same answer, no second charge
        self.say(self.client_, SEND, 'Bridal makeup artists in Ahmedabad under 5000?', [], 'ignored', client_message_id='9b1d6c1e-0001')
        self.client_.get('/customers/chatbot/conversations/get_all/')
        self.client_.get('/customers/chatbot/messages/get_all/', {'conversation_id': conversation, 'limit': 4})
        # artist
        a = self.artist_client
        self.say(a, ARTIST_SEND, 'Why can customers not see my profile?', [('get_my_account_status', {}), ('get_platform_info', {'topic': 'going-live'})],
                 'Aapka profile approved hai, par registration fee baaki hai. Card me checklist dekhiye.', client_message_id='a-0001')
        self.say(a, ARTIST_SEND, 'My packages and photos', [('get_my_packages', {}), ('get_my_portfolio', {})],
                 'Aapke packages aur photos ka status card me hai.', client_message_id='a-0002')
        # refusals and errors
        self.client_.post(SEND, {'message': 'hello'}, format='json')                                       # assistant switched off -> 503
        self.client_.post(SEND, {'message': '   '}, format='json')                                       # blank -> 400
        self.client_.post(SEND, {'message': 'x' * 1001}, format='json')                                  # too long -> 400
        self.client_.post(SEND, {'message': 'hi', 'conversation_id': 999999}, format='json')             # not yours -> 400
        self.client_.post(SEND, {'message': 'hi', 'client_message_id': 'bad id!'}, format='json')        # bad id -> 400
        APIClient().post(SEND, {'message': 'hi'}, format='json')                                          # not signed in -> 401
        self.client_.post(ARTIST_SEND, {'message': 'hi'}, format='json')                                  # a customer on the artist endpoint -> 400
        with assistant_on(FakeLLM(), chatbot_daily_messages=1):
            other, _ = make_customer(phone_number='+919500000071')
            other.post(SEND, {'message': 'one'}, format='json')
            other.post(SEND, {'message': 'two'}, format='json')                                           # daily limit -> 429
        busy_client, busy_user = make_customer(phone_number='+919500000072')
        conv = ChatbotConversation.start(busy_user.user_id, 'busy')
        ChatbotMessage.add_user_message(conv, 'still being answered', 'busy-1')
        with assistant_on(FakeLLM()):
            busy_client.post(SEND, {'message': 'still being answered', 'conversation_id': conv, 'client_message_id': 'busy-1'}, format='json')   # 409
        from sunndari_apps.chatbot.llm import LLMTimeout
        slow_client, _ = make_customer(phone_number='+919500000073')
        with assistant_on(FakeLLM(error=LLMTimeout())):
            slow_client.post(SEND, {'message': 'hello', 'client_message_id': 'slow-1'}, format='json')     # model failed -> 503 busy
        cache.clear()
        fast_client, _ = make_customer(phone_number='+919500000074')
        with assistant_on(FakeLLM()), override_settings(CHATBOT_THROTTLE_RATE='1/min'):
            fast_client.post(SEND, {'message': 'one'}, format='json')
            fast_client.post(SEND, {'message': 'two'}, format='json')                                     # per-minute limit -> 429
        cache.clear()
        # a price the tools never returned is replaced
        with assistant_on(FakeLLM(text='Only ₹999 today!')):
            self.client_.post(SEND, {'message': 'kitna hai?', 'conversation_id': conversation}, format='json')
        self.client_.delete('/customers/chatbot/conversations/delete/', {'conversation_id': conversation}, format='json')
        self.client_.delete('/customers/chatbot/conversations/delete/', {'conversation_id': conversation}, format='json')   # again -> 400


class CollectBookingCards(BookingToolsTest):
    """The booking_list card and open_booking action (a customer with a promo-code booking) and the artist's own bookings card."""

    def test_collect(self):
        self.pay()
        with assistant_on(FakeLLM(script=[('get_my_bookings', {})], text='Aapki booking card me hai.')):
            self.client.post(SEND, {'message': 'meri booking?', 'client_message_id': 'b-0001'}, format='json')
        artist = getattr(self, 'artist_client', None)
        if artist is not None:
            with assistant_on(FakeLLM(script=[('get_my_bookings', {})], text='Aapki upcoming booking card me hai.')):
                artist.post(ARTIST_SEND, {'message': 'upcoming bookings', 'client_message_id': 'b-0002'}, format='json')
