"""Feature 6 of the advance-payment work: at the end of the service the artist says whether the rest of an advance booking was
received. One answer is required before the service can be completed (either lets it complete); a Yes is recorded as a payment the
artist declared, a No leaves the balance owed and can later become a Yes, a Yes is final; the cashback follows only a received
balance; every answer is logged; nobody but the booking's own artist can answer, and nobody can name an amount."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase

from sunndari_apps.customers.balance_confirmation import answer_still_needed, balance_due, cashback_allowed
from sunndari_apps.customers.models import Booking, BookingBalanceDeclaration
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models import CoinTransaction

from tests.booking_time import running_start
from tests.booking_proof import upload_proof
from tests.test_customers import make_artist, make_customer
from tests.test_e2e_salon_lifecycle import SalonLifecycleBase

CONFIRM = '/artists/bookings/balance/confirm/'
COMBINED = 'Completed and Payment Received'


class BalanceBase(SalonLifecycleBase):
    """A ₹1500 In-Salon booking on the advance plan: ₹300 online now, ₹1200 to the artist at the end."""

    def setUp(self):
        super().setUp()
        self.salon = self.add_salon('Studio')
        self.counter = 0

    # ── building a booking up to the moment the artist asks for the rest ───────────────────────────
    def make_booking(self, option='advance', hour=10):
        self.counter += 1
        when = self.start_at(30 + 24 * self.counter).replace(hour=hour, minute=0)
        resp = self.book(self.salon_type, when, salon_address_id=self.salon, payment_option=option)
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']['booking_id']

    def pay(self, booking_id, **body):
        init = self.customer_client.post('/customers/payments/initiate/', {'booking_id': booking_id, **body}, format='json')
        self.assertEqual(init.status_code, 201, init.content)
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': f'pay_{order_id}', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        verified = self.customer_client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': f'pay_{order_id}', 'razorpay_signature': 'ok'}, format='json')
        self.assertEqual(verified.status_code, 200, verified.content)

    def put(self, url, booking_id, client=None, **body):
        return (client or self.artist_client).put(url, {'booking_id': booking_id, **body}, format='json')

    def in_progress(self, option='advance', hour=10):
        booking_id = self.make_booking(option, hour)
        self.pay(booking_id)
        self.assertEqual(self.put('/artists/bookings/update_status/', booking_id, status='confirmed').status_code, 200)
        near = running_start(self.start_at(1), 30)
        Booking.objects.filter(booking_id=booking_id).update(
            booking_date=near.date(), start_time=near.time(), end_time=(near + timedelta(minutes=30)).time())
        self.assertEqual(self.put('/artists/bookings/start_pin/request/', booking_id).status_code, 200)
        pin = self.customer_client.get('/customers/bookings/start_pin/', {'booking_id': booking_id}).data['data']['startServicePin']
        self.assertEqual(self.put('/artists/bookings/start_pin/verify/', booking_id, start_service_pin=pin).status_code, 200)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'in_progress')
        return booking_id

    def confirm(self, booking_id, received, client=None, **extra):
        return self.put(CONFIRM, booking_id, client=client, received=received, **extra)

    def complete(self, booking_id):
        """The finishing steps: photo, Completion PIN, the customer reads it, the artist enters it. Returns the last response."""
        self.assertEqual(upload_proof(self.artist_client, booking_id).status_code, 200)
        requested = self.put('/artists/bookings/completion_pin/request/', booking_id)
        if requested.status_code != 200:
            return requested
        pin = self.customer_client.get('/customers/bookings/completion_pin/', {'booking_id': booking_id}).data['data']['completionPin']
        return self.put('/artists/bookings/completion_pin/verify/', booking_id, completion_pin=pin)

    def view(self, booking_id):
        return self.customer_client.get('/customers/bookings/get/', {'booking_id': booking_id}).json()['data']

    def cashback(self, booking_id):
        return CoinTransaction.objects.filter(booking_id=booking_id, transaction_type='CASHBACK').count()

    def declared(self, booking_id):
        return Payment.objects.filter(booking_id=booking_id, gateway=Payment.ARTIST_DECLARED_GATEWAY)

    def log(self, booking_id):
        return list(BookingBalanceDeclaration.objects.filter(booking_id=booking_id).values_list('received', 'amount'))


class AnsweringTest(BalanceBase):
    def test_yes_records_the_rest_as_a_declared_payment_and_the_booking_reads_paid(self):
        booking_id = self.in_progress()
        resp = self.confirm(booking_id, True)
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.data['data']
        self.assertEqual(data['paymentStatus'], 'paid')
        self.assertEqual(data['paymentSummary'], {
            'totalAmount': '1500.00', 'paymentOption': 'advance', 'advanceAmount': '300.00',
            'paidAmount': '1500.00', 'balanceDue': '0.00', 'balanceStatus': 'received'})
        payment = self.declared(booking_id).get()
        self.assertEqual((payment.payment_type, payment.amount, payment.status.name), ('balance', Decimal('1200.00'), 'paid'))
        self.assertIsNone(payment.gateway_order_id)                                  # nothing the gateway ever saw
        self.assertIsNone(payment.gateway_payment_id)
        self.assertIsNotNone(payment.paid_at)
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertEqual((booking.balance_status, booking.balance_confirmed_by_id), ('received', self.artist_user.user_id))
        self.assertIsNotNone(booking.balance_confirmed_at)
        self.assertEqual(self.log(booking_id), [(True, Decimal('1200.00'))])

    def test_no_leaves_the_rest_owed_and_records_nothing_as_paid(self):
        booking_id = self.in_progress()
        resp = self.confirm(booking_id, False)
        self.assertEqual(resp.status_code, 200, resp.content)
        data = resp.data['data']
        self.assertEqual(data['paymentStatus'], 'partially_paid')
        self.assertEqual((data['paymentSummary']['paidAmount'], data['paymentSummary']['balanceDue'], data['paymentSummary']['balanceStatus']),
                         ('300.00', '1200.00', 'not_received'))
        self.assertFalse(self.declared(booking_id).exists())
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('300.00'))
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertEqual((booking.balance_status, booking.balance_confirmed_by_id), ('not_received', self.artist_user.user_id))
        self.assertEqual(self.log(booking_id), [(False, Decimal('1200.00'))])

    def test_the_customer_sees_the_answer(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, True)
        self.assertEqual(self.view(booking_id)['paymentSummary']['balanceStatus'], 'received')

    def test_the_amount_comes_from_the_server_never_from_the_artist(self):
        booking_id = self.in_progress()
        self.assertEqual(self.confirm(booking_id, True, amount='1.00', balanceDue='1.00', paid_amount='5').status_code, 200)
        self.assertEqual(self.declared(booking_id).get().amount, Decimal('1200.00'))

    def test_the_commission_uses_the_rate_quoted_on_the_booking_not_the_artists_current_one(self):
        booking_id = self.in_progress()
        quoted = Booking.objects.get(booking_id=booking_id).commission_rate
        self.profile.commission_rate = Decimal('50.00')
        self.profile.save()
        self.confirm(booking_id, True)
        payment = self.declared(booking_id).get()
        self.assertEqual(payment.commission_amount, round(Decimal('1200.00') * quoted / 100, 2))
        self.assertEqual(payment.commission_amount + payment.artist_payout_amount, Decimal('1200.00'))


class CompletionRuleTest(BalanceBase):
    def test_the_service_cannot_be_completed_without_an_answer(self):
        booking_id = self.in_progress()
        self.assertEqual(upload_proof(self.artist_client, booking_id).status_code, 200)       # the photo is not the problem
        resp = self.put('/artists/bookings/completion_pin/request/', booking_id)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('remaining payment', resp.data['message'])
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'in_progress')

    def test_a_pin_already_issued_cannot_be_used_before_the_answer_is_given(self):
        booking_id = self.in_progress()
        upload_proof(self.artist_client, booking_id)
        booking = Booking.objects.get(booking_id=booking_id)
        Booking.issue_completion_pin(booking_id=booking_id, booking_date=booking.booking_date, end_time=booking.end_time)
        pin = self.customer_client.get('/customers/bookings/completion_pin/', {'booking_id': booking_id}).data['data']['completionPin']
        resp = self.put('/artists/bookings/completion_pin/verify/', booking_id, completion_pin=pin)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'in_progress')
        self.confirm(booking_id, False)
        self.assertEqual(self.put('/artists/bookings/completion_pin/verify/', booking_id, completion_pin=pin).status_code, 200)

    def test_after_yes_the_service_completes_and_the_booking_reads_completed_and_payment_received(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, True)
        self.assertEqual(self.complete(booking_id).status_code, 200)
        done = self.view(booking_id)
        self.assertEqual((done['statusLabel'], done['paymentStatus']), (COMBINED, 'paid'))
        self.assertEqual(self.cashback(booking_id), 1)

    def test_after_no_the_service_still_completes_but_is_not_called_paid_and_earns_no_cashback_yet(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, False)
        self.assertEqual(self.complete(booking_id).status_code, 200)
        done = self.view(booking_id)
        self.assertEqual((done['statusLabel'], done['paymentStatus']), ('Completed', 'partially_paid'))
        self.assertEqual(done['paymentSummary']['balanceDue'], '1200.00')
        self.assertEqual(self.cashback(booking_id), 0)

    def test_a_full_payment_booking_is_completed_as_before_with_no_question_and_its_cashback(self):
        booking_id = self.in_progress(option='full')
        # (a full-payment booking was paid in full to get here)
        self.assertEqual(self.complete(booking_id).status_code, 200)
        self.assertEqual(self.cashback(booking_id), 1)
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)

    def test_when_the_customer_already_paid_the_rest_online_nothing_is_asked_and_the_cashback_is_given(self):
        booking_id = self.in_progress()
        self.pay(booking_id, payment_type='balance')                                  # the 1200 balance, online
        self.assertEqual(Payment.total_settled_for_booking(booking_id), Decimal('1500.00'))
        self.assertIsNone(answer_still_needed(booking_id))
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)             # nothing is left to confirm
        self.assertEqual(self.complete(booking_id).status_code, 200)
        self.assertEqual(self.cashback(booking_id), 1)
        self.assertEqual(self.view(booking_id)['statusLabel'], COMBINED)


class ChangingAnAnswerTest(BalanceBase):
    def test_a_no_can_become_a_yes_after_completion_and_only_then_the_cashback_and_the_paid_label_arrive(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, False)
        self.complete(booking_id)
        self.assertEqual(self.cashback(booking_id), 0)
        resp = self.confirm(booking_id, True)
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data['data']['paymentStatus'], 'paid')
        self.assertEqual(self.declared(booking_id).get().amount, Decimal('1200.00'))
        self.assertEqual(self.cashback(booking_id), 1)
        self.assertEqual(self.view(booking_id)['statusLabel'], COMBINED)
        self.assertEqual(self.log(booking_id), [(False, Decimal('1200.00')), (True, Decimal('1200.00'))])    # both answers kept
        self.assertEqual(self.confirm(booking_id, True).status_code, 200)             # repeating it adds nothing
        self.assertEqual(self.cashback(booking_id), 1)
        self.assertEqual(self.declared(booking_id).count(), 1)

    def test_a_late_yes_never_pays_the_cashback_twice(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, False)
        self.complete(booking_id)
        booking = Booking.objects.get(booking_id=booking_id)
        from sunndari_apps.wallet.models import CustomerWallet
        CustomerWallet.award_cashback(customer_id=booking.customer_id, booking_id=booking_id, service_amount=booking.total_amount)
        self.assertEqual(self.cashback(booking_id), 1)                                # (it was somehow already given)
        self.assertEqual(self.confirm(booking_id, True).status_code, 200)
        self.assertEqual(self.cashback(booking_id), 1)

    def test_a_no_can_become_a_yes_while_the_service_is_still_in_progress(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, False)
        self.assertEqual(self.confirm(booking_id, True).status_code, 200)
        self.assertEqual(self.complete(booking_id).status_code, 200)
        self.assertEqual(self.cashback(booking_id), 1)                                # given at completion: it was received by then
        self.assertEqual(self.log(booking_id), [(False, Decimal('1200.00')), (True, Decimal('1200.00'))])

    def test_a_yes_is_final(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, True)
        resp = self.confirm(booking_id, False)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('cannot be changed', resp.data['message'])
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertEqual(booking.balance_status, 'received')
        self.assertEqual(self.declared(booking_id).count(), 1)
        self.assertEqual(self.log(booking_id), [(True, Decimal('1200.00'))])

    def test_asking_again_for_the_answer_already_given_changes_and_records_nothing(self):
        for answer in (True, False):
            booking_id = self.in_progress(hour=8 if answer else 12)
            first = self.confirm(booking_id, answer)
            stamp = Booking.objects.get(booking_id=booking_id).balance_confirmed_at
            again = self.confirm(booking_id, answer)
            self.assertEqual((first.status_code, again.status_code), (200, 200))
            self.assertEqual(first.data['data'], again.data['data'])
            self.assertEqual(len(self.log(booking_id)), 1, answer)
            self.assertEqual(self.declared(booking_id).count(), 1 if answer else 0)
            self.assertEqual(Booking.objects.get(booking_id=booking_id).balance_confirmed_at, stamp)


class WhoAndWhenTest(BalanceBase):
    def test_only_the_bookings_own_artist_can_answer(self):
        booking_id = self.in_progress()
        other_client, _, _ = make_artist(phone_number='+919800070099')
        for client in (other_client, self.customer_client):
            self.assertEqual(self.confirm(booking_id, True, client=client).status_code, 400)
        self.assertEqual(self.client.put(CONFIRM, {'booking_id': booking_id, 'received': True}, format='json').status_code, 401)
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertIsNone(booking.balance_status)
        self.assertFalse(self.declared(booking_id).exists())
        self.assertEqual(self.log(booking_id), [])

    def test_only_while_the_service_is_in_progress(self):
        booking_id = self.make_booking()
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)             # still pending, unpaid
        self.pay(booking_id)
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)             # paid, not accepted
        self.put('/artists/bookings/update_status/', booking_id, status='confirmed')
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)             # accepted, not started
        self.assertEqual(self.confirm(booking_id, False).status_code, 400)
        self.assertFalse(self.declared(booking_id).exists())
        self.assertEqual(self.log(booking_id), [])

    def test_a_first_answer_cannot_be_given_after_the_service_is_complete_or_the_booking_is_closed(self):
        booking_id = self.in_progress()
        self.confirm(booking_id, False)
        self.complete(booking_id)
        Booking.objects.filter(booking_id=booking_id).update(balance_status=None)     # (cannot happen: forces the situation)
        self.assertEqual(self.confirm(booking_id, True).status_code, 400)
        self.assertEqual(self.confirm(booking_id, False).status_code, 400)
        cancelled = self.make_booking(hour=15)
        self.pay(cancelled)
        self.customer_client.put('/customers/bookings/cancel/', {'booking_id': cancelled}, format='json')
        self.assertEqual(self.confirm(cancelled, True).status_code, 400)

    def test_a_full_payment_booking_has_nothing_to_confirm(self):
        booking_id = self.in_progress(option='full')
        resp = self.confirm(booking_id, True)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('no remaining payment', resp.data['message'])
        self.assertEqual(self.log(booking_id), [])

    def test_a_missing_or_malformed_request_is_refused(self):
        booking_id = self.in_progress()
        for body in ({'booking_id': booking_id}, {'booking_id': booking_id, 'received': 'maybe'},
                     {'booking_id': booking_id, 'received': None}, {'received': True}, {'booking_id': 999999, 'received': True}):
            self.assertEqual(self.artist_client.put(CONFIRM, body, format='json').status_code, 400, body)
        self.assertEqual(self.log(booking_id), [])
        self.assertIsNone(Booking.objects.get(booking_id=booking_id).balance_status)


class HelpersTest(BalanceBase):
    def test_balance_due_is_total_minus_what_is_settled_never_below_zero(self):
        booking_id = self.make_booking()
        self.assertEqual(balance_due(booking_id, Decimal('1500.00')), Decimal('1500.00'))
        self.pay(booking_id)
        self.assertEqual(balance_due(booking_id, Decimal('1500.00')), Decimal('1200.00'))
        self.assertEqual(balance_due(booking_id, Decimal('100.00')), Decimal('0'))

    def test_cashback_is_allowed_for_full_payment_and_held_back_for_an_open_advance_balance(self):
        full = self.make_booking('full', hour=9)
        advance = self.make_booking('advance', hour=12)
        self.assertTrue(cashback_allowed(full))
        self.assertFalse(cashback_allowed(advance))
        Booking.objects.filter(booking_id=advance).update(balance_status='not_received')
        self.assertFalse(cashback_allowed(advance))
        Booking.objects.filter(booking_id=advance).update(balance_status='received')
        self.assertTrue(cashback_allowed(advance))
