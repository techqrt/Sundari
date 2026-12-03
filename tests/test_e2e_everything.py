"""One artist and three customers live through everything built in this round, in one story, through the real endpoints only
(Razorpay and Firebase are the only things faked). The test also fails on any unexpected ERROR log, so a swallowed exception
cannot hide behind a green run.

  the artist sets up   experience range, both work types, profile photo, two salons, portfolio image and video, buffers
  customers look       the artist page, the server's slot list (30-minute grid), the salons with coordinates
  bookings             an In-Salon booking, three back-to-back Home Visits (one trip), a double tap, off-grid and clashing refusals
  money                payments through the real initiate/verify endpoints, a cancel with refund, cashback on completion
  the service          In-Salon: Start Service, PIN, completion photo, Complete service, PIN; Home Visit: on my way, arrived, PINs
  what everyone sees   salon snapshot unchanged after the artist edits and deletes it, status label, completion photo
"""
import io
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, ArtistSalonAddress, Portfolio
from sunndari_apps.customers.models import Booking
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.payments.models import Payment
from sunndari_apps.wallet.models import CoinTransaction, CustomerWallet
from tests.booking_time import running_start
from tests.booking_address import address_for
from tests.booking_proof import proof_image_bytes, upload_proof
from tests.portfolio_approval import approve_portfolio
from tests.test_artists import make_image_bytes
from tests.test_customers import make_customer
from tests.test_e2e_salon_lifecycle import SalonLifecycleBase

COMBINED = 'Completed and Payment Received'


class EverythingTest(SalonLifecycleBase):

    def setUp(self):
        super().setUp()
        self.second_client, self.second = make_customer(phone_number='+919800180001')
        self.third_client, self.third = make_customer(phone_number='+919800180002')

    # ------------------------------------------------------------------------------------------------------ helpers
    def pay_as(self, client, booking_id):
        init = client.post('/customers/payments/initiate/', {'booking_id': booking_id}, format='json')
        self.assertEqual(init.status_code, 201, init.content)
        order_id, paise = init.data['data']['gateway_order_id'], init.data['data']['amount']
        self.gateway.payment.fetch.return_value = {'id': f'pay_{order_id}', 'order_id': order_id, 'status': 'captured', 'amount': paise}
        self.gateway.order.fetch.return_value = {'id': order_id, 'amount': paise, 'amount_paid': paise, 'amount_due': 0, 'currency': 'INR', 'status': 'paid'}
        verified = client.post('/customers/payments/verify/', {
            'razorpay_order_id': order_id, 'razorpay_payment_id': f'pay_{order_id}', 'razorpay_signature': 'ok'}, format='json')
        self.assertEqual(verified.status_code, 200, verified.content)

    def put(self, url, booking_id, **body):
        return self.artist_client.put(url, {'booking_id': booking_id, **body}, format='json')

    def accept(self, booking_id):
        self.assertEqual(self.put('/artists/bookings/update_status/', booking_id, status='confirmed').status_code, 200)

    def bring_to_now(self, booking_id, minutes_long):
        near = running_start(self.start_at(1), minutes_long)
        Booking.objects.filter(booking_id=booking_id).update(
            booking_date=near.date(), start_time=near.time(), end_time=(near + timedelta(minutes=minutes_long)).time())

    def finish_with_photo(self, booking_id, client):
        self.assertEqual(self.put('/artists/bookings/completion_pin/request/', booking_id).status_code, 400)       # not without the photo
        self.assertEqual(upload_proof(self.artist_client, booking_id).status_code, 200)
        self.assertEqual(self.put('/artists/bookings/completion_pin/request/', booking_id).status_code, 200)
        pin = client.get('/customers/bookings/completion_pin/', {'booking_id': booking_id}).data['data']['completionPin']
        self.assertEqual(self.put('/artists/bookings/completion_pin/verify/', booking_id, completion_pin=pin).status_code, 200)

    def customer_sees(self, client, booking_id):
        response = client.get('/customers/bookings/get/', {'booking_id': booking_id})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()['data']

    # ------------------------------------------------------------------------------------------------------ the story
    def test_a_whole_working_day_on_the_platform(self):
        # ══ 1. the artist sets up ══════════════════════════════════════════════════════════════════════════════
        self.assertEqual(self.artist_client.put('/artists/profile/update/', {
            'experience_range': '3-5', 'profile_types': ['studio', 'freelance'], 'bio': 'Bridal makeup',
            'travel_time_before_minutes': 30, 'return_buffer_minutes': 30}, format='json').status_code, 200)
        big_photo = io.BytesIO()
        Image.new('RGB', (4000, 3000), (200, 120, 90)).save(big_photo, format='JPEG', quality=95)
        photo = self.artist_client.put('/artists/profile/photo/upload/', {
            'profile_photo': SimpleUploadedFile('me.jpg', big_photo.getvalue(), content_type='image/jpeg')}, format='multipart')
        self.assertEqual(photo.status_code, 200, photo.content)
        self.assertTrue(ArtistProfile.objects.get(pk=self.profile.pk).profile_photo.name.endswith('.webp'))
        gomti = self.add_salon('Gomti Nagar Studio', address_line_2='Near Metro Pillar 120')
        hazrat = self.add_salon('Hazratganj Studio', latitude='26.85', longitude='80.94')
        for media, name, data, kind in (('image', 'work.jpg', make_image_bytes('JPEG'), 'image/jpeg'),
                                        ('video', 'clip.mp4', b'\x00\x00\x00\x18ftypmp42' + b'\x00' * 300, 'video/mp4')):
            created = self.artist_client.post('/artists/portfolio/create/', {
                'media_type': media, 'sub_category_id': self.package.sub_category_id, 'file': SimpleUploadedFile(name, data, content_type=kind)}, format='multipart')
            self.assertEqual(created.status_code, 201, created.content)
            self.assertEqual(created.json()['data']['processing_status'], 'ready')

        # ══ 2. a customer looks at the artist ═══════════════════════════════════════════════════════════════
        unreviewed = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id}).json()['data']
        self.assertEqual(unreviewed['portfolio'], [])                       # nothing until an admin approves it
        approve_portfolio(artist=self.profile)
        page = self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id}).json()['data']
        self.assertEqual((page['profile']['experienceRange'], page['profile']['profileTypes']), ('3-5', ['studio', 'freelance']))
        self.assertEqual([s['salonAddressId'] for s in page['salonAddresses']], [gomti, hazrat])
        self.assertEqual(len(page['portfolio']), 2)
        day = self.start_at(30)
        query = {'artist_id': self.profile.artist_id, 'booking_date': day.strftime('%d-%m-%y'), 'package_id': self.package.package_id}
        slots = self.customer_client.get('/customers/artists/availability/', query).json()['data']
        self.assertEqual(slots['slotIntervalMinutes'], 30)
        self.assertTrue(all(s['startTime'][3:5] in ('00', '30') for s in slots['availableSlots']))
        artist_slots = self.artist_client.get('/artists/availability/slots/', {k: v for k, v in query.items() if k != 'artist_id'}).json()['data']
        self.assertEqual(slots['availableSlots'], artist_slots['availableSlots'])          # both apps agree

        # ══ 3. bookings ═══════════════════════════════════════════════════════════════════════════════════════
        in_salon_at = day.replace(hour=10, minute=0, second=0, microsecond=0)
        in_salon = self.book(self.salon_type, in_salon_at, salon_address_id=gomti)
        self.assertEqual((in_salon.status_code, in_salon.data['data']['travel_fee']), (201, '0.00'))
        in_salon_id = in_salon.data['data']['booking_id']
        again = self.book(self.salon_type, in_salon_at, salon_address_id=gomti)
        self.assertEqual(again.data['data']['booking_id'], in_salon_id)                    # a double tap is the same booking
        self.assertEqual(self.book(self.salon_type, in_salon_at.replace(minute=15), salon_address_id=gomti).status_code, 400)   # off the grid
        self.assertEqual(self.book(self.salon_type, in_salon_at).status_code, 400)           # no salon chosen, none picked for them
        self.assertEqual(self.book(self.home_type, in_salon_at + timedelta(hours=1), salon_address_id=gomti, **address_for(self.customer_client)).status_code, 400)
        self.pay_as(self.customer_client, in_salon_id)
        self.assertEqual(Notification.objects.filter(booking_id=in_salon_id, type='new_booking_alert', user_id=self.artist_user.user_id).count(), 1)
        rival = self.book(self.salon_type, in_salon_at, client=self.third_client, salon_address_id=gomti)
        self.assertEqual(rival.status_code, 400)                                           # the slot is taken
        self.assertIn(Constants.double_booking, rival.json()['message'])

        chain = []
        for hour in (14, 15, 16):                                                           # three back-to-back Home Visits: one trip
            made = self.book(self.home_type, day.replace(hour=hour, minute=0, second=0, microsecond=0), client=self.second_client, **address_for(self.second_client))
            self.assertEqual(made.status_code, 201, made.content)
            self.pay_as(self.second_client, made.data['data']['booking_id'])
            chain.append(made.data['data']['booking_id'])
        ranges = self.customer_client.get('/customers/artists/availability/', {**query, 'package_id': self.package.package_id,
                                                                                 'location_type_id': self.home_type.location_type_id}).json()['data']
        self.assertIn(('13:30:00', '17:00:00'), [(r['startTime'], r['endTime']) for r in ranges['blockedRanges']])   # 30 before the first, 30 after the last
        self.assertEqual(self.book(self.salon_type, day.replace(hour=14, minute=30, second=0, microsecond=0), client=self.third_client, salon_address_id=hazrat).status_code, 400)

        cancelled = self.book(self.salon_type, day.replace(hour=19, minute=0, second=0, microsecond=0), client=self.third_client, salon_address_id=hazrat).data['data']['booking_id']
        self.pay_as(self.third_client, cancelled)
        refunds_before = self.gateway.payment.refund.call_count
        self.assertEqual(self.third_client.put('/customers/bookings/cancel/', {'booking_id': cancelled, 'reason': 'Change of plans'}, format='json').status_code, 200)
        self.assertEqual(self.gateway.payment.refund.call_count, refunds_before + 1)
        view = self.customer_sees(self.third_client, cancelled)
        self.assertEqual((view['statusLabel'], view['paymentStatus'], view['salonAddress']['name']), ('Cancelled', 'refunded', 'Hazratganj Studio'))

        # ══ 4. the artist accepts and the artist edits the salon underneath ═══════════════════════════════════
        for booking_id in [in_salon_id] + chain:
            self.accept(booking_id)
        snapshot = self.customer_sees(self.customer_client, in_salon_id)['salonAddress']
        self.assertEqual((snapshot['name'], snapshot['latitude']), ('Gomti Nagar Studio', 26.846694))
        self.artist_client.put('/artists/salon_addresses/update/', {'salon_address_id': gomti, 'name': 'Renamed', 'city': 'Kanpur', 'latitude': '1.5'}, format='json')
        self.artist_client.delete(f'/artists/salon_addresses/delete/?salon_address_id={gomti}')
        self.assertEqual(self.customer_sees(self.customer_client, in_salon_id)['salonAddress'], snapshot)   # the booking keeps what the customer saw
        self.assertEqual([s['salonAddressId'] for s in self.customer_client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id}).json()['data']['salonAddresses']], [hazrat])

        # ══ 5. the In-Salon service: Start Service, PIN, photo, Complete service, PIN ═════════════════════════
        self.bring_to_now(in_salon_id, 30)
        self.assertEqual(self.put('/artists/bookings/on_my_way/', in_salon_id).status_code, 400)             # there is no On My Way
        self.assertEqual(self.put('/artists/bookings/arrived/', in_salon_id).status_code, 400)
        self.assertEqual(self.put('/artists/bookings/start_pin/request/', in_salon_id).status_code, 200)
        start_pin = self.customer_client.get('/customers/bookings/start_pin/', {'booking_id': in_salon_id}).data['data']['startServicePin']
        self.assertEqual(self.put('/artists/bookings/start_pin/verify/', in_salon_id, start_service_pin=start_pin).status_code, 200)
        self.assertEqual(self.customer_sees(self.customer_client, in_salon_id)['statusLabel'], 'In Progress')
        self.finish_with_photo(in_salon_id, self.customer_client)
        done = self.customer_sees(self.customer_client, in_salon_id)
        self.assertEqual((done['statusLabel'], done['paymentStatus']), (COMBINED, 'paid'))
        self.assertIsNotNone(done['completionProof'])
        self.assertEqual(self.customer_client.get(done['completionProof']['url']).status_code, 200)          # the customer can open it
        self.assertEqual(self.third_client.get(done['completionProof']['url']).status_code, 400)             # nobody else can
        self.assertEqual(CoinTransaction.objects.filter(booking_id=in_salon_id, transaction_type='CASHBACK').count(), 1)

        # ══ 6. the Home Visits, one by one: on my way, arrived, PIN, photo, PIN ═══════════════════════════════
        for booking_id in chain:
            self.bring_to_now(booking_id, 60)
            self.assertEqual(self.put('/artists/bookings/start_pin/request/', booking_id).status_code, 400)      # only In-Salon starts that way
            self.assertEqual(self.put('/artists/bookings/on_my_way/', booking_id).status_code, 200)
            self.assertEqual(self.put('/artists/bookings/arrived/', booking_id).status_code, 200)
            pin = self.second_client.get('/customers/bookings/start_pin/', {'booking_id': booking_id}).data['data']['startServicePin']
            self.assertEqual(self.put('/artists/bookings/start_pin/verify/', booking_id, start_service_pin=pin).status_code, 200)
            self.finish_with_photo(booking_id, self.second_client)
            view = self.customer_sees(self.second_client, booking_id)
            self.assertEqual((view['statusLabel'], view['salonAddress'], view['address']['city']), (COMBINED, None, 'Gurugram'))

        # ══ 7. the books balance ═════════════════════════════════════════════════════════════════════════════
        self.assertEqual(Booking.objects.filter(status__name='completed').count(), 4)
        self.assertEqual(Payment.objects.filter(status__name='paid').count(), 4)
        self.assertEqual(Payment.objects.filter(status__name='refunded').count(), 1)
        self.assertEqual(CustomerWallet.objects.get(customer_id=self.customer.user_id).balance_coins, 15)
        self.assertEqual(Portfolio.objects.count(), 2)
        self.assertEqual(ArtistSalonAddress.objects.filter(is_active=True).count(), 1)
        for booking_id in [in_salon_id] + chain:
            self.assertEqual(Notification.objects.filter(booking_id=booking_id, type='booking_completed').count(), 1, booking_id)
        mine = self.artist_client.get('/artists/bookings/get_all/').json()['data']['data']
        completed = [row for row in mine if row['statusLabel'] == COMBINED]
        self.assertEqual(len(completed), 4)
        self.assertTrue(all(row['completionProof'] for row in completed))
