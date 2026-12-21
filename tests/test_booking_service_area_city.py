"""Home Visit booking: the city of the customer's SAVED address must be one the artist serves (an active Service Area). The city is read
from the database, never from the request, so the app cannot talk its way past it; the artist's registered city plays no part. In-Salon
and On-Site Event keep their own rules. An artist with no active Service Area stays unrestricted (the approved behaviour)."""
from django.test import TestCase

from sunndari.constants import Constants
from sunndari_apps.artists.models import ArtistProfile, ArtistSalonAddress, ArtistServiceArea
from sunndari_apps.core.models import LocationType
from sunndari_apps.customers.models import Booking
from sunndari_apps.users.models.customer_address import CustomerAddress
from tests.test_addons_and_travel import make_address_in
from tests.test_customers import (
    make_artist, make_customer, make_location_preference, make_location_type, make_package, make_schedule, make_sub_category,
    next_weekday, seed_booking_statuses, seed_payment_statuses,
)
from tests.test_salon_addresses import make_address as make_salon

CREATE = '/customers/bookings/create/'


class CityFixture(TestCase):

    def setUp(self):
        seed_booking_statuses()
        seed_payment_statuses()
        _, _, self.profile = make_artist(phone_number='+919900080001')
        ArtistProfile.objects.filter(pk=self.profile.pk).update(city='Ahmedabad')
        self.sub = make_sub_category()
        self.package = make_package(self.profile, sub_category=self.sub, price=1500, duration=60)
        self.home = make_location_type(LocationType.HOME_VISIT)
        self.salon = make_location_type(LocationType.IN_SALON)
        self.event = make_location_type(LocationType.ON_SITE_EVENT)
        for location_type in (self.home, self.salon, self.event):
            make_location_preference(self.profile, location_type)
        self.date = next_weekday(2)
        make_schedule(self.profile, day_of_week=self.date.weekday(), start='08:00:00', end='20:00:00')
        self.client_, self.customer = make_customer(phone_number='+919900080002')
        for city in ('Ahmedabad', 'Gandhinagar'):
            ArtistServiceArea.objects.create(artist=self.profile, city=city)

    def book(self, location_type=None, address=None, start='09:00:00', client=None, **extra):
        body = {
            'artist_id': self.profile.artist_id, 'package_id': self.package.package_id,
            'location_type_id': (location_type or self.home).location_type_id,
            'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': start, **extra,
        }
        if address is not None:
            body['address_id'] = address.address_id if hasattr(address, 'address_id') else address
        return (client or self.client_).post(CREATE, body, format='json')

    def address(self, city, user=None):
        return make_address_in(user or self.customer, city)

    def refused(self, resp, message):
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn(message, resp.json()['message'])

    def count(self):
        return Booking.objects.count()


class HomeVisitCityRuleTest(CityFixture):

    def test_an_address_in_a_served_city_is_accepted(self):
        for index, city in enumerate(('Ahmedabad', 'Gandhinagar')):
            resp = self.book(address=self.address(city), start=f'{9 + index * 3:02d}:00:00')
            self.assertEqual(resp.status_code, 201, (city, resp.content))

    def test_an_address_in_a_city_the_artist_does_not_serve_is_refused_and_nothing_is_created(self):
        self.refused(self.book(address=self.address('Vadodara')), Constants.service_area_outside)
        self.assertEqual(self.count(), 0)

    def test_the_registered_city_does_not_decide_it_in_either_direction(self):
        ArtistServiceArea.objects.filter(artist=self.profile, city='Ahmedabad').delete()            # registered in Ahmedabad, no longer served
        self.refused(self.book(address=self.address('Ahmedabad')), Constants.service_area_outside)
        ArtistServiceArea.objects.create(artist=self.profile, city='Vadodara')                      # served although registered elsewhere
        self.assertEqual(self.book(address=self.address('Vadodara')).status_code, 201)

    def test_case_and_spaces_in_the_saved_city_do_not_matter_but_a_different_spelling_does(self):
        self.assertEqual(self.book(address=self.address('  gandhinagar ')).status_code, 201)
        for index, wrong in enumerate(('Gandhi Nagar', 'Gandhinagr', 'Ahmedabad City')):
            self.refused(self.book(address=self.address(wrong), start=f'{12 + index}:00:00'), Constants.service_area_outside)

    def test_an_inactive_service_area_does_not_count(self):
        ArtistServiceArea.objects.filter(artist=self.profile, city='Gandhinagar').update(is_active=False)
        self.refused(self.book(address=self.address('Gandhinagar')), Constants.service_area_outside)

    def test_the_latest_saved_areas_are_used_at_once(self):
        address = self.address('Surat')
        self.refused(self.book(address=address), Constants.service_area_outside)
        ArtistServiceArea.objects.create(artist=self.profile, city='Surat')
        self.assertEqual(self.book(address=address).status_code, 201)
        ArtistServiceArea.objects.filter(artist=self.profile, city='Surat').delete()
        self.refused(self.book(address=self.address('Surat'), start='13:00:00'), Constants.service_area_outside)

    def test_an_artist_with_no_active_service_area_stays_unrestricted_as_approved(self):
        ArtistServiceArea.objects.filter(artist=self.profile).update(is_active=False)
        self.assertEqual(self.book(address=self.address('Anywhere')).status_code, 201)


class TheAddressIsTrustedOnlyFromTheDatabaseTest(CityFixture):

    def test_a_city_sent_in_the_request_changes_nothing(self):
        served = self.address('Ahmedabad')
        resp = self.book(address=served, city='Vadodara', address_city='Vadodara')                  # junk the app might send: ignored
        self.assertEqual(resp.status_code, 201, resp.content)
        outside = self.address('Vadodara')
        self.refused(self.book(address=outside, city='Ahmedabad', address_city='Ahmedabad', start='12:00:00'), Constants.service_area_outside)

    def test_another_customers_address_is_refused_even_if_its_city_is_served(self):
        other_client, other = make_customer(phone_number='+919900080003')
        theirs = self.address('Ahmedabad', user=other)
        self.refused(self.book(address=theirs), Constants.data_no_match)
        self.assertEqual(self.count(), 0)

    def test_an_address_that_does_not_exist_or_is_junk_is_refused(self):
        for junk in (999999, 0, -1, 'abc', '1; DROP TABLE x', 1.5):
            resp = self.book(address=junk)
            self.assertEqual(resp.status_code, 400, repr(junk))
        self.assertEqual(self.count(), 0)

    def test_a_home_visit_without_an_address_is_refused(self):
        self.refused(self.book(), Constants.customer_address_required)

    def test_changing_the_address_city_before_booking_is_what_counts_not_an_old_value(self):
        address = self.address('Vadodara')
        self.refused(self.book(address=address), Constants.service_area_outside)
        CustomerAddress.objects.filter(address_id=address.address_id).update(city='Ahmedabad')
        self.assertEqual(self.book(address=address).status_code, 201)


class EveryBookingOfAVisitIsCheckedTest(CityFixture):

    def second_package(self):
        return make_package(self.profile, sub_category=self.sub, price=2000, duration=60, name='Second service')

    def test_a_second_service_with_a_visit_reference_is_checked_like_the_first(self):
        address = self.address('Ahmedabad')
        first = self.book(address=address)
        reference = first.data['data']['visit_group']
        other = self.second_package()
        ok = self.client_.post(CREATE, {'artist_id': self.profile.artist_id, 'package_id': other.package_id, 'location_type_id': self.home.location_type_id,
                                        'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': '12:00:00', 'address_id': address.address_id,
                                        'visit_group': reference}, format='json')
        self.assertEqual(ok.status_code, 201, ok.content)

    def test_the_visit_reference_cannot_carry_a_booking_to_a_city_the_artist_does_not_serve(self):
        reference = self.book(address=self.address('Ahmedabad')).data['data']['visit_group']
        other = self.second_package()
        outside = self.address('Vadodara')
        resp = self.client_.post(CREATE, {'artist_id': self.profile.artist_id, 'package_id': other.package_id, 'location_type_id': self.home.location_type_id,
                                          'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': '12:00:00', 'address_id': outside.address_id,
                                          'visit_group': reference}, format='json')
        self.assertEqual(resp.status_code, 400, resp.content)                 # refused as a different address or as outside the area: either way, no booking
        self.assertEqual(self.count(), 1)

    def test_the_artist_dropping_a_city_mid_visit_blocks_only_the_new_service(self):
        address = self.address('Gandhinagar')
        reference = self.book(address=address).data['data']['visit_group']
        ArtistServiceArea.objects.filter(artist=self.profile, city='Gandhinagar').delete()
        other = self.second_package()
        resp = self.client_.post(CREATE, {'artist_id': self.profile.artist_id, 'package_id': other.package_id, 'location_type_id': self.home.location_type_id,
                                          'booking_date': self.date.strftime('%d-%m-%y'), 'start_time': '12:00:00', 'address_id': address.address_id,
                                          'visit_group': reference}, format='json')
        self.refused(resp, Constants.service_area_outside)
        self.assertEqual(self.count(), 1)                                       # the first booking is untouched

    def test_group_payment_cannot_be_used_to_create_a_booking_outside_the_area(self):
        resp = self.client_.post('/customers/payments/initiate_group/', {'booking_ids': [999991, 999992]}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(self.count(), 0)


class OtherBookingTypesKeepTheirOwnRulesTest(CityFixture):

    def test_in_salon_ignores_the_customers_city_and_uses_the_artists_salon(self):
        salon_id = make_salon(self.profile)
        far = self.address('Vadodara')                                                        # not served, and irrelevant to a salon visit
        resp = self.book(location_type=self.salon, salon_address_id=salon_id, address=far)
        self.assertEqual(resp.status_code, 201, resp.content)

    def test_in_salon_still_needs_a_salon_address(self):
        self.refused(self.book(location_type=self.salon), Constants.salon_address_required)

    def test_on_site_event_is_unchanged_it_needs_the_customers_own_address_and_no_city_rule(self):
        resp = self.book(location_type=self.event, address=self.address('Vadodara'))
        self.assertEqual(resp.status_code, 201, resp.content)                                 # no Service Area rule for events (decision recorded)
        other_client, other = make_customer(phone_number='+919900080004')
        self.refused(self.book(location_type=self.event, address=self.address('Ahmedabad', user=other), start='12:00:00'), Constants.data_no_match)
        self.refused(self.book(location_type=self.event, start='15:00:00'), Constants.customer_address_required)

    def test_home_visit_travel_fee_still_follows_the_matching_area(self):
        ArtistServiceArea.objects.filter(artist=self.profile, city='Gandhinagar').update(travel_charge_type='per_visit', charge_amount=300)
        resp = self.book(address=self.address('Gandhinagar'))
        self.assertEqual((resp.data['data']['travel_fee'], resp.data['data']['total_amount']), ('300.00', '1800.00'))
