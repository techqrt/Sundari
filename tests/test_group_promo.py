"""A percent promo code on a multi-booking checkout (POST /customers/payments/initiate_group/ with promo_code).

The code's percent comes off each booking's own amount, so the group's discount is the percent of the group's total (the visit's travel
fee sits on one booking, so it is counted once), worked out on the server. Each booking's payment gets its own redemption row with its own
share; together they are ONE use of the code, counted as used only when the order is paid. Cancelling a booking gives back only its share.
The cases are the ways real customers and apps break this: replacing a checkout, paying an old one late, retrying, partial cancellations,
other people's bookings, tampered amounts, and a gateway or signature failure leaving the code locked."""
from decimal import Decimal

import razorpay
from django.test import TestCase

from sunndari.constants import Constants
from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment, PaymentOrder
from tests.booking_address import address_for
from tests.test_customer_promo_quote import PromoFixture

D = Decimal
GROUP = '/customers/payments/initiate_group/'
CANCEL = '/customers/bookings/cancel/'
TOTALS = ('1200.00', '1500.00', '2000.00')                      # a visit: 1,000 + 200 travel, 1,500 and 2,000


class GroupPromoFixture(PromoFixture):

    def setUp(self):
        super().setUp()
        self.ids = [self.booking_id, self.booking_at('12:00:00'), self.booking_at('15:00:00')]
        self.set_totals(*TOTALS)

    def booking_at(self, start, client=None):
        first = Booking.objects.get(booking_id=self.booking_id)
        resp = (client or self.client).post('/customers/bookings/create/', {
            'artist_id': self.profile.artist_id, 'package_id': self.package.package_id, 'location_type_id': first.location_type_id,
            'booking_date': first.booking_date.strftime('%d-%m-%y'), 'start_time': start, **address_for(client or self.client),
        }, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']['booking_id']

    def set_totals(self, *totals, ids=None):
        for booking_id, total in zip(ids or self.ids, totals):
            Booking.objects.filter(booking_id=booking_id).update(total_amount=D(total))

    def group(self, code='SAVE10', ids=None, **extra):
        body = {'booking_ids': ids or self.ids, **({'promo_code': code} if code else {}), **extra}
        return self.client.post(GROUP, body, format='json')

    def refused(self, resp, message):
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn(message, resp.json()['message'])

    def nothing_created(self):
        self.assertEqual((PaymentOrder.objects.count(), Payment.objects.count(), PromoRedemption.objects.count()), (0, 0, 0))

    def pay_order(self, resp):
        """The gateway captures the order and the app verifies it."""
        order_id, paise = resp.data['data']['gateway_order_id'], resp.data['data']['amount']
        self._gateway_says_paid(order_id, paise)
        return self._verify(order_id)

    def rows(self, *statuses):
        queryset = PromoRedemption.objects.order_by('payment__booking_id')
        return queryset.filter(status__in=statuses) if statuses else queryset

    def settled(self, booking_id):
        return Payment.total_settled_for_booking(booking_id)


class DiscountAmountsTest(GroupPromoFixture, TestCase):

    def test_the_group_pays_the_services_plus_one_travel_fee_minus_the_codes_percent_of_that_total(self):
        resp = self.group()
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.data['data']
        self.assertEqual((data['amount'], data['promo_code'], data['discount_amount'], data['payable_amount'], data['fully_covered_by_promo']),
                         (423000, 'SAVE10', '470.00', '4230.00', False))                  # 4,700 - 10% = 4,230
        self.assertEqual(self.gateway.order.create.call_args.kwargs['data']['amount'], 423000)
        order = PaymentOrder.objects.get()
        self.assertEqual(order.total_amount, D('4230.00'))

    def test_each_booking_pays_its_own_amount_minus_its_own_share(self):
        self.group()
        payments = Payment.objects.order_by('booking_id')
        self.assertEqual([p.amount for p in payments], [D('1080.00'), D('1350.00'), D('1800.00')])
        self.assertEqual([r.discount_amount for r in self.rows()], [D('120.00'), D('150.00'), D('200.00')])

    def test_the_rows_belong_to_the_one_order_and_are_reserved_for_this_customer_only(self):
        self.group()
        order = PaymentOrder.objects.get()
        for row in self.rows():
            self.assertEqual((row.status, row.order_id, row.customer_id, row.promo_id), ('reserved', order.order_id, self.customer.user_id, self.promo.pk))
        self.assertEqual(self.rows().count(), 3)

    def test_the_artists_commission_and_payout_stay_on_each_bookings_full_price(self):
        self.group()
        for payment in Payment.objects.all():
            booking = Booking.objects.get(booking_id=payment.booking_id)
            expected = round(booking.total_amount * booking.commission_rate / 100, 2)
            self.assertEqual((payment.commission_amount, payment.artist_payout_amount), (expected, booking.total_amount - expected))

    def test_the_shares_always_add_up_to_exactly_the_percent_of_the_whole(self):
        cases = [(('333.33', '333.33', '333.34'), '10.00'), (('999.99', '1000.01', '1.00'), '7.50'), (('1234.56', '789.01', '2468.13'), '33.33'),
                 (('10.00', '10.00', '10.00'), '12.50'), (('5000.00', '0.01', '3.33'), '25.00')]
        for totals, percent in cases:
            PromoRedemption.objects.all().delete()
            Payment.objects.all().delete()
            PaymentOrder.objects.all().delete()
            PromoCode.objects.filter(pk=self.promo.pk).update(discount_percent=D(percent))
            self.set_totals(*totals)
            resp = self.group()
            self.assertEqual(resp.status_code, 201, (totals, percent, resp.content))
            expected = PromoCode.discount_amount(sum(D(t) for t in totals), D(percent))
            self.assertEqual(sum(r.discount_amount for r in self.rows()), expected, (totals, percent))
            self.assertEqual(sum(p.amount for p in Payment.objects.all()), sum(D(t) for t in totals) - expected, (totals, percent))

    def test_the_app_cannot_set_any_amount(self):
        resp = self.group(discount_amount='4699.00', payable_amount='1.00', amount=1, total_amount='5', discountPercent='99')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual((resp.data['data']['discount_amount'], resp.data['data']['amount']), ('470.00', 423000))

    def test_the_code_is_read_in_any_case_and_with_spaces(self):
        self.assertEqual(self.group('  save10 ').data['data']['promo_code'], 'SAVE10')

    def test_each_booking_shows_its_own_discount_to_the_customer(self):
        self.group()
        detail = self.client.get('/customers/bookings/get/', {'booking_id': self.ids[0]}).data['data']
        self.assertEqual((detail['originalAmount'], detail['discountAmount'], detail['totalAmount'], detail['promoCode']),
                         ('1200.00', '120.00', '1080.00', 'SAVE10'))

    def test_without_a_code_the_group_is_charged_in_full_as_before(self):
        resp = self.group(code=None)
        self.assertEqual((resp.status_code, resp.data['data']['amount']), (201, 470000))
        self.assertEqual(PromoRedemption.objects.count(), 0)
        self.assertNotIn('promo_code', resp.data['data'])


class RefusalsTest(GroupPromoFixture, TestCase):

    def test_a_code_that_covers_everything_is_refused_for_a_group_and_nothing_is_created(self):
        self.code('FREE100', 100)
        self.refused(self.group('FREE100'), Constants.promo_group_covers_all)
        self.nothing_created()

    def test_unknown_expired_and_switched_off_codes_are_refused(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(is_active=False)
        self.refused(self.group('SAVE10'), Constants.promo_invalid)
        self.refused(self.group('NOPE'), Constants.promo_invalid)
        PromoCode.objects.filter(pk=self.promo.pk).update(is_active=True, valid_until='2020-01-01T00:00:00Z')
        self.refused(self.group('SAVE10'), Constants.promo_expired)
        self.nothing_created()

    def test_a_code_cannot_be_combined_with_coins(self):
        self.refused(self.group(redemption_tier_id=1), Constants.promo_with_coins)
        self.nothing_created()

    def test_a_booking_with_money_already_settled_cannot_take_the_code(self):
        self.payment(booking_id=self.ids[1], amount='100.00', paid=True)
        self.refused(self.group(), Constants.promo_not_applicable_booking)
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_an_advance_plan_booking_is_still_refused_in_a_group(self):
        Booking.objects.filter(booking_id=self.ids[2]).update(payment_option='advance', advance_amount=D('400.00'))
        self.refused(self.group(), Constants.advance_not_in_group)
        self.nothing_created()

    def test_someone_elses_booking_in_the_group_is_refused_and_no_use_is_taken(self):
        stranger = self.another_customer()
        from tests.test_customers import make_client
        stranger_client = make_client(stranger)
        other = self.booking_at('17:00:00', client=stranger_client)
        resp = self.group(ids=[self.ids[0], other])
        self.refused(resp, f'Booking #{other} not found')
        self.nothing_created()

    def test_a_repeated_booking_id_is_refused(self):
        self.refused(self.group(ids=[self.ids[0], self.ids[0]]), Constants.duplicate_booking_in_group)
        self.nothing_created()

    def test_a_code_the_customer_already_holds_on_another_booking_is_refused(self):
        elsewhere = self.booking_at('17:00:00')
        self.use(payment=self.payment(booking_id=elsewhere), status='reserved')
        self.refused(self.group(), Constants.promo_already_used)
        self.assertEqual((PaymentOrder.objects.count(), PromoRedemption.objects.count()), (0, 1))

    def test_a_code_that_would_leave_a_booking_with_nothing_to_pay_is_refused(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(discount_percent=D('99.99'))
        self.set_totals('0.01', '1500.00', '2000.00')
        self.refused(self.group(), Constants.promo_not_applicable_booking)
        self.nothing_created()


class PayingTheDiscountedOrderTest(GroupPromoFixture, TestCase):

    def test_paying_settles_every_booking_in_full_counting_each_share_and_the_use_becomes_final(self):
        resp = self.group()
        self.assertEqual(self.pay_order(resp).status_code, 200)
        for booking_id, total in zip(self.ids, TOTALS):
            self.assertEqual(self.settled(booking_id), D(total))                          # cash + share = the booking's own total
        self.assertEqual({r.status for r in self.rows()}, {'redeemed'})
        self.assertEqual({p.status.name for p in Payment.objects.all()}, {'paid'})

    def test_the_customer_cannot_use_the_code_again_once_the_group_is_paid(self):
        self.pay_order(self.group())
        extra = self.booking_at('17:00:00')
        self.refused(self._initiate(promo_code='SAVE10', booking_id=extra), Constants.promo_already_used)

    def test_a_duplicate_verify_call_changes_nothing(self):
        resp = self.group()
        self.pay_order(resp)
        order_id = resp.data['data']['gateway_order_id']
        again = self._verify(order_id)
        self.assertEqual(again.status_code, 200)
        self.assertEqual({r.status for r in self.rows()}, {'redeemed'})
        self.assertEqual([self.settled(i) for i in self.ids], [D(t) for t in TOTALS])

    def test_the_artist_can_accept_each_booking_once_paid(self):
        self.pay_order(self.group())
        for booking_id in self.ids:
            resp = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
            self.assertEqual(resp.status_code, 200, resp.content)

    def test_a_gateway_amount_that_does_not_match_the_discounted_order_is_not_accepted(self):
        resp = self.group()
        order_id = resp.data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, 470000)                                          # the customer paid the full price at the gateway
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual([self.settled(i) for i in self.ids], [0, 0, 0])

    def test_a_payment_of_the_full_price_cannot_be_passed_off_against_the_discounted_order(self):
        resp = self.group()
        order_id = resp.data['data']['gateway_order_id']
        self.gateway.payment.fetch.return_value = {'id': 'pay_x', 'order_id': order_id, 'status': 'captured', 'amount': 470000}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': 470000, 'amount_paid': 470000, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        self.assertEqual(self._verify(order_id, payment_id='pay_x').status_code, 400)


class RetriesAndReplacementTest(GroupPromoFixture, TestCase):

    def test_starting_the_checkout_again_replaces_the_first_and_keeps_one_use(self):
        first = self.group()
        second = self.group()
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(second.data['data']['amount'], first.data['data']['amount'])
        self.assertEqual(self.rows('reserved').count(), 3)
        self.assertEqual(self.rows('released').count(), 3)
        self.assertEqual({r.order_id for r in self.rows('reserved')}, {second.data['data']['order_id']})

    def test_retrying_with_fewer_bookings_frees_the_whole_old_checkout(self):
        self.group()
        resp = self.group(ids=self.ids[:2])
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(self.rows('reserved').count(), 2)
        self.assertEqual(resp.data['data']['amount'], 243000 - 0 if False else int(round((D('1200') + D('1500')) * D('0.9') * 100)))

    def test_paying_without_a_code_after_a_coded_attempt_charges_the_full_price_and_frees_the_code(self):
        self.group()
        resp = self.group(code=None)
        self.assertEqual(resp.data['data']['amount'], 470000)
        self.assertEqual(self.rows('reserved').count(), 0)
        self.assertEqual(self.group().status_code, 201)                                    # the code is usable again

    def test_an_old_checkout_paid_late_wins_once_and_the_new_one_cannot_discount_a_second_time(self):
        first = self.group()
        second = self.group()
        self.assertEqual(self.pay_order(first).status_code, 200)                           # the customer finishes the OLD page
        self.assertEqual([self.settled(i) for i in self.ids], [D(t) for t in TOTALS])
        self.assertEqual(sum(r.discount_amount for r in self.rows('redeemed')), D('470.00'))
        self.assertEqual(self.rows('reserved').count(), 0)                                  # the new checkout gave way
        again = self.pay_order(second)                                                       # and then pays the new one too
        self.assertEqual([self.settled(i) for i in self.ids], [D(t) for t in TOTALS])      # nothing is applied on top
        self.assertEqual(sum(r.discount_amount for r in self.rows('redeemed')), D('470.00'))
        self.assertIn(again.status_code, (200, 400))

    def test_two_requests_at_once_never_leave_two_live_uses(self):
        self.group()
        self.group()
        self.assertEqual(PromoCode.objects.get(pk=self.promo.pk).redemptions.filter(status__in=['reserved', 'redeemed']).count(), 3)


class FailureLeavesTheCodeFreeTest(GroupPromoFixture, TestCase):

    def test_the_gateway_refusing_to_make_the_order_frees_the_code(self):
        self.gateway.order.create.side_effect = razorpay.errors.BadRequestError('bad')
        self.assertEqual(self.group().status_code, 400)
        self.assertEqual(self.rows('reserved', 'redeemed').count(), 0)
        self.gateway.order.create.side_effect = lambda data: {'id': f"order_{data['receipt']}", 'amount': data['amount'], 'currency': 'INR', 'status': 'created'}
        self.assertEqual(self.group().status_code, 201)

    def test_a_failed_signature_check_frees_the_code(self):
        resp = self.group()
        self.gateway.utility.verify_payment_signature.side_effect = razorpay.errors.SignatureVerificationError('bad signature')
        self.assertEqual(self._verify(resp.data['data']['gateway_order_id']).status_code, 400)
        self.assertEqual(self.rows('reserved', 'redeemed').count(), 0)
        self.assertEqual(self.settled(self.ids[0]), 0)

    def test_an_amount_mismatch_at_verification_frees_the_code(self):
        resp = self.group()
        order_id = resp.data['data']['gateway_order_id']
        self._gateway_says_paid(order_id, 1)
        self.assertEqual(self._verify(order_id).status_code, 400)
        self.assertEqual(self.rows('reserved', 'redeemed').count(), 0)

    def test_an_abandoned_checkout_stops_holding_the_code_after_the_pending_window(self):
        from datetime import timedelta
        from django.utils import timezone
        self.group()
        Payment.objects.update(created_at=timezone.now() - timedelta(hours=3))
        PromoRedemption.release_stale_reservations(customer_id=self.customer.user_id)
        self.assertEqual(self.rows('reserved').count(), 0)


class CancellingOneBookingAfterPayingTest(GroupPromoFixture, TestCase):

    def paid_group(self):
        self.assertEqual(self.pay_order(self.group()).status_code, 200)

    def cancel(self, booking_id):
        resp = self.client.put(CANCEL, {'booking_id': booking_id}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)

    def test_cancelling_one_booking_gives_back_only_its_own_share_and_the_code_stays_in_use_for_the_rest(self):
        self.paid_group()
        self.cancel(self.ids[2])
        by_booking = {r.payment.booking_id: r.status for r in self.rows()}
        self.assertEqual(by_booking, {self.ids[0]: 'redeemed', self.ids[1]: 'redeemed', self.ids[2]: 'released'})
        self.assertEqual([self.settled(i) for i in self.ids[:2]], [D('1200.00'), D('1500.00')])     # the others keep their discount
        extra = self.booking_at('17:00:00')
        self.refused(self._initiate(promo_code='SAVE10', booking_id=extra), Constants.promo_already_used)

    def test_the_cancelled_booking_is_refunded_what_it_paid_in_cash_only(self):
        self.paid_group()
        self.cancel(self.ids[2])
        refunded = Payment.objects.get(booking_id=self.ids[2])
        self.assertEqual((refunded.status.name, refunded.amount), ('refunded', D('1800.00')))

    def test_cancelling_every_booking_gives_the_code_back(self):
        self.paid_group()
        for booking_id in self.ids:
            self.cancel(booking_id)
        self.assertEqual(self.rows('reserved', 'redeemed').count(), 0)
        extra = self.booking_at('17:00:00')
        resp = self._initiate(promo_code='SAVE10', booking_id=extra)
        self.assertEqual(resp.status_code, 201, resp.content)

    def test_cancelling_before_paying_frees_the_whole_checkout_share_of_that_booking(self):
        self.group()
        self.cancel(self.ids[1])
        self.assertEqual({r.payment.booking_id for r in self.rows('released')}, {self.ids[1]})


class CountingUsesTest(GroupPromoFixture, TestCase):

    def test_a_group_counts_as_one_use_towards_the_codes_overall_limit(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(max_redemptions=2)
        self.group()
        self.assertEqual(PromoRedemption.count_uses(PromoRedemption.objects.all()), 1)
        second = self.another_customer('+919200000061')
        self.assertEqual(PromoCode.find_usable('SAVE10', 'customer', customer_id=second.user_id), self.promo)       # one of two uses left
        self.use(customer=second, payment=self.payment(booking_id=self.ids[0], customer=second))
        third = self.another_customer('+919200000062')
        with self.assertRaises(ValueError) as caught:
            PromoCode.find_usable('SAVE10', 'customer', customer_id=third.user_id)
        self.assertEqual(str(caught.exception), Constants.promo_fully_redeemed)

    def test_a_single_payment_use_still_cannot_be_doubled_by_the_database(self):
        from django.db import IntegrityError, transaction
        self.use(payment=self.payment(booking_id=self.ids[0]))
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.use(payment=self.payment(booking_id=self.ids[1]))
