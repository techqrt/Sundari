"""R13: the booking status text. A booking reads 'Completed and Payment Received' only when it is completed AND money was
actually received for it; every other case keeps the plain status. The stored status names are not renamed."""
from datetime import timedelta
from decimal import Decimal

from django.db import connection
from django.test.utils import CaptureQueriesContext

from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.booking_extras import BookingExtras
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from tests.booking_time import running_start
from tests.booking_proof import upload_proof
from tests.test_customers import make_booking
from tests.test_e2e_salon_lifecycle import SalonLifecycleBase

COMBINED = 'Completed and Payment Received'


class StatusLabelRulesTest(SalonLifecycleBase):

    def test_payment_status_from_the_payments_of_a_booking(self):
        ps = BookingExtras.payment_status
        self.assertEqual(ps([]), 'unpaid')
        self.assertEqual(ps(['pending']), 'unpaid')
        self.assertEqual(ps(['failed']), 'unpaid')
        self.assertEqual(ps(['pending', 'failed']), 'unpaid')
        self.assertEqual(ps(['paid']), 'paid')
        self.assertEqual(ps(['partially_refunded']), 'paid')
        self.assertEqual(ps(['refunded']), 'refunded')
        self.assertEqual(ps(['refunded', 'failed']), 'refunded')
        self.assertEqual(ps(['paid', 'refunded']), 'paid')           # money is still held for one of them

    def test_the_label_table(self):
        label = BookingExtras.status_label
        self.assertEqual(label('completed', 'paid'), COMBINED)
        self.assertEqual(label('completed', 'unpaid'), 'Completed')
        self.assertEqual(label('completed', 'refunded'), 'Completed')
        for name, text in (('pending', 'Pending'), ('confirmed', 'Confirmed'), ('in_progress', 'In Progress'),
                           ('cancelled', 'Cancelled'), ('no_show', 'No Show')):
            for payment in ('paid', 'unpaid', 'refunded'):
                self.assertEqual(label(name, payment), text, (name, payment))
        self.assertEqual(label(None, 'paid'), '')


class StatusLabelApiTest(SalonLifecycleBase):

    def setUp(self):
        super().setUp()
        self.when = self.start_at(30)

    def booking_in(self, status_name, payments=(), hours=30):
        when = self.start_at(hours)
        booking = make_booking(self.customer, self.profile, self.package, self.home_type, when.date(),
                               when.strftime('%H:%M'), (when + timedelta(minutes=30)).strftime('%H:%M'), status_name=status_name)
        for name in payments:
            status, _ = PaymentStatus.objects.get_or_create(name=name)
            Payment().create(booking_id=booking.booking_id, customer_id=booking.customer_id, artist_id=booking.artist_id,
                             amount=booking.total_amount, commission_amount=Decimal('0'),
                             artist_payout_amount=booking.total_amount, status_id=status.status_id)
        return booking.booking_id

    def both(self, booking_id):
        return self.customer_view(booking_id), self.artist_view(booking_id)

    def test_completed_and_paid_reads_completed_and_payment_received_for_both_sides(self):
        booking_id = self.booking_in('completed', ['paid'])
        for data in self.both(booking_id):
            self.assertEqual(data['paymentStatus'], 'paid')
            self.assertEqual(data['statusLabel'], COMBINED)

    def test_completed_but_refunded_does_not_claim_payment(self):
        booking_id = self.booking_in('completed', ['refunded'])
        for data in self.both(booking_id):
            self.assertEqual(data['paymentStatus'], 'refunded')
            self.assertEqual(data['statusLabel'], 'Completed')

    def test_completed_but_never_paid_does_not_claim_payment(self):
        for payments in ([], ['pending'], ['failed']):
            booking_id = self.booking_in('completed', payments)
            for data in self.both(booking_id):
                self.assertEqual(data['paymentStatus'], 'unpaid', payments)
                self.assertEqual(data['statusLabel'], 'Completed', payments)

    def test_a_partial_refund_still_means_payment_was_received(self):
        booking_id = self.booking_in('completed', ['partially_refunded'])
        for data in self.both(booking_id):
            self.assertEqual(data['paymentStatus'], 'paid')
            self.assertEqual(data['statusLabel'], COMBINED)

    def test_other_statuses_keep_their_plain_text_whatever_the_payment(self):
        cases = {'confirmed': ('paid', 'Confirmed'), 'in_progress': ('paid', 'In Progress'),
                 'cancelled': ('refunded', 'Cancelled'), 'no_show': ('paid', 'No Show')}
        for status_name, (payment, text) in cases.items():
            booking_id = self.booking_in(status_name, [payment], hours=30 + len(status_name))
            data = self.customer_view(booking_id)
            self.assertEqual(data['statusLabel'], text, status_name)
            self.assertEqual(data['paymentStatus'], payment, status_name)

    def test_the_label_follows_a_real_booking_through_its_life(self):
        salon = self.add_salon('Studio')
        booking_id = self.book(self.salon_type, self.when, salon_address_id=salon).data['data']['booking_id']
        data = self.customer_view(booking_id)
        self.assertEqual((data['statusLabel'], data['paymentStatus']), ('Pending', 'unpaid'))
        self.pay(booking_id)
        data = self.customer_view(booking_id)
        self.assertEqual((data['statusLabel'], data['paymentStatus']), ('Pending', 'paid'))
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(self.artist_view(booking_id)['statusLabel'], 'Confirmed')
        near = running_start(self.start_at(1), 60)
        Booking.objects.filter(booking_id=booking_id).update(booking_date=near.date(), start_time=near.time())
        self.artist_client.put('/artists/bookings/start_pin/request/', {'booking_id': booking_id}, format='json')
        pin = Booking.objects.get(booking_id=booking_id).start_service_pin
        self.artist_client.put('/artists/bookings/start_pin/verify/', {'booking_id': booking_id, 'start_service_pin': pin}, format='json')
        self.assertEqual(self.customer_view(booking_id)['statusLabel'], 'In Progress')
        upload_proof(self.artist_client, booking_id)
        self.artist_client.put('/artists/bookings/completion_pin/request/', {'booking_id': booking_id}, format='json')
        completion = Booking.objects.get(booking_id=booking_id).completion_pin
        done = self.artist_client.put('/artists/bookings/completion_pin/verify/', {'booking_id': booking_id, 'completion_pin': completion}, format='json')
        self.assertEqual(done.status_code, 200, done.content)
        for data in self.both(booking_id):
            self.assertEqual((data['statusLabel'], data['paymentStatus']), (COMBINED, 'paid'))

    def test_a_refund_after_completion_changes_the_label_back(self):
        booking_id = self.booking_in('completed', ['paid'])
        self.assertEqual(self.customer_view(booking_id)['statusLabel'], COMBINED)
        refunded, _ = PaymentStatus.objects.get_or_create(name='refunded')
        Payment.objects.filter(booking_id=booking_id).update(status_id=refunded.status_id)
        data = self.customer_view(booking_id)
        self.assertEqual((data['statusLabel'], data['paymentStatus']), ('Completed', 'refunded'))

    def test_lists_label_each_booking_on_its_own_and_cost_the_same_queries(self):
        paid = self.booking_in('completed', ['paid'], hours=30)
        refunded = self.booking_in('completed', ['refunded'], hours=34)
        pending = self.booking_in('pending', [], hours=38)

        def rows(client, url):
            with CaptureQueriesContext(connection) as ctx:
                response = client.get(url)
            self.assertEqual(response.status_code, 200, response.content)
            return {r['bookingId']: r for r in response.json()['data']['data']}, len(ctx)

        customer_rows, customer_queries = rows(self.customer_client, '/customers/bookings/get_all/')
        self.assertEqual(customer_rows[paid]['statusLabel'], COMBINED)
        self.assertEqual(customer_rows[refunded]['statusLabel'], 'Completed')
        self.assertEqual(customer_rows[pending]['statusLabel'], 'Pending')
        artist_rows, artist_queries = rows(self.artist_client, '/artists/bookings/get_all/')
        self.assertEqual(artist_rows[paid]['statusLabel'], COMBINED)
        self.assertEqual(artist_rows[refunded]['paymentStatus'], 'refunded')
        for i in range(6):
            self.booking_in('completed', ['paid'], hours=60 + i * 4)
        self.assertEqual(rows(self.customer_client, '/customers/bookings/get_all/')[1], customer_queries)
        self.assertEqual(rows(self.artist_client, '/artists/bookings/get_all/')[1], artist_queries)

    def test_stored_status_names_are_not_renamed(self):
        booking_id = self.booking_in('completed', ['paid'])
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'completed')
        response = self.customer_client.get('/core/booking-status/get_all/')
        self.assertEqual(response.status_code, 200)
        names = [row.get('name') for row in response.json()['data']]
        self.assertIn('completed', names)
        self.assertNotIn(COMBINED, names)

    def test_a_customer_cannot_see_another_customers_label(self):
        from tests.test_customers import make_customer
        booking_id = self.booking_in('completed', ['paid'])
        other, _ = make_customer(phone_number='+919800070077')
        response = other.get('/customers/bookings/get/', {'booking_id': booking_id})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn('Payment Received', response.content.decode())
