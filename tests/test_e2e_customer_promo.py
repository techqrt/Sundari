"""The whole customer promo-code story, in one run, through the real endpoints only (Razorpay is the only thing faked).

  admin      makes the codes: two listed in the app, one only typed, one expired, one that covers everything
  customer A browses, types an unlisted code, pays with a code (verify), the artist accepts, A cannot use it twice
  customer A pays a second booking with another code through the webhook only (the app never verifies)
  customer B uses the last of a limited code; customer C is told it is used up; B abandons and the use comes back
  customer A cancels the paid booking: the refund goes out and the code can be used again
  customer A pays a booking with a 100% code (no gateway at all), then cancels it
  the books  every settled payment is audited at the end: cash + discount = total, commission on the full price, one live use each

Then the regression checks: a payment without a code is exactly what it was, and a code of the wrong audience does nothing.
"""
import hashlib
import hmac
import json
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from tests.booking_address import address_for
from tests.test_customer_promo_quote import PromoFixture
from tests.test_customers import make_customer

D = Decimal
WEBHOOK = '/customers/payments/webhook/razorpay/'
SECRET = 'whsec_promo_e2e'
INITIATE = '/customers/payments/initiate/'


class PromoStoryBase(PromoFixture):

    def setUp(self):
        super().setUp()
        patcher = patch.object(Configurations, 'razorpay_webhook_secret', SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)

    def booking_for(self, client, start):
        first = Booking.objects.get(booking_id=self.booking_id)
        body = {'artist_id': self.profile.artist_id, 'package_id': self.package.package_id, 'location_type_id': first.location_type_id,
                'booking_date': first.booking_date.strftime('%d-%m-%y'), 'start_time': start, **address_for(client)}
        resp = client.post('/customers/bookings/create/', body, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']['booking_id']

    def pay(self, client, booking_id, code=None, expect=201):
        body = {'booking_id': booking_id, **({'promo_code': code} if code else {})}
        resp = client.post(INITIATE, body, format='json')
        self.assertEqual(resp.status_code, expect, resp.content)
        return resp.data['data'] if resp.status_code < 400 else resp.json()

    def settle_by_verify(self, client, data, payment_id='pay_e2e'):
        self._gateway_says_paid(data['gateway_order_id'], data['amount'], payment_id=payment_id)
        resp = self._verify(data['gateway_order_id'], payment_id=payment_id, client=client)
        self.assertEqual(resp.status_code, 200, resp.content)

    def settle_by_webhook(self, data, payment_id='pay_hook'):
        raw = json.dumps({'event': 'payment.captured', 'payload': {'payment': {'entity': {
            'id': payment_id, 'order_id': data['gateway_order_id'], 'amount': data['amount'], 'status': 'captured'}}}}).encode()
        signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        resp = APIClient().generic('POST', WEBHOOK, raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=signature)
        self.assertEqual(resp.status_code, 200, resp.content)

    def validate(self, client, booking_id, code):
        return client.post('/customers/promo/validate/', {'booking_id': booking_id, 'promo_code': code}, format='json')

    def listed(self, client, booking_id=None):
        resp = client.get('/customers/promo/get_all/', {'booking_id': booking_id} if booking_id else {})
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['promoCode'] for row in resp.data['data']['data']]

    def uses_of(self, code):
        return list(PromoRedemption.objects.filter(promo__code=code).order_by('redemption_id').values_list('status', flat=True))


class CustomerPromoStoryTest(PromoStoryBase, TestCase):

    def test_the_whole_promo_story(self):
        # ══ the admin makes the codes ═════════════════════════════════════════════════════════════
        PromoCode.objects.filter(pk=self.promo.pk).update(show_in_app=True, max_redemptions=2)       # SAVE10: listed, two uses in all
        self.code('BIG', 25, show_in_app=True)
        self.code('FRIENDS30', 30)                                                                   # typed only
        self.code('OLD5', 5, show_in_app=True, valid_until=timezone.now() - timedelta(days=1))
        self.code('FREE', 100)
        client_b, _ = make_customer(phone_number='+919200000061')
        client_c, _ = make_customer(phone_number='+919200000062')
        a1 = self.booking_id
        a2 = self.booking_for(self.client, '12:00:00')
        a3 = self.booking_for(self.client, '15:00:00')
        a4 = self.booking_for(self.client, '16:00:00')
        b1 = self.booking_for(client_b, '13:00:00')
        c1 = self.booking_for(client_c, '14:00:00')

        # ══ customer A browses and types ═════════════════════════════════════════════════════════
        self.assertEqual(self.listed(self.client), ['BIG', 'SAVE10'])                  # the unlisted and the expired ones are not shown
        self.assertEqual(self.listed(self.client, a1), ['BIG', 'SAVE10'])
        typed = self.validate(self.client, a1, ' friends30 ')
        self.assertEqual((typed.status_code, typed.data['data']['payableAmount']), (200, '1400.00'))   # an unlisted code works when typed
        self.assertEqual(self.validate(self.client, a1, 'OLD5').status_code, 400)
        self.assertEqual(PromoRedemption.objects.count(), 0)                           # nothing so far has used a code

        # ══ A pays booking 1 with SAVE10 ═════════════════════════════════════════════════════════
        first = self.pay(self.client, a1, 'SAVE10')
        self.assertEqual((first['amount'], first['discount_amount'], first['payable_amount']), (180000, '200.00', '1800.00'))
        self.assertEqual(self.uses_of('SAVE10'), ['reserved'])
        self.assertEqual(self.pay(self.client, a1, 'save10', expect=200)['payment_id'], first['payment_id'])      # a second tap
        self.settle_by_verify(self.client, first)
        self.assertEqual(self.uses_of('SAVE10'), ['redeemed'])
        self.assertEqual(Payment.total_settled_for_booking(a1), D('2000.00'))
        accepted = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': a1, 'status': 'confirmed'}, format='json')
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertEqual(self.validate(self.client, a2, 'SAVE10').status_code, 400)       # one use per customer
        self.assertEqual(self.listed(self.client, a2), ['BIG'])

        # ══ A pays booking 2 with BIG; only the webhook arrives ═══════════════════════════════════
        second = self.pay(self.client, a2, 'BIG')
        self.assertEqual(second['payable_amount'], '1500.00')
        self.settle_by_webhook(second)
        self.assertEqual((self.uses_of('BIG'), Payment.total_settled_for_booking(a2)), (['redeemed'], D('2000.00')))

        # ══ B takes the last use of SAVE10, C is told it is used up ═══════════════════════════════
        b_data = self.pay(client_b, b1, 'SAVE10')
        c_try = self.validate(client_c, c1, 'SAVE10')
        self.assertEqual(c_try.status_code, 400)
        self.assertIn(Constants.promo_fully_redeemed, c_try.json()['message'])
        # B walks away. After the pending window the use is free again and C can have it.
        Payment.objects.filter(payment_id=b_data['payment_id']).update(created_at=timezone.now() - timedelta(minutes=40))
        self.assertEqual(self.validate(client_c, c1, 'SAVE10').status_code, 200)
        self.assertEqual(self.listed(client_c, c1), ['BIG', 'SAVE10'])

        # ══ A cancels booking 1: the refund goes out and the code comes back ═════════════════════
        cancelled = self.client.put('/customers/bookings/cancel/', {'booking_id': a1}, format='json')
        self.assertEqual(cancelled.status_code, 200, cancelled.content)
        refunded = Payment.objects.get(payment_id=first['payment_id'])
        self.assertEqual(refunded.status.name, 'refunded')
        self.gateway.payment.refund.assert_called_once_with('pay_e2e', {
            'amount': 180000, 'notes': {'payment_id': str(refunded.payment_id), 'booking_id': str(a1)}})        # the cash, not the discount
        self.assertEqual(self.uses_of('SAVE10')[0], 'released')
        again = self.pay(self.client, a3, 'SAVE10')
        self.settle_by_verify(self.client, again, payment_id='pay_again')
        # A's first use (released), B's abandoned one (still marked reserved but stale, so it counts for nothing), A's new one
        self.assertEqual(self.uses_of('SAVE10'), ['released', 'reserved', 'redeemed'])

        # ══ A pays booking 4 with the 100% code: no gateway at all ═══════════════════════════════
        orders_before = self.gateway.order.create.call_count
        free = self.pay(self.client, a4, 'FREE')
        self.assertEqual((free['amount'], free['fully_covered_by_promo']), (0, True))
        self.assertEqual(self.gateway.order.create.call_count, orders_before)
        self.assertEqual(Payment.total_settled_for_booking(a4), D('2000.00'))
        refunds_before = self.gateway.payment.refund.call_count
        self.client.put('/customers/bookings/cancel/', {'booking_id': a4}, format='json')
        self.assertEqual(self.uses_of('FREE'), ['released'])
        self.assertEqual(self.gateway.payment.refund.call_count, refunds_before)      # nothing was charged, so nothing is sent back

        # ══ the books ════════════════════════════════════════════════════════════════════════════
        for booking_id in (a1, a2, a3, a4):
            booking = Booking.objects.get(booking_id=booking_id)
            for payment in Payment.objects.filter(booking_id=booking_id, status__name__in=['paid', 'refunded']):
                use = PromoRedemption.objects.get(payment=payment)
                self.assertEqual(payment.amount + use.discount_amount, booking.total_amount)
                self.assertEqual(payment.commission_amount + payment.artist_payout_amount, booking.total_amount)    # the artist's side is on the full price
        live = PromoRedemption.objects.filter(status__in=['reserved', 'redeemed'])
        for customer_id, promo_id in live.values_list('customer_id', 'promo_id'):
            self.assertEqual(live.filter(customer_id=customer_id, promo_id=promo_id).count(), 1)


class RegressionTest(PromoStoryBase, TestCase):

    def test_a_payment_without_a_code_is_exactly_what_it_was(self):
        data = self.pay(self.client, self.booking_id)
        self.assertEqual(set(data), {'payment_id', 'gateway_order_id', 'razorpay_key_id', 'amount', 'currency'})
        self.assertEqual(data['amount'], 200000)
        self.settle_by_verify(self.client, data)
        self.assertEqual(PromoRedemption.objects.count(), 0)
        payment = Payment.objects.get(payment_id=data['payment_id'])
        self.assertEqual((payment.amount, payment.status.name, payment.gateway), (D('2000.00'), 'paid', 'razorpay'))

    def test_a_blank_code_is_the_same_as_no_code(self):
        resp = self.client.post(INITIATE, {'booking_id': self.booking_id, 'promo_code': '   '}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertNotIn('promo_code', resp.data['data'])
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_an_artist_code_does_nothing_for_a_booking(self):
        PromoCode.objects.create(code='ARTIST50', discount_percent=50, audience='artist')
        self.assertEqual(self.validate(self.client, self.booking_id, 'ARTIST50').status_code, 400)
        resp = self.client.post(INITIATE, {'booking_id': self.booking_id, 'promo_code': 'ARTIST50'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual((Payment.objects.count(), PromoRedemption.objects.count()), (0, 0))

    def test_a_customer_code_does_nothing_for_the_artist_registration_fee(self):
        from sunndari_apps.artists.registration_fee import RegistrationFee
        with self.assertRaises(ValueError):
            RegistrationFee.find_promo('SAVE10', self.profile.artist_id)

    def test_the_artist_can_not_use_the_customer_endpoints(self):
        resp = self.artist_client.post('/customers/promo/validate/', {'booking_id': self.booking_id, 'promo_code': 'SAVE10'}, format='json')
        self.assertIn(resp.status_code, (400, 401, 403))
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_one_customer_cannot_use_a_code_on_another_customers_booking(self):
        other, _ = make_customer(phone_number='+919200000063')
        resp = self.validate(other, self.booking_id, 'SAVE10')
        self.assertEqual(resp.status_code, 400)
        resp = other.post(INITIATE, {'booking_id': self.booking_id, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual((Payment.objects.count(), PromoRedemption.objects.count()), (0, 0))

    def test_a_paid_promo_booking_cannot_be_paid_again_with_or_without_a_code(self):
        data = self.pay(self.client, self.booking_id, 'SAVE10')
        self.settle_by_verify(self.client, data)
        for code in (None, 'SAVE10'):
            resp = self.client.post(INITIATE, {'booking_id': self.booking_id, **({'promo_code': code} if code else {})}, format='json')
            self.assertEqual(resp.status_code, 400)
        self.assertEqual(Payment.objects.filter(booking_id=self.booking_id).count(), 1)
