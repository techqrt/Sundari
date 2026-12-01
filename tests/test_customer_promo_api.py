"""Task 3 of the Customer promo codes: the two read-only APIs. POST /customers/promo/validate/ answers what a code would do for
a booking; GET /customers/promo/get_all/ lists the codes an admin has listed for customers that this customer can use. Both
work every amount out on the server and neither records anything."""
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari.constants import Constants
from sunndari_apps.artists.models import PromoCode, PromoRedemption
from sunndari_apps.customers.models import Booking
from sunndari_apps.payments.models import Payment
from tests.test_customer_promo_quote import PromoFixture

VALIDATE = '/customers/promo/validate/'
LISTING = '/customers/promo/get_all/'
D = Decimal


class ValidatePromoApiTest(PromoFixture, TestCase):

    def validate(self, code='SAVE10', booking_id=None, client=None, **extra):
        body = {'booking_id': booking_id or self.booking_id, 'promo_code': code, **extra}
        return (client or self.client).post(VALIDATE, body, format='json')

    def refused(self, resp, message, status=400):
        self.assertEqual(resp.status_code, status, resp.content)
        self.assertIn(message, resp.json()['message'])
        self.assertNotIn('data', resp.json())

    def test_a_valid_code_returns_the_discount_and_the_amount_payable(self):
        resp = self.validate()
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.data['message'], Constants.promo_applied)
        self.assertEqual(resp.data['data'], {
            'promoCode': 'SAVE10', 'bookingId': self.booking_id, 'totalAmount': '2000.00', 'discountPercent': '10.00',
            'discountAmount': '200.00', 'payableAmount': '1800.00', 'currency': 'INR', 'requiresPayment': True,
        })

    def test_the_code_may_be_typed_in_any_case_with_spaces(self):
        for typed in ('save10', '  Save10  '):
            self.assertEqual(self.validate(typed).data['data']['promoCode'], 'SAVE10')

    def test_a_code_that_covers_the_whole_booking_needs_no_payment(self):
        self.code('FREE', 100)
        data = self.validate('FREE').data['data']
        self.assertEqual((data['discountAmount'], data['payableAmount'], data['requiresPayment']), ('2000.00', '0.00', False))

    def test_the_amounts_follow_the_booking_and_the_stored_code_not_the_request(self):
        resp = self.validate(discountAmount='1999.00', payableAmount='1.00', amount='1.00', discount_percent='99', totalAmount='5')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual((resp.data['data']['discountAmount'], resp.data['data']['payableAmount']), ('200.00', '1800.00'))
        self.set_booking(total_amount=D('1000.00'))
        self.assertEqual(self.validate().data['data']['payableAmount'], '900.00')

    def test_validating_records_nothing_and_can_be_repeated(self):
        before = (PromoRedemption.objects.count(), Payment.objects.count())
        first, second = self.validate().data, self.validate().data
        self.assertEqual(first, second)
        self.assertEqual((PromoRedemption.objects.count(), Payment.objects.count()), before)

    # ── codes that cannot be used ────────────────────────────────────────────────────────────────
    def test_the_reasons_a_code_is_refused(self):
        now = timezone.now()
        self.code('OFF', 10, is_active=False)
        self.code('OLD', 10, valid_until=now - timezone.timedelta(days=1))
        self.code('SOON', 10, valid_from=now + timezone.timedelta(days=1))
        PromoCode.objects.create(code='ARTISTONLY', discount_percent=50)
        for code, message in (('NOPE', Constants.promo_invalid), ('OFF', Constants.promo_invalid), ('ARTISTONLY', Constants.promo_invalid),
                              ('OLD', Constants.promo_expired), ('SOON', Constants.promo_expired)):
            self.refused(self.validate(code), message)

    def test_a_code_the_customer_already_used_or_that_is_fully_used_is_refused(self):
        other = self.second_booking()
        self.use(payment=self.payment(other))
        self.refused(self.validate(), Constants.promo_already_used)
        PromoRedemption.objects.update(status='released')
        self.assertEqual(self.validate().status_code, 200)
        PromoCode.objects.filter(pk=self.promo.pk).update(max_redemptions=1)
        stranger = self.another_customer()
        self.use(customer=stranger, payment=self.payment(other, customer=stranger))
        self.refused(self.validate(), Constants.promo_fully_redeemed)

    # ── bookings that cannot take a code ─────────────────────────────────────────────────────────
    def test_only_the_customers_own_booking_can_be_checked(self):
        self.refused(self.validate(booking_id=999999), Constants.booking_not_found)
        stranger = self.another_customer()
        from tests.test_customers import make_client
        self.refused(self.validate(client=make_client(stranger)), Constants.booking_not_found)

    def test_the_booking_rules_are_reported(self):
        self.set_booking(payment_option='advance', advance_amount=D('400.00'))
        self.refused(self.validate(), Constants.promo_advance_booking)
        self.set_booking(payment_option='full', advance_amount=None)
        self.payment(amount='500.00', paid=True)
        self.refused(self.validate(), Constants.promo_not_applicable_booking)

    def test_a_leftover_below_one_rupee_is_refused(self):
        self.set_booking(total_amount=D('100.00'))
        self.code('NEARLY', D('99.50'))
        self.refused(self.validate('NEARLY'), Constants.promo_not_applicable_booking)

    # ── who may ask ──────────────────────────────────────────────────────────────────────────────
    def test_it_needs_a_signed_in_customer(self):
        self.assertIn(APIClient().post(VALIDATE, {'booking_id': self.booking_id, 'promo_code': 'SAVE10'}, format='json').status_code, (401, 403))
        self.refused(self.validate(client=self.artist_client), Constants.user_not_found)

    def test_missing_or_bad_fields_are_a_validation_error(self):
        for body in ({}, {'promo_code': 'SAVE10'}, {'booking_id': self.booking_id}, {'booking_id': 'x', 'promo_code': 'SAVE10'},
                     {'booking_id': self.booking_id, 'promo_code': ''}, {'booking_id': self.booking_id, 'promo_code': 'X' * 41}):
            resp = self.client.post(VALIDATE, body, format='json')
            self.assertEqual(resp.status_code, 400, body)
            self.assertEqual(resp.json()['message'], Constants.validation_error)


class ListPromosApiTest(PromoFixture, TestCase):

    def listing(self, client=None, **query):
        return (client or self.client).get(LISTING, query)

    def codes(self, **query):
        resp = self.listing(**query)
        self.assertEqual(resp.status_code, 200, resp.content)
        return [row['promoCode'] for row in resp.data['data']['data']]

    def setUp(self):
        super().setUp()
        PromoCode.objects.filter(pk=self.promo.pk).update(show_in_app=True)                      # SAVE10, listed

    def test_only_listed_active_customer_codes_are_shown(self):
        self.code('HIDDEN', 20)                                                                   # works when typed, not listed
        self.code('OFF', 20, show_in_app=True, is_active=False)
        PromoCode.objects.create(code='ARTISTLISTED', discount_percent=30, show_in_app=True)     # an artist code
        self.assertEqual(self.codes(), ['SAVE10'])

    def test_the_list_shows_the_percent_and_dates_best_discount_first(self):
        now = timezone.now()
        self.code('BIG', 25, show_in_app=True, valid_until=now + timezone.timedelta(days=5))
        rows = self.listing().data['data']['data']
        self.assertEqual([row['promoCode'] for row in rows], ['BIG', 'SAVE10'])
        self.assertEqual((rows[0]['discountPercent'], rows[1]['discountPercent']), ('25.00', '10.00'))
        self.assertIsNotNone(rows[0]['validUntil'])
        self.assertIsNone(rows[1]['validUntil'])
        self.assertNotIn('discountAmount', rows[0])

    def test_codes_outside_their_dates_or_used_up_are_not_shown(self):
        now = timezone.now()
        self.code('OLD', 20, show_in_app=True, valid_until=now - timezone.timedelta(days=1))
        self.code('SOON', 20, show_in_app=True, valid_from=now + timezone.timedelta(days=1))
        self.code('LAST', 20, show_in_app=True, max_redemptions=1)
        stranger = self.another_customer()
        self.use(promo=PromoCode.objects.get(code='LAST'), customer=stranger, payment=self.payment(customer=stranger))
        self.assertEqual(self.codes(), ['SAVE10'])

    def test_a_code_the_customer_already_used_is_hidden_until_it_is_released(self):
        other = self.second_booking()
        held = self.use(payment=self.payment(other))
        self.assertEqual(self.codes(), [])
        PromoRedemption.objects.filter(pk=held.pk).update(status='released')
        self.assertEqual(self.codes(), ['SAVE10'])

    def test_another_customers_use_does_not_hide_a_code(self):
        stranger = self.another_customer()
        self.use(customer=stranger, payment=self.payment(customer=stranger))
        self.assertEqual(self.codes(), ['SAVE10'])

    # ── for one booking ──────────────────────────────────────────────────────────────────────────
    def test_for_a_booking_each_code_comes_with_its_discount_and_payable_amount(self):
        self.code('BIG', 25, show_in_app=True)
        rows = self.listing(booking_id=self.booking_id).data['data']['data']
        self.assertEqual([(r['promoCode'], r['totalAmount'], r['discountAmount'], r['payableAmount']) for r in rows],
                         [('BIG', '2000.00', '500.00', '1500.00'), ('SAVE10', '2000.00', '200.00', '1800.00')])

    def test_for_a_booking_a_code_that_would_leave_under_one_rupee_is_left_out(self):
        self.set_booking(total_amount=D('100.00'))
        self.code('NEARLY', D('99.50'), show_in_app=True)
        self.assertEqual(self.codes(booking_id=self.booking_id), ['SAVE10'])

    def test_a_booking_that_cannot_take_a_promo_has_no_codes_and_is_not_an_error(self):
        self.set_booking(payment_option='advance', advance_amount=D('400.00'))
        self.assertEqual(self.codes(booking_id=self.booking_id), [])
        self.set_booking(payment_option='full', advance_amount=None)
        self.payment(amount='500.00', paid=True)
        self.assertEqual(self.codes(booking_id=self.booking_id), [])

    def test_a_use_held_on_this_booking_does_not_hide_the_code_for_it(self):
        self.use(payment=self.payment(self.booking_id))
        self.assertEqual(self.codes(booking_id=self.booking_id), ['SAVE10'])
        self.assertEqual(self.codes(), [])                                                       # the general list hides it

    def test_someone_elses_booking_is_not_found(self):
        from tests.test_customers import make_client
        resp = self.listing(client=make_client(self.another_customer()), booking_id=self.booking_id)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.booking_not_found, resp.json()['message'])
        self.assertEqual(self.listing(booking_id=999999).status_code, 400)

    # ── paging, access, side effects ─────────────────────────────────────────────────────────────
    def test_the_list_is_paged_like_the_other_lists(self):
        for index, percent in enumerate((30, 25, 20)):
            self.code(f'P{index}', percent, show_in_app=True)
        first = self.listing(limit=2, page_num=1).data['data']
        second = self.listing(limit=2, page_num=2).data['data']
        self.assertEqual((first['presentPage'], first['totalPage'], len(first['data']), len(second['data'])), (1, 2, 2, 2))
        self.assertIn('nextPageUrl', first)
        self.assertEqual([r['promoCode'] for r in first['data'] + second['data']], ['P0', 'P1', 'P2', 'SAVE10'])
        too_far = self.listing(limit=2, page_num=3)
        self.assertEqual(too_far.status_code, 400)

    def test_no_codes_gives_an_empty_page(self):
        PromoCode.objects.filter(pk=self.promo.pk).update(show_in_app=False)
        data = self.listing().data['data']
        self.assertEqual((data['data'], data['presentPage'], data['totalPage']), ([], 1, 1))

    def test_it_needs_a_signed_in_customer(self):
        self.assertIn(APIClient().get(LISTING).status_code, (401, 403))
        resp = self.listing(client=self.artist_client)
        self.assertEqual(resp.status_code, 400)
        self.assertIn(Constants.user_not_found, resp.json()['message'])

    def test_a_code_that_is_not_listed_still_validates_when_typed(self):
        self.code('SECRET', 40)
        self.assertNotIn('SECRET', self.codes())
        resp = self.client.post(VALIDATE, {'booking_id': self.booking_id, 'promo_code': 'secret'}, format='json')
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data['data']['discountAmount'], '800.00')

    def test_listing_records_nothing(self):
        before = (PromoRedemption.objects.count(), Payment.objects.count(), Booking.objects.count())
        self.listing()
        self.listing(booking_id=self.booking_id)
        self.assertEqual((PromoRedemption.objects.count(), Payment.objects.count(), Booking.objects.count()), before)
