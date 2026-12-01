"""Task 1 of the Customer promo codes: the data and the admin. A promo code now has an audience (artist or customer) and a
"show in app" switch; a redemption can belong to an artist's registration payment or to a customer's booking payment;
the admin has a separate section for Customer codes; and an Artist registration accepts only Artist codes.

Nothing here creates or uses a redemption for a customer yet (that is a later task): these tests are about the
structure, the admin and the Artist side staying exactly as it was."""
from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse

from sunndari.constants import Constants
from sunndari_apps.artists.models import (
    ArtistProfile, ArtistRegistrationPayment, CustomerPromoCode, PromoCode, PromoRedemption,
)
from sunndari_apps.core.models.payment_status import PaymentStatus
from sunndari_apps.payments.models import Payment
from tests.test_customers import make_artist, seed_payment_statuses
from tests.test_failure_modes import GatewayFixture

GATEWAY = 'sunndari_apps.artists.registration_payment_service.RazorpayGateway.get_client'
VALIDATE = '/artists/registration/promo/validate/'
INITIATE = '/artists/registration/payment/initiate/'


def refused(operation) -> bool:
    try:
        with transaction.atomic():
            operation()
    except IntegrityError:
        return True
    return False


class PromoCodeModelTest(TestCase):

    def test_a_new_code_is_an_artist_code_that_is_not_listed(self):
        promo = PromoCode.objects.create(code=' launch ', discount_percent=50)
        self.assertEqual((promo.code, promo.audience, promo.show_in_app), ('LAUNCH', 'artist', False))

    def test_the_customer_section_is_the_same_table_with_the_customer_audience(self):
        promo = CustomerPromoCode(code='newyear', discount_percent=10, audience='customer', show_in_app=True)
        promo.save()
        row = PromoCode.objects.get(code='NEWYEAR')
        self.assertEqual((row.audience, row.show_in_app), ('customer', True))
        self.assertEqual(PromoCode.objects.count(), 1)

    def test_a_code_text_belongs_to_one_audience_only(self):
        PromoCode.objects.create(code='SAVE10', discount_percent=10)
        self.assertTrue(refused(lambda: CustomerPromoCode.objects.create(code='save10', discount_percent=5, audience='customer')))
        self.assertEqual(PromoCode.objects.count(), 1)

    def test_the_audience_cannot_be_edited_in_a_form(self):
        self.assertFalse(PromoCode._meta.get_field('audience').editable)


class RedemptionStructureTest(GatewayFixture, TestCase):
    """The same table now holds an artist's redemption (a registration payment) or a customer's (a booking payment)."""

    def setUp(self):
        super().setUp()
        self.promo = PromoCode.objects.create(code='BOOK10', discount_percent=10, audience='customer')
        self.other = PromoCode.objects.create(code='BOOK20', discount_percent=20, audience='customer')
        self.pending = PaymentStatus.objects.get(name='pending')
        self.payment = self.new_payment()
        _, _, self.artist = make_artist(phone_number='+919100009001', approved=False)
        self.registration = ArtistRegistrationPayment.objects.create(
            artist=self.artist, fee_amount=Decimal('1999.00'), payable_amount=Decimal('1999.00'), status=self.pending)

    def new_payment(self):
        return Payment().create(
            booking_id=self.booking_id, customer_id=self.customer.user_id, artist_id=self.profile.artist_id,
            amount=Decimal('100.00'), commission_amount=0, artist_payout_amount=0, status_id=self.pending.status_id,
        ) and Payment.objects.order_by('-payment_id').first()

    def customer_side(self, promo=None, payment=None, **extra):
        return PromoRedemption(
            promo=promo or self.promo, customer=self.customer, payment=payment or self.payment,
            discount_amount=Decimal('10.00'), **extra)

    def artist_side(self, promo=None):
        return PromoRedemption(promo=promo or self.promo, artist=self.artist, registration_payment=self.registration)

    def test_an_artists_redemption_and_a_customers_both_save(self):
        self.artist_side().save()
        self.customer_side(promo=self.other).save()
        self.assertEqual(PromoRedemption.objects.count(), 2)
        saved = PromoRedemption.objects.get(customer=self.customer)
        self.assertEqual((saved.payment_id, saved.discount_amount, saved.artist_id, saved.registration_payment_id),
                         (self.payment.payment_id, Decimal('10.00'), None, None))

    def test_a_redemption_must_belong_to_exactly_one_side(self):
        both = self.artist_side()
        both.customer, both.payment = self.customer, self.payment
        self.assertTrue(refused(both.save))
        no_payment = PromoRedemption(promo=self.promo, customer=self.customer)
        self.assertTrue(refused(no_payment.save))
        no_registration = PromoRedemption(promo=self.promo, artist=self.artist)
        self.assertTrue(refused(no_registration.save))
        neither = PromoRedemption(promo=self.promo)
        self.assertTrue(refused(neither.save))
        self.assertEqual(PromoRedemption.objects.count(), 0)

    def test_a_customer_holds_one_live_use_of_a_code_and_gets_it_back_when_released(self):
        first = self.customer_side()
        first.save()
        second_payment = self.new_payment()
        self.assertTrue(refused(self.customer_side(payment=second_payment).save))
        PromoRedemption.objects.filter(pk=first.pk).update(status='released')
        self.customer_side(payment=second_payment).save()
        self.assertEqual(PromoRedemption.objects.filter(status__in=['reserved', 'redeemed']).count(), 1)

    def test_different_customers_can_each_use_the_same_code(self):
        self.customer_side().save()
        from sunndari_apps.authentication.models import User
        other_customer = User.objects.create(phone_number='+919100009002', role='customer', name='Other')
        other_payment = Payment().create(
            booking_id=self.booking_id, customer_id=other_customer.user_id, artist_id=self.profile.artist_id,
            amount=Decimal('100.00'), commission_amount=0, artist_payout_amount=0, status_id=self.pending.status_id,
        ) and Payment.objects.order_by('-payment_id').first()
        PromoRedemption(promo=self.promo, customer=other_customer, payment=other_payment, discount_amount=Decimal('5.00')).save()
        self.assertEqual(PromoRedemption.objects.filter(promo=self.promo).count(), 2)

    def test_one_payment_can_carry_only_one_redemption(self):
        self.customer_side().save()
        self.assertTrue(refused(self.customer_side(promo=self.other).save))

    def test_the_artist_rule_of_one_live_use_per_code_is_unchanged(self):
        self.artist_side().save()
        second = ArtistRegistrationPayment.objects.create(
            artist=self.artist, fee_amount=Decimal('1999.00'), payable_amount=Decimal('1999.00'), status=self.pending)
        again = PromoRedemption(promo=self.promo, artist=self.artist, registration_payment=second)
        self.assertTrue(refused(again.save))

    def test_the_old_artist_redemptions_still_report_their_status_and_count_as_used(self):
        redemption = self.artist_side()
        redemption.save()
        self.assertEqual(self.promo.redemptions.filter(status__in=['reserved', 'redeemed']).count(), 1)
        self.assertEqual(str(redemption), f'Redemption #{redemption.redemption_id} (reserved)')


class ArtistRegistrationKeepsToArtistCodesTest(TestCase):
    """A customer code must never discount the artist registration fee, and an artist code behaves exactly as before."""

    def setUp(self):
        seed_payment_statuses()
        self.client_, _, self.profile = make_artist(phone_number='+919100009101')
        ArtistProfile.objects.filter(artist_id=self.profile.artist_id).update(registration_fee_exempt=False)
        self.gateway = MagicMock()
        self.gateway.order.create.side_effect = lambda data: {'id': f"order_{data['receipt']}", 'amount': data['amount']}
        patcher = patch(GATEWAY, return_value=self.gateway)
        patcher.start()
        self.addCleanup(patcher.stop)
        PromoCode.objects.create(code='ARTIST50', discount_percent=50)
        PromoCode.objects.create(code='CUST50', discount_percent=50, audience='customer', show_in_app=True)

    def test_an_artist_code_still_discounts_the_fee(self):
        resp = self.client_.post(VALIDATE, {'promo_code': 'artist50'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data['data']['payableAmount'], '999.50')
        resp = self.client_.post(INITIATE, {'promo_code': 'ARTIST50'}, format='json')
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(PromoRedemption.objects.get().artist_id, self.profile.artist_id)

    def test_a_customer_code_is_an_invalid_promo_code_for_an_artist(self):
        resp = self.client_.post(VALIDATE, {'promo_code': 'cust50'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.promo_invalid, resp.json()['message'])
        resp = self.client_.post(INITIATE, {'promo_code': 'CUST50'}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.promo_invalid, resp.json()['message'])
        self.assertEqual(ArtistRegistrationPayment.objects.count(), 0)
        self.assertEqual(PromoRedemption.objects.count(), 0)


class PromoCodeAdminTest(TestCase):

    def setUp(self):
        admin_user = get_user_model().objects.create_superuser(
            username='promo-admin', email='promo-admin@example.com', password='test-password')
        self.client.force_login(admin_user)
        self.artist_add = reverse('admin:artists_promocode_add')
        self.customer_add = reverse('admin:artists_customerpromocode_add')

    def customer_code(self, code='NEWYEAR', **extra):
        return CustomerPromoCode.objects.create(code=code, discount_percent=10, audience='customer', **extra)

    def change_url(self, section, promo):
        return reverse(f'admin:artists_{section}_change', args=[promo.pk])

    def form(self, **extra):
        return {'code': 'newyear', 'discount_percent': '15', 'is_active': 'on', 'show_in_app': 'on', 'max_redemptions': '100', **extra}

    # ── the pages open ───────────────────────────────────────────────────────────────────────────
    def test_both_sections_and_the_redemption_list_open(self):
        for name in ('artists_promocode_changelist', 'artists_customerpromocode_changelist', 'artists_promoredemption_changelist',
                     'artists_promocode_add', 'artists_customerpromocode_add'):
            self.assertEqual(self.client.get(reverse(f'admin:{name}')).status_code, 200, name)

    # ── Customer codes: create, edit, activate and deactivate ────────────────────────────────────
    def test_the_admin_creates_a_customer_code(self):
        resp = self.client.post(self.customer_add, self.form())
        self.assertEqual(resp.status_code, 302, getattr(resp, 'context_data', None) and resp.context_data['adminform'].form.errors)
        promo = PromoCode.objects.get()
        self.assertEqual((promo.code, promo.audience, promo.discount_percent, promo.show_in_app, promo.max_redemptions, promo.is_active),
                         ('NEWYEAR', 'customer', Decimal('15.00'), True, 100, True))

    def test_the_admin_sets_the_validity_dates(self):
        resp = self.client.post(self.customer_add, self.form(
            valid_from_0='2026-12-01', valid_from_1='00:00:00', valid_until_0='2026-12-31', valid_until_1='23:59:59'))
        self.assertEqual(resp.status_code, 302)
        promo = PromoCode.objects.get()
        self.assertEqual((promo.valid_from.date().isoformat(), promo.valid_until.date().isoformat()), ('2026-12-01', '2026-12-31'))

    def test_the_admin_edits_a_customer_code_and_it_stays_a_customer_code(self):
        promo = self.customer_code()
        resp = self.client.post(self.change_url('customerpromocode', promo), self.form(
            code='NEWYEAR', discount_percent='20', audience='artist', show_in_app=''))
        self.assertEqual(resp.status_code, 302)
        promo.refresh_from_db()
        self.assertEqual((promo.discount_percent, promo.audience, promo.show_in_app), (Decimal('20.00'), 'customer', False))

    def test_the_admin_deactivates_and_reactivates_a_customer_code(self):
        promo = self.customer_code()
        url = self.change_url('customerpromocode', promo)
        self.client.post(url, {'code': 'NEWYEAR', 'discount_percent': '10'})                 # is_active left out: switched off
        promo.refresh_from_db()
        self.assertFalse(promo.is_active)
        self.client.post(url, {'code': 'NEWYEAR', 'discount_percent': '10', 'is_active': 'on'})
        promo.refresh_from_db()
        self.assertTrue(promo.is_active)

    def test_a_percent_outside_1_to_100_is_refused(self):
        for percent in ('0', '101', '-5'):
            resp = self.client.post(self.customer_add, self.form(discount_percent=percent))
            self.assertEqual(resp.status_code, 200, percent)
        self.assertEqual(PromoCode.objects.count(), 0)

    def test_a_code_already_used_by_the_other_audience_is_refused_cleanly(self):
        PromoCode.objects.create(code='LAUNCH', discount_percent=50)
        resp = self.client.post(self.customer_add, self.form(code='launch'))
        self.assertEqual(resp.status_code, 200)                                              # the form shows an error, no crash
        self.assertEqual(PromoCode.objects.count(), 1)

    # ── the two sections stay apart ──────────────────────────────────────────────────────────────
    def test_each_section_lists_only_its_own_codes(self):
        PromoCode.objects.create(code='ARTISTONLY', discount_percent=50)
        self.customer_code('CUSTONLY')
        artist_page = self.client.get(reverse('admin:artists_promocode_changelist')).content.decode()
        customer_page = self.client.get(reverse('admin:artists_customerpromocode_changelist')).content.decode()
        self.assertIn('ARTISTONLY', artist_page)
        self.assertNotIn('CUSTONLY', artist_page)
        self.assertIn('CUSTONLY', customer_page)
        self.assertNotIn('ARTISTONLY', customer_page)

    def test_a_code_cannot_be_opened_through_the_other_section(self):
        artist_code = PromoCode.objects.create(code='ARTISTONLY', discount_percent=50)
        customer_code = self.customer_code('CUSTONLY')
        self.assertIn(self.client.get(self.change_url('customerpromocode', artist_code)).status_code, (302, 404))
        self.assertIn(self.client.get(self.change_url('promocode', customer_code)).status_code, (302, 404))
        before = PromoCode.objects.get(pk=artist_code.pk).discount_percent
        self.client.post(self.change_url('customerpromocode', artist_code), self.form(code='ARTISTONLY', discount_percent='99'))
        self.assertEqual(PromoCode.objects.get(pk=artist_code.pk).discount_percent, before)

    def test_the_artist_section_makes_artist_codes_and_cannot_list_them_in_the_app(self):
        resp = self.client.post(self.artist_add, self.form(code='welcome', show_in_app='on'))
        self.assertEqual(resp.status_code, 302)
        promo = PromoCode.objects.get()
        self.assertEqual((promo.audience, promo.show_in_app), ('artist', False))

    def test_the_artist_section_looks_and_works_as_before(self):
        promo = PromoCode.objects.create(code='LAUNCH', discount_percent=50, max_redemptions=3)
        self.client.post(self.change_url('promocode', promo), {'code': 'LAUNCH', 'discount_percent': '40', 'is_active': 'on'})
        promo.refresh_from_db()
        self.assertEqual((promo.discount_percent, promo.audience, promo.is_active), (Decimal('40.00'), 'artist', True))
        page = self.client.get(reverse('admin:artists_promocode_changelist')).content.decode()
        self.assertIn('LAUNCH', page)
        self.assertNotIn('Show in app', page)


class CustomerRedemptionInTheAdminTest(GatewayFixture, TestCase):

    def test_a_customers_redemption_shows_the_customer_and_counts_as_used(self):
        admin_user = get_user_model().objects.create_superuser(
            username='promo-admin-2', email='promo-admin-2@example.com', password='test-password')
        self.client.force_login(admin_user)
        promo = CustomerPromoCode.objects.create(code='BOOK10', discount_percent=10, audience='customer')
        pending = PaymentStatus.objects.get(name='pending')
        Payment().create(booking_id=self.booking_id, customer_id=self.customer.user_id, artist_id=self.profile.artist_id,
                         amount=Decimal('100.00'), commission_amount=0, artist_payout_amount=0, status_id=pending.status_id)
        payment = Payment.objects.order_by('-payment_id').first()
        PromoRedemption.objects.create(promo=promo, customer=self.customer, payment=payment, discount_amount=Decimal('10.00'))
        listed = self.client.get(reverse('admin:artists_promoredemption_changelist'))
        self.assertEqual(listed.status_code, 200)
        self.assertContains(listed, 'BOOK10')
        self.assertContains(listed, self.customer.name)
        by_customer = self.client.get(reverse('admin:artists_promoredemption_changelist'), {'q': self.customer.phone_number})
        self.assertContains(by_customer, 'BOOK10')
        codes = self.client.get(reverse('admin:artists_customerpromocode_changelist'))
        self.assertEqual(codes.status_code, 200)
        PromoRedemption.objects.update(status='released')
        self.assertEqual(promo.redemptions.filter(status__in=['reserved', 'redeemed']).count(), 0)
