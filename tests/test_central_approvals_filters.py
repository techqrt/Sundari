"""Centralized Approval Management, step 3: the list can be narrowed by type, status (Pending by default), submitted date, and a search for an
artist (name or phone), a record's own text, or its ID. Filters survive paging and a decision, bad input falls back to the default with a note,
and the staff member's rights still decide which types can be seen at all."""
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from sunndari_apps.admin_panel.approvals import PER_PAGE, Filters, parse_filters
from sunndari_apps.artists.models import ArtistDocument, ArtistProfile, BrandRequest, Portfolio
from sunndari_apps.core.models.approval_status import ApprovalStatus
from tests.test_central_approvals_artist import PAGE, Base as ArtistBase
from tests.test_customers import make_artist, make_sub_category


def at(year, month, day, hour=12):
    return datetime(year, month, day, hour, tzinfo=dt_timezone.utc)


class Base(ArtistBase):
    def setUp(self):
        super().setUp()
        self.st = {name: ApprovalStatus.objects.get(name=name) for name in ('pending', 'approved', 'rejected', 'suspended')}
        self.sub = make_sub_category()
        self.riya = self.artist('+919700000001', 'Riya Shah', city='Surat')
        self.meera = self.artist('+919700000002', 'Meera Kapoor', city='Pune')

    def artist(self, phone, name, state='suspended', display_name=None, city=None, submitted=None):
        # The artists that own the records default to 'suspended', a status no filter lists, so they never show up as rows themselves.
        _, _, profile = make_artist(phone_number=phone, name=name, approved=False)
        ArtistProfile.objects.filter(pk=profile.pk).update(approval_status=self.st[state], display_name=display_name, city=city,
                                                           submitted_for_review_at=submitted)
        return ArtistProfile.objects.get(pk=profile.pk)

    def brand(self, profile, name, state='pending', when=None):
        request = BrandRequest.objects.create(artist=profile, name=name, status=state)
        if when:
            BrandRequest.objects.filter(pk=request.pk).update(created_at=when)
        return request

    def document(self, profile, state='pending', when=None, id_type='aadhaar'):
        document = ArtistDocument.objects.create(artist=profile, document_type='id_proof', id_type=id_type, file='d/x.jpg', verification_status=self.st[state])
        if when:
            ArtistDocument.objects.filter(pk=document.pk).update(created_at=when)
        return document

    def portfolio(self, profile, state='pending', caption=None, when=None, **extra):
        item = Portfolio.objects.create(artist=profile, file='p/x.jpg', media_type='image', sub_category=self.sub, approval_status=self.st[state],
                                        caption=caption, **extra)
        if when:
            Portfolio.objects.filter(pk=item.pk).update(created_at=when)
        return item

    def listing(self, **params):
        resp = self.client.get(PAGE, params)
        self.assertEqual(resp.status_code, 200)
        return resp

    def keys(self, **params):
        return [(r.type_key, r.record_id) for r in self.listing(**params).context['rows']]

    def notes(self, **params):
        return list(self.listing(**params).context['filters'].notes)


class StatusTest(Base):
    def setUp(self):
        super().setUp()
        self.pending_brand = self.brand(self.riya, 'Kryolan')
        self.approved_brand = self.brand(self.riya, 'Huda', 'approved')
        self.rejected_brand = self.brand(self.meera, 'Dodgy', 'rejected')

    def test_it_opens_on_pending(self):
        self.assertEqual(self.keys(), [('brand', self.pending_brand.pk)])
        self.assertEqual(self.listing().context['filters'].status, 'pending')

    def test_each_status_shows_only_its_records_and_all_shows_the_three(self):
        self.assertEqual(self.keys(status='approved'), [('brand', self.approved_brand.pk)])
        self.assertEqual(self.keys(status='rejected'), [('brand', self.rejected_brand.pk)])
        self.assertCountEqual(self.keys(status='all'), [('brand', b.pk) for b in (self.pending_brand, self.approved_brand, self.rejected_brand)])

    def test_rows_carry_their_real_status(self):
        shown = {r.record_id: r.status for r in self.listing(status='all').context['rows']}
        self.assertEqual(shown, {self.pending_brand.pk: 'Pending', self.approved_brand.pk: 'Approved', self.rejected_brand.pk: 'Rejected'})

    def test_decision_buttons_are_only_on_pending_rows(self):
        html = self.listing(status='all').content.decode()
        self.assertIn(reverse('admin_approvals_decide', args=['brand', self.pending_brand.pk, 'approve']), html)
        for decided in (self.approved_brand, self.rejected_brand):
            self.assertNotIn(reverse('admin_approvals_decide', args=['brand', decided.pk, 'approve']), html)
            self.assertNotIn(reverse('admin_approvals_decide', args=['brand', decided.pk, 'reject']), html)
            self.assertIn(reverse('admin:artists_brandrequest_change', args=[decided.pk]), html)         # still viewable

    def test_every_type_has_a_decided_history(self):
        doc, item = self.document(self.riya, 'approved'), self.portfolio(self.riya, 'rejected')
        self.assertCountEqual(self.keys(status='approved'), [('brand', self.approved_brand.pk), ('document', doc.pk)])
        self.assertCountEqual(self.keys(status='rejected'), [('brand', self.rejected_brand.pk), ('portfolio', item.pk)])

    def test_artists_decided_before_or_after_review_appear_under_their_status_with_a_date(self):
        legacy = self.artist('+919700000010', 'Old Timer', 'approved')                                # approved, never sent for review
        rejected = self.artist('+919700000011', 'Turned Down', 'rejected')                # a rejection clears the "sent for review" time
        waiting = self.artist('+919700000012', 'Waiting Wendy', 'pending', submitted=timezone.now())
        approved = {r.record_id: r for r in self.listing(type='artist', status='approved').context['rows']}
        self.assertIn(legacy.artist_id, approved)
        self.assertIsNotNone(approved[legacy.artist_id].submitted_at)
        self.assertEqual([r.record_id for r in self.listing(type='artist', status='rejected').context['rows']], [rejected.artist_id])
        self.assertEqual([r.record_id for r in self.listing(type='artist').context['rows']], [waiting.artist_id])

    def test_an_artist_who_has_not_sent_the_profile_is_not_pending_and_a_suspended_one_is_in_no_status(self):
        never_sent = self.artist('+919700000013', 'Never Sent', 'pending')               # pending but never submitted for review
        suspended = self.artist('+919700000014', 'Suspended Sam', 'suspended')
        everything = [r.record_id for r in self.listing(type='artist', status='all').context['rows']]
        self.assertNotIn(suspended.artist_id, everything)
        self.assertNotIn(never_sent.artist_id, everything)                               # not waiting, and not decided either
        self.assertEqual([r.record_id for r in self.listing(type='artist').context['rows']], [])

    def test_an_unknown_status_falls_back_to_pending_with_a_note(self):
        self.assertEqual(self.keys(status='bogus'), [('brand', self.pending_brand.pk)])
        self.assertTrue(any('not a status' in n for n in self.notes(status='bogus')))

    def test_a_hidden_portfolio_item_is_not_waiting_but_its_decided_history_shows(self):
        self.portfolio(self.riya, 'pending', is_active=False)
        done = self.portfolio(self.riya, 'approved', is_active=False)
        self.assertEqual(self.keys(type='portfolio'), [])
        self.assertEqual(self.keys(type='portfolio', status='approved'), [('portfolio', done.pk)])


class TypeTest(Base):
    def setUp(self):
        super().setUp()
        self.brand_ = self.brand(self.riya, 'Kryolan')
        self.doc = self.document(self.riya)
        self.item = self.portfolio(self.riya)

    def test_each_type_filter_shows_only_that_type(self):
        self.assertEqual(self.keys(type='brand'), [('brand', self.brand_.pk)])
        self.assertEqual(self.keys(type='document'), [('document', self.doc.pk)])
        self.assertEqual(self.keys(type='portfolio'), [('portfolio', self.item.pk)])
        self.assertEqual(len(self.keys()), 3)

    def test_an_unknown_type_shows_everything_with_a_note(self):
        self.assertEqual(len(self.keys(type='nope')), 3)
        self.assertTrue(any('not a type' in n for n in self.notes(type='nope')))

    def test_a_type_the_staff_member_may_not_view_stays_hidden_even_when_asked_for(self):
        clerk = get_user_model().objects.create_user(username='clerk', password='x', is_staff=True)
        clerk.user_permissions.add(Permission.objects.get(codename='view_brandrequest'))
        self.client.force_login(clerk)
        self.assertEqual(self.keys(type='document'), [])
        self.assertEqual(self.keys(type='document', status='all'), [])
        resp = self.listing()
        self.assertEqual([key for key, _ in resp.context['types']], ['brand'])
        self.assertEqual(self.keys(), [('brand', self.brand_.pk)])


class DateTest(Base):
    def setUp(self):
        super().setUp()
        self.early = self.brand(self.riya, 'Early', when=at(2026, 12, 1, 0))
        self.mid = self.brand(self.riya, 'Mid', when=at(2026, 12, 10, 23))
        self.late = self.brand(self.riya, 'Late', when=at(2026, 12, 20, 12))

    def ids(self, **params):
        return {pk for _, pk in self.keys(type='brand', **params)}

    def test_from_and_to_are_inclusive_by_the_submitted_day(self):
        self.assertEqual(self.ids(date_from='2026-12-10', date_to='2026-12-10'), {self.mid.pk})
        self.assertEqual(self.ids(date_from='2026-12-10'), {self.mid.pk, self.late.pk})
        self.assertEqual(self.ids(date_to='2026-12-10'), {self.early.pk, self.mid.pk})
        self.assertEqual(self.ids(date_from='2026-12-01', date_to='2026-12-20'), {self.early.pk, self.mid.pk, self.late.pk})
        self.assertEqual(self.ids(date_from='2026-12-21'), set())

    def test_dates_apply_to_documents_portfolio_and_artists_too(self):
        old_doc = self.document(self.riya, when=at(2026, 11, 1))
        old_item = self.portfolio(self.riya, when=at(2026, 11, 1))
        old_artist = self.artist('+919700000020', 'Old Submit', 'pending', submitted=at(2026, 11, 1))
        got = set(self.keys(date_to='2026-11-30'))
        self.assertEqual(got, {('document', old_doc.pk), ('portfolio', old_item.pk), ('artist', old_artist.artist_id)})

    def test_a_bad_date_is_ignored_with_a_note(self):
        self.assertEqual(len(self.ids(date_from='soon')), 3)
        self.assertTrue(any('not a date' in n for n in self.notes(date_from='soon')))

    def test_a_from_date_after_the_to_date_is_ignored_with_a_note(self):
        self.assertEqual(len(self.ids(date_from='2026-12-20', date_to='2026-12-01')), 3)
        self.assertTrue(any('after the "to" date' in n for n in self.notes(date_from='2026-12-20', date_to='2026-12-01')))


class SearchTest(Base):
    def setUp(self):
        super().setUp()
        self.riya.display_name = 'Glam by Riya'
        self.riya.save()
        self.riya_brand = self.brand(self.riya, 'Kryolan')
        self.meera_brand = self.brand(self.meera, 'Huda Beauty')
        self.riya_doc = self.document(self.riya, id_type='passport')
        self.meera_item = self.portfolio(self.meera, caption='Reception glam')

    def test_it_finds_an_artist_by_display_name_account_name_or_phone_in_any_case(self):
        riya_all = {('brand', self.riya_brand.pk), ('document', self.riya_doc.pk)}
        for term in ('glam by', 'GLAM BY RIYA', 'riya sh', '97000000', '919700000001'):
            self.assertEqual(set(self.keys(q=term)) & riya_all, riya_all, term)
        self.assertNotIn(('brand', self.meera_brand.pk), self.keys(q='riya'))

    def test_it_finds_a_record_by_its_own_text(self):
        self.assertEqual(self.keys(q='kryol'), [('brand', self.riya_brand.pk)])
        self.assertEqual(self.keys(q='reception'), [('portfolio', self.meera_item.pk)])
        self.assertEqual(self.keys(q='passport'), [('document', self.riya_doc.pk)])
        self.assertEqual(self.keys(q='bridal'), [('portfolio', self.meera_item.pk)])                  # the item's service name

    def test_it_finds_a_record_by_its_id_in_every_type(self):
        number = 9000
        BrandRequest.objects.filter(pk=self.riya_brand.pk).update(request_id=number)
        self.assertIn(('brand', number), self.keys(q=str(number)))
        self.assertNotIn(('brand', self.meera_brand.pk), self.keys(q=str(number)))
        self.assertIn(('document', self.riya_doc.pk), self.keys(q=str(self.riya_doc.pk)))

    def test_a_search_with_no_match_says_so(self):
        resp = self.listing(q='zzzz-nothing')
        self.assertEqual(resp.context['rows'], [])
        self.assertContains(resp, 'Nothing matches these filters')

    def test_percent_and_underscore_are_searched_as_text_not_as_wildcards(self):
        self.assertEqual(self.keys(q='%'), [])
        self.assertEqual(self.keys(q='r_ya'), [])                       # would match "riya" if _ were a wildcard
        self.assertEqual(self.keys(q='k%n'), [])                        # would match "Kryolan" if % were a wildcard

    def test_a_very_long_search_is_cut_not_rejected(self):
        self.assertEqual(self.listing(q='k' * 5000).status_code, 200)
        self.assertEqual(len(self.listing(q='k' * 5000).context['filters'].q), 100)

    def test_search_works_across_statuses(self):
        old = self.brand(self.riya, 'Kryolan Pro', 'approved')
        self.assertEqual(self.keys(q='kryolan', status='approved'), [('brand', old.pk)])
        self.assertCountEqual(self.keys(q='kryolan', status='all'), [('brand', self.riya_brand.pk), ('brand', old.pk)])

    def test_filters_combine(self):
        self.brand(self.riya, 'Kryolan Old', 'approved')
        self.assertEqual(self.keys(type='brand', status='pending', q='riya'), [('brand', self.riya_brand.pk)])
        self.assertEqual(self.keys(type='document', q='kryolan'), [])


class PagingAndFormTest(Base):
    def test_the_filters_survive_paging(self):
        for i in range(PER_PAGE + 3):
            self.brand(self.riya, f'Approved {i}', 'approved', when=timezone.now() - timedelta(minutes=i))
        self.brand(self.riya, 'Pending one')
        first = self.listing(status='approved', type='brand', q='riya')
        self.assertEqual((len(first.context['rows']), first.context['total'], first.context['pages']), (PER_PAGE, PER_PAGE + 3, 2))
        self.assertTrue(all(r.status == 'Approved' for r in first.context['rows']))
        html = first.content.decode()
        self.assertIn('status=approved', html.split('Next')[0].rsplit('<a href="', 1)[1])
        second = self.listing(status='approved', type='brand', q='riya', page=2)
        self.assertEqual((len(second.context['rows']), second.context['has_previous']), (3, True))
        self.assertIn('type=brand', second.content.decode().split('Previous')[0].rsplit('<a href="', 1)[1])

    def test_the_form_shows_the_current_filters(self):
        html = self.listing(status='approved', type='document', q='riya', date_from='2026-12-01', date_to='2026-12-31').content.decode()
        self.assertIn('<option value="document" selected>', html)
        self.assertIn('<option value="approved" selected>', html)
        self.assertIn('value="riya"', html)
        self.assertIn('value="2026-12-01"', html)
        self.assertIn('value="2026-12-31"', html)

    def test_the_default_form_is_on_pending_with_everything_blank(self):
        html = self.listing().content.decode()
        self.assertIn('<option value="pending" selected>', html)
        self.assertNotIn('<option value="" selected>', html.replace('<option value="">All types</option>', ''))

    def test_the_number_of_queries_does_not_grow_with_the_rows_when_filtered(self):
        def count():
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(PAGE, {'status': 'all', 'q': 'riya'})
            return len(ctx)
        for i in range(2):
            self.brand(self.riya, f'B{i}')
        few = count()
        for i in range(10):
            self.brand(self.riya, f'C{i}', 'approved')
            self.document(self.riya, 'rejected')
            self.portfolio(self.riya, 'approved')
        self.assertEqual(count(), few)


class DecisionKeepsFiltersTest(Base):
    def decide(self, request, action, **fields):
        return self.client.post(reverse('admin_approvals_decide', args=['brand', request.pk, action]), fields)

    def test_after_a_decision_the_admin_returns_to_the_same_filters_and_page(self):
        request = self.brand(self.riya, 'Kryolan')
        resp = self.decide(request, 'reject', status='pending', type='brand', q='riya', date_from='2026-01-01', page='2')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp['Location'], '/admin/approvals/?type=brand&q=riya&date_from=2026-01-01&page=2')

    def test_defaults_are_left_out_of_the_return_address(self):
        request = self.brand(self.riya, 'Kryolan')
        self.assertEqual(self.decide(request, 'reject', status='pending', page='1')['Location'], '/admin/approvals/')

    def test_a_hostile_return_address_is_never_followed(self):
        request = self.brand(self.riya, 'Kryolan')
        resp = self.decide(request, 'reject', status='<script>', q='x', next='http://evil.example/', page='-3')
        self.assertTrue(resp['Location'].startswith('/admin/approvals/'))
        self.assertNotIn('evil', resp['Location'])

    def test_the_decision_buttons_carry_the_current_filters(self):
        request = self.brand(self.riya, 'Kryolan')
        html = self.listing(q='riya', type='brand').content.decode()
        form = html.split(reverse('admin_approvals_decide', args=['brand', request.pk, 'approve']))[1].split('</form>')[0]
        self.assertIn('name="q" value="riya"', form)
        self.assertIn('name="type" value="brand"', form)
        self.assertIn('name="status" value="pending"', form)


class ParseFiltersTest(Base):
    def test_defaults(self):
        f = parse_filters({})
        self.assertEqual((f.type_key, f.status, f.q, f.date_from, f.date_to, f.notes), ('', 'pending', '', None, None, ()))

    def test_the_query_string_round_trips_and_omits_defaults(self):
        f = parse_filters({'type': 'brand', 'status': 'all', 'q': ' riya ', 'date_from': '2026-12-01'})
        self.assertEqual(f.query(), 'type=brand&status=all&q=riya&date_from=2026-12-01')
        self.assertEqual(parse_filters({}).query(), '')
        self.assertEqual(f.query(3), 'type=brand&status=all&q=riya&date_from=2026-12-01&page=3')
        self.assertEqual(Filters().query(1), '')
