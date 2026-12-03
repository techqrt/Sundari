"""The amount a customer sees on a booking after a promo code: totalAmount is what they pay, originalAmount the price before
the code. Through the real endpoints; Razorpay is the only fake."""
from decimal import Decimal

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.customers.booking_extras import BookingExtras
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from tests.test_customer_promo_lifecycle import LifeCycleBase
from tests.test_customers import make_customer

D = Decimal
GET = '/customers/bookings/get/'
GET_ALL = '/customers/bookings/get_all/'
ARTIST_GET = '/artists/bookings/get/'
INITIATE = '/customers/payments/initiate/'


class AmountBase(LifeCycleBase):

    def booking(self, booking_id=None, client=None, url=GET, **params):
        resp = (client or self.client).get(url, {'booking_id': booking_id or self.booking_id, **params})
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.data['data']

    def money(self, booking_id=None):
        """(totalAmount, originalAmount, discountAmount, promoCode, paidAmount, balanceDue); the summary total must agree."""
        data = self.booking(booking_id)
        summary = data['paymentSummary']
        self.assertEqual(summary['totalAmount'], data['totalAmount'])
        return (data['totalAmount'], data['originalAmount'], data['discountAmount'], data['promoCode'],
                summary['paidAmount'], summary['balanceDue'])

    def settle(self, code='SAVE10'):
        data = self.pay(code)
        self.assertEqual(self.verify(data['gateway_order_id'], data['amount']).status_code, 200)
        return data


PLAIN = ('2000.00', '2000.00', '0.00', None, '0.00', '2000.00')
STARTED = ('1800.00', '2000.00', '200.00', 'SAVE10', '0.00', '1800.00')
PAID = ('1800.00', '2000.00', '200.00', 'SAVE10', '1800.00', '0.00')
REFUNDED = ('1800.00', '2000.00', '200.00', 'SAVE10', '0.00', '1800.00')


class WithoutACodeTest(AmountBase, TestCase):

    def test_a_booking_without_a_code_is_what_it_was(self):
        self.assertEqual(self.money(), PLAIN)

    def test_a_plain_payment_started_and_paid_keeps_the_full_price(self):
        data = self._initiate().data['data']
        self.assertEqual(self.money(), PLAIN)
        self.verify(data['gateway_order_id'], data['amount'])
        self.assertEqual(self.money(), ('2000.00', '2000.00', '0.00', None, '2000.00', '0.00'))

    def test_validating_a_code_changes_nothing(self):
        self.client.post('/customers/promo/validate/', {'booking_id': self.booking_id, 'promo_code': 'SAVE10'}, format='json')
        self.assertEqual(self.money(), PLAIN)


class WithACodeTest(AmountBase, TestCase):

    def test_the_discount_shows_as_soon_as_the_payment_is_started_and_matches_the_gateway_amount(self):
        data = self.pay()
        self.assertEqual(self.money(), STARTED)
        self.assertEqual(D(self.money()[0]) * 100, data['amount'])

    def test_success_keeps_the_amount_and_shows_the_cash_paid(self):
        data = self.settle()
        self.assertEqual(self.money(), PAID)
        self.assertEqual(Payment.objects.get(payment_id=data['payment_id']).amount, D('1800.00'))
        self.assertEqual(self.booking()['paymentStatus'], 'paid')

    def test_the_stored_total_and_the_artist_view_are_never_changed(self):
        self.settle()
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).total_amount, D('2000.00'))
        artist = self.booking(client=self.artist_client, url=ARTIST_GET)
        self.assertEqual((artist['totalAmount'], artist['paymentSummary']['totalAmount'], artist['paymentSummary']['paidAmount']),
                         ('2000.00', '2000.00', '2000.00'))
        for name in ('originalAmount', 'discountAmount', 'promoCode'):
            self.assertNotIn(name, artist)

    def test_duplicate_callbacks_do_not_take_the_discount_off_twice(self):
        data = self.settle()
        self.verify(data['gateway_order_id'], data['amount'])
        self.webhook(data['gateway_order_id'], data['amount'], payment_id='pay_ok')
        self.webhook(data['gateway_order_id'], data['amount'], payment_id='pay_ok')
        self.assertEqual(self.money(), PAID)

    def test_a_webhook_only_payment_shows_the_same(self):
        data = self.pay()
        self.assertEqual(self.webhook(data['gateway_order_id'], data['amount']).status_code, 200)
        self.assertEqual(self.money(), PAID)

    def test_a_second_tap_does_not_take_the_discount_off_twice(self):
        self.pay()
        self.pay()
        self.assertEqual(self.money(), STARTED)

    def test_a_failed_payment_gives_the_full_price_back_and_a_retry_with_the_code_discounts_once(self):
        data = self.pay()
        self.assertNotEqual(self.verify(data['gateway_order_id'], 100).status_code, 200)
        self.assertEqual(self.money(), PLAIN)
        self.settle()
        self.assertEqual(self.money(), PAID)
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).total_amount, D('2000.00'))

    def test_starting_again_without_the_code_removes_the_discount(self):
        self.pay()
        resp = self._initiate()
        self.assertEqual(resp.data['data']['amount'], 200000)
        self.assertEqual(self.money(), PLAIN)

    def test_changing_the_code_shows_the_new_one(self):
        self.code('BIG', 25)
        self.pay()
        self.pay('BIG')
        self.assertEqual(self.money(), ('1500.00', '2000.00', '500.00', 'BIG', '0.00', '1500.00'))

    def test_an_abandoned_payment_stops_showing_its_discount_and_a_late_payment_brings_it_back(self):
        data = self.pay()
        self.age(data['payment_id'])
        self.assertEqual(self.money(), PLAIN)                       # before any sweep has run
        PromoRedemption.release_stale_reservations()
        self.assertEqual(self.money(), PLAIN)
        self.verify(data['gateway_order_id'], data['amount'])
        self.assertEqual(self.money(), PAID)

    def test_a_switched_off_code_does_not_change_an_amount_already_quoted(self):
        self.pay()
        PromoCode.objects.filter(pk=self.promo.pk).update(is_active=False, discount_percent=50)
        self.assertEqual(self.money(), STARTED)

    def test_a_code_covering_everything_shows_zero_to_pay(self):
        self.code('FREE', 100)
        self.pay('FREE')
        self.assertEqual(self.money(), ('0.00', '2000.00', '2000.00', 'FREE', '0.00', '0.00'))
        self.assertEqual(self.booking()['paymentStatus'], 'paid')

    def test_a_cancelled_and_refunded_booking_keeps_showing_what_was_charged(self):
        self.settle()
        self.gateway.payment.refund.return_value = {'id': 'rfnd', 'status': 'processed'}
        self.assertEqual(self.cancel().status_code, 200)
        self.assertEqual(self.money(), REFUNDED)
        self.assertEqual(self.booking()['paymentStatus'], 'refunded')

    def test_while_the_refund_is_still_waiting_the_booking_shows_the_money_held(self):
        self.settle()
        self.gateway.payment.refund.side_effect = RuntimeError('gateway down')
        self.cancel()
        self.assertEqual(self.money(), PAID)

    def test_cancelling_an_unpaid_booking_shows_the_full_price(self):
        self.pay()
        self.cancel()
        self.assertEqual(self.money(), PLAIN)

    def test_a_capture_that_could_not_be_applied_shows_no_discount_even_after_it_is_refunded(self):
        data = self.pay()
        self.profile.user.is_active = False
        self.profile.user.save(update_fields=['is_active'])
        self.gateway.payment.refund.return_value = {'id': 'rfnd', 'status': 'processed'}
        self.verify(data['gateway_order_id'], data['amount'])
        self.assertEqual(Payment.objects.get(payment_id=data['payment_id']).status.name, 'refunded')
        self.assertEqual(self.money(), PLAIN)

    def test_a_group_checkout_started_afterwards_charges_the_full_price_so_the_booking_shows_it(self):
        self.pay()
        other = self.second_booking()
        resp = self.client.post('/customers/payments/initiate_group/', {'booking_ids': [self.booking_id, other]}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.data['data']['amount'], 400000)
        self.assertEqual(self.money(), PLAIN)

    def test_a_reservation_never_shows_on_a_booking_that_money_has_already_settled(self):
        data = self.pay()
        self.payment(amount='2000.00', paid=True)
        self.assertEqual(self.use_of(data['payment_id']), 'reserved')
        self.assertEqual(self.money(), ('2000.00', '2000.00', '0.00', None, '2000.00', '0.00'))


class ListAndColumnsTest(AmountBase, TestCase):

    def test_get_all_shows_each_booking_its_own_amount(self):
        other = self.second_booking()
        self.pay()
        rows = {r['bookingId']: r for r in self.client.get(GET_ALL).data['data']['data']}
        self.assertEqual((rows[self.booking_id]['totalAmount'], rows[self.booking_id]['promoCode']), ('1800.00', 'SAVE10'))
        self.assertEqual((rows[other]['totalAmount'], rows[other]['discountAmount'], rows[other]['promoCode']), ('2000.00', '0.00', None))

    def test_the_new_columns_are_the_customers_only_and_can_be_picked(self):
        self.assertTrue(set(BookingExtras.PROMO_COLUMNS) <= BookingExtras.extra_names(for_artist=False))
        self.assertFalse(set(BookingExtras.PROMO_COLUMNS) & BookingExtras.extra_names(for_artist=True))
        self.pay()
        raw = Booking.get(booking_id=self.booking_id)
        picked = BookingExtras.attach([raw], [{'totalAmount': '2000.00'}], for_artist=False, only=['discountAmount'])[0]
        self.assertEqual(picked, {'totalAmount': '1800.00', 'discountAmount': '200.00'})

    def test_another_customer_still_cannot_read_the_booking(self):
        self.pay()
        other, _ = make_customer(phone_number='+919200000081')
        self.assertEqual(other.get(GET, {'booking_id': self.booking_id}).status_code, 400)

    def test_the_list_does_not_query_more_for_more_bookings(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.assertEqual(self.client.get(GET_ALL).status_code, 200)
            return len(ctx)
        self.pay()
        one = count()
        self.second_booking()
        self.assertEqual(count(), one)
