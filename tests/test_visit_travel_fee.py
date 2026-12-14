"""One visit, one travel fee. A customer booking several services from the same artist for the same day and place makes one booking per
service, but the artist travels once, so the travel fee is charged once for the visit, not once per booking. The bookings of a visit share a
`visit_group` reference the server returns; the app sends it back on the next services.

The cases are the ways real customers and apps break this: forged or stale references, mixing days or addresses, booking the same service
twice, paying together or one by one, retrying, and cancelling the booking that carries the fee."""
from decimal import Decimal
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from sunndari_apps.artists.models import ArtistServiceArea
from sunndari_apps.core.models import BookingStatus
from sunndari_apps.customers.models import Booking
from sunndari_apps.customers.tasks import cancel_stale_pending_bookings
from sunndari_apps.payments.models import Payment
from tests.booking_paid import pay_booking
from tests.test_addons_and_travel import make_address_in
from tests.test_customers import (
    make_artist, make_customer, make_location_preference, make_location_type, make_package, make_schedule, make_sub_category,
    next_weekday, seed_booking_statuses, seed_payment_statuses,
)

CREATE = '/customers/bookings/create/'
CANCEL = '/customers/bookings/cancel/'
GET = '/customers/bookings/get/'
ARTIST_STATUS = '/artists/bookings/update_status/'
INITIATE = '/customers/payments/initiate/'
INITIATE_GROUP = '/customers/payments/initiate_group/'
FEE = Decimal('200.00')


class VisitFixture(TestCase):

    def setUp(self):
        seed_booking_statuses()
        seed_payment_statuses()
        self.artist_client, self.artist_user, self.profile = make_artist(phone_number='+919900070001')
        self.sub = make_sub_category()
        self.packages = [
            make_package(self.profile, sub_category=self.sub, price=price, duration=60, name=f'Service {price}')
            for price in (1000, 1500, 2000)
        ]
        self.home = make_location_type('Home Visit')
        make_location_preference(self.profile, self.home)
        self.date = next_weekday(2)
        make_schedule(self.profile, day_of_week=self.date.weekday(), start='08:00:00', end='20:00:00')
        ArtistServiceArea.objects.create(artist=self.profile, city='Lucknow', travel_charge_type='per_visit', charge_amount=FEE)
        self.customer, self.customer_user = make_customer(phone_number='+919900070002')
        self.address = make_address_in(self.customer_user, 'Lucknow')

    def book(self, index=0, start='09:00:00', visit_group=None, client=None, address=None, date=None, **extra):
        payload = {
            'artist_id': self.profile.artist_id, 'package_id': self.packages[index].package_id,
            'location_type_id': self.home.location_type_id, 'booking_date': (date or self.date).strftime('%d-%m-%y'),
            'start_time': start, 'address_id': (address or self.address).address_id, **extra,
        }
        if visit_group is not None:
            payload['visit_group'] = visit_group
        return (client or self.customer).post(CREATE, payload, format='json')

    def visit_of_three(self):
        """Three services, one visit: returns the booking ids in order and the shared reference."""
        first = self.book(0, '09:00:00')
        self.assertEqual(first.status_code, 201, first.data)
        reference = first.data['data']['visit_group']
        second = self.book(1, '12:00:00', visit_group=reference)
        third = self.book(2, '15:00:00', visit_group=reference)
        self.assertEqual((second.status_code, third.status_code), (201, 201), (second.data, third.data))
        return [r.data['data']['booking_id'] for r in (first, second, third)], reference

    @staticmethod
    def row(booking_id):
        return Booking.objects.select_related('status').get(booking_id=booking_id)

    def standing_travel(self, reference):
        """The travel fee the visit would collect: the sum over its bookings that are not cancelled."""
        return sum((b.travel_fee for b in Booking.objects.filter(visit_group=reference).exclude(status__name='cancelled')), Decimal('0'))

    def cancel(self, booking_id):
        resp = self.customer.put(CANCEL, {'booking_id': booking_id, 'reason': 'changed my mind'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)


class TravelFeeChargedOncePerVisitTest(VisitFixture):

    def test_three_services_in_one_visit_charge_the_travel_fee_once(self):
        ids, reference = self.visit_of_three()
        rows = [self.row(i) for i in ids]
        self.assertEqual([r.travel_fee for r in rows], [FEE, Decimal('0.00'), Decimal('0.00')])
        self.assertEqual([r.total_amount for r in rows], [Decimal('1200.00'), Decimal('1500.00'), Decimal('2000.00')])
        self.assertEqual(sum(r.total_amount for r in rows), Decimal('4700.00'))               # 1000 + 1500 + 2000 + 200, travel counted once
        self.assertEqual({r.visit_group for r in rows}, {reference})

    def test_the_responses_show_the_visit_reference_and_each_bookings_own_fee_and_total(self):
        first = self.book(0, '09:00:00')
        reference = first.data['data']['visit_group']
        second = self.book(1, '12:00:00', visit_group=reference)
        self.assertEqual((first.data['data']['travel_fee'], first.data['data']['total_amount']), ('200.00', '1200.00'))
        self.assertEqual((second.data['data']['travel_fee'], second.data['data']['total_amount']), ('0.00', '1500.00'))
        self.assertEqual(second.data['data']['visit_group'], reference)
        detail = self.customer.get(GET, {'booking_id': second.data['data']['booking_id']}).data['data']
        self.assertEqual((detail['visitGroup'], detail['travelFee'], detail['totalAmount']), (reference, '0.00', '1500.00'))

    def test_the_artist_sees_the_same_visit_reference(self):
        ids, reference = self.visit_of_three()
        pay_booking(ids[1])                                                                   # the artist only sees paid bookings
        detail = self.artist_client.get('/artists/bookings/get/', {'booking_id': ids[1]}).data['data']
        self.assertEqual((detail['visitGroup'], detail['travelFee']), (reference, '0.00'))

    def test_a_single_service_booking_behaves_exactly_as_before(self):
        resp = self.book(0)
        booking = self.row(resp.data['data']['booking_id'])
        self.assertEqual((booking.travel_fee, booking.total_amount), (FEE, Decimal('1200.00')))
        self.assertTrue(booking.visit_group)

    def test_without_a_reference_each_booking_is_its_own_visit_and_pays_its_own_travel(self):
        first, second = self.book(0, '09:00:00'), self.book(1, '12:00:00')
        self.assertNotEqual(first.data['data']['visit_group'], second.data['data']['visit_group'])
        self.assertEqual((first.data['data']['travel_fee'], second.data['data']['travel_fee']), ('200.00', '200.00'))

    def test_a_blank_or_null_reference_means_a_new_visit(self):
        for blank in ('', None):
            resp = self.customer.post(CREATE, {
                'artist_id': self.profile.artist_id, 'package_id': self.packages[0].package_id, 'location_type_id': self.home.location_type_id,
                'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': '09:00:00' if blank == '' else '12:00:00',
                'address_id': self.address.address_id, 'visit_group': blank,
            }, format='json')
            self.assertEqual(resp.status_code, 201, resp.data)
            self.assertEqual(resp.data['data']['travel_fee'], '200.00')

    def test_the_platform_fee_and_net_of_each_booking_follow_its_own_total(self):
        ids, _ = self.visit_of_three()
        for booking_id in ids:
            booking = self.row(booking_id)
            self.assertEqual(booking.platform_fee, round(booking.total_amount * booking.commission_rate / 100, 2))
            self.assertEqual(booking.net_amount, booking.total_amount - booking.platform_fee)

    def test_the_service_area_is_still_checked_for_the_extra_services(self):
        reference = self.book(0).data['data']['visit_group']
        ArtistServiceArea.objects.filter(artist=self.profile).update(city='Agra')
        resp = self.book(1, '12:00:00', visit_group=reference)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Booking.objects.count(), 1)

    def test_the_same_request_twice_returns_the_same_booking_and_never_adds_a_second_fee(self):
        first = self.book(0, '09:00:00')
        reference = first.data['data']['visit_group']
        second = self.book(1, '12:00:00', visit_group=reference)
        again = self.book(1, '12:00:00', visit_group=reference)                              # a double tap
        self.assertEqual(again.data['data']['booking_id'], second.data['data']['booking_id'])
        self.assertEqual(Booking.objects.count(), 2)
        self.assertEqual(self.standing_travel(reference), FEE)

    def test_the_artist_free_travel_area_charges_nothing_for_any_service_of_the_visit(self):
        ArtistServiceArea.objects.filter(artist=self.profile).update(travel_charge_type='free', charge_amount=0)
        ids, _ = self.visit_of_three()
        self.assertEqual([self.row(i).travel_fee for i in ids], [Decimal('0.00')] * 3)


class PayingAVisitCountsTheFeeOnceTest(VisitFixture):

    def setUp(self):
        super().setUp()
        self.gateway = patch('sunndari_apps.payments.views.initiate_group_payment.RazorpayGateway.get_client')
        solo = patch('sunndari_apps.payments.views.initiate_payment.RazorpayGateway.get_client')
        self.orders = 0

        def new_order(data):
            self.orders += 1                                                                  # the gateway makes a new order each time
            return {'id': f'order_{self.orders}'}
        for patcher in (self.gateway, solo):
            patcher.start().return_value.order.create.side_effect = new_order
            self.addCleanup(patcher.stop)

    def test_paying_the_whole_visit_together_charges_the_services_plus_one_travel_fee(self):
        ids, _ = self.visit_of_three()
        resp = self.customer.post(INITIATE_GROUP, {'booking_ids': ids}, format='json')
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['data']['amount'], 470000)                                # ₹4,700 in paise: not ₹5,300

    def test_retrying_the_group_payment_asks_for_the_same_amount_each_time(self):
        ids, _ = self.visit_of_three()
        responses = [self.customer.post(INITIATE_GROUP, {'booking_ids': ids}, format='json') for _ in range(3)]
        self.assertEqual([r.status_code for r in responses], [201, 201, 201], [r.data for r in responses])
        self.assertEqual({r.data['data']['amount'] for r in responses}, {470000})

    def test_paying_the_services_one_by_one_adds_up_to_the_same_total(self):
        ids, _ = self.visit_of_three()
        amounts = [self.customer.post(INITIATE, {'booking_id': i}, format='json').data['data']['amount'] for i in ids]
        self.assertEqual(amounts, [120000, 150000, 200000])
        self.assertEqual(sum(amounts), 470000)

    def test_a_visit_cannot_be_paid_with_a_booking_of_someone_elses_visit(self):
        ids, _ = self.visit_of_three()
        stranger, stranger_user = make_customer(phone_number='+919900070009')
        other = self.book(0, '17:00:00', client=stranger, address=make_address_in(stranger_user, 'Lucknow'))
        resp = self.customer.post(INITIATE_GROUP, {'booking_ids': [ids[0], other.data['data']['booking_id']]}, format='json')
        self.assertEqual(resp.status_code, 400)


class VisitReferenceCannotBeAbusedTest(VisitFixture):

    def test_another_customers_reference_is_refused_and_creates_nothing(self):
        reference = self.book(0).data['data']['visit_group']
        stranger, stranger_user = make_customer(phone_number='+919900070009')
        resp = self.book(1, '12:00:00', visit_group=reference, client=stranger, address=make_address_in(stranger_user, 'Lucknow'))
        self.assertEqual(resp.status_code, 400)
        self.assertIn('visit reference', resp.data['message'])
        self.assertEqual(Booking.objects.count(), 1)

    def test_a_reference_from_another_artist_is_refused(self):
        _, _, other_artist = make_artist(phone_number='+919900070010')
        other_package = make_package(other_artist, sub_category=self.sub, price=900, name='Other artist service')
        make_location_preference(other_artist, self.home)
        make_schedule(other_artist, day_of_week=self.date.weekday(), start='08:00:00', end='20:00:00')
        reference = self.book(0).data['data']['visit_group']
        resp = self.customer.post(CREATE, {
            'artist_id': other_artist.artist_id, 'package_id': other_package.package_id, 'location_type_id': self.home.location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': '12:00:00', 'address_id': self.address.address_id,
            'visit_group': reference,
        }, format='json')
        self.assertEqual(resp.status_code, 400)

    def test_unknown_odd_and_oversized_references_are_refused_the_same_way(self):
        for junk in ('does-not-exist', '0', "' OR 1=1 --", '<script>', 'x' * 41, 'x' * 5000):
            resp = self.book(0, '09:00:00', visit_group=junk)
            self.assertEqual(resp.status_code, 400, junk)
        self.assertEqual(Booking.objects.count(), 0)

    def test_a_service_for_another_day_cannot_join_the_visit(self):
        reference = self.book(0).data['data']['visit_group']
        other_day = next_weekday(3)
        make_schedule(self.profile, day_of_week=other_day.weekday(), start='08:00:00', end='20:00:00')
        resp = self.book(1, '12:00:00', visit_group=reference, date=other_day)
        self.assertEqual(resp.status_code, 400)
        self.assertIn('same day', resp.data['message'])
        self.assertEqual(Booking.objects.count(), 1)

    def test_a_service_at_another_address_cannot_join_the_visit(self):
        reference = self.book(0).data['data']['visit_group']
        elsewhere = make_address_in(self.customer_user, 'Lucknow')
        resp = self.book(1, '12:00:00', visit_group=reference, address=elsewhere)
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(Booking.objects.count(), 1)

    def test_a_visit_whose_bookings_were_all_cancelled_charges_the_fee_again_to_the_next_service(self):
        first = self.book(0)
        reference = first.data['data']['visit_group']
        self.cancel(first.data['data']['booking_id'])
        resp = self.book(1, '12:00:00', visit_group=reference)
        self.assertEqual(resp.status_code, 201, resp.data)
        self.assertEqual(resp.data['data']['travel_fee'], '200.00')

    def test_a_reference_cannot_be_used_to_dodge_the_fee_after_the_carrier_was_cancelled(self):
        ids, reference = self.visit_of_three()
        self.cancel(ids[0])
        fourth = self.book(0, '17:00:00', visit_group=reference)                              # a new service for the same visit
        self.assertEqual(fourth.data['data']['travel_fee'], '0.00')                           # the fee moved to the second booking already
        self.assertEqual(self.standing_travel(reference), FEE)


class FeeMovesWhenTheCarrierIsCancelledTest(VisitFixture):

    def test_cancelling_the_unpaid_booking_that_carries_the_fee_hands_it_to_the_next_booking(self):
        ids, reference = self.visit_of_three()
        self.cancel(ids[0])
        second, third = self.row(ids[1]), self.row(ids[2])
        self.assertEqual((second.travel_fee, second.total_amount), (FEE, Decimal('1700.00')))
        self.assertEqual((third.travel_fee, third.total_amount), (Decimal('0.00'), Decimal('2000.00')))
        self.assertEqual(self.standing_travel(reference), FEE)

    def test_the_moved_fee_updates_the_platform_fee_and_net_consistently(self):
        ids, _ = self.visit_of_three()
        self.cancel(ids[0])
        second = self.row(ids[1])
        self.assertEqual(second.platform_fee, round(second.total_amount * second.commission_rate / 100, 2))
        self.assertEqual(second.net_amount, second.total_amount - second.platform_fee)

    def test_the_customer_response_shows_the_new_fee_and_total_on_the_booking_that_took_it(self):
        ids, _ = self.visit_of_three()
        self.cancel(ids[0])
        detail = self.customer.get(GET, {'booking_id': ids[1]}).data['data']
        self.assertEqual((detail['travelFee'], detail['totalAmount']), ('200.00', '1700.00'))

    def test_it_keeps_moving_on_when_the_next_carrier_is_cancelled_too(self):
        ids, reference = self.visit_of_three()
        self.cancel(ids[0])
        self.cancel(ids[1])
        self.assertEqual((self.row(ids[2]).travel_fee, self.row(ids[2]).total_amount), (FEE, Decimal('2200.00')))
        self.assertEqual(self.standing_travel(reference), FEE)

    def test_cancelling_a_booking_that_does_not_carry_the_fee_changes_nothing(self):
        ids, reference = self.visit_of_three()
        self.cancel(ids[2])
        self.assertEqual([self.row(i).total_amount for i in ids[:2]], [Decimal('1200.00'), Decimal('1500.00')])
        self.assertEqual(self.standing_travel(reference), FEE)

    def test_cancelling_the_only_booking_of_a_visit_is_fine(self):
        resp = self.book(0)
        self.cancel(resp.data['data']['booking_id'])
        self.assertEqual(self.row(resp.data['data']['booking_id']).status.name, 'cancelled')

    def test_cancelling_the_same_booking_twice_never_moves_the_fee_twice(self):
        ids, reference = self.visit_of_three()
        self.cancel(ids[0])
        again = self.customer.put(CANCEL, {'booking_id': ids[0]}, format='json')
        self.assertEqual(again.status_code, 400)
        self.assertEqual(self.standing_travel(reference), FEE)
        self.assertEqual(self.row(ids[1]).total_amount, Decimal('1700.00'))

    def test_a_booking_already_paid_does_not_take_the_fee_so_nothing_is_owed_on_it_later(self):
        ids, reference = self.visit_of_three()
        pay_booking(ids[1])                                                                   # the second service is already paid
        self.cancel(ids[0])
        self.assertEqual(self.row(ids[1]).total_amount, Decimal('1500.00'))
        self.assertEqual((self.row(ids[2]).travel_fee, self.row(ids[2]).total_amount), (FEE, Decimal('2200.00')))   # the next unpaid one takes it

    def test_when_every_other_booking_is_paid_the_fee_stays_with_the_cancelled_one_and_goes_back_with_its_refund(self):
        ids, reference = self.visit_of_three()
        for booking_id in ids:
            pay_booking(booking_id)
        self.cancel(ids[0])
        self.assertEqual([self.row(i).total_amount for i in ids[1:]], [Decimal('1500.00'), Decimal('2000.00')])
        self.assertEqual(Payment.objects.get(booking_id=ids[0]).status.name, 'refunded')

    def test_an_artist_cancelling_a_paid_carrier_refunds_it_and_moves_the_fee_to_an_unpaid_booking(self):
        ids, reference = self.visit_of_three()
        pay_booking(ids[0])
        resp = self.artist_client.put(ARTIST_STATUS, {'booking_id': ids[0], 'status': 'cancelled', 'reason': 'ill'}, format='json')
        self.assertEqual(resp.status_code, 200, resp.data)
        self.assertEqual(Payment.objects.get(booking_id=ids[0]).status.name, 'refunded')
        self.assertEqual((self.row(ids[1]).travel_fee, self.row(ids[1]).total_amount), (FEE, Decimal('1700.00')))
        self.assertEqual(self.standing_travel(reference), FEE)

    def test_the_expiry_sweep_moves_the_fee_off_an_expired_carrier_to_a_booking_still_being_held(self):
        ids, reference = self.visit_of_three()
        Booking.objects.filter(booking_id=ids[0]).update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
        self.assertEqual(cancel_stale_pending_bookings(), 1)
        self.assertEqual(self.row(ids[0]).status.name, 'cancelled')
        self.assertEqual((self.row(ids[1]).travel_fee, self.row(ids[1]).total_amount), (FEE, Decimal('1700.00')))
        self.assertEqual(self.standing_travel(reference), FEE)

    def test_the_expiry_sweep_of_a_whole_visit_moves_nothing(self):
        ids, _ = self.visit_of_three()
        Booking.objects.filter(booking_id__in=ids).update(expires_at=timezone.now() - timezone.timedelta(minutes=1))
        self.assertEqual(cancel_stale_pending_bookings(), 3)
        self.assertEqual({self.row(i).status.name for i in ids}, {'cancelled'})

    def test_a_booking_on_the_advance_payment_plan_does_not_take_the_fee(self):
        ids, reference = self.visit_of_three()
        Booking.objects.filter(booking_id=ids[1]).update(payment_option='advance', advance_amount=Decimal('300.00'))
        self.cancel(ids[0])
        self.assertEqual(self.row(ids[1]).total_amount, Decimal('1500.00'))
        self.assertEqual((self.row(ids[2]).travel_fee, self.row(ids[2]).total_amount), (FEE, Decimal('2200.00')))
