"""Task 2 of the Customer promo codes: the discount rule shared with the artist registration fee, the checks that decide whether
a customer may use a code, the quote for a booking, and the discount counting as settled value once its payment is paid.
Nothing here starts a payment or reserves a use: the quote only works an answer out."""
from datetime import date
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from sunndari.constants import Constants
from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.artists.registration_fee import RegistrationFee
from sunndari_apps.authentication.models import User
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.customers.models import Booking
from sunndari_apps.customers.promo import BookingPromo
from sunndari_apps.payments.models import Payment
from tests.booking_address import address_for
from tests.test_failure_modes import GatewayFixture

D = Decimal


class DiscountMathTest(TestCase):

    def test_the_discount_is_the_percent_of_the_amount_rounded_half_up_to_two_places(self):
        for amount, percent, expected in (
            ('2000.00', '10', '200.00'), ('1999.00', '33.33', '666.27'), ('10.50', '5', '0.53'),      # 0.525 rounds up
            ('0.50', '1', '0.01'), ('100.00', '0', '0.00'), ('999.99', '100', '999.99'), ('1250.00', '50', '625.00'),
        ):
            self.assertEqual(PromoCode.discount_amount(D(amount), D(percent)), D(expected), (amount, percent))

    def test_the_artist_registration_fee_uses_the_same_rule(self):
        for percent in (0, 25, 33.33, 50, 75, 99.99, 100):
            fee = RegistrationFee.fee()
            self.assertEqual(RegistrationFee.calculate(percent)['discount'], PromoCode.discount_amount(fee, D(str(percent))))
            self.assertEqual(RegistrationFee.calculate(percent)['payable'], fee - PromoCode.discount_amount(fee, D(str(percent))))

    def test_a_discount_never_goes_below_nothing_or_above_the_amount(self):
        for percent in ('1', '50', '99.99', '100'):
            discount = PromoCode.discount_amount(D('1234.56'), D(percent))
            self.assertTrue(D('0') <= discount <= D('1234.56'), percent)


class PromoFixture(GatewayFixture):
    """The customer, the artist and a ₹2000 booking of the shared fixture, plus helpers to make payments and uses."""

    def setUp(self):
        super().setUp()
        self.pending = PaymentStatus.objects.get(name='pending')
        self.paid = PaymentStatus.objects.get(name='paid')
        self.promo = self.code('SAVE10', 10)

    def code(self, code, percent, **extra):
        return PromoCode.objects.create(code=code, discount_percent=percent, audience='customer', **extra)

    def payment(self, booking_id=None, amount='1800.00', customer=None, paid=False):
        payment_id = Payment().create(
            booking_id=booking_id or self.booking_id, customer_id=(customer or self.customer).user_id, artist_id=self.profile.artist_id,
            amount=D(amount), commission_amount=0, artist_payout_amount=0, status_id=self.pending.status_id)
        if paid:
            Payment.mark_paid(payment_id=payment_id, gateway_payment_id=f'pay_{payment_id}', status_id=self.paid.status_id)
        return Payment.objects.get(pk=payment_id)

    def use(self, promo=None, payment=None, customer=None, status='reserved', discount='200.00'):
        return PromoRedemption.objects.create(
            promo=promo or self.promo, customer=customer or self.customer, payment=payment or self.payment(),
            discount_amount=D(discount), status=status)

    def another_customer(self, phone='+919200000050'):
        return User.objects.create(phone_number=phone, role='customer', name='Another')

    def second_booking(self):
        first = Booking.objects.get(booking_id=self.booking_id)
        body = {'artist_id': self.profile.artist_id, 'package_id': self.package.package_id, 'location_type_id': first.location_type_id,
                'booking_date': first.booking_date.strftime('%d-%m-%y'), 'start_time': '12:00:00', **address_for(self.client)}
        resp = self.client.post('/customers/bookings/create/', body, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        return resp.data['data']['booking_id']

    def set_booking(self, **fields):
        Booking.objects.filter(booking_id=self.booking_id).update(**fields)


class FindUsableTest(PromoFixture, TestCase):

    def find(self, code='SAVE10', **extra):
        return PromoCode.find_usable(code, 'customer', customer_id=extra.pop('customer_id', self.customer.user_id), **extra)

    def refused_with(self, message, code='SAVE10', **extra):
        with self.assertRaises(ValueError) as caught:
            self.find(code, **extra)
        self.assertEqual(str(caught.exception), message)

    def test_a_live_code_is_usable_whatever_the_capital_letters_or_spaces(self):
        for typed in ('SAVE10', 'save10', '  Save10 '):
            self.assertEqual(self.find(typed), self.promo)

    def test_an_unknown_empty_or_switched_off_code_is_invalid(self):
        self.refused_with(Constants.promo_invalid, 'NOPE')
        self.refused_with(Constants.promo_invalid, '')
        self.refused_with(Constants.promo_invalid, None)
        PromoCode.objects.filter(pk=self.promo.pk).update(is_active=False)
        self.refused_with(Constants.promo_invalid)

    def test_a_code_of_the_other_audience_is_invalid(self):
        PromoCode.objects.create(code='ARTISTONLY', discount_percent=50)                    # an artist code
        self.refused_with(Constants.promo_invalid, 'ARTISTONLY')
        with self.assertRaises(ValueError) as caught:                                          # a customer code, asked for as an artist
            PromoCode.find_usable('SAVE10', 'artist', artist_id=self.profile.artist_id)
        self.assertEqual(str(caught.exception), Constants.promo_invalid)

    def test_a_code_outside_its_dates_is_not_valid_at_this_time(self):
        now = timezone.now()
        PromoCode.objects.filter(pk=self.promo.pk).update(valid_until=now - timezone.timedelta(minutes=1))
        self.refused_with(Constants.promo_expired)
        PromoCode.objects.filter(pk=self.promo.pk).update(valid_until=None, valid_from=now + timezone.timedelta(hours=1))
        self.refused_with(Constants.promo_expired)
        PromoCode.objects.filter(pk=self.promo.pk).update(
            valid_from=now - timezone.timedelta(hours=1), valid_until=now + timezone.timedelta(hours=1))
        self.assertEqual(self.find(), self.promo)

    def test_a_customer_who_holds_a_live_use_cannot_use_the_code_again_but_a_released_use_frees_it(self):
        for status in ('reserved', 'redeemed'):
            PromoRedemption.objects.all().delete()
            self.use(status=status)
            self.refused_with(Constants.promo_already_used)
        PromoRedemption.objects.update(status='released')
        self.assertEqual(self.find(), self.promo)

    def test_another_customers_use_does_not_block_this_customer(self):
        self.use(customer=self.another_customer())
        self.assertEqual(self.find(), self.promo)

    def test_a_use_held_on_the_same_booking_does_not_block_coming_back_to_it(self):
        self.use(payment=self.payment(self.booking_id))
        self.refused_with(Constants.promo_already_used)
        self.assertEqual(self.find(except_booking_id=self.booking_id), self.promo)

    def test_a_use_held_on_another_booking_of_the_same_customer_still_blocks(self):
        other = self.second_booking()
        self.use(payment=self.payment(other))
        self.refused_with(Constants.promo_already_used, except_booking_id=self.booking_id)

    def test_the_overall_limit_counts_live_uses_by_everyone(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(max_redemptions=1)
        stranger = self.another_customer()
        held = self.use(customer=stranger, payment=self.payment(customer=stranger))
        self.refused_with(Constants.promo_fully_redeemed)
        PromoRedemption.objects.filter(pk=held.pk).update(status='released')
        self.assertEqual(self.find(), self.promo)
        PromoCode.objects.filter(pk=self.promo.pk).update(max_redemptions=None)
        self.use(customer=stranger, payment=self.payment(customer=stranger))
        self.assertEqual(self.find(), self.promo)                                              # no limit set

    def test_the_artist_side_still_counts_an_artists_own_use(self):
        from sunndari_apps.artists.models import ArtistRegistrationPayment
        artist_code = PromoCode.objects.create(code='ARTIST50', discount_percent=50)
        registration = ArtistRegistrationPayment.objects.create(
            artist=self.profile, fee_amount=D('1999.00'), payable_amount=D('1999.00'), status=self.pending)
        PromoRedemption.objects.create(promo=artist_code, artist=self.profile, registration_payment=registration)
        with self.assertRaises(ValueError) as caught:
            PromoCode.find_usable('ARTIST50', 'artist', artist_id=self.profile.artist_id)
        self.assertEqual(str(caught.exception), Constants.promo_already_used)


class QuoteTest(PromoFixture, TestCase):

    def quote(self, code='SAVE10', booking_id=None, customer=None):
        return BookingPromo.quote(booking_id or self.booking_id, (customer or self.customer).user_id, code)

    def refused_with(self, message, **extra):
        with self.assertRaises(ValueError) as caught:
            self.quote(**extra)
        self.assertEqual(str(caught.exception), message)

    def test_ten_percent_of_a_two_thousand_booking(self):
        quote = self.quote()
        self.assertEqual((quote['total'], quote['discount_percent'], quote['discount'], quote['payable']),
                         (D('2000.00'), D('10.00'), D('200.00'), D('1800.00')))
        self.assertEqual(quote['promo'], self.promo)

    def test_the_amounts_come_from_the_booking_and_the_stored_code(self):
        self.set_booking(total_amount=D('1999.99'))
        PromoCode.objects.filter(pk=self.promo.pk).update(discount_percent=D('33.33'))
        expected = PromoCode.discount_amount(D('1999.99'), D('33.33'))
        quote = self.quote()
        self.assertEqual((quote['discount'], quote['payable']), (expected, D('1999.99') - expected))

    def test_a_full_discount_leaves_nothing_to_pay(self):
        self.code('FREE', 100)
        quote = self.quote('free')
        self.assertEqual((quote['discount'], quote['payable']), (D('2000.00'), D('0.00')))

    def test_a_leftover_below_one_rupee_cannot_be_charged_so_the_code_is_refused(self):
        self.set_booking(total_amount=D('100.00'))
        self.code('NEARLY', D('99.50'))
        self.refused_with(Constants.promo_not_applicable_booking, code='NEARLY')               # ₹0.50 would be left
        self.code('EXACT', 99)
        self.assertEqual(self.quote('EXACT')['payable'], D('1.00'))                              # ₹1 is the least the gateway takes

    def test_a_booking_too_small_to_discount_is_refused(self):
        # Under ₹1 there is nothing the gateway could charge after a discount, and a 1% discount rounds to ₹0.00.
        self.set_booking(total_amount=D('0.40'))
        self.refused_with(Constants.promo_not_applicable_booking)
        self.set_booking(total_amount=D('0.04'))
        self.code('ONE', 1)
        self.refused_with(Constants.promo_not_applicable_booking, code='ONE')

    def test_only_the_customers_own_booking_can_be_quoted(self):
        self.refused_with(Constants.booking_not_found, customer=self.another_customer())
        self.refused_with(Constants.booking_not_found, booking_id=999999)

    def test_a_bad_code_is_refused_with_the_code_message(self):
        self.refused_with(Constants.promo_invalid, code='NOPE')
        PromoCode.objects.create(code='ARTISTONLY', discount_percent=50)
        self.refused_with(Constants.promo_invalid, code='ARTISTONLY')

    def test_a_closed_booking_cannot_be_discounted(self):
        for name in ('cancelled', 'completed', 'no_show'):
            from sunndari_apps.core.models.booking_status import BookingStatus
            Booking.objects.filter(booking_id=self.booking_id).update(status=BookingStatus.objects.get(name=name))
            self.refused_with(Constants.promo_not_applicable_booking)

    def test_a_booking_on_the_advance_plan_is_refused_for_now(self):
        self.set_booking(payment_option='advance', advance_amount=D('400.00'))
        self.refused_with(Constants.promo_advance_booking)

    def test_a_booking_that_already_has_money_applied_is_refused(self):
        self.payment(amount='500.00', paid=True)
        self.refused_with(Constants.promo_not_applicable_booking)

    def test_a_fully_paid_booking_is_refused(self):
        self._pay()
        self.refused_with(Constants.promo_not_applicable_booking)

    def test_coming_back_to_the_booking_after_a_failed_attempt_can_apply_the_code_again(self):
        self.use(payment=self.payment(self.booking_id))                                          # the earlier attempt still holds it
        self.assertEqual(self.quote()['payable'], D('1800.00'))

    def test_a_use_on_another_booking_blocks_the_code_here(self):
        other = self.second_booking()
        self.use(payment=self.payment(other))
        self.refused_with(Constants.promo_already_used)

    def test_quoting_records_nothing(self):
        before = (PromoRedemption.objects.count(), Payment.objects.count(), PromoCode.objects.count())
        self.quote()
        self.quote()
        self.assertEqual((PromoRedemption.objects.count(), Payment.objects.count(), PromoCode.objects.count()), before)


class SettledTotalsWithPromoTest(PromoFixture, TestCase):

    def settled(self, booking_id=None):
        booking_id = booking_id or self.booking_id
        return Payment.total_settled_for_booking(booking_id), Payment.settled_totals([booking_id]).get(booking_id, D('0'))

    def test_a_paid_payment_and_its_discount_together_settle_the_booking(self):
        self.use(payment=self.payment(amount='1800.00', paid=True), status='redeemed')
        self.assertEqual(self.settled(), (D('2000.00'), D('2000.00')))

    def test_a_reserved_use_on_a_paid_payment_counts_too(self):
        self.use(payment=self.payment(amount='1800.00', paid=True), status='reserved')
        self.assertEqual(self.settled()[0], D('2000.00'))

    def test_a_discount_on_a_payment_that_is_not_paid_does_not_count(self):
        self.use(payment=self.payment(amount='1800.00', paid=False), status='reserved')
        self.assertEqual(self.settled(), (0, D('0')))

    def test_a_released_use_does_not_count(self):
        self.use(payment=self.payment(amount='1800.00', paid=True), status='released')
        self.assertEqual(self.settled()[0], D('1800.00'))

    def test_a_refunded_payment_takes_its_discount_with_it(self):
        payment = self.payment(amount='1800.00', paid=True)
        self.use(payment=payment, status='redeemed')
        Payment.objects.filter(pk=payment.pk).update(status=PaymentStatus.objects.get(name='refunded'))
        self.assertEqual(self.settled(), (0, D('0')))

    def test_without_a_promo_only_the_cash_counts_as_before(self):
        self.payment(amount='700.00', paid=True)
        self.assertEqual(self.settled(), (D('700.00'), D('700.00')))

    def test_one_booking_with_a_promo_does_not_change_another(self):
        other = self.second_booking()
        self.use(payment=self.payment(amount='1800.00', paid=True), status='redeemed')
        self.payment(other, amount='300.00', paid=True)
        totals = Payment.settled_totals([self.booking_id, other])
        self.assertEqual((totals[self.booking_id], totals[other]), (D('2000.00'), D('300.00')))

    def test_a_booking_settled_by_cash_and_a_discount_cannot_be_paid_again(self):
        self.use(payment=self.payment(amount='1800.00', paid=True), status='redeemed')
        resp = self._initiate()
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.payment_already_completed, resp.json()['message'])

    def test_the_artist_can_accept_a_booking_settled_by_cash_and_a_discount(self):
        self.use(payment=self.payment(amount='1800.00', paid=True), status='redeemed')
        resp = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(Booking.objects.get(booking_id=self.booking_id).status.name, 'confirmed')

    def test_the_artist_cannot_accept_when_cash_alone_falls_short_and_there_is_no_discount(self):
        self.payment(amount='1800.00', paid=True)
        resp = self.artist_client.put('/artists/bookings/update_status/', {'booking_id': self.booking_id, 'status': 'confirmed'}, format='json')
        self.assertEqual(resp.status_code, 400)
