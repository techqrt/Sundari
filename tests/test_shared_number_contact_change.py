"""T4 of the shared-number work: changing the phone number on an account (users/contact/change/*) is refused only when ANOTHER
account IN THE SAME ROLE already uses it, in whatever way it is written. An Artist can move to a number a Customer holds, and the
other way round. The check runs at the request, again at confirmation, and the database has the last word."""
from unittest.mock import patch

from django.db import IntegrityError
from django.test import TestCase
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.authentication.models import User
from sunndari_apps.notifications.models.notification import Notification
from sunndari_apps.users.views.contact_change import ContactChangeView
from tests.test_authentication import make_authenticated_client, make_user

REQUEST = '/users/contact/change/request/'
VERIFY = '/users/contact/change/verify/'
MINE = '+919000000001'
TARGET = '+919876543210'


class SharedNumberContactChangeTest(TestCase):

    def start(self, role='artist'):
        return make_authenticated_client(phone_number=MINE, role=role, email=f'{role}@example.com')

    def request(self, client, phone):
        with patch('sunndari_apps.users.views.contact_change.send_otp_sms') as sms:
            resp = client.post(REQUEST, {'phone_number': phone}, format='json')
        return resp, sms

    def confirm(self, client, user):
        user.refresh_from_db()
        return client.post(VERIFY, {'otp': str(user.contact_otp)}, format='json')

    def message(self, resp):
        return resp.json()['message']

    # ── the other role's number is free to take ──────────────────────────────────────────────────
    def test_an_artist_can_move_to_a_number_a_customer_holds(self):
        client, artist = self.start('artist')
        customer = make_user(phone_number=TARGET, role='customer', name='Chitra')
        resp, sms = self.request(client, TARGET)
        self.assertEqual(resp.status_code, 200, resp.content)
        sms.assert_called_once()
        self.assertEqual(sms.call_args[0][0], TARGET)
        self.assertEqual(self.confirm(client, artist).status_code, 200)
        artist.refresh_from_db()
        customer.refresh_from_db()
        self.assertEqual((artist.phone_number, artist.role), (TARGET, 'artist'))
        self.assertEqual((customer.phone_number, customer.role, customer.name), (TARGET, 'customer', 'Chitra'))
        self.assertEqual(User.objects.filter(phone_number=TARGET).count(), 2)
        self.assertFalse(Notification.objects.filter(user_id=customer.user_id).exists())   # told only the account that changed

    def test_a_customer_can_move_to_a_number_an_artist_holds(self):
        client, customer = self.start('customer')
        make_user(phone_number=TARGET, role='artist')
        self.assertEqual(self.request(client, TARGET)[0].status_code, 200)
        self.assertEqual(self.confirm(client, customer).status_code, 200)
        customer.refresh_from_db()
        self.assertEqual(customer.phone_number, TARGET)

    def test_after_the_move_each_role_still_signs_in_on_the_shared_number(self):
        client, artist = self.start('artist')
        make_user(phone_number=TARGET, role='customer')
        self.request(client, TARGET)
        self.confirm(client, artist)
        anon = APIClient()
        with patch('sunndari_apps.authentication.views.send_otp_sms'):
            for role in ('artist', 'customer'):
                resp = anon.post('/auth/phone-otp/request/', {'phone_number': TARGET, 'role': role}, format='json')
                self.assertEqual(resp.status_code, 200, role)
                code = User.objects.get(phone_number=TARGET, role=role).otp
                signed_in = anon.post('/auth/phone-otp/verify/', {'phone_number': TARGET, 'otp': str(code), 'role': role}, format='json')
                self.assertEqual(signed_in.json()['data']['role'], role)

    # ── the same role keeps the number to one account ────────────────────────────────────────────
    def test_a_number_another_account_in_the_same_role_holds_is_refused_in_any_spelling(self):
        for role in ('artist', 'customer'):
            User.objects.filter(phone_number__endswith='9876543210').delete()
            client, user = make_authenticated_client(phone_number=f'+9190000000{1 if role == "artist" else 2}', role=role,
                                                     email=f'{role}1@example.com')
            make_user(phone_number=TARGET, role=role, email=f'{role}2@example.com')
            for written in (TARGET, '9876543210', '919876543210'):
                User.objects.filter(user_id=user.user_id).update(contact_otp_requested_at=None)
                resp, sms = self.request(client, written)
                self.assertEqual(resp.status_code, 400, (role, written))
                self.assertIn(Constants.mobile_number_not_unique, self.message(resp))
                sms.assert_not_called()
            user.refresh_from_db()
            self.assertIsNone(user.pending_phone_number)
            self.assertIsNone(user.contact_otp)

    def test_asking_to_keep_the_current_number_is_still_the_same_number_error(self):
        client, user = self.start('artist')
        resp, sms = self.request(client, MINE)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.contact_change_same, self.message(resp))
        sms.assert_not_called()

    # ── at confirmation ──────────────────────────────────────────────────────────────────────────
    def test_a_same_role_account_taking_the_number_before_confirmation_stops_the_change(self):
        client, artist = self.start('artist')
        self.request(client, TARGET)
        make_user(phone_number=TARGET, role='artist', email='other@example.com')
        resp = self.confirm(client, artist)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.mobile_number_not_unique, self.message(resp))
        artist.refresh_from_db()
        self.assertEqual(artist.phone_number, MINE)
        self.assertIsNone(artist.pending_phone_number)
        self.assertIsNone(artist.contact_otp)
        self.assertFalse(Notification.objects.filter(user_id=artist.user_id).exists())

    def test_a_same_role_account_that_wrote_the_number_differently_also_stops_the_change(self):
        # The database compares exact strings, so only the application check can see that these are one number.
        client, artist = self.start('artist')
        self.request(client, TARGET)                                   # '+919876543210'
        make_user(phone_number='9876543210', role='artist', email='other@example.com')
        resp = self.confirm(client, artist)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.mobile_number_not_unique, self.message(resp))
        artist.refresh_from_db()
        self.assertEqual(artist.phone_number, MINE)

    def test_the_other_role_taking_the_number_before_confirmation_does_not_stop_it(self):
        client, artist = self.start('artist')
        self.request(client, TARGET)
        make_user(phone_number=TARGET, role='customer')
        self.assertEqual(self.confirm(client, artist).status_code, 200)
        artist.refresh_from_db()
        self.assertEqual(artist.phone_number, TARGET)

    def test_the_database_refusing_at_the_last_moment_is_a_clean_400_and_changes_nothing(self):
        client, artist = self.start('artist')
        self.request(client, TARGET)
        make_user(phone_number=TARGET, role='artist', email='other@example.com')
        with patch.object(ContactChangeView, '_phone_taken', return_value=False):      # both checks missed the other account
            resp = self.confirm(client, artist)
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn(Constants.mobile_number_not_unique, self.message(resp))
        artist.refresh_from_db()
        self.assertEqual(artist.phone_number, MINE)
        self.assertIsNone(artist.pending_phone_number)
        self.assertIsNone(artist.contact_otp)
        self.assertEqual(User.objects.filter(phone_number=TARGET, role='artist').count(), 1)
        self.assertFalse(Notification.objects.filter(user_id=artist.user_id).exists())

    def test_the_database_refusing_an_email_at_the_last_moment_is_a_clean_400_too(self):
        client, user = self.start('artist')
        with patch('sunndari_apps.users.views.contact_change.send_otp_email'):
            client.post(REQUEST, {'email': 'fresh@example.com'}, format='json')
        real_save = User.save
        calls = []

        def refuse_the_first_save(instance, *args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise IntegrityError('UNIQUE constraint failed: users.email')
            return real_save(instance, *args, **kwargs)

        user.refresh_from_db()
        with patch.object(User, 'save', refuse_the_first_save):
            resp = client.post(VERIFY, {'otp': str(user.contact_otp)}, format='json')
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn(Constants.email_not_unique, self.message(resp))
        user.refresh_from_db()
        self.assertEqual(user.email, 'artist@example.com')
        self.assertIsNone(user.pending_email)

    def test_a_successful_change_still_works_end_to_end_and_the_code_is_single_use(self):
        client, user = self.start('customer')
        self.assertEqual(self.request(client, '+919123456780')[0].status_code, 200)
        user.refresh_from_db()
        code = user.contact_otp
        self.assertEqual(client.post(VERIFY, {'otp': str(code)}, format='json').status_code, 200)
        user.refresh_from_db()
        self.assertEqual(user.phone_number, '+919123456780')
        self.assertIsNone(user.contact_otp)
        self.assertEqual(client.post(VERIFY, {'otp': str(code)}, format='json').status_code, 400)
        self.assertTrue(Notification.objects.filter(user_id=user.user_id, type='contact_changed').exists())
