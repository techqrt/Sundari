"""T1 of the shared-number work: the database lets one phone number hold one Artist account and one Customer account, and still
refuses a second account in the same role. Only the constraint is covered here (rows made through the model); how sign-up and
login use it comes in later tasks."""
from django.db import IntegrityError, transaction
from django.test import TestCase

from sunndari_apps.authentication.models import User

PHONE = '+919876543210'


class PhoneUniquePerRoleTest(TestCase):

    def make(self, role, phone=PHONE, **extra):
        return User.objects.create(phone_number=phone, role=role, **extra)

    def refused(self, role, phone=PHONE):
        try:
            with transaction.atomic():
                self.make(role, phone)
        except IntegrityError:
            return True
        return False

    def test_one_number_can_hold_an_artist_and_a_customer(self):
        artist, customer = self.make('artist'), self.make('customer')
        self.assertNotEqual(artist.user_id, customer.user_id)
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 2)

    def test_the_two_accounts_stay_separate_rows_with_their_own_data(self):
        artist = self.make('artist', name='Asha', fcm_token='tok-artist')
        customer = self.make('customer', name='Chitra', fcm_token='tok-customer')
        artist.refresh_from_db()
        customer.refresh_from_db()
        self.assertEqual((artist.name, artist.role, artist.fcm_token), ('Asha', 'artist', 'tok-artist'))
        self.assertEqual((customer.name, customer.role, customer.fcm_token), ('Chitra', 'customer', 'tok-customer'))

    def test_a_second_account_in_the_same_role_is_refused(self):
        self.make('artist')
        self.make('customer')
        self.assertTrue(self.refused('artist'))
        self.assertTrue(self.refused('customer'))
        self.assertEqual(User.objects.filter(phone_number=PHONE).count(), 2)

    def test_the_refusal_is_per_number_so_another_number_is_free(self):
        self.make('artist')
        self.assertFalse(self.refused('artist', '+919123456780'))

    def test_accounts_without_a_number_are_never_compared(self):
        for email in ('a@x.com', 'b@x.com'):
            User.objects.create(email=email, role='artist')
        self.assertEqual(User.objects.filter(phone_number__isnull=True, role='artist').count(), 2)

    def test_an_admin_may_share_a_number_with_a_customer_but_not_with_another_admin(self):
        self.make('customer')
        self.make('admin')
        self.assertTrue(self.refused('admin'))
