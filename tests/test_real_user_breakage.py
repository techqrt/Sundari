"""How real people break a system, and what each way found.

These are not hostile hackers. They are ordinary users doing what ordinary users do:

  1. HUGE BUT LEGAL PHOTO. A 50-megapixel panorama passes every format and size check. Decoding it, and then making a
     full-size copy for the rotation and another for the colour change, once used up to 630 MB for one request, so a handful
     of artists uploading big pictures at once could stall the server. FOUND, FIXED (shrink first, in place).
  2. A FLAKY NETWORK: EVERY TAP SENT TWICE. Mobile apps retry. Booking twice made two bookings and two payment pages.
     FOUND, FIXED (the same open booking is returned). Everything else must be safe to repeat too.
  3. TWO CUSTOMERS PAYING FOR ADJACENT HOME VISIT SLOTS. The chain rule changes who clashes with whom; it has to hold when
     real money moves, including a payment already in flight when someone else's lands.
  4. POKING OTHER PEOPLE'S IDS. Change a number in a request and read someone else's booking, photo, salon or slots.
  5. THE APP IS OLDER THAN THE SERVER. Apps update later than the backend. Bookings that were half-way when the new rules
     arrived, and old apps, must not get stuck. FOUND, FIXED: a reschedule agreed before the 30-minute rule could no
     longer be accepted; and the completion-photo rule had no switch, so every artist on the old app would be unable to
     complete a booking until they updated.
"""
import os
import subprocess
import sys
import textwrap
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, ArtistSalonAddress
from sunndari_apps.customers.models import Booking, BookingCompletionProof, BookingReschedule
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models import CoinTransaction, CustomerWallet
from tests.booking_time import running_start
from tests.booking_address import address_for
from tests.booking_proof import add_proof, proof_image_bytes, upload_proof
from tests.test_customers import make_artist, make_booking, make_customer
from tests.test_e2e_salon_lifecycle import SalonLifecycleBase

BASE_DIR = str(settings.BASE_DIR)


# ═════════════════════════════ 1. A huge but legal photo ═════════════════════════════

MEASURE = textwrap.dedent('''
    import io, resource, sys, time
    import numpy as np
    from PIL import Image
    from sunndari_apps.common.uploads import process_uploaded_image

    class Upload(io.BytesIO):
        def __init__(self, data, name):
            super().__init__(data)
            self.name, self.size = name, len(data)

    kind, width, height = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    gradient = np.tile(np.linspace(0, 255, width, dtype=np.uint8), (height, 1))
    image = Image.fromarray(gradient).convert('RGBA' if kind == 'RGBA' else 'RGB')
    buffer = io.BytesIO()
    image.save(buffer, format='JPEG' if kind == 'JPEG' else 'PNG')
    data = buffer.getvalue()
    del image, gradient, buffer
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    start = time.time()
    try:
        out = process_uploaded_image(Upload(data, 'p.jpg' if kind == 'JPEG' else 'p.png'))
        result = 'stored %d' % out.size
    except ValueError as error:
        result = 'refused %s' % error
    after = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    scale = 1 if sys.platform == 'darwin' else 1024                    # macOS reports bytes, Linux kilobytes
    print('RESULT|%s|%.2f|%d' % (result, time.time() - start, (after - before) * scale // 1048576))
''')


def measure(kind, width, height):
    env = {**os.environ, 'PYTHONPATH': BASE_DIR}
    done = subprocess.run([sys.executable, '-c', MEASURE, kind, str(width), str(height)], capture_output=True, text=True, env=env, cwd=BASE_DIR, timeout=120)
    line = next((l for l in done.stdout.splitlines() if l.startswith('RESULT|')), None)
    if line is None:
        raise AssertionError(f'measurement failed: {done.stderr[-400:]}')
    _, result, seconds, megabytes = line.split('|')
    return result, float(seconds), int(megabytes)


import unittest  # noqa: E402


class HugeButLegalPhotoTest(unittest.TestCase):
    """Each picture is processed in a fresh process, so the peak memory it needs can be measured on its own."""

    def test_a_59_megapixel_png_does_not_need_several_copies_in_memory(self):
        result, seconds, extra_mb = measure('PNG', 7700, 7700)
        self.assertTrue(result.startswith('stored'), result)
        self.assertLess(seconds, 15)
        # The decoded picture is about 170 MB. The old order of steps (rotate, convert, then shrink) needed about 630 MB
        # on top of the interpreter; shrinking first needs roughly one decoded copy.
        self.assertLess(extra_mb, 320, f'used {extra_mb} MB extra')

    def test_a_transparent_59_megapixel_png_stays_within_bounds_too(self):
        result, seconds, extra_mb = measure('RGBA', 7700, 7700)
        self.assertTrue(result.startswith('stored'), result)
        self.assertLess(extra_mb, 520, f'used {extra_mb} MB extra')           # four bytes a pixel: about 240 MB decoded

    def test_a_48_megapixel_phone_jpeg_is_cheap(self):
        result, seconds, extra_mb = measure('JPEG', 8000, 6000)
        self.assertTrue(result.startswith('stored'), result)
        self.assertLess(extra_mb, 260, f'used {extra_mb} MB extra')           # the old order needed about 310 MB

    def test_a_tiny_file_with_enormous_dimensions_is_refused_before_it_is_decoded(self):
        result, seconds, extra_mb = measure('PNG', 12000, 12000)                # 144 MP, a few hundred KB on disk
        self.assertTrue(result.startswith('refused'), result)
        self.assertIn('megapixels', result)
        self.assertLess(extra_mb, 120, f'a refused image used {extra_mb} MB')   # nothing was decoded
        self.assertLess(seconds, 5)

    def test_an_ordinary_photo_is_quick_and_light(self):
        result, seconds, extra_mb = measure('JPEG', 4000, 3000)
        self.assertTrue(result.startswith('stored'), result)
        self.assertLess(seconds, 5)
        self.assertLess(extra_mb, 120, f'used {extra_mb} MB extra')


# ═════════════════════════════ shared base for the flow tests ═════════════════════════════

class RealUserBase(SalonLifecycleBase):

    def setUp(self):
        super().setUp()
        self.rival_client, self.rival = make_customer(phone_number='+919800170001')
        self.salon = self.add_salon('Studio')

    def pay_as(self, client, booking_id):
        init = client.post('/customers/payments/initiate/', {'booking_id': booking_id}, format='json')
        self.assertEqual(init.status_code, 201, init.content)
        return self.capture(client, init)

    def capture(self, client, init):
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': f'pay_{order_id}', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        return client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': f'pay_{order_id}', 'razorpay_signature': 'ok'}, format='json')

    def home(self, when, client=None, **extra):
        client = client or self.customer_client
        return self.book(self.home_type, when, client=client, **address_for(client), **extra)

    def count(self, booking_id, kind):
        return Notification.objects.filter(booking_id=booking_id, type=kind).count()


# ═════════════════════════════ 2. A flaky network: every tap sent twice ═════════════════════════════

class EveryTapSentTwiceTest(RealUserBase):

    def test_tapping_book_twice_gives_one_booking_not_two(self):
        when = self.start_at(30)
        first = self.book(self.salon_type, when, salon_address_id=self.salon)
        again = self.book(self.salon_type, when, salon_address_id=self.salon)
        self.assertEqual((first.status_code, again.status_code), (201, 201))
        self.assertEqual(first.data['data']['booking_id'], again.data['data']['booking_id'])
        self.assertEqual(again.data['data']['total_amount'], first.data['data']['total_amount'])
        self.assertEqual(Booking.objects.filter(customer_id=self.customer.user_id).count(), 1)
        self.assertEqual(len(self.customer_client.get('/customers/bookings/get_all/').json()['data']['data']), 1)

    def test_a_request_that_differs_in_any_way_is_a_different_booking(self):
        # Pinned to 11:00 IST: "now + 30h" lands late at night at some hours of the day, and the
        # "+1 hour" case then runs past the artist's 23:59 end of day and is refused as unavailable.
        when = self.start_at(30).replace(hour=11, minute=0)
        base = self.book(self.salon_type, when, salon_address_id=self.salon).data['data']['booking_id']
        other_salon = self.add_salon('Second Studio')
        for label, response in (
            ('another day', self.book(self.salon_type, when + timedelta(days=1), salon_address_id=self.salon)),
            ('another time', self.book(self.salon_type, when + timedelta(hours=1), salon_address_id=self.salon)),
            ('another salon', self.book(self.salon_type, when, salon_address_id=other_salon)),
            ('a note', self.book(self.salon_type, when, salon_address_id=self.salon, notes='Please bring HD kit')),
        ):
            self.assertEqual(response.status_code, 201, (label, response.content))
            self.assertNotEqual(response.data['data']['booking_id'], base, label)

    def test_the_same_request_by_another_customer_is_never_merged(self):
        when = self.start_at(30)
        mine = self.book(self.salon_type, when, salon_address_id=self.salon).data['data']['booking_id']
        theirs = self.book(self.salon_type, when, client=self.rival_client, salon_address_id=self.salon).data['data']['booking_id']
        self.assertNotEqual(mine, theirs)

    def test_after_the_lock_has_run_out_or_the_booking_is_paid_a_repeat_is_not_a_duplicate(self):
        when = self.start_at(30)
        first = self.book(self.salon_type, when, salon_address_id=self.salon).data['data']['booking_id']
        Booking.objects.filter(booking_id=first).update(expires_at=timezone.now() - timedelta(minutes=1))
        second = self.book(self.salon_type, when, salon_address_id=self.salon)
        self.assertNotEqual(second.data['data']['booking_id'], first)             # the old lock is gone: a fresh booking
        self.pay_as(self.customer_client, second.data['data']['booking_id'])
        third = self.book(self.salon_type, when, salon_address_id=self.salon)
        self.assertEqual(third.status_code, 400)                                  # the slot is now the customer's own paid booking
        self.assertIn(Constants.double_booking, third.json()['message'])

    def test_a_home_visit_double_tap_with_add_ons_returns_the_same_booking(self):
        from sunndari_apps.artists.models import PackageAddOn
        addon = PackageAddOn().create(artist_id=self.profile.artist_id, name='Hair', price=Decimal('300'), duration_minutes=30,
                                      package_ids=[self.package.package_id])
        when = self.start_at(30)
        first = self.home(when, addon_ids=[addon])
        again = self.home(when, addon_ids=[addon])
        without = self.home(when + timedelta(hours=3))                             # a different time, no add-on
        self.assertEqual(first.data['data']['booking_id'], again.data['data']['booking_id'])
        self.assertNotEqual(without.data['data']['booking_id'], first.data['data']['booking_id'])
        self.assertEqual(first.data['data']['total_amount'], '1800.00')

    def test_the_same_time_with_and_without_an_add_on_are_two_different_bookings(self):
        from sunndari_apps.artists.models import PackageAddOn
        addon = PackageAddOn().create(artist_id=self.profile.artist_id, name='Hair', price=Decimal('300'), duration_minutes=0,
                                      package_ids=[self.package.package_id])
        when = self.start_at(30)
        with_addon = self.home(when, addon_ids=[addon])
        plain = self.home(when)
        self.assertNotEqual(with_addon.data['data']['booking_id'], plain.data['data']['booking_id'])
        self.assertEqual((with_addon.data['data']['total_amount'], plain.data['data']['total_amount']), ('1800.00', '1500.00'))

    def test_retrying_after_a_payment_was_started_but_not_finished_returns_the_same_booking(self):
        when = self.start_at(30)
        first = self.book(self.salon_type, when, salon_address_id=self.salon).data['data']['booking_id']
        self.assertEqual(self.customer_client.post('/customers/payments/initiate/', {'booking_id': first}, format='json').status_code, 201)
        self.assertTrue(Payment.objects.filter(booking_id=first).exists())            # an unfinished attempt exists
        again = self.book(self.salon_type, when, salon_address_id=self.salon)
        self.assertEqual(again.data['data']['booking_id'], first)                      # the customer carries on with the same one

    def test_paying_twice_takes_the_money_once(self):
        booking_id = self.book(self.salon_type, self.start_at(30), salon_address_id=self.salon).data['data']['booking_id']
        first = self.customer_client.post('/customers/payments/initiate/', {'booking_id': booking_id}, format='json')
        again = self.customer_client.post('/customers/payments/initiate/', {'booking_id': booking_id}, format='json')
        self.assertEqual(first.status_code, 201)
        self.assertEqual(again.data['data']['gateway_order_id'], first.data['data']['gateway_order_id'])   # the same open order
        verified = self.capture(self.customer_client, first)
        replay = self.capture(self.customer_client, first)
        self.assertEqual((verified.status_code, replay.status_code), (200, 200))
        self.assertEqual(Payment.objects.filter(booking_id=booking_id, status__name='paid').count(), 1)
        self.assertEqual(self.count(booking_id, 'new_booking_alert'), 1)            # the artist hears about it once

    def test_accepting_twice_confirms_once_and_tells_the_customer_once(self):
        booking_id = self.book(self.salon_type, self.start_at(30), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        accept = lambda: self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(accept().status_code, 200)
        self.assertEqual(accept().status_code, 400)
        self.assertEqual(self.count(booking_id, 'booking_confirmed'), 1)

    def test_cancelling_twice_refunds_once_and_returns_coins_once(self):
        wallet = CustomerWallet.objects.get_or_create(customer_id=self.customer.user_id)[0]
        booking_id = self.book(self.salon_type, self.start_at(48), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        cancel = lambda: self.customer_client.put('/customers/bookings/cancel/', {'booking_id': booking_id, 'reason': 'x'}, format='json')
        self.assertEqual(cancel().status_code, 200)
        refunds_after_first = self.gateway.payment.refund.call_count
        self.assertEqual(cancel().status_code, 400)
        self.assertEqual(self.gateway.payment.refund.call_count, refunds_after_first)    # no second refund
        self.assertEqual(Payment.objects.filter(booking_id=booking_id, status__name='refunded').count(), 1)
        self.assertEqual(self.count(booking_id, 'booking_cancelled'), 1)
        self.assertEqual(self.count(booking_id, 'refund_initiated'), 1)

    def test_the_whole_in_salon_service_with_every_step_repeated(self):
        booking_id = self.book(self.salon_type, self.start_at(30), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        near = running_start(self.start_at(1), 30)
        Booking.objects.filter(booking_id=booking_id).update(booking_date=near.date(), start_time=near.time(), end_time=(near + timedelta(minutes=30)).time())
        put = lambda url, **body: self.artist_client.put(url, {'booking_id': booking_id, **body}, format='json')
        # Start Service twice: the second is refused for a minute and the PIN does not change
        self.assertEqual(put('/artists/bookings/start_pin/request/').status_code, 200)
        pin = Booking.objects.get(booking_id=booking_id).start_service_pin
        self.assertEqual(put('/artists/bookings/start_pin/request/').status_code, 400)
        self.assertEqual(Booking.objects.get(booking_id=booking_id).start_service_pin, pin)
        self.assertEqual(self.count(booking_id, 'start_pin_ready'), 1)
        # the PIN twice: the second finds the service already running
        self.assertEqual(put('/artists/bookings/start_pin/verify/', start_service_pin=pin).status_code, 200)
        self.assertEqual(put('/artists/bookings/start_pin/verify/', start_service_pin=pin).status_code, 400)
        self.assertEqual(self.count(booking_id, 'service_started'), 1)
        # the photo twice: one row, the last picture wins
        self.assertEqual(upload_proof(self.artist_client, booking_id, proof_image_bytes(colour=(255, 0, 0))).status_code, 200)
        self.assertEqual(upload_proof(self.artist_client, booking_id, proof_image_bytes(colour=(0, 0, 255))).status_code, 200)
        self.assertEqual(BookingCompletionProof.objects.filter(booking_id=booking_id).count(), 1)
        # Complete service twice, then the PIN twice
        self.assertEqual(put('/artists/bookings/completion_pin/request/').status_code, 200)
        self.assertEqual(put('/artists/bookings/completion_pin/request/').status_code, 400)
        self.assertEqual(self.count(booking_id, 'completion_pin_ready'), 1)
        completion = Booking.objects.get(booking_id=booking_id).completion_pin
        self.assertEqual(put('/artists/bookings/completion_pin/verify/', completion_pin=completion).status_code, 200)
        self.assertEqual(put('/artists/bookings/completion_pin/verify/', completion_pin=completion).status_code, 400)
        self.assertEqual(self.count(booking_id, 'booking_completed'), 1)
        self.assertEqual(CoinTransaction.objects.filter(booking_id=booking_id, transaction_type='CASHBACK').count(), 1)   # cashback once
        self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'completed')

    def test_salon_actions_repeated(self):
        body = {'name': 'Gomti Studio', 'address_line_1': '1 Road', 'city': 'Lucknow', 'pin_code': '226010', 'latitude': '26.8', 'longitude': '80.9'}
        self.assertEqual(self.artist_client.post('/artists/salon_addresses/create/', body, format='json').status_code, 201)
        self.assertEqual(self.artist_client.post('/artists/salon_addresses/create/', body, format='json').status_code, 400)
        self.assertEqual(ArtistSalonAddress.objects.filter(artist_id=self.profile.artist_id, name='Gomti Studio').count(), 1)
        sid = ArtistSalonAddress.objects.get(artist_id=self.profile.artist_id, name='Gomti Studio').pk
        edit = lambda: self.artist_client.put('/artists/salon_addresses/update/', {'salon_address_id': sid, 'city': 'Kanpur'}, format='json')
        self.assertEqual((edit().status_code, edit().status_code), (200, 200))        # repeating an edit is harmless
        delete = lambda: self.artist_client.delete(f'/artists/salon_addresses/delete/?salon_address_id={sid}')
        self.assertEqual((delete().status_code, delete().status_code), (200, 400))

    def test_a_reschedule_answered_twice_moves_the_booking_once(self):
        booking_id = self.book(self.salon_type, self.start_at(48), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        new_day = self.start_at(72)
        request = self.artist_client.post('/artists/bookings/reschedule/request/', {
            'booking_id': booking_id, 'proposed_date': new_day.strftime('%d-%m-%y'), 'proposed_start_time': new_day.strftime('%H:%M:%S')}, format='json')
        self.assertEqual(request.status_code, 201, request.content)
        respond = lambda: self.customer_client.put('/customers/bookings/reschedule/respond/', {
            'reschedule_id': request.data['data']['reschedule_id'], 'decision': 'accepted'}, format='json')
        self.assertEqual((respond().status_code, respond().status_code), (200, 400))
        self.assertEqual(Booking.objects.get(booking_id=booking_id).booking_date, new_day.date())


# ═════════════════════════════ 3. Two customers paying for adjacent Home Visit slots ═════════════════════════════

class AdjacentSlotsPaymentRaceTest(RealUserBase):

    def setUp(self):
        super().setUp()
        ArtistProfile.objects.filter(pk=self.profile.pk).update(travel_time_before_minutes=30, return_buffer_minutes=30)
        self.profile.refresh_from_db()
        self.base = self.start_at(30).replace(minute=0)                           # an hour on the hour, a day and a bit ahead

    def at(self, hours):
        return self.base + timedelta(hours=hours)

    def initiate(self, client, booking_id):
        return client.post('/customers/payments/initiate/', {'booking_id': booking_id}, format='json')

    def paid_rows(self, booking_id):
        return Payment.objects.filter(booking_id=booking_id, status__name='paid').count()

    def test_back_to_back_home_visits_can_both_be_paid_for(self):
        first = self.home(self.at(0)).data['data']['booking_id']                   # 10:00-10:30 (30-minute package)
        second = self.home(self.at(0) + timedelta(minutes=30), client=self.rival_client).data['data']['booking_id']
        self.assertEqual(self.pay_as(self.customer_client, first).status_code, 200)
        self.assertEqual(self.initiate(self.rival_client, second).status_code, 201)    # straight after: one trip, no clash
        self.assertEqual(self.paid_rows(first), 1)

    def test_overlapping_bookings_the_second_payer_is_turned_away_before_any_money_moves(self):
        first = self.home(self.at(0)).data['data']['booking_id']
        overlapping = self.book(self.salon_type, self.at(0), client=self.rival_client, salon_address_id=self.salon)
        self.pay_as(self.customer_client, first)
        refused = self.initiate(self.rival_client, overlapping.data['data']['booking_id'])
        self.assertEqual(refused.status_code, 400, refused.content)
        self.assertIn(Constants.payment_slot_taken_before_pay, refused.json()['message'])
        self.assertEqual(self.paid_rows(overlapping.data['data']['booking_id']), 0)       # not charged
        # the slot comes back when the first customer cancels, and the second can then pay
        self.customer_client.put('/customers/bookings/cancel/', {'booking_id': first, 'reason': 'x'}, format='json')
        self.assertEqual(self.initiate(self.rival_client, overlapping.data['data']['booking_id']).status_code, 201)

    def test_a_studio_booking_made_before_the_home_visit_was_paid_cannot_then_squeeze_into_its_return_trip(self):
        home = self.home(self.at(0)).data['data']['booking_id']                      # 10:00-10:30, back home by 11:00
        studio = self.book(self.salon_type, self.at(0) + timedelta(minutes=30), client=self.rival_client, salon_address_id=self.salon)
        self.assertEqual(studio.status_code, 201, studio.content)                    # fine while nothing is paid
        self.pay_as(self.customer_client, home)
        refused = self.initiate(self.rival_client, studio.data['data']['booking_id'])
        self.assertEqual(refused.status_code, 400, refused.content)                  # 10:30 is inside the return trip
        self.assertIn(Constants.payment_slot_taken_before_pay, refused.json()['message'])

    def test_a_home_visit_made_before_the_neighbour_was_paid_still_chains_after_it(self):
        neighbour = self.home(self.at(0)).data['data']['booking_id']
        chained = self.home(self.at(0) + timedelta(minutes=30), client=self.rival_client).data['data']['booking_id']
        self.pay_as(self.customer_client, neighbour)
        self.assertEqual(self.initiate(self.rival_client, chained).status_code, 201)

    def test_the_slot_list_shown_to_the_second_customer_follows_the_first_payment(self):
        day = self.at(0).strftime('%d-%m-%y')
        query = {'artist_id': self.profile.artist_id, 'booking_date': day, 'package_id': self.package.package_id, 'location_type_id': self.home_type.location_type_id}
        before = [s['startTime'][:5] for s in self.rival_client.get('/customers/artists/availability/', query).json()['data']['availableSlots']]
        first = self.home(self.at(0)).data['data']['booking_id']
        self.pay_as(self.customer_client, first)
        after = [s['startTime'][:5] for s in self.rival_client.get('/customers/artists/availability/', query).json()['data']['availableSlots']]
        start = self.at(0).strftime('%H:%M')
        self.assertIn(start, before)
        self.assertNotIn(start, after)                                              # the paid slot disappears
        beside = (self.at(0) + timedelta(minutes=30)).strftime('%H:%M')
        self.assertIn(beside, after)                                                # the chain neighbour is still offered

    def test_a_payment_already_in_flight_when_the_other_customers_landed_is_refunded_not_applied(self):
        first = self.home(self.at(0)).data['data']['booking_id']
        overlapping = self.book(self.salon_type, self.at(0), client=self.rival_client, salon_address_id=self.salon).data['data']['booking_id']
        in_flight = self.initiate(self.rival_client, overlapping)                    # the second customer is already at the gateway
        self.assertEqual(in_flight.status_code, 201, in_flight.content)
        self.pay_as(self.customer_client, first)                                     # and the first customer's payment lands first
        landed = self.capture(self.rival_client, in_flight)                           # the second customer's money now arrives
        self.assertEqual(landed.status_code, 400, landed.content)
        self.assertIn('refunded', landed.json()['message'])
        self.assertEqual(self.paid_rows(overlapping), 0)                             # never recorded as a paid booking
        self.assertEqual(Booking.objects.get(booking_id=overlapping).status.name, 'pending')
        self.assertGreaterEqual(self.gateway.payment.refund.call_count, 1)           # and the money is on its way back
        self.assertEqual(self.paid_rows(first), 1)


# ═════════════════════════════ 4. Poking other people's ids ═════════════════════════════

class PokingOtherPeoplesIdsTest(RealUserBase):
    """Two artists, two customers and an admin. Every request that names somebody else's id must be refused, and nothing
    private may appear in an answer or change in the database."""

    SECRET_NOTE = 'PRIVATE-NOTE-OF-FIRST-CUSTOMER'
    SECRET_HOUSE = 'PRIVATE-HOUSE-OF-FIRST-CUSTOMER'

    def setUp(self):
        super().setUp()
        from tests.test_admin_panel import make_admin_client
        self.other_artist_client, _, self.other_profile = make_artist(phone_number='+919800170010')
        self.admin_client, _ = make_admin_client(phone_number='+919800170011')
        self.other_salon = ArtistSalonAddress().create(
            artist_id=self.other_profile.artist_id, name='SECRET-SALON-OF-OTHER-ARTIST', address_line_1='9 Hidden Lane', city='Delhi',
            pin_code='110001', latitude=Decimal('28.6'), longitude=Decimal('77.2'))
        # the first customer's service, in progress, with a photo
        self.home_address = {'address_id': address_for(self.customer_client)['address_id']}
        from sunndari_apps.users.models.customer_address import CustomerAddress
        CustomerAddress.objects.filter(address_id=self.home_address['address_id']).update(address_line_1=self.SECRET_HOUSE)
        when = self.start_at(30)
        self.booking_id = self.book(self.home_type, when, notes=self.SECRET_NOTE, **self.home_address).data['data']['booking_id']
        self.pay(self.booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'confirmed'}, format='json')
        Booking.objects.filter(booking_id=self.booking_id).update(status=type(Booking.objects.get(booking_id=self.booking_id).status).objects.get(name='in_progress'))
        add_proof(self.booking_id)
        self.pending_id = self.book(self.salon_type, self.start_at(60), salon_address_id=self.salon).data['data']['booking_id']
        # live PINs the first customer holds, which nobody else may read
        Booking.objects.filter(booking_id=self.booking_id).update(completion_pin=4321, completion_pin_expiry=timezone.now() + timedelta(hours=3))
        Booking.objects.filter(booking_id=self.pending_id).update(start_service_pin=1234, start_pin_expiry=timezone.now() + timedelta(hours=3))
        # a pending reschedule request on the first customer's booking, for the other customer to try to answer
        Booking.objects.filter(booking_id=self.pending_id).update(status=type(Booking.objects.get(booking_id=self.booking_id).status).objects.get(name='confirmed'))
        later = self.start_at(90)
        self.reschedule_id = BookingReschedule.objects.create(
            booking_id=self.pending_id, requested_by_id=self.artist_user.user_id, previous_date=self.start_at(60).date(),
            previous_start_time=self.start_at(60).time(), previous_end_time=(self.start_at(60) + timedelta(minutes=30)).time(),
            proposed_date=later.date(), proposed_start_time=later.time(), proposed_end_time=(later + timedelta(minutes=30)).time(),
            status='pending', expires_at=timezone.now() + timedelta(hours=20)).reschedule_id

    def snapshot(self):
        booking = Booking.objects.get(booking_id=self.booking_id)
        return (booking.status.name, booking.notes, Booking.objects.get(booking_id=self.pending_id).status.name, ArtistSalonAddress.objects.filter(is_active=True).count(),
                BookingCompletionProof.objects.count(), Payment.objects.count())

    def leaked(self, response):
        body = response.content.decode(errors='ignore') if not getattr(response, 'streaming', False) else b''.join(response.streaming_content).decode(errors='ignore')
        return any(secret in body for secret in (self.SECRET_NOTE, self.SECRET_HOUSE, 'SECRET-SALON-OF-OTHER-ARTIST', '9 Hidden Lane', 'RIFF', '"startServicePin"', '"completionPin"'))

    def probes(self):
        b, p = self.booking_id, self.pending_id
        other_artist, stranger, admin = self.other_artist_client, self.rival_client, self.admin_client
        return [
            # an artist reaching another artist's booking
            ('artist reads a booking that is not theirs', other_artist, 'get', '/artists/bookings/get/', {'booking_id': b}),
            ('artist opens another artist\'s completion photo', other_artist, 'get', '/artists/bookings/completion_proof/file/', {'booking_id': b}),
            ('artist uploads a photo to another artist\'s booking', other_artist, 'put', '/artists/bookings/completion_proof/upload/', {'booking_id': b}),
            ('artist starts another artist\'s service', other_artist, 'put', '/artists/bookings/start_pin/request/', {'booking_id': p}),
            ('artist answers a customer\'s reschedule', other_artist, 'put', '/customers/bookings/reschedule/respond/', {'reschedule_id': self.reschedule_id, 'decision': 'accepted'}),
            ('artist completes another artist\'s service', other_artist, 'put', '/artists/bookings/completion_pin/request/', {'booking_id': b}),
            ('artist cancels another artist\'s confirmed booking', other_artist, 'put', '/artists/bookings/update_status/', {'booking_id': p, 'status': 'cancelled'}),
            ('artist cancels another artist\'s booking', other_artist, 'put', '/artists/bookings/update_status/', {'booking_id': b, 'status': 'cancelled'}),
            ('artist proposes a new time for another artist\'s booking', other_artist, 'post', '/artists/bookings/reschedule/request/', {'booking_id': b, 'proposed_date': '01-01-30', 'proposed_start_time': '10:00:00'}),
            # an artist reaching another artist's salons
            ('artist edits another artist\'s salon', other_artist, 'put', '/artists/salon_addresses/update/', {'salon_address_id': self.salon, 'name': 'Hijacked'}),
            ('artist deletes another artist\'s salon', other_artist, 'delete', f'/artists/salon_addresses/delete/?salon_address_id={self.salon}', None),
            ('artist edits a salon of the other artist from this side', self.artist_client, 'put', '/artists/salon_addresses/update/', {'salon_address_id': self.other_salon, 'name': 'Hijacked'}),
            ('artist deletes a salon of the other artist from this side', self.artist_client, 'delete', f'/artists/salon_addresses/delete/?salon_address_id={self.other_salon}', None),
            # a customer reaching another customer's booking
            ('customer reads a booking that is not theirs', stranger, 'get', '/customers/bookings/get/', {'booking_id': b}),
            ('customer opens another customer\'s completion photo', stranger, 'get', '/customers/bookings/completion_proof/file/', {'booking_id': b}),
            ('customer reads another customer\'s start PIN', stranger, 'get', '/customers/bookings/start_pin/', {'booking_id': p}),
            ('customer reads another customer\'s completion PIN', stranger, 'get', '/customers/bookings/completion_pin/', {'booking_id': b}),
            ('customer cancels another customer\'s booking', stranger, 'put', '/customers/bookings/cancel/', {'booking_id': p}),
            ('customer pays for another customer\'s booking', stranger, 'post', '/customers/payments/initiate/', {'booking_id': p}),
            ('customer answers another customer\'s reschedule', stranger, 'put', '/customers/bookings/reschedule/respond/', {'reschedule_id': self.reschedule_id, 'decision': 'accepted'}),
            # wrong role on the other side's routes
            ('customer opens a completion photo on the artist route', self.customer_client, 'get', '/artists/bookings/completion_proof/file/', {'booking_id': b}),
            ('artist opens a completion photo on the customer route', self.artist_client, 'get', '/customers/bookings/completion_proof/file/', {'booking_id': b}),
            ('customer uploads a completion photo', self.customer_client, 'put', '/artists/bookings/completion_proof/upload/', {'booking_id': b}),
            ('customer lists salon addresses', self.customer_client, 'get', '/artists/salon_addresses/get_all/', {}),
            ('customer reads the artist slot list', self.customer_client, 'get', '/artists/availability/slots/', {'booking_date': '01-01-30'}),
            # admin has no special reach into customer photos
            ('admin opens a completion photo on the customer route', admin, 'get', '/customers/bookings/completion_proof/file/', {'booking_id': b}),
            ('admin opens a completion photo on the artist route', admin, 'get', '/artists/bookings/completion_proof/file/', {'booking_id': b}),
        ]

    def test_every_request_naming_someone_elses_id_is_refused_and_leaks_nothing(self):
        before = self.snapshot()
        problems = []
        for label, client, method, url, body in self.probes():
            if method == 'get':
                response = client.get(url, body or {})
            elif method == 'delete':
                response = client.delete(url)
            else:
                response = getattr(client, method)(url, body or {}, format='json' if 'proof/upload' not in url else 'multipart')
            if response.status_code < 400 or self.leaked(response):
                problems.append(f'{label}: HTTP {response.status_code}')
        self.assertEqual(problems, [], '\n' + '\n'.join(problems))
        self.assertEqual(self.snapshot(), before, 'a refused request changed something')

    def test_the_salon_and_slot_lists_only_ever_show_the_callers_own_data(self):
        mine = self.artist_client.get('/artists/salon_addresses/get_all/', {'artist_id': self.other_profile.artist_id}).json()['data']
        self.assertEqual([row['salon_address_id'] for row in mine], [self.salon])             # an artist_id in the query changes nothing
        theirs = self.other_artist_client.get('/artists/salon_addresses/get_all/').json()['data']
        self.assertEqual([row['salon_address_id'] for row in theirs], [self.other_salon])
        slots = self.other_artist_client.get('/artists/availability/slots/', {'booking_date': self.start_at(30).strftime('%d-%m-%y'), 'artist_id': self.profile.artist_id}).json()['data']
        self.assertEqual(slots['artistId'], self.other_profile.artist_id)

    def test_booking_lists_never_include_another_persons_bookings(self):
        stranger_rows = self.rival_client.get('/customers/bookings/get_all/').json()['data']['data']
        self.assertEqual(stranger_rows, [])
        other_rows = self.other_artist_client.get('/artists/bookings/get_all/').json()['data']['data']
        self.assertEqual(other_rows, [])

    def test_the_owner_can_read_their_own_pins_so_the_probe_above_is_meaningful(self):
        self.assertEqual(self.customer_client.get('/customers/bookings/start_pin/', {'booking_id': self.pending_id}).json()['data']['startServicePin'], 1234)
        self.assertEqual(self.customer_client.get('/customers/bookings/completion_pin/', {'booking_id': self.booking_id}).json()['data']['completionPin'], 4321)

    def test_the_owners_still_can_do_everything_the_strangers_could_not(self):
        self.assertEqual(self.customer_client.get('/customers/bookings/completion_proof/file/', {'booking_id': self.booking_id}).status_code, 200)
        self.assertEqual(self.artist_client.get('/artists/bookings/completion_proof/file/', {'booking_id': self.booking_id}).status_code, 200)
        self.assertEqual(self.customer_client.get('/customers/bookings/get/', {'booking_id': self.booking_id}).status_code, 200)

    def test_nothing_works_without_logging_in(self):
        anonymous = APIClient()
        for label, client, method, url, body in self.probes():
            if method == 'get':
                response = anonymous.get(url, body or {})
            elif method == 'delete':
                response = anonymous.delete(url)
            else:
                response = getattr(anonymous, method)(url, body or {}, format='json')
            self.assertEqual(response.status_code, 401, label)

    def test_garbage_tokens_are_refused_everywhere(self):
        for token in ('Bearer garbage', 'Bearer ' + 'a' * 3000, 'Basic abc', 'Bearer null'):
            client = APIClient()
            client.credentials(HTTP_AUTHORIZATION=token)
            for url in ('/customers/bookings/get_all/', '/artists/bookings/get_all/', '/artists/salon_addresses/get_all/'):
                self.assertIn(client.get(url).status_code, (401, 403), (token[:20], url))


# ═════════════════════════════ 5. The app is older than the server ═════════════════════════════

class AppOlderThanServerTest(RealUserBase):

    def start_service(self, booking_id):
        Booking.objects.filter(booking_id=booking_id).update(
            status=type(Booking.objects.get(booking_id=booking_id).status).objects.get(name='in_progress'))

    # -- a reschedule agreed before the 30-minute rule ----------------------------------------------------------
    def test_a_reschedule_both_sides_agreed_to_before_the_grid_rule_can_still_be_accepted(self):
        booking_id = self.book(self.salon_type, self.start_at(48), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        when = self.start_at(72).replace(minute=15)                                # a 10:15 start, legal before the grid rule
        legacy = BookingReschedule.objects.create(
            booking_id=booking_id, requested_by_id=self.artist_user.user_id, previous_date=self.start_at(48).date(),
            previous_start_time=self.start_at(48).time(), previous_end_time=(self.start_at(48) + timedelta(minutes=30)).time(),
            proposed_date=when.date(), proposed_start_time=when.time(), proposed_end_time=(when + timedelta(minutes=30)).time(),
            status='pending', expires_at=timezone.now() + timedelta(hours=20))
        response = self.customer_client.put('/customers/bookings/reschedule/respond/', {'reschedule_id': legacy.reschedule_id, 'decision': 'accepted'}, format='json')
        self.assertEqual(response.status_code, 200, response.content)
        moved = Booking.objects.get(booking_id=booking_id)
        self.assertEqual((moved.booking_date, moved.start_time.minute), (when.date(), 15))

    def test_but_a_new_request_for_an_off_grid_time_is_still_refused(self):
        booking_id = self.book(self.salon_type, self.start_at(48), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        when = self.start_at(72).replace(minute=15)
        response = self.artist_client.post('/artists/bookings/reschedule/request/', {
            'booking_id': booking_id, 'proposed_date': when.strftime('%d-%m-%y'), 'proposed_start_time': when.strftime('%H:%M:%S')}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.slot_not_on_grid, response.json()['message'])

    def test_accepting_an_old_reschedule_still_refuses_a_time_that_clashes(self):
        booking_id = self.book(self.salon_type, self.start_at(48), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        other = self.book(self.salon_type, self.start_at(72), client=self.rival_client, salon_address_id=self.salon).data['data']['booking_id']
        self.pay_as(self.rival_client, other)
        when = self.start_at(72).replace(minute=15)                               # lands inside the other customer's paid slot
        legacy = BookingReschedule.objects.create(
            booking_id=booking_id, requested_by_id=self.artist_user.user_id, previous_date=self.start_at(48).date(),
            previous_start_time=self.start_at(48).time(), previous_end_time=(self.start_at(48) + timedelta(minutes=30)).time(),
            proposed_date=when.date(), proposed_start_time=when.time(), proposed_end_time=(when + timedelta(minutes=30)).time(),
            status='pending', expires_at=timezone.now() + timedelta(hours=20))
        response = self.customer_client.put('/customers/bookings/reschedule/respond/', {'reschedule_id': legacy.reschedule_id, 'decision': 'accepted'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.double_booking, response.json()['message'])

    # -- a service that is half-way when the photo rule arrives -----------------------------------------------------
    def in_progress_with_a_pin(self):
        booking_id = self.book(self.salon_type, self.start_at(30), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        self.start_service(booking_id)
        Booking.objects.filter(booking_id=booking_id).update(completion_pin=4321, completion_pin_expiry=timezone.now() + timedelta(hours=3))
        return booking_id

    def test_with_the_photo_rule_on_an_artist_on_the_old_app_cannot_complete_but_can_once_the_photo_is_added(self):
        booking_id = self.in_progress_with_a_pin()
        refused = self.artist_client.put('/artists/bookings/completion_pin/verify/', {'booking_id': booking_id, 'completion_pin': 4321}, format='json')
        self.assertEqual(refused.status_code, 400)
        self.assertIn(Constants.completion_proof_required, refused.json()['message'])
        add_proof(booking_id)
        done = self.artist_client.put('/artists/bookings/completion_pin/verify/', {'booking_id': booking_id, 'completion_pin': 4321}, format='json')
        self.assertEqual(done.status_code, 200, done.content)

    def test_the_rollout_switch_lets_the_old_app_finish_bookings_until_the_new_app_is_out(self):
        from unittest.mock import patch
        booking_id = self.in_progress_with_a_pin()
        with patch.object(Configurations, 'completion_proof_required', False):
            done = self.artist_client.put('/artists/bookings/completion_pin/verify/', {'booking_id': booking_id, 'completion_pin': 4321}, format='json')
            self.assertEqual(done.status_code, 200, done.content)
            self.assertEqual(Booking.objects.get(booking_id=booking_id).status.name, 'completed')
            self.assertFalse(BookingCompletionProof.exists_for(booking_id))
        second = self.in_progress_with_a_pin()
        with patch.object(Configurations, 'completion_proof_required', False):
            self.assertEqual(self.artist_client.put('/artists/bookings/completion_pin/request/', {'booking_id': second}, format='json').status_code, 200)

    def test_with_the_switch_off_the_new_app_can_still_upload_a_photo_and_it_is_kept(self):
        from unittest.mock import patch
        booking_id = self.in_progress_with_a_pin()
        with patch.object(Configurations, 'completion_proof_required', False):
            self.assertEqual(upload_proof(self.artist_client, booking_id).status_code, 200)
        self.assertTrue(BookingCompletionProof.exists_for(booking_id))

    def test_the_photo_rule_is_on_unless_someone_switches_it_off(self):
        self.assertTrue(Configurations.completion_proof_required)

    # -- an In-Salon booking made through an old customer app, and an old artist app ----------------------------------
    def test_an_old_customer_app_booking_in_salon_with_only_a_home_address_is_told_what_to_do(self):
        response = self.book(self.salon_type, self.start_at(30), **address_for(self.customer_client))
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.salon_address_required, response.json()['message'])

    def test_an_old_artist_app_pressing_on_my_way_for_an_in_salon_booking_gets_a_clear_message_and_nothing_changes(self):
        booking_id = self.book(self.salon_type, self.start_at(30), salon_address_id=self.salon).data['data']['booking_id']
        self.pay(booking_id)
        self.artist_client.put('/artists/bookings/update_status/', {'booking_id': booking_id, 'status': 'confirmed'}, format='json')
        near = running_start(self.start_at(1), 30)
        Booking.objects.filter(booking_id=booking_id).update(booking_date=near.date(), start_time=near.time(), end_time=(near + timedelta(minutes=30)).time())
        response = self.artist_client.put('/artists/bookings/on_my_way/', {'booking_id': booking_id}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertIn(Constants.in_salon_no_travel_steps, response.json()['message'])
        booking = Booking.objects.get(booking_id=booking_id)
        self.assertEqual((booking.status.name, booking.on_my_way_at), ('confirmed', None))
        self.assertEqual(self.artist_client.put('/artists/bookings/start_pin/request/', {'booking_id': booking_id}, format='json').status_code, 200)   # and the way forward works

    # -- old data -------------------------------------------------------------------------------------------------
    def test_a_booking_made_before_the_grid_with_an_off_grid_time_can_still_be_run_to_completion(self):
        legacy = make_booking(self.customer, self.profile, self.package, self.home_type, self.start_at(30).date(), '10:07', '11:07', status_name='confirmed')
        Booking.objects.filter(booking_id=legacy.booking_id).update(travel_minutes_before=None, return_buffer_minutes=None)
        from tests.booking_paid import pay_booking
        pay_booking(legacy.booking_id)
        near = running_start(self.start_at(1), 67)
        Booking.objects.filter(booking_id=legacy.booking_id).update(booking_date=near.date(), start_time=near.time().replace(minute=7), end_time=(near + timedelta(minutes=67)).time().replace(minute=7))
        put = lambda url, **body: self.artist_client.put(url, {'booking_id': legacy.booking_id, **body}, format='json')
        self.assertEqual(put('/artists/bookings/on_my_way/').status_code, 200)
        self.assertEqual(put('/artists/bookings/arrived/').status_code, 200)
        pin = Booking.objects.get(booking_id=legacy.booking_id).start_service_pin
        self.assertEqual(put('/artists/bookings/start_pin/verify/', start_service_pin=pin).status_code, 200)
        self.assertEqual(upload_proof(self.artist_client, legacy.booking_id).status_code, 200)
        self.assertEqual(put('/artists/bookings/completion_pin/request/').status_code, 200)
        completion = Booking.objects.get(booking_id=legacy.booking_id).completion_pin
        self.assertEqual(put('/artists/bookings/completion_pin/verify/', completion_pin=completion).status_code, 200)

    def test_an_off_grid_legacy_booking_still_blocks_the_slots_it_overlaps(self):
        day = self.start_at(30).date()
        legacy = make_booking(self.customer, self.profile, self.package, self.salon_type, day, '10:07', '10:37', status_name='confirmed')
        from tests.booking_paid import pay_booking
        pay_booking(legacy.booking_id)
        query = {'artist_id': self.profile.artist_id, 'booking_date': day.strftime('%d-%m-%y'), 'package_id': self.package.package_id}
        starts = [s['startTime'][:5] for s in self.rival_client.get('/customers/artists/availability/', query).json()['data']['availableSlots']]
        self.assertNotIn('10:00', starts)                                          # 10:00-10:30 overlaps 10:07-10:37
        self.assertNotIn('10:30', starts)                                          # 10:30-11:00 overlaps it too
        self.assertIn('11:00', starts)
        at_ten_thirty = self.start_at(30).replace(hour=10, minute=30, second=0, microsecond=0)
        refused = self.book(self.salon_type, at_ten_thirty, client=self.rival_client, salon_address_id=self.salon)
        self.assertEqual(refused.status_code, 400)
        self.assertIn(Constants.double_booking, refused.json()['message'])

    def test_older_items_and_profiles_read_fine_with_the_new_fields_missing(self):
        ArtistProfile.objects.filter(pk=self.profile.pk).update(profile_types='', experience_range=None, profile_type='freelance')
        data = self.artist_client.get('/artists/profile/get/').json()['data']
        self.assertEqual((data['profileType'], data['profileTypes'], data['experienceRange']), ('freelance', [], None))
        old = make_booking(self.customer, self.profile, self.package, self.salon_type, self.start_at(30).date(), '09:00', '09:30', status_name='completed')
        view = self.customer_client.get('/customers/bookings/get/', {'booking_id': old.booking_id}).json()['data']
        self.assertEqual((view['salonAddress'], view['completionProof'], view['paymentStatus']), (None, None, 'unpaid'))
