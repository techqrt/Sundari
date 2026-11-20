"""The whole advance-payment story, in one run, through the real endpoints only (Razorpay and Firebase are the only things
faked). The base class also fails the test on any unexpected ERROR log, so a swallowed exception cannot hide behind a green run.

  customer A   In-Salon, advance, double taps, pays, artist accepts, starts, photo, tries to finish without answering, says Yes, finishes
  customer B   Home Visit, advance paid by webhook only (the app never verifies), says No, finishes, later Yes: cashback and label follow
  customer C   a plain full-payment booking: nothing changes for them (regression)
  customer D   advance, then cancels: exactly the advance comes back
  the books    every booking is audited at the end: money, commission, cashback, who was told what
"""
import hashlib
import hmac
import json
from decimal import Decimal
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari_apps.customers.models import Booking, BookingBalanceDeclaration
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models import CoinTransaction

from tests.booking_time import running_start
from tests.booking_address import address_for
from tests.booking_proof import upload_proof
from tests.test_balance_confirmation import BalanceBase, CONFIRM, COMBINED
from tests.test_customers import make_customer

WEBHOOK = '/customers/payments/webhook/razorpay/'
SECRET = 'whsec_e2e'


class AdvanceJourneyTest(BalanceBase):
    def setUp(self):
        super().setUp()
        self.b_client, self.b = make_customer(phone_number='+919800080002')
        self.c_client, self.c = make_customer(phone_number='+919800080003')
        self.d_client, self.d = make_customer(phone_number='+919800080004')
        patcher = patch.object(Configurations, 'razorpay_webhook_secret', SECRET)
        patcher.start()
        self.addCleanup(patcher.stop)

    # ── helpers for the customers other than the base class's own ──────────────────────────────────
    def pay_as(self, client, booking_id, **body):
        init = client.post('/customers/payments/initiate/', {'booking_id': booking_id, **body}, format='json')
        self.assertEqual(init.status_code, 201, init.content)
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': f'pay_{order_id}', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        verified = client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': f'pay_{order_id}', 'razorpay_signature': 'ok'}, format='json')
        self.assertEqual(verified.status_code, 200, verified.content)

    def webhook_capture(self, order_id, paise, payment_id='pay_wh'):
        raw = json.dumps({'event': 'payment.captured', 'payload': {'payment': {'entity': {
            'id': payment_id, 'order_id': order_id, 'amount': paise, 'status': 'captured'}}}}).encode()
        signature = hmac.new(SECRET.encode(), raw, hashlib.sha256).hexdigest()
        return APIClient().generic('POST', WEBHOOK, raw, content_type='application/json', HTTP_X_RAZORPAY_SIGNATURE=signature)

    def to_now(self, booking_id, minutes):
        from datetime import timedelta
        near = running_start(self.start_at(1), minutes)
        Booking.objects.filter(booking_id=booking_id).update(
            booking_date=near.date(), start_time=near.time(), end_time=(near + timedelta(minutes=minutes)).time())

    def artist_sees(self, booking_id):
        rows = self.artist_client.get('/artists/bookings/get_all/').json()['data']['data']
        return [r for r in rows if r['bookingId'] == booking_id]

    def row(self, client, booking_id, who='customers'):
        return client.get(f'/{who}/bookings/get/', {'booking_id': booking_id}).json()['data']

    # ── the story ─────────────────────────────────────────────────────────────────────────────────
    def test_the_advance_flow_from_booking_to_the_books_balancing(self):
        # ══ 1. customer A: In-Salon, advance ═════════════════════════════════════════════════════════
        when = self.start_at(30).replace(hour=10, minute=0)
        made = self.book(self.salon_type, when, salon_address_id=self.salon, payment_option='advance')
        self.assertEqual(made.status_code, 201, made.content)
        a = made.data['data']
        self.assertEqual((a['total_amount'], a['advanceAmount'], a['balanceAmount']), ('1500.00', '300.00', '1200.00'))
        again = self.book(self.salon_type, when, salon_address_id=self.salon, payment_option='advance')
        self.assertEqual(again.data['data']['booking_id'], a['booking_id'])                           # a double tap is one booking
        a_id = a['booking_id']
        self.assertEqual(self.artist_sees(a_id), [])                                                    # invisible until paid
        self.assertEqual(self.row(self.customer_client, a_id)['paymentStatus'], 'unpaid')
        self.assertEqual(self.put('/artists/bookings/update_status/', a_id, status='confirmed').status_code, 400)

        first = self.customer_client.post('/customers/payments/initiate/', {'booking_id': a_id}, format='json')
        second = self.customer_client.post('/customers/payments/initiate/', {'booking_id': a_id}, format='json')
        self.assertEqual((first.status_code, second.status_code, first.data['data']['amount']), (201, 200, 30000))
        self.assertEqual(self.customer_client.post('/customers/payments/initiate/', {'booking_id': a_id, 'amount': '1500.00'}, format='json').status_code, 400)
        order_id = first.data['data']['gateway_order_id']
        self.gateway.payment.fetch.return_value = {'id': 'pay_a', 'order_id': order_id, 'status': 'captured', 'amount': 30000}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': 30000, 'amount_paid': 30000, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        verify = {'razorpay_order_id': order_id, 'razorpay_payment_id': 'pay_a', 'razorpay_signature': 'ok'}
        self.assertEqual(self.customer_client.post('/customers/payments/verify/', verify, format='json').status_code, 200)
        self.assertEqual(self.customer_client.post('/customers/payments/verify/', verify, format='json').status_code, 200)   # replayed
        self.assertEqual(self.customer_client.post('/customers/payments/initiate/', {'booking_id': a_id}, format='json').status_code, 400)   # a resend
        mine = self.row(self.customer_client, a_id)
        self.assertEqual(mine['paymentStatus'], 'partially_paid')
        self.assertEqual(mine['paymentSummary']['balanceDue'], '1200.00')
        self.assertEqual(len(self.artist_sees(a_id)), 1)
        self.assertEqual(Notification.objects.filter(booking_id=a_id, type='new_booking_alert').count(), 1)
        self.assertEqual(self.put('/artists/bookings/update_status/', a_id, status='confirmed').status_code, 200)   # the advance is enough

        self.to_now(a_id, 30)
        self.assertEqual(self.put('/artists/bookings/start_pin/request/', a_id).status_code, 200)
        pin = self.customer_client.get('/customers/bookings/start_pin/', {'booking_id': a_id}).data['data']['startServicePin']
        self.assertEqual(self.put('/artists/bookings/start_pin/verify/', a_id, start_service_pin=pin).status_code, 200)   # no full payment needed
        artist_row = self.row(self.artist_client, a_id, 'artists')
        self.assertEqual((artist_row['statusLabel'], artist_row['paymentSummary']['balanceDue']), ('In Progress', '1200.00'))
        self.assertEqual(upload_proof(self.artist_client, a_id).status_code, 200)
        self.assertEqual(self.put('/artists/bookings/completion_pin/request/', a_id).status_code, 400)            # not before the answer
        self.assertEqual(self.confirm(a_id, True).status_code, 200)
        self.assertEqual(self.complete(a_id).status_code, 200)
        done = self.row(self.customer_client, a_id)
        self.assertEqual((done['statusLabel'], done['paymentStatus']), (COMBINED, 'paid'))
        self.assertEqual(self.cashback(a_id), 1)

        # ══ 2. customer B: Home Visit, advance paid by webhook only, says No, then Yes later ══════════
        home_when = self.start_at(54).replace(hour=14, minute=0)
        b_made = self.book(self.home_type, home_when, client=self.b_client, payment_option='advance', **address_for(self.b_client))
        self.assertEqual(b_made.status_code, 201, b_made.content)
        b_id = b_made.data['data']['booking_id']
        b_init = self.b_client.post('/customers/payments/initiate/', {'booking_id': b_id}, format='json')
        self.assertEqual(b_init.status_code, 201)
        for _ in range(3):                                                                              # the gateway repeats itself
            self.assertEqual(self.webhook_capture(b_init.data['data']['gateway_order_id'], b_init.data['data']['amount']).status_code, 200)
        self.assertEqual(Payment.objects.filter(booking_id=b_id, status__name='paid').count(), 1)
        self.assertEqual(Notification.objects.filter(booking_id=b_id, type='new_booking_alert').count(), 1)
        self.assertEqual(self.put('/artists/bookings/update_status/', b_id, status='confirmed').status_code, 200)
        self.to_now(b_id, 60)
        self.assertEqual(self.put('/artists/bookings/on_my_way/', b_id).status_code, 200)
        self.assertEqual(self.put('/artists/bookings/arrived/', b_id).status_code, 200)
        b_pin = self.b_client.get('/customers/bookings/start_pin/', {'booking_id': b_id}).data['data']['startServicePin']
        self.assertEqual(self.put('/artists/bookings/start_pin/verify/', b_id, start_service_pin=b_pin).status_code, 200)
        self.assertEqual(self.confirm(b_id, False).status_code, 200)
        self.assertEqual(upload_proof(self.artist_client, b_id).status_code, 200)
        self.assertEqual(self.put('/artists/bookings/completion_pin/request/', b_id).status_code, 200)
        c_pin = self.b_client.get('/customers/bookings/completion_pin/', {'booking_id': b_id}).data['data']['completionPin']
        self.assertEqual(self.put('/artists/bookings/completion_pin/verify/', b_id, completion_pin=c_pin).status_code, 200)   # a No still completes
        b_done = self.row(self.b_client, b_id)
        self.assertEqual((b_done['statusLabel'], b_done['paymentStatus'], b_done['paymentSummary']['balanceStatus']),
                         ('Completed', 'partially_paid', 'not_received'))
        self.assertEqual(self.cashback(b_id), 0)
        self.assertEqual(self.confirm(b_id, True).status_code, 200)                                     # the customer paid later
        b_paid = self.row(self.b_client, b_id)
        self.assertEqual((b_paid['statusLabel'], b_paid['paymentStatus']), (COMBINED, 'paid'))
        self.assertEqual(self.cashback(b_id), 1)
        self.assertEqual(self.confirm(b_id, False).status_code, 400)                                    # a Yes is final

        # ══ 3. customer C: a plain full-payment booking behaves exactly as before ═════════════════════
        c_when = self.start_at(78).replace(hour=11, minute=0)
        c_made = self.book(self.salon_type, c_when, client=self.c_client, salon_address_id=self.salon)
        c_data = c_made.data['data']
        self.assertEqual((c_data['paymentOption'], c_data['advanceAmount'], c_data['balanceAmount']), ('full', None, None))
        c_id = c_data['booking_id']
        self.pay_as(self.c_client, c_id)
        self.assertEqual(self.put('/artists/bookings/update_status/', c_id, status='confirmed').status_code, 200)
        self.to_now(c_id, 30)
        self.assertEqual(self.put('/artists/bookings/start_pin/request/', c_id).status_code, 200)
        c_start = self.c_client.get('/customers/bookings/start_pin/', {'booking_id': c_id}).data['data']['startServicePin']
        self.assertEqual(self.put('/artists/bookings/start_pin/verify/', c_id, start_service_pin=c_start).status_code, 200)
        self.assertEqual(upload_proof(self.artist_client, c_id).status_code, 200)
        self.assertEqual(self.put('/artists/bookings/completion_pin/request/', c_id).status_code, 200)      # no question for a full payment
        c_fin = self.c_client.get('/customers/bookings/completion_pin/', {'booking_id': c_id}).data['data']['completionPin']
        self.assertEqual(self.put('/artists/bookings/completion_pin/verify/', c_id, completion_pin=c_fin).status_code, 200)
        self.assertEqual(self.row(self.c_client, c_id)['statusLabel'], COMBINED)
        self.assertEqual(self.cashback(c_id), 1)
        self.assertEqual(self.confirm(c_id, True).status_code, 400)

        # ══ 4. customer D: advance, then cancels: exactly the advance comes back ══════════════════════
        d_when = self.start_at(102).replace(hour=12, minute=0)
        d_id = self.book(self.salon_type, d_when, client=self.d_client, salon_address_id=self.salon,
                         payment_option='advance').data['data']['booking_id']
        self.pay_as(self.d_client, d_id)
        self.gateway.payment.refund.reset_mock()
        self.assertEqual(self.d_client.put('/customers/bookings/cancel/', {'booking_id': d_id}, format='json').status_code, 200)
        self.assertEqual(self.gateway.payment.refund.call_count, 1)
        self.assertEqual(self.gateway.payment.refund.call_args[0][1]['amount'], 30000)
        d_row = self.row(self.d_client, d_id)
        self.assertEqual((d_row['paymentStatus'], d_row['paymentSummary']['paidAmount']), ('refunded', '0.00'))
        self.assertEqual(self.cashback(d_id), 0)

        # ══ 5. the books balance ═════════════════════════════════════════════════════════════════════
        self.audit_the_books()
        self.assertEqual(len(self.customer_client.get('/customers/bookings/get_all/').json()['data']['data']), 1)
        self.listings_do_not_grow_with_the_number_of_bookings()

    def audit_the_books(self):
        for booking in Booking.objects.select_related('status'):
            payments = Payment.objects.filter(booking_id=booking.booking_id)
            paid = [p for p in payments if p.status.name == 'paid']
            settled = Payment.total_settled_for_booking(booking.booking_id)
            self.assertLessEqual(settled, booking.total_amount, booking.booking_id)                    # never paid beyond the total
            self.assertEqual(settled, sum(p.amount for p in paid), booking.booking_id)
            declared = [p for p in payments if p.gateway == Payment.ARTIST_DECLARED_GATEWAY]
            if booking.payment_option == 'full':
                self.assertEqual((booking.advance_amount, booking.balance_status, declared), (None, None, []), booking.booking_id)
            else:
                self.assertIsNotNone(booking.advance_amount)
                self.assertLessEqual(len(declared), 1)
                for p in declared:                                                                       # a declaration is never a gateway payment
                    self.assertEqual((p.payment_type, p.status.name, p.gateway_order_id, p.gateway_payment_id), ('balance', 'paid', None, None))
            if booking.status.name == 'completed':
                self.assertTrue(booking.payment_option == 'full' or booking.balance_status is not None, booking.booking_id)
            # cashback exactly once, and only for a completed booking whose money is all in
            cashback = CoinTransaction.objects.filter(booking_id=booking.booking_id, transaction_type='CASHBACK').count()
            fully_paid = settled == booking.total_amount
            self.assertEqual(cashback, 1 if booking.status.name == 'completed' and fully_paid else 0, booking.booking_id)
            if fully_paid and paid:
                self.assertEqual(sum(p.commission_amount for p in paid), booking.platform_fee, booking.booking_id)
                self.assertEqual(sum(p.commission_amount + p.artist_payout_amount for p in paid), booking.total_amount, booking.booking_id)
            # every answer the artist gave is on record, in order, and the last one is what the booking shows
            log = list(BookingBalanceDeclaration.objects.filter(booking_id=booking.booking_id).values_list('received', flat=True))
            if log:
                self.assertEqual(booking.balance_status, 'received' if log[-1] else 'not_received', booking.booking_id)
        # nobody was told anything twice
        for kind in ('new_booking_alert', 'booking_completed'):
            for booking_id in Booking.objects.values_list('booking_id', flat=True):
                self.assertLessEqual(Notification.objects.filter(booking_id=booking_id, type=kind).count(), 1, (kind, booking_id))

    def listings_do_not_grow_with_the_number_of_bookings(self):
        """The money columns are computed for a whole page at once: asking for more bookings must not mean more queries."""
        def queries(client, path):
            with CaptureQueriesContext(connection) as captured:
                self.assertEqual(client.get(path).status_code, 200)
            return len(captured)
        customer_before = queries(self.b_client, '/customers/bookings/get_all/')
        artist_before = queries(self.artist_client, '/artists/bookings/get_all/')
        for index in range(6):
            when = self.start_at(200 + 24 * index).replace(hour=9, minute=0)
            self.assertEqual(self.book(self.salon_type, when, client=self.b_client, salon_address_id=self.salon,
                                       payment_option='advance').status_code, 201)
        self.assertEqual(queries(self.b_client, '/customers/bookings/get_all/'), customer_before)
        # the new ones are unpaid, so the artist cannot see them yet: pay them, then the artist's list is longer, not slower
        for booking in Booking.objects.filter(customer_id=self.b.user_id, status__name='pending'):
            self.pay_as(self.b_client, booking.booking_id)
        self.assertEqual(queries(self.artist_client, '/artists/bookings/get_all/'), artist_before)
        self.assertEqual(len(self.b_client.get('/customers/bookings/get_all/').json()['data']['data']), 7)
