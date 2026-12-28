"""Centralized Approval Management, step 1: one read-only list of everything waiting for approval, built from the existing tables
(artist onboarding, documents, portfolio items, brand requests). Nothing is stored for it and nothing on it can change a decision yet."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from sunndari_apps.admin_panel.approvals import PER_PAGE
from sunndari_apps.artists.models import ArtistDocument, BrandRequest, Portfolio
from sunndari_apps.core.models.approval_status import ApprovalStatus
from tests.test_customers import make_artist, make_sub_category

URL = '/admin/approvals/'


def status(name):
    return ApprovalStatus.objects.get_or_create(name=name, defaults={'description': name})[0]


class Base(TestCase):
    def setUp(self):
        self.pending, self.approved, self.rejected = status('pending'), status('approved'), status('rejected')
        self.staff = get_user_model().objects.create_superuser(username='boss', email='boss@sundari.test', password='x')
        self.client.force_login(self.staff)
        self.sub = make_sub_category()
        _, self.artist_user, self.profile = make_artist(phone_number='+919700000001', name='Riya Shah', approved=False)

    def submit_for_review(self, profile, when=None):
        profile.submitted_for_review_at = when or timezone.now()
        profile.approval_status = self.pending
        profile.save()

    def document(self, profile=None, state=None, **extra):
        return ArtistDocument.objects.create(artist=profile or self.profile, document_type='id_proof', id_type='aadhaar', file='d/x.jpg',
                                             verification_status=state or self.pending, **extra)

    def portfolio(self, profile=None, state=None, **extra):
        return Portfolio.objects.create(artist=profile or self.profile, file='p/x.jpg', media_type='image', sub_category=self.sub,
                                        approval_status=state or self.pending, **extra)

    def brand(self, profile=None, state='pending', name='Kryolan'):
        return BrandRequest.objects.create(artist=profile or self.profile, name=name, status=state)

    def rows(self, **params):
        resp = self.client.get(URL, params)
        self.assertEqual(resp.status_code, 200)
        return resp


class ListTest(Base):
    def test_every_type_waiting_for_approval_is_on_the_page_with_its_real_id_and_artist(self):
        self.submit_for_review(self.profile)
        doc, item, brand = self.document(), self.portfolio(caption='Bridal look'), self.brand()
        rows = {r.type_key: r for r in self.rows().context['rows']}
        self.assertEqual(set(rows), {'artist', 'document', 'portfolio', 'brand'})
        self.assertEqual((rows['artist'].record_id, rows['document'].record_id, rows['portfolio'].record_id, rows['brand'].record_id),
                         (self.profile.artist_id, doc.document_id, item.portfolio_id, brand.request_id))
        self.assertTrue(all(r.artist_name == 'Riya Shah' and r.status == 'Pending' for r in rows.values()))
        self.assertEqual(self.rows().context['total'], 4)

    def test_each_row_links_to_its_own_existing_screen(self):
        self.submit_for_review(self.profile)
        doc, item, brand = self.document(), self.portfolio(), self.brand()
        urls = {r.type_key: r.detail_url for r in self.rows().context['rows']}
        self.assertEqual(urls['artist'], reverse('admin:artists_artistprofile_change', args=[self.profile.pk]))
        self.assertEqual(urls['document'], reverse('admin:artists_artistdocument_change', args=[doc.pk]))
        self.assertEqual(urls['portfolio'], reverse('admin:artists_portfolio_change', args=[item.pk]))
        self.assertEqual(urls['brand'], reverse('admin:artists_brandrequest_change', args=[brand.pk]))
        for url in urls.values():
            self.assertEqual(self.client.get(url).status_code, 200)         # the old screens still open

    def test_decided_records_are_not_listed(self):
        self.document(state=self.approved)
        self.document(state=self.rejected)
        self.portfolio(state=self.approved)
        self.brand(state='approved')
        self.brand(state='rejected')
        self.assertEqual(self.rows().context['total'], 0)

    def test_an_artist_who_has_not_sent_the_profile_for_review_is_not_listed_and_one_who_is_approved_is_not(self):
        self.assertEqual(self.rows().context['total'], 0)                   # created, never submitted
        self.profile.submitted_for_review_at = timezone.now()
        self.profile.approval_status = self.approved
        self.profile.save()
        self.assertEqual(self.rows().context['total'], 0)

    def test_a_hidden_portfolio_item_is_not_waiting_for_anyone(self):
        self.portfolio(is_active=False)
        self.assertEqual(self.rows().context['total'], 0)

    def test_the_artists_display_name_wins_over_the_account_name(self):
        self.profile.display_name = 'Riya Makeovers'
        self.profile.save()
        self.brand()
        self.assertEqual(self.rows().context['rows'][0].artist_name, 'Riya Makeovers')

    def test_newest_first_across_types(self):
        now = timezone.now()
        old_brand, new_doc = self.brand(), self.document()
        BrandRequest.objects.filter(pk=old_brand.pk).update(created_at=now - timedelta(days=3))
        ArtistDocument.objects.filter(pk=new_doc.pk).update(created_at=now - timedelta(hours=1))
        self.assertEqual([r.type_key for r in self.rows().context['rows']], ['document', 'brand'])

    def test_empty_state(self):
        resp = self.rows()
        self.assertEqual(resp.context['rows'], [])
        self.assertContains(resp, 'Nothing is waiting for approval')

    def test_the_page_names_itself(self):
        self.assertContains(self.rows(), 'Centralized Approval Management')

    def test_the_sidebar_links_to_it_on_every_admin_page_and_marks_it_on_its_own_page(self):
        link = f'href="{reverse("admin_approvals")}" id="link-centralized-approvals"'
        for url in ('/admin/', reverse('admin:artists_brandrequest_changelist'), URL):
            self.assertContains(self.client.get(url), link)
        self.assertContains(self.client.get(URL), 'active')
        self.assertContains(self.client.get('/admin/'), 'Artist profiles')      # the model list is still there

    def test_the_sidebar_link_is_hidden_from_staff_who_may_view_none_of_the_types(self):
        nobody = get_user_model().objects.create_user(username='nobody2', password='x', is_staff=True)
        self.client.force_login(nobody)
        self.assertNotContains(self.client.get('/admin/'), 'link-centralized-approvals')


class PaginationTest(Base):
    def test_pages_split_and_cover_every_record_once_in_order(self):
        total = PER_PAGE + 5
        base = timezone.now()
        for i in range(total):
            brand = self.brand(name=f'Brand {i}')
            BrandRequest.objects.filter(pk=brand.pk).update(created_at=base - timedelta(minutes=i))
        first, second = self.rows().context, self.rows(page=2).context
        self.assertEqual((len(first['rows']), len(second['rows']), first['pages'], first['total']), (PER_PAGE, 5, 2, total))
        names = [r.title for r in first['rows'] + second['rows']]
        self.assertEqual(names, [f'Brand {i}' for i in range(total)])
        self.assertTrue(first['has_next'] and not first['has_previous'] and second['has_previous'] and not second['has_next'])

    def test_a_bad_or_too_large_page_number_falls_back_safely(self):
        self.brand()
        self.assertEqual(self.rows(page='abc').context['page'], 1)
        self.assertEqual(self.rows(page=99).context['page'], 1)
        self.assertEqual(self.rows(page=-4).context['page'], 1)

    def test_the_number_of_queries_does_not_grow_with_the_rows(self):
        for i in range(3):
            self.brand(name=f'B{i}')
        with self.assertNumQueries(self._count()):
            self.rows()
        for i in range(10):
            self.brand(name=f'C{i}')
            self.document()
        with self.assertNumQueries(self._count()):
            self.rows()

    def _count(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(URL)
        return len(ctx)


class AccessTest(Base):
    def test_an_anonymous_visitor_is_sent_to_login(self):
        self.client.logout()
        resp = self.client.get(URL)
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/admin/login/', resp['Location'])

    def test_a_logged_in_user_who_is_not_staff_is_refused(self):
        self.client.logout()
        user = get_user_model().objects.create_user(username='plain', password='x')
        self.client.force_login(user)
        self.assertEqual(self.client.get(URL).status_code, 302)

    def test_the_page_never_changes_anything(self):
        self.document()
        self.brand()
        self.rows()
        self.assertEqual(ArtistDocument.objects.get().verification_status_id, self.pending.pk)
        self.assertEqual(BrandRequest.objects.get().status, 'pending')
        self.assertEqual(self.client.post(URL).status_code, 405)

    def test_staff_see_only_the_types_they_may_view(self):
        self.document()
        self.brand()
        limited = get_user_model().objects.create_user(username='clerk', password='x', is_staff=True)
        limited.user_permissions.add(Permission.objects.get(codename='view_brandrequest'))
        self.client.force_login(limited)
        resp = self.rows()
        self.assertEqual([r.type_key for r in resp.context['rows']], ['brand'])
        self.assertEqual(resp.context['total'], 1)

    def test_staff_with_no_viewing_rights_see_an_empty_page(self):
        self.document()
        nobody = get_user_model().objects.create_user(username='nobody', password='x', is_staff=True)
        self.client.force_login(nobody)
        self.assertEqual(self.rows().context['total'], 0)


class OldScreensTest(Base):
    def test_the_existing_model_screens_still_list(self):
        for name in ('artistprofile', 'artistdocument', 'portfolio', 'brandrequest'):
            self.assertEqual(self.client.get(reverse(f'admin:artists_{name}_changelist')).status_code, 200)
