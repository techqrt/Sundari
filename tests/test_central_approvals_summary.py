"""Centralized Approval Management, step 4: the summary above the list. Pending, approved and rejected totals, and the same per type, counted
straight from the tables as they are now (nothing stored), over all records whatever the list is filtered to, and only for the types the staff
member may view. The numbers must be the same ones the list shows when it is filtered to them."""
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from sunndari_apps.admin_panel.approvals import DECIDED, listing, parse_filters, summary
from sunndari_apps.artists.models import BrandRequest
from tests.test_central_approvals_filters import Base, PAGE


def by_type(data):
    return {item['key']: (item['pending'], item['approved'], item['rejected']) for item in data['types']}


class Mixed(Base):
    """A realistic mix: waiting, approved and rejected records of every type, and artists that belong to no status."""

    def setUp(self):
        super().setUp()
        for state, n in (('pending', 3), ('approved', 2), ('rejected', 1)):
            for i in range(n):
                self.brand(self.riya, f'{state}-{i}', state)
        for state, n in (('pending', 2), ('approved', 1), ('rejected', 2)):
            for _ in range(n):
                self.document(self.riya, state)
        for state, n in (('pending', 1), ('approved', 3), ('rejected', 1)):
            for _ in range(n):
                self.portfolio(self.riya, state)
        self.portfolio(self.riya, 'pending', is_active=False)                                   # hidden: not waiting
        self.artist('+919700000031', 'Waiting', 'pending', submitted=timezone.now())
        self.artist('+919700000032', 'Waiting Too', 'pending', submitted=timezone.now())
        self.artist('+919700000033', 'Never Sent', 'pending')                                   # not waiting
        self.artist('+919700000034', 'Done', 'approved')
        self.artist('+919700000035', 'Done Too', 'approved')
        self.artist('+919700000036', 'Turned Down', 'rejected')
        self.artist('+919700000037', 'Suspended', 'suspended')                                  # counted nowhere


class CountsTest(Mixed):
    def test_every_count_is_the_real_number_of_records(self):
        data = summary(self.staff)
        self.assertEqual(by_type(data), {'artist': (2, 2, 1), 'document': (2, 1, 2), 'portfolio': (1, 3, 1), 'brand': (3, 2, 1)})
        self.assertEqual((data['pending'], data['approved'], data['rejected']), (8, 8, 5))

    def test_the_types_come_in_the_order_of_the_list_with_their_labels(self):
        self.assertEqual([(i['key'], i['label']) for i in summary(self.staff)['types']],
                         [('artist', 'Artist onboarding'), ('document', 'Document'), ('portfolio', 'Portfolio'), ('brand', 'Brand request')])

    def test_each_number_equals_what_the_list_shows_when_filtered_to_it(self):
        data = summary(self.staff)
        for item in data['types']:
            for status in ('pending', *DECIDED):
                shown = listing(self.staff, parse_filters({'type': item['key'], 'status': status}))['total']
                self.assertEqual(shown, item[status], (item['key'], status))
        for status in ('pending', *DECIDED):
            self.assertEqual(listing(self.staff, parse_filters({'status': status}))['total'], data[status], status)

    def test_a_suspended_artist_and_one_who_never_sent_the_profile_are_counted_nowhere(self):
        artist = by_type(summary(self.staff))['artist']
        self.assertEqual(sum(artist), 5)                                                        # 2 waiting + 2 approved + 1 rejected, of 7 artists

    def test_an_empty_system_shows_zeros_for_every_type(self):
        for model in (BrandRequest,):
            model.objects.all().delete()
        from sunndari_apps.artists.models import ArtistDocument, Portfolio, ArtistProfile
        ArtistDocument.objects.all().delete()
        Portfolio.objects.all().delete()
        ArtistProfile.objects.all().delete()
        data = summary(self.staff)
        self.assertEqual((data['pending'], data['approved'], data['rejected']), (0, 0, 0))
        self.assertEqual(len(data['types']), 4)


class LiveTest(Mixed):
    def test_the_counts_follow_the_records_at_once_with_nothing_stored(self):
        before = summary(self.staff)
        BrandRequest.objects.filter(status='pending').first().delete()
        request = BrandRequest.objects.filter(status='pending').first()
        BrandRequest.objects.filter(pk=request.pk).update(status='approved')
        after = summary(self.staff)
        self.assertEqual((before['pending'] - after['pending'], after['approved'] - before['approved']), (2, 1))
        self.assertEqual(by_type(after)['brand'], (1, 3, 1))

    def test_deciding_on_the_page_moves_a_record_from_pending_to_its_new_total(self):
        request = BrandRequest.objects.filter(status='pending').first()
        before = summary(self.staff)
        resp = self.client.post(reverse('admin_approvals_decide', args=['brand', request.pk, 'reject']), {'page': 1})
        self.assertEqual(resp.status_code, 302)
        after = summary(self.staff)
        self.assertEqual((after['pending'], after['rejected'], after['approved']), (before['pending'] - 1, before['rejected'] + 1, before['approved']))
        html = self.listing().content.decode()
        self.assertIn(f'id="count-pending">{after["pending"]}<', html)
        self.assertIn(f'id="count-rejected">{after["rejected"]}<', html)

    def test_a_refused_decision_changes_no_count(self):
        document = self.document(self.riya, 'pending')
        before = summary(self.staff)
        self.client.post(reverse('admin_approvals_decide', args=['document', document.pk, 'reject']), {'page': 1})      # a reason is required
        self.assertEqual(summary(self.staff), before)

    def test_the_numbers_do_not_depend_on_the_filters(self):
        plain = summary(self.staff)
        html_plain = self.listing().content.decode()
        for params in ({'type': 'brand'}, {'status': 'approved'}, {'q': 'zzzz-nothing'}, {'date_from': '2099-01-01'}, {'status': 'all', 'q': 'riya'}):
            resp = self.listing(**params)
            self.assertEqual(resp.context['summary'], plain, params)
        self.assertIn(f'id="count-pending">{plain["pending"]}<', html_plain)


class PermissionTest(Mixed):
    def test_only_the_types_the_staff_member_may_view_are_counted(self):
        clerk = get_user_model().objects.create_user(username='clerk', password='x', is_staff=True)
        clerk.user_permissions.add(*Permission.objects.filter(codename__in=['view_brandrequest', 'view_portfolio']))
        data = summary(clerk)
        self.assertEqual(by_type(data), {'portfolio': (1, 3, 1), 'brand': (3, 2, 1)})
        self.assertEqual((data['pending'], data['approved'], data['rejected']), (4, 5, 2))
        self.client.force_login(clerk)
        html = self.listing().content.decode()
        self.assertNotIn('id="summary-document"', html)
        self.assertNotIn('id="summary-artist"', html)
        self.assertIn('id="summary-brand"', html)

    def test_staff_who_may_view_nothing_see_zeros_and_no_types(self):
        nobody = get_user_model().objects.create_user(username='nobody', password='x', is_staff=True)
        data = summary(nobody)
        self.assertEqual((data['types'], data['pending'], data['approved'], data['rejected']), ([], 0, 0, 0))
        self.client.force_login(nobody)
        self.assertEqual(self.listing().status_code, 200)


class PageTest(Mixed):
    def test_the_page_shows_the_totals_and_a_row_per_type(self):
        html = self.listing().content.decode()
        for ident, number in (('count-pending', 8), ('count-approved', 8), ('count-rejected', 5)):
            self.assertIn(f'id="{ident}">{number}<', html)
        for key in ('artist', 'document', 'portfolio', 'brand'):
            self.assertIn(f'id="summary-{key}"', html)

    def test_each_number_links_to_the_list_it_counts(self):
        html = self.listing().content.decode()
        approvals = reverse('admin_approvals')
        for link in (f'{approvals}?status=approved', f'{approvals}?status=rejected', f'{approvals}?type=brand',
                     f'{approvals}?type=brand&amp;status=approved', f'{approvals}?type=document&amp;status=rejected'):
            self.assertIn(f'href="{link}"', html, link)

    def test_the_links_open_exactly_the_records_that_were_counted(self):
        item = by_type(summary(self.staff))['document']
        resp = self.client.get(PAGE, {'type': 'document', 'status': 'rejected'})
        self.assertEqual(resp.context['total'], item[2])

    def test_the_summary_costs_a_fixed_number_of_queries_however_many_records_there_are(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                summary(self.staff)
            return len(ctx)
        few = count()
        for i in range(15):
            self.brand(self.meera, f'x{i}', 'approved')
            self.document(self.meera, 'rejected')
            self.portfolio(self.meera, 'pending')
        self.assertEqual(count(), few)
        self.assertLessEqual(few, 8)
