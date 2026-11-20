"""How real people break the advance-payment flow, and what must still hold.

  1. A phone that resends or taps again after the advance is paid, or a multi-booking checkout that ignores the chosen plan
  2. Odd prices and rates: the split must add up to the paisa, and what was quoted must not move when prices are edited
  3. Paying the same money twice: cash to the artist AND the online balance
  4. Two customers, one slot, both on the advance plan
  5. Shortcuts and tangles around the artist's Yes / No: finishing without answering, answering for someone else's booking,
     a No followed by the customer paying online, answers hammered in any order

Each test states the damage it prevents. A test that fails here is a real hole, not a style point."""
import random
from decimal import Decimal, ROUND_HALF_UP

from django.core.files.uploadedfile import SimpleUploadedFile

from sunndari.config import Configurations
from sunndari_apps.customers.advance_payment import advance_amount_for
from sunndari_apps.customers.models import Booking, BookingBalanceDeclaration
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from sunndari_apps.core.models.booking_status import BookingStatus
from sunndari_apps.artists.models import PackageAddOn
from sunndari_apps.wallet.models import CoinTransaction

from tests.booking_address import address_for
from tests.test_balance_confirmation import BalanceBase, CONFIRM
from tests.test_customers import make_customer

INITIATE = '/customers/payments/initiate/'
GROUP = '/customers/payments/initiate_group/'


class _Base(BalanceBase):
    def order_count(self, booking_id):
        return Payment.objects.filter(booking_id=booking_id).count()

    def force_in_progress(self, booking_id):
        """Skips the service steps: these tests are about money, not about PINs."""
        Booking.objects.filter(booking_id=booking_id).update(
            status=BookingStatus.objects.get(name='in_progress'))


# ═══════════════════════ 1. a phone that resends, or a checkout that ignores the plan ═══════════════════════
class ResendAfterPayingTest(_Base):
    def test_tapping_pay_again_after_the_advance_is_paid_does_not_open_a_new_order_for_the_rest(self):
        """The app resumes after paying and sends the same request again. It must not silently create a ₹1200 order for what
        the customer chose to hand over in cash."""
        booking_id = self.make_booking()
        self.pay(booking_id)
        before = self.order_count(booking_id)
        for body in ({}, {'payment_type': 'advance'}, {'payment_type': 'advance', 'amount': '300.00'},
                     {'payment_type': 'full'}, {'amount': '300.00'}):
            resp = self.customer_client.post(INITIATE, {'booking_id': booking_id, **body}, format='json')
            self.assertEqual(resp.status_code, 400, (body, resp.content))
            self.assertIn('advance', resp.data['message'].lower())
        self.assertEqual(self.order_count(booking_id), before)
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('300.00'))

    def test_paying_the_rest_online_is_still_possible_when_the_customer_asks_for_it_explicitly(self):
        booking_id = self.make_booking()
        self.pay(booking_id)
        self.pay(booking_id, payment_type='balance')
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('1500.00'))
        kinds = list(Payment.objects.filter(booking_id=booking_id).order_by('payment_id').values_list('payment_type', 'amount'))
        self.assertEqual(kinds, [('advance', Decimal('300.00')), ('balance', Decimal('1200.00'))])

    def test_a_multi_booking_checkout_does_not_quietly_charge_the_whole_total_for_an_advance_booking(self):
        """The group checkout settles every booking in full. A customer who chose the advance plan must not be charged five
        times what they agreed to, and a refusal must leave nothing half-created for the other bookings in the list."""
        advance = self.make_booking('advance', hour=9)
        full = self.make_booking('full', hour=13)
        resp = self.customer_client.post(GROUP, {'booking_ids': [full, advance]}, format='json')
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertEqual(Payment.objects.filter(booking_id__in=[advance, full]).count(), 0)
        self.assertEqual(Payment.total_settled_for_booking(advance), 0)

    def test_the_same_advance_request_sent_many_times_before_paying_is_one_order(self):
        booking_id = self.make_booking()
        replies = [self.customer_client.post(INITIATE, {'booking_id': booking_id}, format='json') for _ in range(5)]
        self.assertEqual([r.status_code for r in replies], [201, 200, 200, 200, 200])
        self.assertEqual(len({r.data['data']['gateway_order_id'] for r in replies}), 1)
        self.assertEqual(replies[0].data['data']['amount'], 30000)
        self.assertEqual(self.order_count(booking_id), 1)

    def test_verify_replayed_and_initiate_replayed_in_any_order_leave_exactly_one_advance(self):
        booking_id = self.make_booking()
        self.pay(booking_id)
        self.pay_again = self.customer_client.post('/customers/payments/verify/', {
            'razorpay_order_id': Payment.objects.get(booking_id=booking_id).gateway_order_id,
            'razorpay_payment_id': 'pay_x', 'razorpay_signature': 's'}, format='json')
        self.assertEqual(self.pay_again.status_code, 200)
        self.assertEqual(Payment.objects.filter(booking_id=booking_id, status__name='paid').count(), 1)
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('300.00'))


# ═══════════════════════════════════ 2. odd prices and rates ═══════════════════════════════════
class OddAmountsTest(_Base):
    def test_the_split_adds_up_to_the_paisa_for_any_total(self):
        """advance + balance must equal the total exactly, the advance must be a whole number of paise, at least the gateway's
        ₹1 and strictly less than the total, for any price, including the awkward ones."""
        rng = random.Random(20261119)
        totals = [Decimal(str(t)) for t in ('5.00', '5.01', '9.99', '10.00', '33.33', '99.95', '333.33', '999.99', '1234.56', '4999.99',
                                              '12345.67', '99999.99', '0.01', '1.00', '4.99', '4.90')]
        totals += [Decimal(rng.randint(500, 9999999)) / 100 for _ in range(3000)]
        offered = 0
        for total in totals:
            advance = advance_amount_for(total)
            if advance is None:
                self.assertTrue(total * 20 / 100 < 1 or total <= 1, total)       # only ever refused when it is too small
                continue
            offered += 1
            balance = total - advance
            self.assertEqual(advance + balance, total, total)
            self.assertEqual(advance, advance.quantize(Decimal('0.01')), total)
            self.assertEqual(int(advance * 100) / 100, float(advance), total)     # whole paise: what the gateway is sent
            self.assertTrue(Decimal('1.00') <= advance < total, total)
            self.assertLessEqual(abs(advance - (total * Decimal('0.2')).quantize(Decimal('0.01'), ROUND_HALF_UP)), Decimal('0'), total)
        self.assertGreater(offered, 2900)

    def test_the_artists_commission_on_the_declared_balance_makes_the_booking_commission_exact(self):
        """Rounding the commission on the advance and on the balance separately can drift by a paisa from the commission the
        booking quoted. Over many bookings that is real money that does not reconcile."""
        cases = [('333.33', '12.5'), ('999.99', '7.5'), ('1234.56', '12.5'), ('10.01', '15'), ('4999.99', '8.75'), ('77.77', '12.5')]
        for index, (price, rate) in enumerate(cases):
            self.profile.commission_rate = Decimal(rate)
            self.profile.save()
            self.package.price = Decimal(price)
            self.package.save()
            booking_id = self.make_booking(hour=8 + index)
            self.pay(booking_id)
            self.force_in_progress(booking_id)
            self.assertEqual(self.confirm(booking_id, True).status_code, 200, (price, rate))
            booking = Booking.objects.get(booking_id=booking_id)
            rows = Payment.objects.filter(booking_id=booking_id, status__name='paid')
            self.assertEqual(sum(p.amount for p in rows), booking.total_amount, (price, rate))
            self.assertEqual(sum(p.commission_amount for p in rows), booking.platform_fee, (price, rate))
            self.assertEqual(sum(p.commission_amount + p.artist_payout_amount for p in rows), booking.total_amount, (price, rate))

    def test_editing_the_price_after_booking_changes_nothing_that_was_quoted(self):
        booking_id = self.make_booking()
        quoted = Booking.objects.get(booking_id=booking_id)
        self.package.price = Decimal('9999.00')
        self.package.is_active = False
        self.package.save()
        self.profile.commission_rate = Decimal('40.00')
        self.profile.save()
        with self.settings():
            from unittest.mock import patch
            with patch.object(Configurations, 'advance_payment_percent', 90):
                self.pay(booking_id)
        payment = Payment.objects.get(booking_id=booking_id)
        self.assertEqual(payment.amount, quoted.advance_amount)
        self.assertEqual(payment.commission_amount, round(quoted.advance_amount * quoted.commission_rate / 100, 2))
        self.assertEqual(Booking.objects.get(booking_id=booking_id).total_amount, quoted.total_amount)
        self.force_in_progress(booking_id)
        self.confirm(booking_id, True)
        self.assertEqual(self.declared(booking_id).get().amount, quoted.total_amount - quoted.advance_amount)

    def test_add_ons_and_the_advance_agree_with_the_total_the_customer_saw(self):
        addon = PackageAddOn.objects.create(artist=self.profile, name='Lashes', price=Decimal('333.33'), duration_minutes=15, is_active=True)
        addon.packages.add(self.package)
        self.counter += 1
        when = self.start_at(30 + 24 * self.counter).replace(hour=11, minute=0)
        resp = self.book(self.salon_type, when, salon_address_id=self.salon, payment_option='advance', addon_ids=[addon.addon_id])
        self.assertEqual(resp.status_code, 201, resp.content)
        data = resp.data['data']
        self.assertEqual(data['total_amount'], '1833.33')
        self.assertEqual((data['advanceAmount'], data['balanceAmount']), ('366.67', '1466.66'))
        self.pay(data['booking_id'])
        self.assertEqual(Payment.total_settled_for_booking(data['booking_id']), Decimal('366.67'))


# ═══════════════════════════════════ 3. paying the same money twice ═══════════════════════════════════
class PayingTwiceTest(_Base):
    def test_cash_to_the_artist_and_the_online_balance_at_the_same_time_never_double_counts(self):
        """The customer opens the online checkout for the rest, then also hands over the cash and the artist ticks Yes. When the
        online payment finally goes through it must be returned, not kept on top of the cash."""
        booking_id = self.in_progress()
        init = self.customer_client.post(INITIATE, {'booking_id': booking_id, 'payment_type': 'balance'}, format='json')
        self.assertEqual(init.status_code, 201, init.content)
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.assertEqual(self.confirm(booking_id, True).status_code, 200)             # the cash, declared
        self.gateway.payment.fetch.return_value = {'id': 'pay_late', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        self.gateway.payment.refund.reset_mock()
        late = self.customer_client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': 'pay_late', 'razorpay_signature': 'ok'}, format='json')
        self.assertEqual(late.status_code, 400)                                       # not applied
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('1500.00'))      # never 2700
        self.assertEqual(self.gateway.payment.refund.call_count, 1)
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], paise)           # all of the online payment back
        online = Payment.objects.get(booking_id=booking_id, gateway_order_id=order_id)
        self.assertEqual(online.status.name, 'refunded')
        self.assertEqual(self.declared(booking_id).get().status.name, 'paid')                    # the cash stays
        self.assertEqual(self.view(booking_id)['paymentSummary']['balanceDue'], '0.00')

    def test_once_the_cash_is_declared_the_app_cannot_open_an_online_order_for_it_too(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, True)
        for body in ({'payment_type': 'balance'}, {}, {'payment_type': 'balance', 'amount': '1200.00'}):
            self.assertEqual(self.customer_client.post(INITIATE, {'booking_id': booking_id, **body}, format='json').status_code, 400, body)

    def test_two_open_online_orders_for_the_rest_cannot_both_be_applied(self):
        booking_id = self.in_progress()
        first = self.customer_client.post(INITIATE, {'booking_id': booking_id, 'payment_type': 'balance'}, format='json')
        second = self.customer_client.post(INITIATE, {'booking_id': booking_id, 'payment_type': 'balance'}, format='json')
        self.assertEqual(first.data['data']['gateway_order_id'], second.data['data']['gateway_order_id'])     # one order, reused
        self.assertEqual(Payment.objects.filter(booking_id=booking_id, payment_type='balance').count(), 1)


# ═══════════════════════════════════ 4. two customers, one slot, both on advance ═══════════════════════════════════
class RivalCustomersTest(_Base):
    def setUp(self):
        super().setUp()
        self.rival_client, self.rival = make_customer(phone_number='+919800070055')

    def rival_book(self, when):
        return self.rival_client.post('/customers/bookings/create/', {
            'artist_id': self.profile.artist_id, 'package_id': self.package.package_id,
            'location_type_id': self.salon_type.location_type_id, 'booking_date': when.strftime('%d-%m-%y'),
            'start_time': when.strftime('%H:%M:%S'), 'salon_address_id': self.salon, 'payment_option': 'advance'}, format='json')

    def pay_as_rival(self, booking_id):
        init = self.rival_client.post(INITIATE, {'booking_id': booking_id}, format='json')
        if init.status_code != 201:
            return init
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': f'pay_{order_id}', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        return self.rival_client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': f'pay_{order_id}', 'razorpay_signature': 'ok'}, format='json')

    def test_the_second_customer_to_pay_the_advance_for_a_taken_slot_gets_exactly_that_advance_back(self):
        when = self.start_at(30).replace(hour=15, minute=0)
        mine = self.book(self.salon_type, when, salon_address_id=self.salon, payment_option='advance').data['data']['booking_id']
        theirs = self.rival_book(when).data['data']['booking_id']       # both unpaid reservations: neither holds the slot yet
        init = self.rival_client.post(INITIATE, {'booking_id': theirs}, format='json')
        self.assertEqual(init.status_code, 201, init.content)           # their payment page opens first...
        self.pay(mine)                                                   # ...but I pay first, so the slot is mine
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': 'pay_rival', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        self.gateway.payment.refund.reset_mock()
        late = self.rival_client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': 'pay_rival', 'razorpay_signature': 'ok'}, format='json')
        self.assertEqual(late.status_code, 400)
        self.assertEqual(self.gateway.payment.refund.call_count, 1)
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], 30000)           # their advance, nothing more
        self.assertEqual(Payment.total_settled_for_booking(theirs), 0)
        self.assertEqual(self.put('/artists/bookings/update_status/', theirs, status='confirmed').status_code, 400)
        self.assertEqual(self.put('/artists/bookings/update_status/', mine, status='confirmed').status_code, 200)
        listed = [r['bookingId'] for r in self.artist_client.get('/artists/bookings/get_all/').json()['data']['data']]
        self.assertEqual(listed.count(mine), 1)

    def test_after_the_slot_is_paid_for_nobody_else_can_open_a_payment_or_book_it(self):
        when = self.start_at(30).replace(hour=16, minute=0)
        mine = self.book(self.salon_type, when, salon_address_id=self.salon, payment_option='advance').data['data']['booking_id']
        theirs = self.rival_book(when).data['data']['booking_id']
        self.pay(mine)
        self.assertEqual(self.rival_client.post(INITIATE, {'booking_id': theirs}, format='json').status_code, 400)
        self.assertEqual(self.rival_book(when).status_code, 400)
        self.assertEqual(Payment.objects.filter(booking_id=theirs).count(), 0)

    def test_one_customer_cannot_pay_or_answer_for_another_customers_advance_booking(self):
        mine = self.make_booking()
        self.assertEqual(self.rival_client.post(INITIATE, {'booking_id': mine}, format='json').status_code, 400)
        self.assertEqual(self.rival_client.put(CONFIRM, {'booking_id': mine, 'received': True}, format='json').status_code, 400)
        self.assertEqual(Payment.objects.filter(booking_id=mine).count(), 0)


# ═══════════════════════════════════ 5. shortcuts and tangles around the Yes / No ═══════════════════════════════════
class AnswerShortcutsTest(_Base):
    def test_the_artist_cannot_finish_an_advance_service_by_any_route_without_answering(self):
        booking_id = self.in_progress()
        self.assertEqual(upload_ok := self.complete(booking_id).status_code, 400, upload_ok)
        for status_name in ('completed', 'confirmed', 'pending', 'cancelled'):
            self.assertEqual(self.put('/artists/bookings/update_status/', booking_id, status=status_name).status_code, 400, status_name)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'in_progress')
        self.assertEqual(self.cashback(booking_id), 0)

    def test_a_customer_cannot_answer_for_the_artist_to_collect_cashback_nor_complete_the_booking(self):
        booking_id = self.in_progress()
        self.assertEqual(self.confirm(booking_id, True, client=self.customer_client).status_code, 400)
        self.assertEqual(self.put('/artists/bookings/completion_pin/verify/', booking_id, client=self.customer_client, completion_pin=1).status_code, 400)
        self.assertIsNone(Booking.objects.get(booking_id=booking_id).balance_status)
        self.assertEqual(self.cashback(booking_id), 0)

    def test_a_booking_that_is_not_yours_and_one_that_does_not_exist_look_the_same(self):
        """No oracle for walking booking ids: both answers are the same message."""
        from tests.test_customers import make_artist
        booking_id = self.in_progress()
        other_client, _, _ = make_artist(phone_number='+919800070098')
        stranger = other_client.put(CONFIRM, {'booking_id': booking_id, 'received': True}, format='json')
        missing = other_client.put(CONFIRM, {'booking_id': 987654, 'received': True}, format='json')
        self.assertEqual((stranger.status_code, missing.status_code), (400, 400))
        self.assertEqual(stranger.data['message'], missing.data['message'])

    def test_a_no_followed_by_the_customer_paying_online_reads_consistently_everywhere(self):
        """The artist says No; the customer then pays the rest through the app. The booking must not read 'not received' with
        nothing owed, must still complete, and must earn its cashback."""
        booking_id = self.in_progress()
        self.assertEqual(self.confirm(booking_id, False).status_code, 200)
        self.pay(booking_id, payment_type='balance')
        for client in (self.customer_client, self.artist_client):
            path = '/customers/bookings/get/' if client is self.customer_client else '/artists/bookings/get/'
            row = client.get(path, {'booking_id': booking_id}).json()['data']
            self.assertEqual((row['paymentStatus'], row['paymentSummary']['balanceDue']), ('paid', '0.00'))
            self.assertEqual(row['paymentSummary']['balanceStatus'], 'received', 'a settled balance cannot read as not received')
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)              # nothing left to confirm
        self.assertEqual(self.complete(booking_id).status_code, 200)
        self.assertEqual(self.cashback(booking_id), 1)
        self.assertEqual(self.view(booking_id)['statusLabel'], 'Completed and Payment Received')

    def test_hammering_yes_and_no_in_any_order_ends_in_one_consistent_state(self):
        booking_id = self.in_progress()
        replies = [self.confirm(booking_id, answer).status_code for answer in (False, False, True, True, False, True, False)]
        self.assertEqual(replies, [200, 200, 200, 200, 400, 200, 400])               # a Yes is final; repeats are harmless
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertEqual(booking.balance_status, 'received')
        self.assertEqual(self.declared(booking_id).count(), 1)
        self.assertEqual(self.log(booking_id), [(False, Decimal('1200.00')), (True, Decimal('1200.00'))])
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('1500.00'))

    def test_a_malformed_or_tampering_body_never_changes_anything(self):
        booking_id = self.in_progress()
        bad = [{'booking_id': booking_id}, {'booking_id': booking_id, 'received': 'yes please'}, {'booking_id': 'abc', 'received': True},
               {'booking_id': -1, 'received': True}, {'booking_id': booking_id, 'received': [True]}, {'booking_id': [booking_id], 'received': True}]
        for body in bad:
            self.assertEqual(self.artist_client.put(CONFIRM, body, format='json').status_code, 400, body)
        self.assertEqual(self.artist_client.put(CONFIRM, [1, 2], format='json').status_code, 400)
        self.assertEqual(self.artist_client.put(CONFIRM, 'received', content_type='application/json').status_code, 400)
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertEqual((booking.balance_status, self.declared(booking_id).count(), self.log(booking_id)), (None, 0, []))
