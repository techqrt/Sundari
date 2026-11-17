"""The "Payout account updated" security notification is for a real change of an account the artist already had. The first
save (the end of onboarding) gets the welcome message instead, and saving the same details again says nothing."""
from django.test import TestCase

from sunndari.constants import Constants
from sunndari_apps.artists.models.payout_account import ArtistPayoutAccount
from sunndari_apps.core.models.approval_status import ApprovalStatus
from sunndari_apps.notifications.models.notification import Notification
from tests.test_customers import make_artist

URL = '/artists/payout_account/set/'
BODY = {'account_holder_name': 'Asha Verma', 'bank_account_number': '123456789012', 'ifsc_code': 'HDFC0001234'}


class PayoutNotificationTest(TestCase):

    def setUp(self):
        self.client, self.user, self.profile = make_artist(phone_number='+919000005000')
        self.body = dict(BODY)

    def save(self, **changes):
        resp = self.client.put(URL, {**self.body, **changes}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        return resp

    def count(self, type_):
        return Notification.objects.filter(user_id=self.user.user_id, type=type_).count()

    def welcomes(self):
        return Notification.objects.filter(user_id=self.user.user_id, title=Constants.welcome_title).count()

    def verify(self):
        approved, _ = ApprovalStatus.objects.get_or_create(name='approved', defaults={'description': 'Approved'})
        ArtistPayoutAccount.objects.filter(artist=self.profile).update(verification_status=approved)

    def status(self):
        return ArtistPayoutAccount.objects.get(artist=self.profile).verification_status.name

    def test_first_save_sends_the_welcome_and_no_security_notice(self):
        self.save()
        self.assertEqual(self.count('payout_account_changed'), 0)
        self.assertEqual(self.welcomes(), 1)
        welcome = Notification.objects.get(user_id=self.user.user_id, title=Constants.welcome_title)
        self.assertEqual(welcome.message, Constants.welcome_message)
        self.assertIn('Your beauty journey just got bigger!', welcome.message)

    def test_the_same_account_again_sends_nothing_and_keeps_verification(self):
        self.save()
        self.verify()
        before = Notification.objects.filter(user_id=self.user.user_id).count()
        self.save()
        self.save()
        self.assertEqual(Notification.objects.filter(user_id=self.user.user_id).count(), before)
        self.assertEqual(self.count('payout_account_changed'), 0)
        self.assertEqual(self.status(), 'approved')                      # a no-op save does not undo the admin's verification

    def test_a_real_change_sends_the_security_notice_once_and_resets_verification(self):
        self.save()
        self.verify()
        self.save(bank_account_number='999988887777')
        self.assertEqual(self.count('payout_account_changed'), 1)
        self.assertEqual(self.status(), 'pending')
        self.assertEqual(self.welcomes(), 1)                              # no second welcome

    def test_each_detail_counts_as_a_change(self):
        self.save()
        for number, changes in enumerate(({'ifsc_code': 'ICIC0004321'}, {'account_holder_name': 'Asha V'}, {'upi_id': 'asha@upi'}, {'upi_id': 'asha2@upi'}), 1):
            self.save(**changes)
            self.assertEqual(self.count('payout_account_changed'), number, changes)
            self.save(**changes)                                          # the same details again are not a change
            self.assertEqual(self.count('payout_account_changed'), number, changes)
            self.body.update(changes)                                     # the next change builds on what is stored now

    def test_blank_upi_and_missing_upi_are_the_same(self):
        self.save()
        self.save(upi_id='')
        self.save()
        self.assertEqual(self.count('payout_account_changed'), 0)

    def test_welcome_only_ever_once_per_artist(self):
        self.save()
        self.save(bank_account_number='111122223333')
        self.save(bank_account_number='444455556666')
        self.assertEqual(self.welcomes(), 1)
        self.assertEqual(self.count('payout_account_changed'), 2)

    def test_the_stored_number_is_still_encrypted_and_readable(self):
        self.save()
        self.save(bank_account_number='999988887777')
        stored = ArtistPayoutAccount.objects.get(artist=self.profile).bank_account_number
        self.assertNotIn('9999', stored)
        self.assertEqual(self.client.get('/artists/payout_account/get/').data['data']['bankAccountNumberMasked'], 'XXXXXXXX7777')

    def test_another_artists_account_does_not_count_as_the_first(self):
        other, _, _ = make_artist(phone_number='+919000005001')
        other.put(URL, BODY, format='json')
        self.save()                                                       # a different artist saved first; this one is still a first save
        self.assertEqual(self.welcomes(), 1)
        self.assertEqual(self.count('payout_account_changed'), 0)
