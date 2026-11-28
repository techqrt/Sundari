"""Records the real request and response of the shared-number calls (one phone number holding an Artist account and a Customer
account) into docs/tools/shared_number_examples.json, which build_shared_number_guide.py turns into the frontend guide.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_shared_number_examples
"""
import json
import os
from unittest.mock import patch

from django.test import TestCase
from rest_framework.test import APIClient

from sunndari_apps.authentication.models import User
from tests import collect_round_examples as recorder
from tests.test_authentication import make_user

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'shared_number_examples.json')
OTP_PHONE = '+919200000010'        # signs in with a phone code
PASSWORD_PHONE = '+919200000011'   # signs up with a password
ARTIST_PASSWORD = 'MyArtist#Pass42'
CUSTOMER_PASSWORD = 'MyCustomer#Pass42'
NEW_PASSWORD = 'MyNewPass#Word42'


class CollectSharedNumberExamples(TestCase):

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
            print(c['method'], c['path'], c['query'] or '', c['request'] or '', c['status'])
        super().tearDownClass()

    def code(self, phone, role):
        return User.objects.get(phone_number=phone, role=role).otp

    def test_collect(self):
        with patch('sunndari_apps.authentication.views.send_otp_sms'), \
                patch('sunndari_apps.users.views.contact_change.send_otp_sms'):
            self.phone_code_flow()
            self.password_flow()

    def phone_code_flow(self):
        app = APIClient()
        # The Artist app signs up, then the Customer app signs up with the same number.
        app.post('/auth/phone-otp/request/', {'phone_number': OTP_PHONE, 'role': 'artist'}, format='json')
        wrong = 111111 if self.code(OTP_PHONE, 'artist') != 111111 else 222222
        app.post('/auth/phone-otp/verify/', {'phone_number': OTP_PHONE, 'otp': str(wrong), 'role': 'artist'}, format='json')
        artist = app.post('/auth/phone-otp/verify/', {
            'phone_number': OTP_PHONE, 'otp': str(self.code(OTP_PHONE, 'artist')), 'role': 'artist', 'fcm_token': 'artist-app-device-token'},
            format='json').json()['data']
        app.post('/auth/phone-otp/request/', {'phone_number': OTP_PHONE, 'role': 'customer'}, format='json')
        app.post('/auth/phone-otp/verify/', {
            'phone_number': OTP_PHONE, 'otp': str(self.code(OTP_PHONE, 'customer')), 'role': 'customer', 'fcm_token': 'customer-app-device-token'},
            format='json')
        # A request that does not say which role it means, now that the number has both.
        app.post('/auth/phone-otp/request/', {'phone_number': OTP_PHONE}, format='json')
        app.post('/auth/phone-otp/verify/', {'phone_number': OTP_PHONE, 'otp': '123456'}, format='json')
        # The artist changes the number on the account: to one a Customer holds, then to one another Artist holds.
        make_user(phone_number='+919200000020', role='customer', name='Chitra')
        make_user(phone_number='+919200000021', role='artist', name='Other Artist')
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f"Bearer {artist['access_token']}")
        client.post('/users/contact/change/request/', {'phone_number': '+919200000021'}, format='json')
        User.objects.filter(user_id=artist['user_id']).update(contact_otp_requested_at=None)
        client.post('/users/contact/change/request/', {'phone_number': '+919200000020'}, format='json')

    def password_flow(self):
        app = APIClient()
        for role, password in (('artist', ARTIST_PASSWORD), ('customer', CUSTOMER_PASSWORD)):
            app.post('/auth/register/', {'name': f'{role.title()} Name', 'phone_number': PASSWORD_PHONE, 'password': password,
                                         'role': role, 'fcm_token': f'{role}-app-device-token'}, format='json')
        app.post('/auth/register/', {'name': 'Artist Name', 'phone_number': PASSWORD_PHONE, 'password': ARTIST_PASSWORD, 'role': 'artist'}, format='json')
        app.post('/auth/login/', {'username': PASSWORD_PHONE, 'password': ARTIST_PASSWORD, 'role': 'artist'}, format='json')
        app.post('/auth/login/', {'username': PASSWORD_PHONE, 'password': CUSTOMER_PASSWORD, 'role': 'customer'}, format='json')
        app.post('/auth/login/', {'username': PASSWORD_PHONE, 'password': CUSTOMER_PASSWORD}, format='json')
        app.post('/auth/forgot-password/', {'username': PASSWORD_PHONE}, format='json')
        app.post('/auth/forgot-password/', {'username': PASSWORD_PHONE, 'role': 'customer'}, format='json')
        app.post('/auth/reset-password/', {'username': PASSWORD_PHONE, 'otp': str(self.code(PASSWORD_PHONE, 'customer')),
                                           'new_password': NEW_PASSWORD}, format='json')
        app.post('/auth/reset-password/', {'username': PASSWORD_PHONE, 'role': 'customer', 'otp': str(self.code(PASSWORD_PHONE, 'customer')),
                                           'new_password': NEW_PASSWORD}, format='json')
