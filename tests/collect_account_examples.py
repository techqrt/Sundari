"""Records the real request and response of the artist delete / return calls, the phone-number rule and the payment refund
into docs/tools/account_examples.json, which build_account_guide.py turns into the frontend guide for this round.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_account_examples
"""
import json
import os
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from sunndari_apps.authentication.models import User
from sunndari_apps.customers.models import Booking
from tests import collect_round_examples as recorder
from tests.booking_address import address_for
from tests.test_customers import make_artist
from tests.test_failure_modes import GatewayFixture

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'account_examples.json')
PHONE = '+919200000001'
CUSTOMER_PHONE = '+919200000002'


class CollectAccountExamples(GatewayFixture, TestCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        recorder.CALLS.clear()
        for method in ('get', 'post', 'put', 'delete'):
            recorder._record(method)

    @classmethod
    def tearDownClass(cls):
        for method, original in recorder._ORIGINALS.items():
            setattr(APIClient, method, original)
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, 'w', encoding='utf-8') as handle:
            json.dump(recorder.CALLS, handle, indent=1, ensure_ascii=False, default=str)
        print(f'RECORDED {len(recorder.CALLS)} calls -> {OUT}')
        for c in recorder.CALLS:
            print(c['method'], c['path'], c['query'] or '', c['status'])
        super().tearDownClass()

    def test_collect(self):
        with patch('sunndari_apps.authentication.views.send_otp_sms') as sms:
            self.record(sms)

    def test_collect_customer(self):
        with patch('sunndari_apps.authentication.views.send_otp_sms'):
            self.record_customer()

    def record_customer(self):
        anon = APIClient()
        uid, artist_uid = self.customer.user_id, self.profile.user_id
        delete = f'/customers/account/delete/?user_id={uid}'
        self.client.delete(f'/customers/account/delete/?user_id={artist_uid}')              # refused: not the customer's own id
        self._pay()
        self.client.delete(delete)                                                          # refused: a paid booking is open
        self.artist_client.put('/artists/bookings/update_status/', {
            'booking_id': self.booking_id, 'status': 'cancelled', 'cancellation_reason': 'Not available'}, format='json')
        self.client.delete(delete)                                                          # deleted
        self.client.delete(delete)                                                          # the old token no longer works
        anon.post('/auth/phone-otp/request/', {'phone_number': CUSTOMER_PHONE}, format='json')                    # no role: no code
        anon.post('/auth/phone-otp/request/', {'phone_number': CUSTOMER_PHONE, 'role': 'artist'}, format='json')  # the other role: refused
        anon.post('/auth/phone-otp/request/', {'phone_number': CUSTOMER_PHONE, 'role': 'customer'}, format='json')
        anon.post('/auth/phone-otp/verify/', {'phone_number': CUSTOMER_PHONE, 'otp': User.objects.get(user_id=uid).otp}, format='json')

    def record(self, sms):
        anon = APIClient()
        uid, artist_id = self.profile.user_id, self.profile.artist_id
        delete = f'/artists/account/delete/?user_id={uid}'
        # 1. The phone number belongs to the artist: another role is refused, in every way of signing up.
        anon.post('/auth/phone-otp/request/', {'phone_number': PHONE, 'role': 'customer'}, format='json')
        anon.post('/auth/register/', {'name': 'Neha', 'phone_number': PHONE, 'password': 'Str0ng!Pass#9', 'role': 'customer'}, format='json')
        # 2. The customer sees the artist; the artist asks to delete: not someone else's, not with a paid booking open.
        self.client.get('/customers/artists/get/', {'artist_id': artist_id})
        self.artist_client.delete(f'/artists/account/delete/?user_id={self.customer.user_id}')
        self._pay()
        self.artist_client.delete(delete)                                                 # refused: a paid booking is open
        self.artist_client.put('/artists/bookings/update_status/', {
            'booking_id': self.booking_id, 'status': 'cancelled', 'cancellation_reason': 'Not available'}, format='json')
        # 3. A second customer request is half paid when the artist leaves.
        first = Booking.objects.get(booking_id=self.booking_id)
        body = {'artist_id': artist_id, 'package_id': self.package.package_id, 'location_type_id': first.location_type_id,
                'booking_date': first.booking_date.strftime('%d-%m-%y'), 'start_time': '12:00:00', **address_for(self.client)}
        second = self.client.post('/customers/bookings/create/', body, format='json').data['data']['booking_id']
        opened = self.client.post('/customers/payments/initiate/', {'booking_id': second}, format='json')
        order_id, paise = opened.data['data']['gateway_order_id'], opened.data['data']['amount']
        self.artist_client.delete(delete)                                                 # deleted
        self.artist_client.delete(delete)                                                 # the old token no longer works
        self._gateway_says_paid(order_id, paise)
        self.client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': 'pay_ok', 'razorpay_signature': 'sig'}, format='json')
        # 4. What customers see now.
        self.client.get('/customers/artists/get/', {'artist_id': artist_id})
        self.client.get('/customers/artists/search/')
        self.client.post('/customers/bookings/create/', {**body, 'start_time': '14:00:00'}, format='json')
        self.client.get('/customers/bookings/get/', {'booking_id': self.booking_id})
        # 5. Coming back: a login without the artist role gets nothing; the artist role gets a code; the code brings the account back.
        anon.post('/auth/phone-otp/request/', {'phone_number': PHONE}, format='json')
        anon.post('/auth/phone-otp/request/', {'phone_number': PHONE, 'role': 'customer'}, format='json')
        anon.post('/auth/phone-otp/request/', {'phone_number': PHONE, 'role': 'artist'}, format='json')
        wrong = 111111 if User.objects.get(user_id=uid).otp != 111111 else 222222
        anon.post('/auth/phone-otp/verify/', {'phone_number': PHONE, 'otp': wrong}, format='json')
        anon.post('/auth/phone-otp/verify/', {'phone_number': PHONE, 'otp': User.objects.get(user_id=uid).otp}, format='json')
        # 6. An account an admin switched off never returns this way.
        _, banned, _ = make_artist(phone_number='+919200000077')
        User.objects.filter(user_id=banned.user_id).update(is_active=False)
        anon.post('/auth/phone-otp/request/', {'phone_number': '+919200000077', 'role': 'artist'}, format='json')
        User.objects.filter(user_id=banned.user_id).update(otp=654321, otp_expiry=__import__('django').utils.timezone.now() + __import__('datetime').timedelta(minutes=5))
        anon.post('/auth/phone-otp/verify/', {'phone_number': '+919200000077', 'otp': 654321}, format='json')
