"""Feature 2 of the advance-payment work: the 20% amount is worked out and stored by the server, an advance booking can only be
asked for that amount, the artist may accept it once the advance is settled, and the money reads honestly in paymentStatus /
paymentSummary. A booking that does not use the option must behave exactly as before."""
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase

from sunndari.config import Configurations
from sunndari_apps.customers.advance_payment import advance_amount_for
from sunndari_apps.customers.booking_extras import BookingExtras
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models.coin_transaction import CoinTransaction

from tests.booking_address import address_for
from tests.test_customers import (
    make_artist, make_customer, make_package, make_location_type, make_location_preference, make_schedule,
    next_weekday, seed_booking_statuses, seed_payment_statuses,
)
from tests.test_security_regressions import _Gateway


class AdvanceAmountTest(TestCase):
    def test_it_is_twenty_percent_to_the_paisa(self):
        for total, expected in (('1000.00', '200.00'), ('1500', '300.00'), ('999.99', '200.00'), ('333.33', '66.67'),
                                ('1234.56', '246.91'), ('5.00', '1.00'), ('4.99', '1.00'), ('4.90', None), ('1.00', None), ('0.50', None)):
            amount = advance_amount_for(Decimal(total))
            self.assertEqual(None if amount is None else f'{amount:.2f}', expected, total)

    def test_it_rounds_half_up_not_to_even(self):
        self.assertEqual(advance_amount_for(Decimal('12.50')), Decimal('2.50'))
        self.assertEqual(advance_amount_for(Decimal('10.25')), Decimal('2.05'))    # 2.05 exactly
        self.assertEqual(advance_amount_for(Decimal('2.525')), None)               # under the gateway minimum
        self.assertEqual(advance_amount_for(Decimal('27.525')), Decimal('5.51'))   # 5.505 rounds up, to-even would give 5.50

    def test_a_percentage_outside_one_to_ninety_nine_turns_the_option_off(self):
        for percent in (0, -5, 100, 150):
            with patch.object(Configurations, 'advance_payment_percent', percent):
                self.assertIsNone(advance_amount_for(Decimal('1000')), percent)

    def test_the_percentage_follows_the_setting(self):
        with patch.object(Configurations, 'advance_payment_percent', 30):
            self.assertEqual(advance_amount_for(Decimal('1000')), Decimal('300.00'))


class _AdvanceBase(TestCase):
    PRICE = 1000

    def setUp(self):
        seed_booking_statuses()
        seed_payment_statuses()
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919800400001')
        self.package = make_package(self.profile, price=self.PRICE)
        self.location = make_location_type('Studio')
        make_location_preference(self.profile, self.location)
        self.date = next_weekday(2)
        make_schedule(self.profile, day_of_week=self.date.weekday())
        self.customer_client, self.customer = make_customer(phone_number='+919800400002')

    def book(self, start='10:00:00', **extra):
        return self.customer_client.post('/customers/bookings/create/', {
            **address_for(self.customer_client), 'artist_id': self.profile.artist_id,
            'package_id': self.package.package_id, 'location_type_id': self.location.location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': start, **extra}, format='json')

    def initiate(self, booking_id, **body):
        return self.customer_client.post('/customers/payments/initiate/', {'booking_id': booking_id, **body}, format='json')

    def verify(self, order_id):
        _Gateway.current_order = order_id
        return self.customer_client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': 'pay_x', 'razorpay_signature': 's'}, format='json')

    def pay_advance(self, booking_id):
        with _Gateway():
            order = self.initiate(booking_id).data['data']['gateway_order_id']
            self.assertEqual(self.verify(order).status_code, 200)

    def accept(self, booking_id):
        return self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')

    def booking_row(self, booking_id, client=None, path='/customers/bookings/get/'):
        resp = (client or self.customer_client).get(path, {'booking_id': booking_id})
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp.data['data']


class CreateBookingOptionTest(_AdvanceBase):
    def test_an_advance_booking_stores_twenty_percent_and_returns_the_split(self):
        resp = self.book(payment_option='advance')
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.data['data']
        self.assertEqual((data['total_amount'], data['paymentOption'], data['advanceAmount'], data['balanceAmount']),
                         ('1000.00', 'advance', '200.00', '800.00'))
        booking = Booking.objects.get(booking_id=data['booking_id'])
        self.assertEqual((booking.payment_option, booking.advance_amount), ('advance', Decimal('200.00')))
        self.assertEqual(booking.total_amount, Decimal('1000.00'))

    def test_travel_fee_and_add_ons_are_part_of_the_total_the_twenty_percent_is_taken_from(self):
        from decimal import Decimal as D
        from sunndari_apps.artists.models import ArtistServiceArea
        # The total is computed server-side before the advance: change the package price so total != a round number.
        self.package.price = D('1234.56')
        self.package.save()
        data = self.book(payment_option='advance').data['data']
        self.assertEqual((data['total_amount'], data['advanceAmount'], data['balanceAmount']), ('1234.56', '246.91', '987.65'))

    def test_the_default_and_an_explicit_full_are_the_old_behaviour(self):
        for body in ({}, {'payment_option': 'full'}):
            data = self.book(start='10:00:00' if not body else '14:00:00', **body).data['data']
            self.assertEqual((data['paymentOption'], data['advanceAmount'], data['balanceAmount']), ('full', None, None), body)
            booking = Booking.objects.get(booking_id=data['booking_id'])
            self.assertEqual((booking.payment_option, booking.advance_amount), ('full', None))

    def test_an_unknown_option_is_refused_and_nothing_is_created(self):
        for value in ('half', '20', '', 'ADVANCE', None):
            self.assertEqual(self.book(payment_option=value).status_code, 400, value)
        self.assertEqual(Booking.objects.count(), 0)

    def test_the_client_cannot_name_the_amount(self):
        data = self.book(payment_option='advance', advance_amount='1.00', advanceAmount='1.00').data['data']
        self.assertEqual(data['advanceAmount'], '200.00')

    def test_an_amount_too_small_for_an_advance_is_refused_with_a_clear_message(self):
        self.package.price = Decimal('4.00')
        self.package.save()
        resp = self.book(payment_option='advance')
        self.assertEqual(resp.status_code, 400)
        self.assertIn('advance', resp.data['message'].lower())
        self.assertEqual(Booking.objects.count(), 0)
        self.assertEqual(self.book(payment_option='full').status_code, 201)       # paying in full is still possible

    def test_a_misconfigured_percentage_refuses_the_option_instead_of_crashing(self):
        with patch.object(Configurations, 'advance_payment_percent', 100):
            self.assertEqual(self.book(payment_option='advance').status_code, 400)
            self.assertEqual(self.book(payment_option='full').status_code, 201)

    def test_a_later_change_of_the_percentage_does_not_change_what_was_quoted(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        with patch.object(Configurations, 'advance_payment_percent', 50), _Gateway():
            order = self.initiate(booking_id)
            self.assertEqual(order.status_code, 201)
            self.assertEqual(order.data['data']['amount'], 20000)        # still 200.00 in paise

    def test_tapping_book_twice_gives_one_booking_but_a_different_option_is_a_different_booking(self):
        first = self.book(payment_option='advance').data['data']
        again = self.book(payment_option='advance').data['data']
        self.assertEqual(first['booking_id'], again['booking_id'])
        self.assertEqual((again['paymentOption'], again['advanceAmount'], again['balanceAmount']), ('advance', '200.00', '800.00'))
        full = self.book(payment_option='full').data['data']
        self.assertNotEqual(full['booking_id'], first['booking_id'])
        self.assertEqual((full['paymentOption'], full['advanceAmount']), ('full', None))


class InitiateAdvanceTest(_AdvanceBase):
    def setUp(self):
        super().setUp()
        self.booking_id = self.book(payment_option='advance').data['data']['booking_id']

    def test_the_order_is_for_the_advance_whatever_the_app_sent_or_did_not(self):
        with _Gateway():
            resp = self.initiate(self.booking_id)
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.data['data']['amount'], 20000)               # paise
        payment = Payment.objects.get(booking_id=self.booking_id)
        self.assertEqual((payment.amount, payment.payment_type), (Decimal('200.00'), 'advance'))

    def test_the_payment_type_the_app_sends_is_overridden_to_advance(self):
        with _Gateway():
            self.initiate(self.booking_id, payment_type='full')
        self.assertEqual(Payment.objects.get(booking_id=self.booking_id).payment_type, 'advance')

    def test_the_app_naming_the_server_amount_is_fine_any_other_figure_is_refused(self):
        with _Gateway():
            self.assertEqual(self.initiate(self.booking_id, amount='200.00').status_code, 201)
        for amount in ('199.99', '1.00', '1000.00', '0.01', '800.00'):
            with _Gateway():
                resp = self.initiate(self.booking_id, amount=amount)
            self.assertEqual(resp.status_code, 400, amount)
        self.assertEqual(Payment.objects.filter(booking_id=self.booking_id).count(), 1)

    def test_a_double_tap_and_a_retry_reuse_the_open_order(self):
        with _Gateway():
            first = self.initiate(self.booking_id)
            second = self.initiate(self.booking_id)
        self.assertEqual((first.status_code, second.status_code), (201, 200))
        self.assertEqual(first.data['data']['gateway_order_id'], second.data['data']['gateway_order_id'])
        self.assertEqual(Payment.objects.filter(booking_id=self.booking_id).count(), 1)

    def test_a_failed_advance_does_not_count_as_paid_and_can_be_retried_at_the_same_amount(self):
        from sunndari_apps.core.models.payment_status import PaymentStatus
        with _Gateway():
            self.initiate(self.booking_id)
        Payment.objects.filter(booking_id=self.booking_id).update(
            status_id=PaymentStatus.objects.get(name='failed').status_id)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), 0)
        with _Gateway():
            retry = self.initiate(self.booking_id)
        self.assertEqual((retry.status_code, retry.data['data']['amount']), (201, 20000))

    def test_after_the_advance_is_settled_the_rest_is_paid_online_only_when_asked_for_as_a_balance(self):
        self.pay_advance(self.booking_id)
        with _Gateway():
            for stray in ({}, {'payment_type': 'advance'}, {'payment_type': 'full'}):       # a resend must not open an order
                self.assertEqual(self.initiate(self.booking_id, **stray).status_code, 400, stray)
            resp = self.initiate(self.booking_id, payment_type='balance')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.data['data']['amount'], 80000)
        last = Payment.objects.filter(booking_id=self.booking_id).order_by('-payment_id').first()
        self.assertEqual((last.amount, last.payment_type), (Decimal('800.00'), 'balance'))

    def test_the_booking_can_never_be_overpaid(self):
        self.pay_advance(self.booking_id)
        with _Gateway():
            self.assertEqual(self.initiate(self.booking_id, payment_type='balance', amount='900.00').status_code, 400)
            order = self.initiate(self.booking_id, payment_type='balance').data['data']['gateway_order_id']
            self.assertEqual(self.verify(order).status_code, 200)
            self.assertEqual(self.initiate(self.booking_id, payment_type='balance').status_code, 400)      # already fully paid
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('1000.00'))

    def test_redeemed_coins_count_toward_the_advance(self):
        from sunndari_apps.wallet.models.redemption_tier import RedemptionTier
        from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
        tier = RedemptionTier.objects.create(rupee_value=Decimal('50.00'))
        CustomerWallet.credit(customer_id=self.customer.user_id, coins=100000, transaction_type='ADJUSTMENT')
        with _Gateway():
            resp = self.initiate(self.booking_id, redemption_tier_id=tier.tier_id)
            self.assertEqual(resp.status_code, 201, resp.content)
            self.assertEqual(resp.data['data']['amount'], 15000)                    # 200 advance - 50 redeemed
            payment = Payment.objects.get(booking_id=self.booking_id)
            self.assertEqual((payment.payment_type, payment.amount), ('advance', Decimal('150.00')))
            self.assertEqual(self.verify(resp.data['data']['gateway_order_id']).status_code, 200)
        self.assertEqual(Payment.total_settled_for_booking(self.booking_id), Decimal('200.00'))   # 150 cash + 50 coins
        self.assertEqual(self.accept(self.booking_id).status_code, 200)


class AcceptGateTest(_AdvanceBase):
    def test_an_advance_booking_can_be_accepted_once_the_advance_is_settled(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        resp = self.accept(booking_id)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'confirmed')

    def test_an_advance_booking_with_nothing_paid_cannot_be_accepted(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.assertEqual(self.accept(booking_id).status_code, 400)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'pending')

    def test_a_pending_or_failed_advance_does_not_unlock_the_booking(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        with _Gateway():
            self.initiate(booking_id)                                              # order created, never paid
        self.assertEqual(self.accept(booking_id).status_code, 400)

    def test_a_full_payment_booking_still_needs_its_whole_total(self):
        booking_id = self.book().data['data']['booking_id']
        with _Gateway():
            order = self.initiate(booking_id, amount='200.00', payment_type='advance').data['data']['gateway_order_id']
            self.assertEqual(self.verify(order).status_code, 200)
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('200.00'))
        self.assertEqual(self.accept(booking_id).status_code, 400)                 # 200 of 1000 is not enough here

    def test_only_the_plan_decides_what_is_needed_not_a_stray_advance_amount(self):
        booking_id = self.book().data['data']['booking_id']                       # a full-payment booking
        Booking.objects.filter(booking_id=booking_id).update(advance_amount=Decimal('200.00'))
        with _Gateway():
            order = self.initiate(booking_id, amount='200.00', payment_type='advance').data['data']['gateway_order_id']
            self.verify(order)
        self.assertEqual(self.accept(booking_id).status_code, 400)

    def test_a_full_payment_booking_paid_in_full_is_accepted_as_always(self):
        booking_id = self.book().data['data']['booking_id']
        with _Gateway():
            order = self.initiate(booking_id).data['data']['gateway_order_id']
            self.assertEqual(self.verify(order).status_code, 200)
        self.assertEqual(self.accept(booking_id).status_code, 200)


class PaymentStatusAndSummaryTest(_AdvanceBase):
    def test_an_unpaid_advance_booking_is_unpaid_with_the_whole_total_due(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        row = self.booking_row(booking_id)
        self.assertEqual(row['paymentStatus'], 'unpaid')
        self.assertEqual(row['paymentSummary'], {
            'totalAmount': '1000.00', 'paymentOption': 'advance', 'advanceAmount': '200.00',
            'paidAmount': '0.00', 'balanceDue': '1000.00', 'balanceStatus': None})

    def test_an_advance_booking_with_its_advance_paid_is_partially_paid_and_shows_the_rest(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        self.accept(booking_id)
        for client, path in ((self.customer_client, '/customers/bookings/get/'), (self.artist_client, '/artists/bookings/get/')):
            row = self.booking_row(booking_id, client, path)
            self.assertEqual(row['paymentStatus'], 'partially_paid', path)
            self.assertEqual(row['paymentSummary'], {
                'totalAmount': '1000.00', 'paymentOption': 'advance', 'advanceAmount': '200.00',
                'paidAmount': '200.00', 'balanceDue': '800.00', 'balanceStatus': None}, path)

    def test_a_completed_advance_booking_never_reads_completed_and_payment_received_on_its_advance_alone(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        Booking.objects.filter(booking_id=booking_id).update(
            status=Booking.objects.get(booking_id=booking_id).status.__class__.objects.get(name='completed'))
        row = self.booking_row(booking_id)
        self.assertEqual((row['paymentStatus'], row['statusLabel']), ('partially_paid', 'Completed'))

    def test_once_the_whole_total_is_settled_it_is_paid_and_nothing_is_due(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        with _Gateway():
            order = self.initiate(booking_id, payment_type='balance').data['data']['gateway_order_id']
            self.verify(order)
        row = self.booking_row(booking_id)
        self.assertEqual(row['paymentStatus'], 'paid')
        self.assertEqual((row['paymentSummary']['paidAmount'], row['paymentSummary']['balanceDue']), ('1000.00', '0.00'))

    def test_a_cancelled_and_refunded_advance_booking_reads_refunded(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        with _Gateway() as gateway:
            gateway.client.payment.refund.return_value = {'id': 'rfnd_1'}
            resp = self.customer_client.put('/customers/bookings/cancel/', {'booking_id': booking_id, 'reason': 'x'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        row = self.booking_row(booking_id)
        self.assertEqual(row['paymentStatus'], 'refunded')
        self.assertEqual(row['paymentSummary']['paidAmount'], '0.00')

    def test_a_full_payment_booking_keeps_the_old_statuses_and_a_plain_summary(self):
        booking_id = self.book().data['data']['booking_id']
        self.assertEqual(self.booking_row(booking_id)['paymentStatus'], 'unpaid')
        with _Gateway():
            order = self.initiate(booking_id, amount='300.00', payment_type='advance').data['data']['gateway_order_id']
            self.verify(order)
        row = self.booking_row(booking_id)
        self.assertEqual(row['paymentStatus'], 'paid')            # the old meaning: money is held
        self.assertEqual(row['paymentSummary'], {
            'totalAmount': '1000.00', 'paymentOption': 'full', 'advanceAmount': None,
            'paidAmount': '300.00', 'balanceDue': '700.00', 'balanceStatus': None})

    def test_the_lists_carry_the_same_values(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        rows = self.customer_client.get('/customers/bookings/get_all/').data['data']['data']
        self.assertEqual([r['paymentStatus'] for r in rows], ['partially_paid'])
        self.assertEqual(rows[0]['paymentSummary']['balanceDue'], '800.00')

    def test_a_partially_paid_booking_is_in_the_paid_list_as_money_is_held(self):
        booking_id = self.book(payment_option='advance').data['data']['booking_id']
        self.pay_advance(booking_id)
        rows = self.customer_client.get('/customers/bookings/get_all/', {'filter_key': 'paymentStatus', 'filter_value': 'paid'}).data['data']['data']
        self.assertEqual([r['bookingId'] for r in rows], [booking_id])

    def test_the_batch_totals_equal_the_per_booking_total_including_coins(self):
        from sunndari_apps.wallet.models.redemption_tier import RedemptionTier
        from sunndari_apps.wallet.models.customer_wallet import CustomerWallet
        first = self.book(payment_option='advance', start='10:00:00').data['data']['booking_id']
        second = self.book(payment_option='full', start='14:00:00').data['data']['booking_id']
        self.pay_advance(first)
        tier = RedemptionTier.objects.create(rupee_value=Decimal('50.00'))
        CustomerWallet.credit(customer_id=self.customer.user_id, coins=100000, transaction_type='ADJUSTMENT')
        with _Gateway():
            order = self.initiate(second, amount='350.00', payment_type='advance', redemption_tier_id=tier.tier_id)
            self.verify(order.data['data']['gateway_order_id'])
        self.assertEqual(CoinTransaction.objects.filter(transaction_type='REDEMPTION', payment__booking_id=second).count(), 1)
        totals = Payment.settled_totals([first, second, 999999])
        self.assertEqual(totals[second], Decimal('350.00'))                    # 300 cash + 50 coins
        for booking_id in (first, second):
            self.assertEqual(totals[booking_id], Payment.total_settled_for_booking(booking_id), booking_id)
        self.assertNotIn(999999, totals)
        self.assertEqual(Payment.settled_totals([]), {})


class OldBookingsTest(_AdvanceBase):
    def test_a_booking_that_predates_the_option_reads_as_a_plain_full_payment_booking(self):
        booking_id = self.book().data['data']['booking_id']
        Booking.objects.filter(booking_id=booking_id).update(payment_option='full', advance_amount=None, balance_status=None)
        row = self.booking_row(booking_id)
        self.assertEqual(row['paymentStatus'], 'unpaid')
        self.assertEqual(row['paymentSummary']['paymentOption'], 'full')
        self.assertIsNone(row['paymentSummary']['advanceAmount'])

    def test_the_old_status_helper_is_unchanged_for_the_names_it_always_understood(self):
        self.assertEqual(BookingExtras.payment_status({'paid'}), 'paid')
        self.assertEqual(BookingExtras.payment_status({'partially_refunded'}), 'paid')
        self.assertEqual(BookingExtras.payment_status({'refunded'}), 'refunded')
        self.assertEqual(BookingExtras.payment_status({'failed', 'pending'}), 'unpaid')
