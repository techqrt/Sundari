"""Push notifications need the artist's device token on the server. It used to arrive only at sign-up or through
profile update, so an artist who signed in by phone OTP, email OTP, password or Google had none and could never be
pushed to (18 of 27 production artists). Now every sign-in path takes the app's current token, a token has one owner
at a time, and the admin can see why a push failed."""
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from sunndari_apps.authentication.models import User
from sunndari_apps.authentication.utils import generate_refresh_token
from sunndari_apps.notifications.models.notification import Notification
from tests.test_authentication import MOCK_GOOGLE_DATA, make_authenticated_client, make_user

TOKEN = 'fcm-token-device-A'
OTHER = 'fcm-token-device-B'


def token_of(user):
    user.refresh_from_db()
    return user.fcm_token


class TokenSavedAtEverySignInTest(TestCase):

    def setUp(self):
        self.client = APIClient()

    def test_phone_otp_verify_saves_the_token(self):
        user = make_user(phone_number='+919876500001', role='artist')
        user.otp, user.otp_expiry = 123456, timezone.now() + timezone.timedelta(minutes=10)
        user.save()
        resp = self.client.post('/auth/phone-otp/verify/', {'phone_number': '+919876500001', 'otp': '123456', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(user), TOKEN)
        self.assertEqual(resp.data['data']['fcm_token'], TOKEN)

    def test_email_otp_verify_saves_the_token(self):
        user = make_user(email='a@example.com', role='artist')
        user.otp, user.otp_expiry = 654321, timezone.now() + timezone.timedelta(minutes=10)
        user.save()
        resp = self.client.post('/auth/email-otp/verify/', {'email': 'a@example.com', 'otp': '654321', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(user), TOKEN)

    def test_password_login_saves_the_token(self):
        user = make_user(email='p@example.com', phone_number='+919876500002', role='artist')
        user.set_password('mypassword123')
        user.save()
        resp = self.client.post('/auth/login/', {'username': 'p@example.com', 'password': 'mypassword123', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(user), TOKEN)

    @patch('sunndari_apps.authentication.views.verify_google_token', return_value=MOCK_GOOGLE_DATA)
    def test_google_sign_in_saves_the_token_for_new_and_existing_users(self, _google):
        resp = self.client.post('/auth/google/', {'id_token': 'x', 'role': 'artist', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        user = User.objects.get(google_id='google_uid_12345')
        self.assertEqual(token_of(user), TOKEN)
        self.client.post('/auth/google/', {'id_token': 'x', 'fcm_token': OTHER})
        self.assertEqual(token_of(user), OTHER)

    def test_token_refresh_saves_the_token(self):
        user = make_user(phone_number='+919876500003', role='artist')
        user.refresh_token = generate_refresh_token(user)
        user.save()
        resp = self.client.post('/auth/token/refresh/', {'refresh_token': user.refresh_token, 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(user), TOKEN)

    def test_register_saves_the_token(self):
        resp = self.client.post('/auth/register/', {'name': 'New', 'email': 'new@example.com', 'password': 'mypassword123',
                                                    'role': 'artist', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(User.objects.get(email='new@example.com').fcm_token, TOKEN)

    def test_a_new_token_replaces_the_old_one(self):
        user = make_user(email='r@example.com', phone_number='+919876500004', role='artist', fcm_token=TOKEN)
        user.set_password('mypassword123')
        user.save()
        self.client.post('/auth/login/', {'username': 'r@example.com', 'password': 'mypassword123', 'fcm_token': OTHER})
        self.assertEqual(token_of(user), OTHER)

    def test_older_app_versions_without_a_token_keep_theirs(self):
        user = make_user(email='o@example.com', phone_number='+919876500005', role='artist', fcm_token=TOKEN)
        user.set_password('mypassword123')
        user.save()
        for body in ({}, {'fcm_token': ''}, {'fcm_token': '   '}):
            resp = self.client.post('/auth/login/', {'username': 'o@example.com', 'password': 'mypassword123', **body})
            self.assertEqual(resp.status_code, 200, (body, resp.content))
            self.assertEqual(token_of(user), TOKEN, body)

    def test_a_failed_sign_in_saves_nothing(self):
        user = make_user(email='f@example.com', phone_number='+919876500006', role='artist')
        user.set_password('mypassword123')
        user.save()
        resp = self.client.post('/auth/login/', {'username': 'f@example.com', 'password': 'wrong-password', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 401)
        self.assertIsNone(token_of(user))
        user.otp, user.otp_expiry = 111111, timezone.now() + timezone.timedelta(minutes=10)
        user.save()
        resp = self.client.post('/auth/phone-otp/verify/', {'phone_number': '+919876500006', 'otp': '222222', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 400)
        self.assertIsNone(token_of(user))

    def test_an_inactive_account_gets_no_token(self):
        user = make_user(email='i@example.com', phone_number='+919876500007', role='artist', is_active=False)
        user.set_password('mypassword123')
        user.save()
        resp = self.client.post('/auth/login/', {'username': 'i@example.com', 'password': 'mypassword123', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 403)

    def test_an_over_long_or_non_text_token_is_handled(self):
        user = make_user(email='l@example.com', phone_number='+919876500008', role='artist')
        user.set_password('mypassword123')
        user.save()
        for value in ('x' * 5000, ['a'], {'a': 1}, 12345):
            resp = self.client.post('/auth/login/', {'username': 'l@example.com', 'password': 'mypassword123', 'fcm_token': value}, format='json')
            self.assertLess(resp.status_code, 500, (value, resp.content))


class OneOwnerPerTokenTest(TestCase):

    def setUp(self):
        self.client = APIClient()
        self.first = make_user(email='first@example.com', phone_number='+919876500011', role='artist', fcm_token=TOKEN)
        self.second = make_user(email='second@example.com', phone_number='+919876500012', role='customer')
        self.second.set_password('mypassword123')
        self.second.save()

    def test_signing_in_on_the_same_phone_takes_the_token_from_the_previous_account(self):
        resp = self.client.post('/auth/login/', {'username': 'second@example.com', 'password': 'mypassword123', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(self.second), TOKEN)
        self.assertIsNone(token_of(self.first))                       # the first account's pushes no longer reach this phone

    def test_other_accounts_tokens_are_untouched(self):
        bystander = make_user(email='b@example.com', phone_number='+919876500013', role='artist', fcm_token=OTHER)
        self.client.post('/auth/login/', {'username': 'second@example.com', 'password': 'mypassword123', 'fcm_token': TOKEN})
        self.assertEqual(token_of(bystander), OTHER)

    def test_profile_update_also_moves_the_token(self):
        client, user = make_authenticated_client(role='customer', phone_number='+919876500014')
        resp = client.put('/users/profile/update/', {'fcm_token': TOKEN}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(token_of(user), TOKEN)
        self.assertIsNone(token_of(self.first))

    def test_profile_update_with_an_empty_token_clears_only_the_callers_own(self):
        client, user = make_authenticated_client(role='customer', phone_number='+919876500015', fcm_token=OTHER)
        resp = client.put('/users/profile/update/', {'fcm_token': ''}, format='json')
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertFalse(token_of(user))
        self.assertEqual(token_of(self.first), TOKEN)

    def test_register_takes_a_token_from_its_previous_holder(self):
        resp = self.client.post('/auth/register/', {'name': 'Third', 'email': 'third@example.com', 'password': 'mypassword123',
                                                    'role': 'customer', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(User.objects.get(email='third@example.com').fcm_token, TOKEN)
        self.assertIsNone(token_of(self.first))

    def test_re_registering_the_same_token_for_the_same_user_keeps_it(self):
        self.second.fcm_token = TOKEN
        self.second.save()
        self.first.fcm_token = None
        self.first.save()
        resp = self.client.post('/auth/login/', {'username': 'second@example.com', 'password': 'mypassword123', 'fcm_token': TOKEN})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(token_of(self.second), TOKEN)

    def test_a_pushed_notification_goes_to_the_current_owner_only(self):
        from sunndari_apps.notifications.utils import NotificationGateway
        self.client.post('/auth/login/', {'username': 'second@example.com', 'password': 'mypassword123', 'fcm_token': TOKEN})
        sent = []
        with patch('sunndari_apps.notifications.utils.FirebaseUtils._ensure_initialized'), \
                patch('sunndari_apps.notifications.utils.messaging.send', side_effect=lambda m: sent.append(m.token) or 'id1'):
            first = NotificationGateway.send(self.first.user_id, 't', 'm')
            second = NotificationGateway.send(self.second.user_id, 't', 'm')
        self.assertFalse(first['success'])
        self.assertEqual(first['reason'], 'No device token registered')
        self.assertTrue(second['success'])
        self.assertEqual(sent, [TOKEN])


class NotificationAdminTest(TestCase):

    def test_the_admin_list_shows_and_filters_the_failure_reason(self):
        from django.contrib import admin as dj_admin
        from sunndari_apps.notifications.admin import NotificationAdmin
        model_admin = NotificationAdmin(Notification, dj_admin.site)
        self.assertIn('failure_reason', model_admin.list_display)
        self.assertIn('failure_reason', model_admin.search_fields)
        self.assertIn('delivery_status', model_admin.list_filter)
        self.assertIn('user__role', model_admin.list_filter)

    def test_a_failed_push_records_why(self):
        user = make_user(email='n@example.com', role='artist')
        from sunndari_apps.notifications.utils import NotificationService
        notification_id = NotificationService.notify(user.user_id, 'Hello', 'World', type='generic')
        row = Notification.objects.get(pk=notification_id)
        self.assertEqual(row.delivery_status, 'failed')
        self.assertEqual(row.failure_reason, 'No device token registered')
