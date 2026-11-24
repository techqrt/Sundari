"""An artist deleting their own account (DELETE /artists/account/delete/?user_id=): the account is switched off, never
erased. The artist cannot log in or use an old token, customers no longer see or book them, and the profile, bookings,
reviews and payments stay exactly as they were. Only the owner can do it, and not while a paid booking is still open."""
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.authentication.utils import generate_refresh_token
from sunndari_apps.authentication.models import User
from sunndari_apps.customers.models import Booking
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.core.models.booking_status import BookingStatus
from tests.test_failure_modes import GatewayFixture
from tests.booking_address import address_for
from tests.test_customers import make_artist, make_client, make_customer

URL = '/artists/account/delete/'


class ArtistAccountDeleteTest(GatewayFixture, TestCase):

    def delete(self, user_id=None, client=None):
        return (client or self.artist_client).delete(f'{URL}?user_id={self.profile.user_id if user_id is None else user_id}')

    def visible_to_customers(self):
        found = self.client.get('/customers/artists/search/').data['data']['data']
        detail = self.client.get('/customers/artists/get/', {'artist_id': self.profile.artist_id})
        return any(a.get('artist_id', a.get('artistId')) == self.profile.artist_id for a in found), detail.status_code == 200

    def set_status(self, name):
        Booking.objects.filter(booking_id=self.booking_id).update(status=BookingStatus.objects.get(name=name))

    # ── the account is switched off, nothing is erased ───────────────────────────────────────────
    def test_deleting_switches_the_account_off_and_keeps_every_row(self):
        user_before, artist_before = self.profile.user_id, self.profile.artist_id
        resp = self.delete()
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data['message'], 'Account deleted successfully')
        user = User.objects.get(user_id=user_before)
        self.assertFalse(user.is_active)
        self.assertEqual((user.access_token, user.refresh_token, user.fcm_token), ('', '', None))
        profile = ArtistProfile.objects.get(user_id=user_before)
        self.assertEqual(profile.artist_id, artist_before)                    # same identity
        self.assertFalse(profile.is_accepting_bookings)
        self.assertEqual(profile.approval_status.name, 'approved')            # approval is untouched
        self.assertEqual(Booking.objects.filter(booking_id=self.booking_id).count(), 1)

    def test_the_old_token_stops_working_and_login_is_refused(self):
        self.assertEqual(self.artist_client.get('/artists/profile/get/').status_code, 200)
        self.assertEqual(self.delete().status_code, 200)
        self.assertIn(self.artist_client.get('/artists/profile/get/').status_code, (401, 403))
        again = self.delete()
        self.assertIn(again.status_code, (401, 403))                         # nothing left to delete

    # ── customers stop seeing and booking the artist ─────────────────────────────────────────────
    def test_customers_see_and_book_the_artist_before_but_not_after(self):
        self.assertEqual(self.visible_to_customers(), (True, True))
        self.delete()
        self.assertEqual(self.visible_to_customers(), (False, False))

    def test_an_inactive_account_is_hidden_even_when_nothing_else_about_the_artist_changed(self):
        # Only the account switch is off: still approved, still accepting, fee settled. The filter alone must hide them.
        self.assertEqual(self.visible_to_customers(), (True, True))
        User.objects.filter(user_id=self.profile.user_id).update(is_active=False)
        profile = ArtistProfile.objects.get(artist_id=self.profile.artist_id)
        self.assertTrue(profile.is_accepting_bookings)
        self.assertEqual(self.visible_to_customers(), (False, False))

    def test_a_deactivated_artist_cannot_be_booked_even_if_switched_on_by_hand(self):
        booking = Booking.objects.get(booking_id=self.booking_id)
        body = {'artist_id': self.profile.artist_id, 'package_id': self.package.package_id,
                'location_type_id': booking.location_type_id, 'booking_date': booking.booking_date.strftime('%d-%m-%y'),
                'start_time': '12:00:00', **address_for(self.client)}
        self.set_status('cancelled')                                         # frees the slot; the same request is valid
        self.assertEqual(self.client.post('/customers/bookings/create/', body, format='json').status_code, 201)
        User.objects.filter(user_id=self.profile.user_id).update(is_active=False)
        resp = self.client.post('/customers/bookings/create/', {**body, 'start_time': '14:00:00'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.artist_not_found, resp.data['message'])

    # ── who may do it, and when ──────────────────────────────────────────────────────────────────
    def test_nobody_can_delete_another_account(self):
        resp = self.delete(user_id=self.customer.user_id)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.account_delete_not_yours, resp.data['message'])
        self.assertTrue(User.objects.get(user_id=self.profile.user_id).is_active)
        self.assertTrue(User.objects.get(user_id=self.customer.user_id).is_active)

    def test_a_customer_cannot_use_it_and_stays_untouched(self):
        resp = self.delete(user_id=self.customer.user_id, client=self.client)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.artist_not_found, resp.data['message'])
        self.assertTrue(User.objects.get(user_id=self.customer.user_id).is_active)

    def test_the_id_is_required_and_a_login_is_too(self):
        self.assertEqual(self.artist_client.delete(URL).status_code, 400)
        self.assertIn(APIClient().delete(f'{URL}?user_id={self.profile.user_id}').status_code, (401, 403))
        self.assertTrue(User.objects.get(user_id=self.profile.user_id).is_active)

    def test_a_paid_open_booking_blocks_the_delete(self):
        self._pay()                                                          # pending and paid
        resp = self.delete()
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.artist_has_open_bookings, resp.data['message'])
        self.assertTrue(User.objects.get(user_id=self.profile.user_id).is_active)

    def test_confirmed_and_in_progress_bookings_block_the_delete(self):
        for name in ('confirmed', 'in_progress'):
            self.set_status(name)
            self.assertEqual(self.delete().status_code, 400, name)
        self.assertTrue(User.objects.get(user_id=self.profile.user_id).is_active)

    def test_finished_cancelled_and_unpaid_bookings_do_not_block_and_stay_in_history(self):
        for name in ('completed', 'cancelled', 'no_show', 'pending'):
            self.set_status(name)
            User.objects.filter(user_id=self.profile.user_id).update(is_active=True)
            self.assertEqual(self.delete().status_code, 200, name)
            self.assertEqual(Booking.objects.filter(booking_id=self.booking_id).count(), 1)
            User.objects.filter(user_id=self.profile.user_id).update(is_active=True)
            self.artist_client = make_client(User.objects.get(user_id=self.profile.user_id))

    # ── the marker that tells a deleted account from one an admin switched off ───────────────────
    def test_deleting_stamps_the_account_and_nothing_else_does(self):
        self.assertIsNone(User.objects.get(user_id=self.profile.user_id).self_deactivated_at)
        before = timezone.now()
        self.assertEqual(self.delete().status_code, 200)
        stamped = User.objects.get(user_id=self.profile.user_id).self_deactivated_at
        self.assertIsNotNone(stamped)
        self.assertTrue(before <= stamped <= timezone.now())
        self.assertIsNone(User.objects.get(user_id=self.customer.user_id).self_deactivated_at)

    def test_a_refused_delete_leaves_no_stamp(self):
        self.delete(user_id=self.customer.user_id)                           # someone else's id
        self.set_status('confirmed')
        self.delete()                                                        # an open booking
        for user_id in (self.profile.user_id, self.customer.user_id):
            user = User.objects.get(user_id=user_id)
            self.assertTrue(user.is_active)
            self.assertIsNone(user.self_deactivated_at)

    def test_an_account_switched_off_by_an_admin_carries_no_stamp(self):
        User.objects.filter(user_id=self.profile.user_id).update(is_active=False)
        self.assertIsNone(User.objects.get(user_id=self.profile.user_id).self_deactivated_at)

    def test_the_refresh_token_from_before_the_delete_gets_nothing(self):
        user = User.objects.get(user_id=self.profile.user_id)
        refresh = generate_refresh_token(user)                               # as login issues it
        User.objects.filter(user_id=user.user_id).update(refresh_token=refresh)
        first = APIClient().post('/auth/token/refresh/', {'refresh_token': refresh}, format='json')
        self.assertEqual(first.status_code, 200, 'the token is valid before the delete')
        refresh = User.objects.get(user_id=user.user_id).refresh_token       # refreshing rotates it: use the current one
        self.artist_client = make_client(User.objects.get(user_id=user.user_id))   # refreshing also issued a new access token
        self.assertEqual(self.delete().status_code, 200)
        resp = APIClient().post('/auth/token/refresh/', {'refresh_token': refresh}, format='json')
        self.assertIn(resp.status_code, (400, 401, 403))
        self.assertNotIn('access_token', str(resp.data))
