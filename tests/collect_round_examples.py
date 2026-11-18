"""Records the real request and response of every call in the whole-journey test (plus a few extra calls) into
docs/tools/round_examples.json, which build_round_guide.py turns into the "what changed" guide.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_round_examples
"""
import json
import os
import re

from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework.test import APIClient

from django.utils import timezone

from sunndari_apps.authentication.utils import generate_refresh_token
from tests.test_authentication import make_user
from tests.test_e2e_everything import EverythingTest

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'round_examples.json')
CALLS = []
_ORIGINALS = {}


def _describe(value):
    if isinstance(value, dict):
        return {k: _describe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_describe(v) for v in value]
    if isinstance(value, SimpleUploadedFile) or hasattr(value, 'read'):
        return f'<file {getattr(value, "name", "upload")}>'
    return value


def _record(method):
    original = getattr(APIClient, method)

    def wrapper(self, path, data=None, *args, **kwargs):
        response = original(self, path, data, *args, **kwargs)
        try:
            body = None if response.streaming else (json.loads(response.content) if response.content and 'json' in response.get('Content-Type', '') else None)
        except ValueError:
            body = None
        clean, _, query = path.partition('?')
        CALLS.append({
            'method': method.upper(), 'path': clean, 'query': query or None,
            'request': _describe(data) if method in ('post', 'put', 'patch', 'delete') else None,
            'params': _describe(data) if method == 'get' else None,
            'format': kwargs.get('format'), 'status': response.status_code, 'body': body,
            'type': response.get('Content-Type', ''), 'cache': response.get('Cache-Control', ''),
        })
        return response
    _ORIGINALS[method] = original
    setattr(APIClient, method, wrapper)


class CollectRoundExamples(EverythingTest):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for method in ('get', 'post', 'put', 'delete'):
            _record(method)

    @classmethod
    def tearDownClass(cls):
        for method, original in _ORIGINALS.items():
            setattr(APIClient, method, original)
        super().tearDownClass()

    def test_collect(self):
        self.test_a_whole_working_day_on_the_platform()
        # Extra calls the journey does not make: the artist's own profile and the customer's search.
        self.artist_client.get('/artists/profile/get/')
        self.artist_client.put('/artists/profile/update/', {'experience_range': '99'}, format='json')
        self.artist_client.put('/artists/profile/update/', {'profile_types': ['studio', 'studio']}, format='json')
        self.customer_client.get('/customers/artists/search/', {'page_num': 1, 'limit': 5})
        self.customer_client.get('/customers/bookings/get_all/', {'page_num': 1, 'limit': 5})
        self.artist_client.get('/artists/bookings/get_all/', {'page_num': 1, 'limit': 5})
        # A reschedule on a fresh In-Salon booking: an off-grid proposal is refused, an on-grid one is accepted.
        from datetime import timedelta
        from sunndari_apps.artists.models import ArtistSalonAddress
        hazrat = ArtistSalonAddress.objects.filter(is_active=True).first().salon_address_id
        day = self.start_at(40).replace(hour=11, minute=0, second=0, microsecond=0)
        made = self.book(self.salon_type, day, salon_address_id=hazrat)
        booking_id = made.data['data']['booking_id']
        self.pay_as(self.customer_client, booking_id)
        self.accept(booking_id)
        new_day = (day + timedelta(days=1)).strftime('%d-%m-%y')
        self.artist_client.post('/artists/bookings/reschedule/request/', {'booking_id': booking_id, 'proposed_date': new_day, 'proposed_start_time': '15:15:00', 'reason': 'Studio closed that morning'}, format='json')
        asked = self.artist_client.post('/artists/bookings/reschedule/request/', {'booking_id': booking_id, 'proposed_date': new_day, 'proposed_start_time': '15:00:00', 'reason': 'Studio closed that morning'}, format='json')
        self.customer_client.put('/customers/bookings/reschedule/respond/', {'reschedule_id': asked.data['data']['reschedule_id'], 'decision': 'accepted'}, format='json')
        self.artist_client.get('/artists/portfolio/get_all/')
        # Payout account: first save (welcome), the same details again (silent), a real change (security notice).
        account = {'account_holder_name': 'Asha Verma', 'bank_account_number': '123456789012', 'ifsc_code': 'HDFC0001234', 'upi_id': 'asha@okhdfc'}
        self.artist_client.put('/artists/payout_account/set/', account, format='json')
        self.artist_client.get('/notifications/get_all/', {'page_num': 1, 'limit': 3, 'sort_by': 'created_at', 'sort_order': 'desc'})
        self.artist_client.put('/artists/payout_account/set/', account, format='json')
        self.artist_client.put('/artists/payout_account/set/', {**account, 'bank_account_number': '999988887777'}, format='json')
        self.artist_client.get('/notifications/get_all/', {'page_num': 1, 'limit': 3, 'sort_by': 'created_at', 'sort_order': 'desc'})
        self.artist_client.get('/artists/payout_account/get/')
        # Sign-in calls that now take the device's push token.
        anon = APIClient()
        user = make_user(email='fcm@example.com', phone_number='+919876500777', role='artist')
        user.set_password('mypassword123')
        user.otp, user.otp_expiry = 123456, timezone.now() + timezone.timedelta(minutes=10)
        user.save()
        anon.post('/auth/phone-otp/verify/', {'phone_number': '+919876500777', 'otp': '123456', 'fcm_token': 'device-token-abc'})
        anon.post('/auth/login/', {'username': 'fcm@example.com', 'password': 'mypassword123', 'fcm_token': 'device-token-abc'})
        user.refresh_from_db()
        user.refresh_token = generate_refresh_token(user)
        user.save()
        anon.post('/auth/token/refresh/', {'refresh_token': user.refresh_token, 'fcm_token': 'device-token-abc'})
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, 'w', encoding='utf-8') as handle:
            json.dump(CALLS, handle, indent=1, ensure_ascii=False, default=str)
        print(f'RECORDED {len(CALLS)} calls -> {OUT}')
        print(sorted({f"{c['method']} {c['path']}" for c in CALLS}))
