"""Records the real request and response of the customer promo-code calls into docs/tools/promo_examples.json, which
build_customer_promo_guide.py turns into the Customer App guide.

Not a test (the file name does not start with test): run it with
    python manage.py test tests.collect_promo_examples
"""
import json
import os
from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from tests import collect_round_examples as recorder
from tests.test_customer_promo_quote import PromoFixture

OUT = os.path.join(os.path.dirname(__file__), '..', 'docs', 'tools', 'promo_examples.json')
INITIATE = '/customers/payments/initiate/'


class CollectPromoExamples(PromoFixture, TestCase):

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
            print(c['method'], c['path'], c['query'] or c['params'] or '', c['request'] or '', c['status'])
        super().tearDownClass()

    def test_collect(self):
        self.code('BIG', 25, show_in_app=True)
        PromoCode = type(self.promo)
        PromoCode.objects.filter(pk=self.promo.pk).update(show_in_app=True)
        self.code('FRIENDS30', 30)                                          # works when typed, is not listed
        self.code('OLD5', 5, show_in_app=True, valid_until=timezone.now() - timedelta(days=1))   # expired: not listed
        c = self.client
        b = self.booking_id

        # Browse the codes, then price them for the booking being paid.
        c.get('/customers/promo/get_all/')
        c.get('/customers/promo/get_all/', {'booking_id': b})
        # Type a code.
        c.post('/customers/promo/validate/', {'booking_id': b, 'promo_code': 'save10'}, format='json')
        c.post('/customers/promo/validate/', {'booking_id': b, 'promo_code': 'NOSUCH'}, format='json')
        c.post('/customers/promo/validate/', {'booking_id': b, 'promo_code': 'OLD5'}, format='json')
        # Pay: without a code first (the plain response, for contrast), then with one.
        plain = c.post(INITIATE, {'booking_id': b}, format='json')
        paid = c.post(INITIATE, {'booking_id': b, 'promo_code': 'SAVE10'}, format='json')
        c.post(INITIATE, {'booking_id': b, 'promo_code': 'save10'}, format='json')           # a second tap: the open order again
        c.post(INITIATE, {'booking_id': b, 'promo_code': 'SAVE10', 'redemption_tier_id': 1}, format='json')
        c.post(INITIATE, {'booking_id': b, 'promo_code': 'SAVE10', 'amount': 500}, format='json')
        order_id, paise = paid.data['data']['gateway_order_id'], paid.data['data']['amount']
        c.get('/customers/bookings/get/', {'booking_id': b})                                # while the payment is open
        self._gateway_says_paid(order_id, paise)
        self._verify(order_id)
        c.get('/customers/bookings/get/', {'booking_id': b})
        # The code is used up: a second booking cannot use it again, but another code works.
        other = self.second_booking()
        c.post('/customers/promo/validate/', {'booking_id': other, 'promo_code': 'SAVE10'}, format='json')
        c.get('/customers/promo/get_all/', {'booking_id': other})
        # A code that covers everything.
        self.code('FREE', 100)
        c.post('/customers/promo/validate/', {'booking_id': other, 'promo_code': 'FREE'}, format='json')
        c.post(INITIATE, {'booking_id': other, 'promo_code': 'FREE'}, format='json')
        # Cancelling the paid booking refunds it and gives the use back.
        c.put('/customers/bookings/cancel/', {'booking_id': b}, format='json')
        c.get('/customers/bookings/get/', {'booking_id': b})                                # after the refund
        again = self.second_booking_at('15:00:00')
        c.post('/customers/promo/validate/', {'booking_id': again, 'promo_code': 'SAVE10'}, format='json')
        third = self.second_booking_at('17:00:00')
        self.code('FULL', 100)
        # Several bookings in one checkout: a percent code works (the code is free again); one covering everything is refused.
        c.post('/customers/payments/initiate_group/', {'booking_ids': [again, third], 'promo_code': 'FULL'}, format='json')
        c.post('/customers/payments/initiate_group/', {'booking_ids': [again, third], 'promo_code': 'SAVE10'}, format='json')

    def second_booking_at(self, start):
        from sunndari_apps.customers.models import Booking
        from tests.booking_address import address_for
        first = Booking.objects.get(booking_id=self.booking_id)
        body = {'artist_id': self.profile.artist_id, 'package_id': self.package.package_id, 'location_type_id': first.location_type_id,
                'booking_date': first.booking_date.strftime('%d-%m-%y'), 'start_time': start, **address_for(self.client)}
        return self.client.post('/customers/bookings/create/', body, format='json').data['data']['booking_id']
