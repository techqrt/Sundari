from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari_apps.authentication.models import User
from tests.booking_proof import add_proof, upload_proof
from tests.booking_address import address_for
from tests.booking_paid import pay_response
from sunndari_apps.authentication.utils import generate_jwt_token
from sunndari_apps.artists.models import (
    ArtistProfile, PricingPackage, ArtistLocationPreference, ArtistAvailabilitySchedule, ArtistServiceArea,
)
from sunndari_apps.core.models import (
    ServiceCategory, ServiceSubCategory, LocationType, ApprovalStatus, BookingStatus, PaymentStatus,
)
from sunndari_apps.users.models.customer_address import CustomerAddress
from sunndari_apps.customers.models import Booking, Review
from sunndari_apps.payments.models import Payment
from sunndari_apps.notifications.models.notification import Notification
from sunndari.constants import Constants

IST = ZoneInfo('Asia/Kolkata')


# ─── Helpers ──────────────────────────────────────────────────────────────────

def make_user(phone_number, role, name='Test User'):
    return User.objects.create(phone_number=phone_number, role=role, name=name)


def make_client(user):
    token = generate_jwt_token(user)
    user.access_token = token
    user.save()
    client = APIClient()
    client.credentials(HTTP_AUTHORIZATION=f'Bearer {token}')
    return client


def make_customer(phone_number='+919000000100', name='Test Customer'):
    user = make_user(phone_number, 'customer', name)
    return make_client(user), user


def make_artist(phone_number='+919000000200', name='Test Artist', approved=True):
    ApprovalStatus.objects.get_or_create(name='pending', defaults={'description': 'Pending'})
    user = make_user(phone_number, 'artist', name)
    ArtistProfile.create_for_user(user_id=user.user_id)
    profile = ArtistProfile.objects.get(user_id=user.user_id)
    if approved:
        approved_status, _ = ApprovalStatus.objects.get_or_create(name='approved', defaults={'description': 'Approved'})
        profile.approval_status = approved_status
        # An approved artist here is a live one: customers can see and book them. A newly registered artist starts
        # with bookings OFF (see ArtistProfile.create_for_user) and must have settled the registration fee (or be
        # exempt) to be visible, so say both explicitly.
        profile.is_accepting_bookings = True
        profile.registration_fee_exempt = True
        profile.save()
    return make_client(user), user, profile


def make_category(name='Bridal Makeup'):
    category, _ = ServiceCategory.objects.get_or_create(name=name)
    return category


def make_sub_category(category=None, name='Full Bridal Makeup'):
    if category is None:
        category = make_category()
    sub_category, _ = ServiceSubCategory.objects.get_or_create(category=category, name=name)
    return sub_category


def make_location_type(name='Home Visit'):
    location_type, _ = LocationType.objects.get_or_create(name=name)
    return location_type


def make_package(profile, sub_category=None, price=1500, duration=60, is_active=True, name='Basic Package'):
    if sub_category is None:
        sub_category = make_sub_category()
    pkg = PricingPackage()
    package_id = pkg.create(
        artist_id=profile.artist_id, sub_category_id=sub_category.sub_category_id,
        name=name, price=price, duration_minutes=duration,
    )
    saved = PricingPackage.objects.get(package_id=package_id)
    if not is_active:
        saved.is_active = False
        saved.save()
    return saved


def make_location_preference(profile, location_type):
    ArtistLocationPreference.add(artist_id=profile.artist_id, location_type_id=location_type.location_type_id)


def make_schedule(profile, day_of_week, start='09:00:00', end='18:00:00'):
    return ArtistAvailabilitySchedule.objects.create(
        artist=profile, day_of_week=day_of_week, start_time=start, end_time=end,
    )


def seed_booking_statuses():
    for name in ['pending', 'confirmed', 'in_progress', 'completed', 'cancelled', 'no_show']:
        BookingStatus.objects.get_or_create(name=name, defaults={'description': name})


def seed_payment_statuses():
    for name in ['pending', 'paid', 'failed', 'refunded', 'partially_refunded']:
        PaymentStatus.objects.get_or_create(name=name, defaults={'description': name})


def make_booking(customer, profile, package, location_type, booking_date, start_time, end_time, status_name='pending', address=None):
    seed_booking_statuses()
    status = BookingStatus.objects.get(name=status_name)
    booking = Booking()
    booking_id = booking.create(
        customer_id=customer.user_id, artist_id=profile.artist_id, sub_category_id=package.sub_category_id,
        package_id=package.package_id, location_type_id=location_type.location_type_id,
        booking_date=booking_date, start_time=start_time, end_time=end_time,
        status_id=status.status_id, total_amount=package.price,
        address_id=address.address_id if address else None,
    )
    return Booking.objects.get(booking_id=booking_id)


def make_paid_payment(booking) -> Payment:
    """A booking cannot be confirmed by the artist without a 'paid' Payment covering its
    full total_amount — tests that exercise the pending->confirmed transition need one of
    these first. Inserts the Payment row directly rather than going through the real
    initiate/verify endpoints, since most callers of this helper aren't testing the
    payment flow itself — see tests/test_payments.py for that."""
    seed_payment_statuses()
    paid_status = PaymentStatus.objects.get(name='paid')
    payment = Payment()
    payment.create(
        booking_id=booking.booking_id,
        customer_id=booking.customer_id,
        artist_id=booking.artist_id,
        amount=booking.total_amount,
        commission_amount=0,
        artist_payout_amount=booking.total_amount,
        status_id=paid_status.status_id,
    )
    return Payment.objects.get(booking_id=booking.booking_id)


def next_weekday(target_weekday: int) -> date:
    today = date.today()
    days_ahead = (target_weekday - today.weekday()) % 7
    days_ahead = days_ahead if days_ahead else 7
    return today + timedelta(days=days_ahead)


# ─── Search & Discovery ───────────────────────────────────────────────────────

class SearchArtistTest(TestCase):
    url = '/customers/artists/search/'

    def test_search_returns_approved_artist_with_active_package(self):
        client, _ = make_customer()
        _, _, profile = make_artist()
        make_package(profile)
        resp = client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 1)

    def test_search_excludes_unapproved_artist(self):
        client, _ = make_customer()
        _, _, profile = make_artist(phone_number='+919000000201', approved=False)
        make_package(profile)
        resp = client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 0)

    def test_search_excludes_artist_without_active_package(self):
        client, _ = make_customer()
        make_artist(phone_number='+919000000202')
        resp = client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 0)

    def test_search_filters_by_city(self):
        client, _ = make_customer()
        _, _, profile1 = make_artist(phone_number='+919000000203')
        profile1.city = 'Faridabad'
        profile1.save()
        make_package(profile1)
        _, _, profile2 = make_artist(phone_number='+919000000204')
        profile2.city = 'Mumbai'
        profile2.save()
        make_package(profile2)
        for profile, city in ((profile1, 'Faridabad'), (profile2, 'Mumbai')):
            ArtistServiceArea.objects.create(artist=profile, city=city)
        resp = client.get(self.url, {'city': 'Faridabad'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 1)
        self.assertEqual(resp.data['data']['data'][0]['city'], 'Faridabad')

    def test_search_unauthenticated_returns_401(self):
        client = APIClient()
        resp = client.get(self.url)
        self.assertEqual(resp.status_code, 401)


# ─── Artist Profile View (Customer Side) ──────────────────────────────────────

class ArtistDetailTest(TestCase):
    url = '/customers/artists/get/'

    def test_get_detail_returns_profile_and_packages(self):
        client, _ = make_customer()
        _, _, profile = make_artist()
        make_package(profile)
        resp = client.get(self.url, {'artist_id': profile.artist_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['profile']['artistId'], profile.artist_id)
        self.assertEqual(len(resp.data['data']['packages']), 1)

    def test_get_detail_excludes_inactive_package(self):
        client, _ = make_customer()
        _, _, profile = make_artist(phone_number='+919000000210')
        make_package(profile, is_active=False)
        resp = client.get(self.url, {'artist_id': profile.artist_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['packages']), 0)

    def test_get_detail_unapproved_artist_returns_400(self):
        client, _ = make_customer()
        _, _, profile = make_artist(phone_number='+919000000211', approved=False)
        resp = client.get(self.url, {'artist_id': profile.artist_id})
        self.assertEqual(resp.status_code, 400)


# ─── Availability Check ───────────────────────────────────────────────────────

class CheckAvailabilityTest(TestCase):
    url = '/customers/artists/availability/'

    def test_availability_returns_working_window(self):
        client, _ = make_customer()
        _, _, profile = make_artist(phone_number='+919000000220')
        booking_date = next_weekday(2)
        make_schedule(profile, day_of_week=booking_date.weekday())
        resp = client.get(self.url, {
            'artist_id': profile.artist_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(resp.data['data']['workingWindow'])
        self.assertFalse(resp.data['data']['isBlocked'])


# ─── Create Booking ───────────────────────────────────────────────────────────

class CreateBookingTest(TestCase):
    url = '/customers/bookings/create/'

    def _setup_bookable_artist(self, phone_number='+919000000230', booking_weekday=2):
        _, _, profile = make_artist(phone_number=phone_number)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub, price=1500, duration=60)
        location_type = make_location_type()
        make_location_preference(profile, location_type)
        booking_date = next_weekday(booking_weekday)
        make_schedule(profile, day_of_week=booking_date.weekday())
        seed_booking_statuses()
        return profile, package, location_type, booking_date

    def test_create_booking_success(self):
        client, _ = make_customer()
        profile, package, location_type, booking_date = self._setup_bookable_artist()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertIn('booking_id', resp.data['data'])
        booking = Booking.objects.get(booking_id=resp.data['data']['booking_id'])
        self.assertEqual(str(booking.total_amount), '1500.00')
        self.assertIsNotNone(booking.expires_at)

    def test_create_booking_still_stores_the_booking_otp_but_sends_no_otp_notification(self):
        client, _ = make_customer()
        profile, package, location_type, booking_date = self._setup_bookable_artist(phone_number='+919000000233')
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 201)
        booking = Booking.objects.get(booking_id=resp.data['data']['booking_id'])

        self.assertIsNotNone(booking.booking_otp)
        self.assertEqual(len(str(booking.booking_otp)), 6)
        self.assertIsNotNone(booking.booking_otp_expiry)
        self.assertGreater(booking.booking_otp_expiry, booking.created_at)
        self.assertEqual(booking.booking_otp_attempts, 0)
        self.assertIsNone(booking.booking_otp_verified_at)

        # The OTP is still stored, but the "Booking verification code" notification is switched off
        # (the artist no longer enters it on arrival).
        self.assertFalse(Notification.objects.filter(booking_id=booking.booking_id, type='booking_otp_issued').exists())
        # The artist is told only once the booking is paid for (see test_notifications).
        self.assertFalse(Notification.objects.filter(
            booking_id=booking.booking_id, type='new_booking_alert', user_id=profile.user_id).exists())

    def test_create_booking_in_the_past_returns_400(self):
        client, _ = make_customer(phone_number='+919000000234')
        _, _, profile = make_artist(phone_number='+919000000235')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub, price=1500, duration=60)
        location_type = make_location_type()
        make_location_preference(profile, location_type)
        yesterday_ist = (timezone.now().astimezone(IST) - timedelta(days=1)).date()
        make_schedule(profile, day_of_week=yesterday_ist.weekday())
        seed_booking_statuses()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': yesterday_ist.strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.past_date_booking, resp.data['message'])

    def test_create_booking_today_at_least_2h_out_returns_201(self):
        client, _ = make_customer(phone_number='+919000000236')
        _, _, profile = make_artist(phone_number='+919000000237')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub, price=1500, duration=60)
        location_type = make_location_type()
        make_location_preference(profile, location_type)
        # Pinned to noon IST (today, or tomorrow if noon today is already <2h away) rather
        # than "now + 3h" — a raw offset can land near midnight IST depending on the actual
        # wall-clock gap between the test host's real timezone and IST, pushing the 60-min
        # package duration into the next calendar date and tripping the (correct,
        # unrelated) cross-midnight rejection. Noon leaves comfortable headroom either way.
        now_ist = timezone.now().astimezone(IST)
        target_date = now_ist.date()
        if Booking.to_aware(target_date, time(12, 0, 0)) < now_ist + timedelta(hours=2, minutes=5):
            target_date = target_date + timedelta(days=1)
        make_schedule(profile, day_of_week=target_date.weekday(), start='00:00:00', end='23:59:00')
        seed_booking_statuses()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': target_date.strftime('%d-%m-%y'),
            'start_time': '12:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 201)

    def test_create_booking_within_2h_returns_400(self):
        client, _ = make_customer(phone_number='+919000000238')
        _, _, profile = make_artist(phone_number='+919000000239')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub, price=1500, duration=60)
        location_type = make_location_type()
        make_location_preference(profile, location_type)
        target = (timezone.now() + timedelta(hours=1)).astimezone(IST)
        make_schedule(profile, day_of_week=target.date().weekday(), start='00:00:00', end='23:59:00')
        seed_booking_statuses()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': target.date().strftime('%d-%m-%y'),
            'start_time': target.time().strftime('%H:%M:%S'),
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.booking_too_soon, resp.data['message'])

    def test_create_booking_outside_schedule_returns_400(self):
        client, _ = make_customer()
        profile, package, location_type, booking_date = self._setup_bookable_artist(phone_number='+919000000231')
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
            'start_time': '23:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_create_booking_location_not_offered_returns_400(self):
        client, _ = make_customer()
        _, _, profile = make_artist(phone_number='+919000000232')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        other_location = make_location_type(name='Salon / Studio')
        booking_date = next_weekday(2)
        make_schedule(profile, day_of_week=booking_date.weekday())
        seed_booking_statuses()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': other_location.location_type_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_create_booking_inactive_package_returns_clear_error(self):
        client, _ = make_customer(phone_number='+919000000242')
        _, _, profile = make_artist(phone_number='+919000000243')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub, is_active=False)
        location_type = make_location_type()
        make_location_preference(profile, location_type)
        booking_date = next_weekday(2)
        make_schedule(profile, day_of_week=booking_date.weekday())
        seed_booking_statuses()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.package_unavailable, resp.data['message'])

    def test_create_booking_double_booking_returns_400(self):
        client, _ = make_customer(phone_number='+919000000240')
        client2, _ = make_customer(phone_number='+919000000241')
        profile, package, location_type, booking_date = self._setup_bookable_artist(phone_number='+919000000233')
        payload = {
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': booking_date.strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }
        resp1 = pay_response(client.post(self.url, {**payload, **address_for(client)}, format='json'))
        self.assertEqual(resp1.status_code, 201)
        resp2 = client2.post(self.url, {**payload, **address_for(client2)}, format='json')
        self.assertEqual(resp2.status_code, 400)

    def test_create_booking_unapproved_artist_returns_400(self):
        client, _ = make_customer()
        _, _, profile = make_artist(phone_number='+919000000234', approved=False)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        seed_booking_statuses()
        resp = client.post(self.url, {**address_for(client), 
            'artist_id': profile.artist_id,
            'package_id': package.package_id,
            'location_type_id': location_type.location_type_id,
            'booking_date': next_weekday(2).strftime('%d-%m-%y'),
            'start_time': '10:00:00',
        }, format='json')
        self.assertEqual(resp.status_code, 400)


# ─── Customer Booking Get / Get All / Cancel ─────────────────────────────────

class CustomerBookingTest(TestCase):
    get_url = '/customers/bookings/get/'
    get_all_url = '/customers/bookings/get_all/'
    cancel_url = '/customers/bookings/cancel/'

    def _make_booking(self, customer, artist_phone='+919000000250', status_name='pending'):
        _, _, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        return make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name=status_name,
        )

    def test_get_booking_returns_200(self):
        client, customer = make_customer()
        booking = self._make_booking(customer)
        resp = client.get(self.get_url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['bookingId'], booking.booking_id)

    def test_get_booking_includes_lifecycle_timestamps_but_not_credentials(self):
        client, customer = make_customer(phone_number='+919000000262')
        booking = self._make_booking(customer, artist_phone='+919000000263')
        booking.on_my_way_at = timezone.now()
        booking.booking_otp = 999999
        booking.save()
        resp = client.get(self.get_url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        data = resp.data['data']
        self.assertIsNotNone(data['onMyWayAt'])
        self.assertIsNone(data['arrivedAt'])
        self.assertNotIn('bookingOtp', data)
        self.assertNotIn('booking_otp', data)

    def test_get_pending_booking_keeps_payment_lock_expiry(self):
        client, customer = make_customer(phone_number='+919000000264')
        booking = self._make_booking(customer, artist_phone='+919000000265', status_name='pending')
        resp = client.get(self.get_url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNotNone(resp.data['data']['expiresAt'])
        # Unchanged from the raw DB value: the 15-minute payment lock set at creation.
        booking.refresh_from_db()
        self.assertAlmostEqual(
            datetime.fromisoformat(resp.data['data']['expiresAt']).timestamp(),
            booking.expires_at.timestamp(),
            delta=1,
        )

    def test_get_confirmed_booking_returns_missed_grace_deadline(self):
        client, customer = make_customer(phone_number='+919000000266')
        booking = self._make_booking(customer, artist_phone='+919000000267', status_name='confirmed')
        resp = client.get(self.get_url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        expires_at = resp.data['data']['expiresAt']
        self.assertIsNotNone(expires_at)
        expected = Booking.to_aware(booking.booking_date, booking.start_time) + timedelta(hours=2)
        self.assertAlmostEqual(
            datetime.fromisoformat(expires_at).timestamp(), expected.timestamp(), delta=1,
        )

    def test_get_completed_booking_has_no_expiry(self):
        client, customer = make_customer(phone_number='+919000000268')
        booking = self._make_booking(customer, artist_phone='+919000000269', status_name='completed')
        resp = client.get(self.get_url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        self.assertIsNone(resp.data['data']['expiresAt'])

    def test_get_another_customers_booking_returns_400(self):
        client, _ = make_customer(phone_number='+919000000251')
        _, other_customer = make_customer(phone_number='+919000000252')
        booking = self._make_booking(other_customer, artist_phone='+919000000253')
        resp = client.get(self.get_url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 400)

    def test_get_all_bookings_returns_own_only(self):
        client, customer = make_customer(phone_number='+919000000254')
        self._make_booking(customer, artist_phone='+919000000255')
        _, other_customer = make_customer(phone_number='+919000000256')
        self._make_booking(other_customer, artist_phone='+919000000257')
        resp = client.get(self.get_all_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 1)

    def test_cancel_pending_booking_returns_200(self):
        client, customer = make_customer(phone_number='+919000000258')
        booking = self._make_booking(customer, artist_phone='+919000000259')
        resp = client.put(self.cancel_url, {'booking_id': booking.booking_id, 'reason': 'Change of plans'}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'cancelled')
        self.assertEqual(booking.cancelled_by, 'customer')

    def test_cancel_booking_invalidates_booking_otp(self):
        client, customer = make_customer(phone_number='+919000000260')
        booking = self._make_booking(customer, artist_phone='+919000000261')
        booking.booking_otp = 654321
        booking.booking_otp_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        resp = client.put(self.cancel_url, {'booking_id': booking.booking_id, 'reason': 'Change of plans'}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'cancelled')
        self.assertEqual(booking.cancelled_by, 'customer')
        self.assertIsNone(booking.booking_otp)
        self.assertIsNone(booking.booking_otp_expiry)

    def test_cancel_completed_booking_returns_400(self):
        client, customer = make_customer(phone_number='+919000000260')
        booking = self._make_booking(customer, artist_phone='+919000000261', status_name='completed')
        resp = client.put(self.cancel_url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_cancel_paid_confirmed_booking_triggers_refund(self):
        # Payment.mark_refunded is a documented stub (flips status to 'refunded', no real
        # gateway refund call yet — that's explicitly out of scope) but it must still fire
        # correctly against a real 'paid' Payment row now that Payment lives in its own
        # app and confirmation is gated on it.
        client, customer = make_customer(phone_number='+919000000320')
        booking = self._make_booking(customer, artist_phone='+919000000321', status_name='confirmed')
        payment = make_paid_payment(booking)
        resp = client.put(self.cancel_url, {'booking_id': booking.booking_id, 'reason': 'Change of plans'}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'cancelled')
        payment.refresh_from_db()
        self.assertEqual(payment.status.name, 'refunded')

    def test_get_all_unauthenticated_returns_401(self):
        client = APIClient()
        resp = client.get(self.get_all_url)
        self.assertEqual(resp.status_code, 401)


# ─── Artist Booking Get / Get All / Update Status ─────────────────────────────

class ArtistBookingTest(TestCase):
    get_all_url = '/artists/bookings/get_all/'
    update_status_url = '/artists/bookings/update_status/'

    def _make_booking(self, profile, customer_phone='+919000000270', status_name='pending', paid=True):
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number=customer_phone)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name=status_name,
        )
        # The artist only sees a booking once it is paid for.
        if paid:
            make_paid_payment(booking)
        return booking

    def test_artist_get_all_bookings(self):
        client, _, profile = make_artist(phone_number='+919000000271')
        self._make_booking(profile, customer_phone='+919000000272')
        resp = client.get(self.get_all_url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 1)

    def test_get_all_bookings_with_mixed_null_and_set_timestamps_returns_200(self):
        # Regression: a nullable datetime column with even one non-null value across the
        # list gets upcast by pandas to datetime64, turning the other rows' None into NaT
        # — which serializes to the literal string "NaT" unless the mapper guards for it.
        client, _, profile = make_artist(phone_number='+919000000278')
        untouched = self._make_booking(profile, customer_phone='+919000000279')
        on_the_way = self._make_booking(profile, customer_phone='+919000000280')
        on_the_way.on_my_way_at = timezone.now()
        on_the_way.save()
        resp = client.get(self.get_all_url)
        self.assertEqual(resp.status_code, 200)
        by_id = {b['bookingId']: b for b in resp.data['data']['data']}
        self.assertIsNone(by_id[untouched.booking_id]['onMyWayAt'])
        self.assertIsNotNone(by_id[on_the_way.booking_id]['onMyWayAt'])

    def test_confirm_pending_booking_returns_200(self):
        client, _, profile = make_artist(phone_number='+919000000273')
        booking = self._make_booking(profile, customer_phone='+919000000274')
        resp = client.put(self.update_status_url, {'booking_id': booking.booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'confirmed')

    def test_artist_cannot_see_or_act_on_an_unpaid_booking(self):
        client, _, profile = make_artist(phone_number='+919000000278')
        booking = self._make_booking(profile, customer_phone='+919000000279', paid=False)
        self.assertEqual(client.get(self.get_all_url).data['data']['data'], [])
        self.assertEqual(client.get('/artists/bookings/get/', {'booking_id': booking.booking_id}).status_code, 400)
        for status_name in ('confirmed', 'cancelled'):
            resp = client.put(self.update_status_url, {'booking_id': booking.booking_id, 'status': status_name}, format='json')
            self.assertEqual(resp.status_code, 400)
            self.assertIn(Constants.booking_not_found, resp.data['message'])
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'pending')

    def test_reject_pending_booking_invalidates_booking_otp(self):
        client, _, profile = make_artist(phone_number='+919000000280')
        booking = self._make_booking(profile, customer_phone='+919000000281')
        booking.booking_otp = 123456
        booking.booking_otp_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        resp = client.put(self.update_status_url, {'booking_id': booking.booking_id, 'status': 'cancelled'}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'cancelled')
        self.assertEqual(booking.cancelled_by, 'artist')
        self.assertIsNone(booking.booking_otp)
        self.assertIsNone(booking.booking_otp_expiry)

    def test_artist_cancel_paid_confirmed_booking_triggers_refund(self):
        client, _, profile = make_artist(phone_number='+919000000322')
        booking = self._make_booking(profile, customer_phone='+919000000323', status_name='confirmed', paid=False)
        payment = make_paid_payment(booking)
        resp = client.put(self.update_status_url, {'booking_id': booking.booking_id, 'status': 'cancelled'}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'cancelled')
        payment.refresh_from_db()
        self.assertEqual(payment.status.name, 'refunded')

    def test_invalid_transition_returns_400(self):
        client, _, profile = make_artist(phone_number='+919000000275')
        booking = self._make_booking(profile, customer_phone='+919000000276', status_name='completed')
        resp = client.put(self.update_status_url, {'booking_id': booking.booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_update_status_on_another_artists_booking_returns_400(self):
        client, _, _ = make_artist(phone_number='+919000000277')
        _, _, other_profile = make_artist(phone_number='+919000000278')
        booking = self._make_booking(other_profile, customer_phone='+919000000279')
        resp = client.put(self.update_status_url, {'booking_id': booking.booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(resp.status_code, 400)


# ─── Artist On My Way ──────────────────────────────────────────────────────────

class OnMyWayTest(TestCase):
    url = '/artists/bookings/on_my_way/'

    def _make_confirmed_booking(self, profile, customer_phone, booking_date, start_time='10:00:00', end_time='11:00:00'):
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number=customer_phone)
        return make_booking(
            customer, profile, package, location_type,
            booking_date=booking_date, start_time=start_time, end_time=end_time,
            status_name='confirmed',
        )

    def test_on_my_way_within_2h_window_returns_200(self):
        client, _, profile = make_artist(phone_number='+919000000290')
        booking_dt = (timezone.now() + timedelta(hours=1)).astimezone(IST)
        booking = self._make_confirmed_booking(
            profile, '+919000000291', booking_dt.date(),
            start_time=booking_dt.time().strftime('%H:%M:%S'),
            end_time=(booking_dt + timedelta(hours=1)).time().strftime('%H:%M:%S'),
        )
        resp = client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.on_my_way_at)

    def test_on_my_way_more_than_2h_before_returns_400(self):
        client, _, profile = make_artist(phone_number='+919000000292')
        booking_dt = (timezone.now() + timedelta(hours=5)).astimezone(IST)
        booking = self._make_confirmed_booking(
            profile, '+919000000293', booking_dt.date(),
            start_time=booking_dt.time().strftime('%H:%M:%S'),
            end_time=(booking_dt + timedelta(hours=1)).time().strftime('%H:%M:%S'),
        )
        resp = client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 400)
        booking.refresh_from_db()
        self.assertIsNone(booking.on_my_way_at)

    def test_on_my_way_already_marked_returns_400(self):
        client, _, profile = make_artist(phone_number='+919000000294')
        booking_dt = (timezone.now() + timedelta(hours=1)).astimezone(IST)
        booking = self._make_confirmed_booking(
            profile, '+919000000295', booking_dt.date(),
            start_time=booking_dt.time().strftime('%H:%M:%S'),
            end_time=(booking_dt + timedelta(hours=1)).time().strftime('%H:%M:%S'),
        )
        first = client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(first.status_code, 200)
        second = client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(second.status_code, 400)

    def test_on_my_way_on_pending_booking_returns_400(self):
        client, _, profile = make_artist(phone_number='+919000000296')
        booking = self._make_confirmed_booking(profile, '+919000000297', next_weekday(2))
        booking.status = BookingStatus.objects.get(name='pending')
        booking.save()
        resp = client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_on_my_way_on_another_artists_booking_returns_400(self):
        client, _, _ = make_artist(phone_number='+919000000298')
        _, _, other_profile = make_artist(phone_number='+919000000299')
        booking_dt = (timezone.now() + timedelta(hours=1)).astimezone(IST)
        booking = self._make_confirmed_booking(
            other_profile, '+919000000209', booking_dt.date(),
            start_time=booking_dt.time().strftime('%H:%M:%S'),
            end_time=(booking_dt + timedelta(hours=1)).time().strftime('%H:%M:%S'),
        )
        resp = client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 400)


# ─── Artist Arrived (Booking OTP verification) ─────────────────────────────────

class ArrivedTest(TestCase):
    url = '/artists/bookings/arrived/'

    def _make_on_my_way_booking(self, artist_phone, customer_phone, otp=111111):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        customer_client, customer = make_customer(phone_number=customer_phone)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        booking.on_my_way_at = timezone.now()
        booking.booking_otp = otp
        booking.booking_otp_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        return artist_client, customer_client, booking

    def test_arrived_with_correct_otp_returns_200_and_generates_start_pin(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000300', '+919000000301')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 111111}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.arrived_at)
        self.assertIsNotNone(booking.booking_otp_verified_at)
        self.assertIsNone(booking.booking_otp)
        self.assertIsNone(booking.booking_otp_expiry)
        self.assertIsNotNone(booking.start_service_pin)
        self.assertEqual(len(str(booking.start_service_pin)), 4)

    def test_arrived_needs_no_booking_otp_and_tells_the_customer_the_start_pin_is_ready(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000302', '+919000000303')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.arrived_at)
        self.assertIsNotNone(booking.start_service_pin)
        self.assertTrue(Notification.objects.filter(
            booking_id=booking.booking_id, type='start_pin_ready', user_id=booking.customer_id).exists())

    def test_arrived_ignores_a_booking_otp_if_one_is_still_sent(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000304', '+919000000305')
        booking.booking_otp_expiry = timezone.now() - timedelta(minutes=1)      # expired and wrong: irrelevant now
        booking.save()
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 999999}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertIsNotNone(booking.arrived_at)
        self.assertEqual(booking.booking_otp_attempts, 0)

    def test_arriving_twice_is_still_refused(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000306', '+919000000307')
        self.assertEqual(artist_client.put(self.url, {'booking_id': booking.booking_id}, format='json').status_code, 200)
        self.assertEqual(artist_client.put(self.url, {'booking_id': booking.booking_id}, format='json').status_code, 400)

    def test_arrived_before_on_my_way_returns_400(self):
        artist_client, artist_user, profile = make_artist(phone_number='+919000000308')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number='+919000000309')
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        booking.booking_otp = 111111
        booking.booking_otp_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 111111}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_arrived_twice_returns_400(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000310', '+919000000311')
        first = artist_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 111111}, format='json')
        self.assertEqual(first.status_code, 200)
        booking.refresh_from_db()
        second = artist_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 111111}, format='json')
        self.assertEqual(second.status_code, 400)

    def test_arrived_on_another_artists_booking_returns_400(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000312', '+919000000313')
        other_client, _, _ = make_artist(phone_number='+919000000314')
        resp = other_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 111111}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_arrived_notifies_customer_and_creates_start_pin_notification(self):
        artist_client, _, booking = self._make_on_my_way_booking('+919000000315', '+919000000316')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'booking_otp': 111111}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Notification.objects.filter(booking_id=booking.booking_id, type='artist_arrived').exists())
        self.assertTrue(Notification.objects.filter(booking_id=booking.booking_id, type='start_pin_ready').exists())


# ─── Customer Get Start PIN ─────────────────────────────────────────────────────

class GetStartPinTest(TestCase):
    url = '/customers/bookings/start_pin/'

    def _arrived_booking(self, artist_phone, customer_phone):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        customer_client, customer = make_customer(phone_number=customer_phone)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        booking.on_my_way_at = timezone.now()
        booking.booking_otp = 222222
        booking.booking_otp_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        artist_client.put(
            '/artists/bookings/arrived/', {'booking_id': booking.booking_id, 'booking_otp': 222222}, format='json',
        )
        booking.refresh_from_db()
        return customer_client, booking

    def test_get_start_pin_after_arrival_returns_200(self):
        customer_client, booking = self._arrived_booking('+919000000320', '+919000000321')
        resp = customer_client.get(self.url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['startServicePin'], booking.start_service_pin)

    def test_get_start_pin_before_arrival_returns_400(self):
        customer_client, customer = make_customer(phone_number='+919000000322')
        _, _, profile = make_artist(phone_number='+919000000323')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        resp = customer_client.get(self.url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 400)

    def test_get_start_pin_for_another_customers_booking_returns_400(self):
        _, booking = self._arrived_booking('+919000000324', '+919000000325')
        outsider_client, _ = make_customer(phone_number='+919000000326')
        resp = outsider_client.get(self.url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 400)


# ─── Artist Verify Start PIN ────────────────────────────────────────────────────

class VerifyStartPinTest(TestCase):
    url = '/artists/bookings/start_pin/verify/'

    def _make_arrived_booking(self, artist_phone, customer_phone, pin=1234):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        customer_client, customer = make_customer(phone_number=customer_phone)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        booking.on_my_way_at = timezone.now()
        booking.arrived_at = timezone.now()
        booking.start_service_pin = pin
        booking.start_pin_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        return artist_client, customer_client, booking

    def test_verify_correct_pin_starts_service_without_generating_completion_pin(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000330', '+919000000331')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'in_progress')
        self.assertIsNotNone(booking.service_started_at)
        self.assertIsNone(booking.start_service_pin)
        self.assertIsNone(booking.start_pin_expiry)
        self.assertIsNone(booking.completion_pin)               # issued later, by completion_pin/request

    def test_verify_incorrect_pin_returns_400_and_does_not_start(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000332', '+919000000333')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 9999}, format='json')
        self.assertEqual(resp.status_code, 400)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'confirmed')
        self.assertIsNone(booking.service_started_at)
        self.assertEqual(booking.start_pin_attempts, 1)

    def test_verify_expired_pin_returns_400(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000334', '+919000000335')
        booking.start_pin_expiry = timezone.now() - timedelta(minutes=1)
        booking.save()
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_verify_pin_locks_out_after_5_failed_attempts(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000336', '+919000000337')
        for _ in range(5):
            resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 9999}, format='json')
            self.assertEqual(resp.status_code, 400)
        locked_resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(locked_resp.status_code, 400)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'confirmed')

    def test_verify_pin_before_arrival_returns_400(self):
        artist_client, artist_user, profile = make_artist(phone_number='+919000000338')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number='+919000000339')
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_verify_pin_twice_returns_400(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000340', '+919000000341')
        first = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(first.status_code, 200)
        second = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(second.status_code, 400)

    def test_verify_pin_on_another_artists_booking_returns_400(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000342', '+919000000343')
        other_client, _, _ = make_artist(phone_number='+919000000344')
        resp = other_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_verify_pin_notifies_customer(self):
        artist_client, _, booking = self._make_arrived_booking('+919000000345', '+919000000346')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'start_service_pin': 1234}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Notification.objects.filter(booking_id=booking.booking_id, type='service_started').exists())
        self.assertFalse(Notification.objects.filter(booking_id=booking.booking_id, type='completion_pin_ready').exists())


# ─── Customer Get Completion PIN ────────────────────────────────────────────────

class GetCompletionPinTest(TestCase):
    url = '/customers/bookings/completion_pin/'

    def _in_progress_booking(self, artist_phone, customer_phone):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        customer_client, customer = make_customer(phone_number=customer_phone)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        booking.on_my_way_at = timezone.now()
        booking.arrived_at = timezone.now()
        booking.start_service_pin = 4321
        booking.start_pin_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        artist_client.put(
            '/artists/bookings/start_pin/verify/',
            {'booking_id': booking.booking_id, 'start_service_pin': 4321}, format='json',
        )
        booking.refresh_from_db()
        add_proof(booking.booking_id)               # the artist's photo of the finished service
        self.artist_client = artist_client
        return customer_client, booking

    def test_get_completion_pin_is_available_only_after_the_artist_requests_it(self):
        customer_client, booking = self._in_progress_booking('+919000000350', '+919000000351')
        self.assertEqual(customer_client.get(self.url, {'booking_id': booking.booking_id}).status_code, 400)
        self.artist_client.put('/artists/bookings/completion_pin/request/', {'booking_id': booking.booking_id}, format='json')
        booking.refresh_from_db()
        resp = customer_client.get(self.url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['completionPin'], booking.completion_pin)

    def test_get_completion_pin_before_service_start_returns_400(self):
        customer_client, customer = make_customer(phone_number='+919000000352')
        _, _, profile = make_artist(phone_number='+919000000353')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        resp = customer_client.get(self.url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 400)

    def test_get_completion_pin_for_another_customers_booking_returns_400(self):
        _, booking = self._in_progress_booking('+919000000354', '+919000000355')
        outsider_client, _ = make_customer(phone_number='+919000000356')
        resp = outsider_client.get(self.url, {'booking_id': booking.booking_id})
        self.assertEqual(resp.status_code, 400)


# ─── Artist Verify Completion PIN ───────────────────────────────────────────────

class VerifyCompletionPinTest(TestCase):
    url = '/artists/bookings/completion_pin/verify/'

    def _make_in_progress_booking(self, artist_phone, customer_phone, pin=5678):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        customer_client, customer = make_customer(phone_number=customer_phone)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='in_progress',
        )
        booking.completion_pin = pin
        booking.completion_pin_expiry = timezone.now() + timedelta(hours=6)
        booking.save()
        add_proof(booking.booking_id)               # the artist's photo of the finished service
        return artist_client, customer_client, booking

    def test_verify_correct_pin_completes_booking(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000360', '+919000000361')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'completed')
        self.assertIsNotNone(booking.service_completed_at)
        self.assertIsNone(booking.completion_pin)
        self.assertIsNone(booking.completion_pin_expiry)

    def test_verify_incorrect_pin_returns_400_and_does_not_complete(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000362', '+919000000363')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 1111}, format='json')
        self.assertEqual(resp.status_code, 400)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'in_progress')
        self.assertIsNone(booking.service_completed_at)
        self.assertEqual(booking.completion_pin_attempts, 1)

    def test_verify_expired_pin_returns_400(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000364', '+919000000365')
        booking.completion_pin_expiry = timezone.now() - timedelta(minutes=1)
        booking.save()
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_verify_pin_locks_out_after_5_failed_attempts(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000366', '+919000000367')
        for _ in range(5):
            resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 1111}, format='json')
            self.assertEqual(resp.status_code, 400)
        locked_resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(locked_resp.status_code, 400)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'in_progress')

    def test_verify_pin_before_service_started_returns_400(self):
        artist_client, artist_user, profile = make_artist(phone_number='+919000000368')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number='+919000000369')
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='confirmed',
        )
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_verify_pin_twice_returns_400(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000370', '+919000000371')
        first = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(first.status_code, 200)
        second = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(second.status_code, 400)

    def test_verify_pin_on_another_artists_booking_returns_400(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000372', '+919000000373')
        other_client, _, _ = make_artist(phone_number='+919000000374')
        resp = other_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_verify_pin_notifies_customer(self):
        artist_client, _, booking = self._make_in_progress_booking('+919000000375', '+919000000376')
        resp = artist_client.put(self.url, {'booking_id': booking.booking_id, 'completion_pin': 5678}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Notification.objects.filter(booking_id=booking.booking_id, type='booking_completed').exists())


# ─── Booking timezone interpretation ────────────────────────────────────────────

class BookingToAwareTest(TestCase):
    """Booking dates/times are IST wall-clock values, not the server's default UTC
    (settings.TIME_ZONE). Booking.to_aware() is the one place that combines them into
    a real, comparable moment — every expiry/grace-window check in the app depends on
    getting this right."""

    def test_to_aware_interprets_naive_time_as_ist(self):
        moment = Booking.to_aware(date(2026, 9, 8), time(10, 0, 0))
        self.assertEqual(moment.utcoffset(), timedelta(hours=5, minutes=30))
        # 10:00 AM IST is 04:30 AM UTC the same day.
        as_utc = moment.astimezone(ZoneInfo('UTC'))
        self.assertEqual(as_utc.hour, 4)
        self.assertEqual(as_utc.minute, 30)
        self.assertEqual(as_utc.date(), date(2026, 9, 8))

    def test_to_aware_matches_timezone_now_for_the_same_real_instant(self):
        real_moment = timezone.now() + timedelta(hours=3)
        ist_moment = real_moment.astimezone(IST)
        rebuilt = Booking.to_aware(ist_moment.date(), ist_moment.time())
        self.assertAlmostEqual(rebuilt.timestamp(), real_moment.timestamp(), delta=1)


# ─── Auto-expire (missed) cron ──────────────────────────────────────────────────

class MarkMissedBookingsTaskTest(TestCase):

    def _booking_at(self, hours_from_now, customer_phone, artist_phone, status_name='pending'):
        _, customer = make_customer(phone_number=customer_phone)
        _, _, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        target = (timezone.now() + timedelta(hours=hours_from_now)).astimezone(IST)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=target.date(), start_time=target.time().replace(microsecond=0),
            end_time=(target + timedelta(hours=1)).time().replace(microsecond=0),
            status_name=status_name,
        )
        return customer, booking

    def test_pending_booking_past_grace_period_becomes_no_show(self):
        from sunndari_apps.customers.tasks import mark_missed_bookings
        customer, booking = self._booking_at(-3, '+919000000440', '+919000000441', status_name='pending')
        booking.booking_otp = 111111
        booking.booking_otp_expiry = timezone.now() + timedelta(hours=1)
        booking.save()
        missed_count = mark_missed_bookings()
        self.assertEqual(missed_count, 1)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'no_show')
        self.assertIsNone(booking.booking_otp)
        self.assertIsNone(booking.booking_otp_expiry)
        self.assertTrue(
            Notification.objects.filter(user_id=customer.user_id, type='booking_no_show', booking_id=booking.booking_id).exists()
        )

    def test_confirmed_booking_past_grace_period_becomes_no_show(self):
        from sunndari_apps.customers.tasks import mark_missed_bookings
        _, booking = self._booking_at(-3, '+919000000442', '+919000000443', status_name='confirmed')
        missed_count = mark_missed_bookings()
        self.assertEqual(missed_count, 1)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'no_show')

    def test_booking_within_grace_period_is_untouched(self):
        from sunndari_apps.customers.tasks import mark_missed_bookings
        _, booking = self._booking_at(-1, '+919000000444', '+919000000445', status_name='confirmed')
        missed_count = mark_missed_bookings()
        self.assertEqual(missed_count, 0)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'confirmed')

    def test_future_booking_is_untouched(self):
        from sunndari_apps.customers.tasks import mark_missed_bookings
        _, booking = self._booking_at(5, '+919000000446', '+919000000447', status_name='confirmed')
        missed_count = mark_missed_bookings()
        self.assertEqual(missed_count, 0)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'confirmed')

    def test_in_progress_booking_past_grace_period_is_not_swept(self):
        # Deliberately excluded: once the Start PIN was verified in person, the service
        # should run to completion regardless of how long it takes, not get swept out
        # from under an artist who is still genuinely on-site.
        from sunndari_apps.customers.tasks import mark_missed_bookings
        _, booking = self._booking_at(-5, '+919000000448', '+919000000449', status_name='in_progress')
        missed_count = mark_missed_bookings()
        self.assertEqual(missed_count, 0)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'in_progress')

    def test_already_completed_booking_is_not_swept(self):
        from sunndari_apps.customers.tasks import mark_missed_bookings
        _, booking = self._booking_at(-5, '+919000000450', '+919000000451', status_name='completed')
        missed_count = mark_missed_bookings()
        self.assertEqual(missed_count, 0)
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'completed')


# ─── Expired booking blocked at the API level ───────────────────────────────────

class ExpiredBookingApiGuardTest(TestCase):

    def _expired_pending_booking(self, artist_phone, customer_phone):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number=customer_phone)
        target = (timezone.now() - timedelta(hours=3)).astimezone(IST)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=target.date(), start_time=target.time().replace(microsecond=0),
            end_time=(target + timedelta(hours=1)).time().replace(microsecond=0),
            status_name='pending',
        )
        make_paid_payment(booking)
        return artist_client, booking

    def _expired_confirmed_booking(self, artist_phone, customer_phone, **extra_fields):
        artist_client, artist_user, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        _, customer = make_customer(phone_number=customer_phone)
        target = (timezone.now() - timedelta(hours=3)).astimezone(IST)
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=target.date(), start_time=target.time().replace(microsecond=0),
            end_time=(target + timedelta(hours=1)).time().replace(microsecond=0),
            status_name='confirmed',
        )
        for field, value in extra_fields.items():
            setattr(booking, field, value)
        if extra_fields:
            booking.save()
        return artist_client, booking

    def test_confirm_expired_pending_booking_returns_400(self):
        artist_client, booking = self._expired_pending_booking('+919000000460', '+919000000461')
        resp = artist_client.put('/artists/bookings/update_status/', {
            'booking_id': booking.booking_id, 'status': 'confirmed',
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.booking_expired, resp.data['message'])
        booking.refresh_from_db()
        self.assertEqual(booking.status.name, 'pending')

    def test_reject_expired_pending_booking_still_allowed(self):
        # Closing moves (cancel/no-show) are never blocked by expiry, only the
        # forward-progressing 'confirmed' move is.
        artist_client, booking = self._expired_pending_booking('+919000000462', '+919000000463')
        resp = artist_client.put('/artists/bookings/update_status/', {
            'booking_id': booking.booking_id, 'status': 'cancelled',
        }, format='json')
        self.assertEqual(resp.status_code, 200)

    def test_on_my_way_on_expired_confirmed_booking_returns_400(self):
        artist_client, booking = self._expired_confirmed_booking('+919000000464', '+919000000465')
        resp = artist_client.put('/artists/bookings/on_my_way/', {'booking_id': booking.booking_id}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.booking_expired, resp.data['message'])

    def test_arrived_on_expired_confirmed_booking_returns_400(self):
        artist_client, booking = self._expired_confirmed_booking(
            '+919000000466', '+919000000467',
            on_my_way_at=timezone.now(), booking_otp=222222, booking_otp_expiry=timezone.now() + timedelta(hours=6),
        )
        resp = artist_client.put('/artists/bookings/arrived/', {
            'booking_id': booking.booking_id, 'booking_otp': 222222,
        }, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.booking_expired, resp.data['message'])

    def test_verify_start_pin_not_blocked_once_already_arrived(self):
        # arrived_at could only have been set by a real, OTP-verified arrival that
        # itself had to happen before the deadline — starting the service afterward
        # must not be retroactively blocked just because the clock has since ticked
        # past the original deadline.
        artist_client, booking = self._expired_confirmed_booking(
            '+919000000468', '+919000000469',
            on_my_way_at=timezone.now(), arrived_at=timezone.now(),
            start_service_pin=3456, start_pin_expiry=timezone.now() + timedelta(hours=6),
        )
        resp = artist_client.put('/artists/bookings/start_pin/verify/', {
            'booking_id': booking.booking_id, 'start_service_pin': 3456,
        }, format='json')
        self.assertEqual(resp.status_code, 200)


# ─── Payment ───────────────────────────────────────────────────────────────────
# Moved to tests/test_payments.py — Payment now lives in sunndari_apps.payments.


# ─── Reviews ───────────────────────────────────────────────────────────────────

class ReviewTest(TestCase):
    create_url = '/customers/reviews/create/'
    get_all_url = '/customers/reviews/get_all/'

    def _completed_booking(self, customer_phone='+919000000290', artist_phone='+919000000291'):
        client, customer = make_customer(phone_number=customer_phone)
        _, _, profile = make_artist(phone_number=artist_phone)
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='completed',
        )
        return client, customer, profile, booking

    def test_create_review_after_completed_returns_201(self):
        client, customer, profile, booking = self._completed_booking()
        resp = client.post(self.create_url, {'booking_id': booking.booking_id, 'rating': 5, 'comment': 'Great!'}, format='json')
        self.assertEqual(resp.status_code, 201)
        profile.refresh_from_db()
        self.assertEqual(profile.total_reviews, 1)
        self.assertEqual(str(profile.avg_rating), '5.00')

    def test_create_review_before_completed_returns_400(self):
        client, customer = make_customer(phone_number='+919000000292')
        _, _, profile = make_artist(phone_number='+919000000293')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        booking = make_booking(
            customer, profile, package, location_type,
            booking_date=next_weekday(2), start_time='10:00:00', end_time='11:00:00',
            status_name='pending',
        )
        resp = client.post(self.create_url, {'booking_id': booking.booking_id, 'rating': 4}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_duplicate_review_returns_400(self):
        client, customer, profile, booking = self._completed_booking(customer_phone='+919000000294', artist_phone='+919000000295')
        client.post(self.create_url, {'booking_id': booking.booking_id, 'rating': 5}, format='json')
        resp = client.post(self.create_url, {'booking_id': booking.booking_id, 'rating': 3}, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_incremental_average_rating(self):
        client1, _, profile, booking1 = self._completed_booking(customer_phone='+919000000296', artist_phone='+919000000297')
        client1.post(self.create_url, {'booking_id': booking1.booking_id, 'rating': 5}, format='json')

        client2, customer2 = make_customer(phone_number='+919000000298')
        sub = make_sub_category()
        package = make_package(profile, sub_category=sub)
        location_type = make_location_type()
        booking2 = make_booking(
            customer2, profile, package, location_type,
            booking_date=next_weekday(3), start_time='10:00:00', end_time='11:00:00',
            status_name='completed',
        )
        client2.post(self.create_url, {'booking_id': booking2.booking_id, 'rating': 3}, format='json')

        profile.refresh_from_db()
        self.assertEqual(profile.total_reviews, 2)
        self.assertEqual(str(profile.avg_rating), '4.00')

    def test_get_all_reviews_by_artist(self):
        client, customer, profile, booking = self._completed_booking(customer_phone='+919000000299', artist_phone='+919000000300')
        client.post(self.create_url, {'booking_id': booking.booking_id, 'rating': 5}, format='json')
        resp = client.get(self.get_all_url, {'artist_id': profile.artist_id})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(len(resp.data['data']['data']), 1)
