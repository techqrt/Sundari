"""Feature 1 of the advance-payment work: the database and config support only.

Nothing reads these fields yet (the 20% calculation, the initiate rules and the accept gate come later), so what
has to hold is that they exist, that every booking and every old behaviour is unaffected by them, and that their
values are constrained."""
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import connection
from django.test import TestCase

from sunndari.config import Configurations
from sunndari_apps.authentication.models import User
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment

from tests.test_customers import (
    make_artist, make_customer, make_sub_category, make_package, make_location_type, make_booking, next_weekday,
)


class AdvanceFieldsTest(TestCase):
    def setUp(self):
        _, _, self.profile = make_artist(phone_number='+919000009701')
        _, self.customer = make_customer(phone_number='+919000009702')
        self.package = make_package(self.profile, sub_category=make_sub_category())
        self.location = make_location_type()

    def booking(self, start='09:00:00', end='10:00:00'):
        return make_booking(self.customer, self.profile, self.package, self.location, next_weekday(2), start, end)

    def test_a_booking_made_the_old_way_is_a_full_payment_booking_with_nothing_else_set(self):
        booking = Booking.objects.get(booking_id=self.booking().booking_id)
        self.assertEqual(booking.payment_option, 'full')
        self.assertIsNone(booking.advance_amount)
        self.assertIsNone(booking.balance_status)
        self.assertIsNone(booking.balance_confirmed_at)
        self.assertIsNone(booking.balance_confirmed_by)

    def test_an_advance_booking_stores_its_amount_and_the_artists_answer(self):
        booking = self.booking()
        confirmer = User.objects.create(phone_number='+919000009703', name='Confirmer')
        Booking.objects.filter(booking_id=booking.booking_id).update(
            payment_option='advance', advance_amount=Decimal('200.00'), balance_status='received',
            balance_confirmed_by=confirmer,
        )
        booking = Booking.objects.get(booking_id=booking.booking_id)
        self.assertEqual(booking.payment_option, 'advance')
        self.assertEqual(booking.advance_amount, Decimal('200.00'))
        self.assertEqual(booking.balance_status, 'received')
        self.assertEqual(booking.balance_confirmed_by_id, confirmer.user_id)

    def test_only_the_defined_values_are_accepted(self):
        booking = Booking.objects.get(booking_id=self.booking().booking_id)
        for field, value in (('payment_option', 'half'), ('payment_option', ''), ('balance_status', 'maybe'),
                             ('balance_status', 'pending')):
            setattr(booking, field, value)
            with self.assertRaises(ValidationError, msg=(field, value)):
                booking.clean_fields(exclude=[f.name for f in Booking._meta.fields if f.name != field])
            booking = Booking.objects.get(booking_id=booking.booking_id)
        for field, value in (('payment_option', 'full'), ('payment_option', 'advance'),
                             ('balance_status', 'received'), ('balance_status', 'not_received'), ('balance_status', None)):
            setattr(booking, field, value)
            booking.clean_fields(exclude=[f.name for f in Booking._meta.fields if f.name != field])

    def test_deleting_the_user_who_answered_does_not_delete_or_block_the_booking(self):
        booking = self.booking()
        confirmer = User.objects.create(phone_number='+919000009704', name='Gone Soon')
        Booking.objects.filter(booking_id=booking.booking_id).update(
            payment_option='advance', advance_amount=Decimal('200.00'), balance_status='not_received',
            balance_confirmed_by=confirmer,
        )
        confirmer.delete()
        booking = Booking.objects.get(booking_id=booking.booking_id)
        self.assertIsNone(booking.balance_confirmed_by_id)
        self.assertEqual(booking.balance_status, 'not_received')     # the answer itself is kept

    def test_the_amount_keeps_two_decimal_places_and_the_booking_total_is_untouched(self):
        booking = self.booking()
        total = Booking.objects.get(booking_id=booking.booking_id).total_amount
        Booking.objects.filter(booking_id=booking.booking_id).update(advance_amount=Decimal('333.33'))
        booking = Booking.objects.get(booking_id=booking.booking_id)
        self.assertEqual(booking.advance_amount, Decimal('333.33'))
        self.assertEqual(booking.total_amount, total)


class AdvanceConfigAndColumnsTest(TestCase):
    def test_the_advance_percentage_defaults_to_twenty(self):
        self.assertEqual(Configurations.advance_payment_percent, 20)
        self.assertIsInstance(Configurations.advance_payment_percent, int)

    def test_the_new_columns_exist_on_the_table_with_the_expected_nullability(self):
        with connection.cursor() as cursor:
            columns = {c.name: c for c in connection.introspection.get_table_description(cursor, 'bookings')}
        for name in ('advance_amount', 'balance_status', 'balance_confirmed_at', 'balance_confirmed_by_id'):
            self.assertIn(name, columns)
            self.assertTrue(columns[name].null_ok, name)
        self.assertIn('payment_option', columns)
        self.assertFalse(columns['payment_option'].null_ok)

    def test_a_declared_balance_payment_will_fit_the_existing_gateway_column(self):
        # Feature 3 records the artist's declared balance as a Payment with this gateway name; the column must hold it
        # without a change to the Payment table.
        self.assertLessEqual(len('artist_declared'), Payment._meta.get_field('gateway').max_length)
