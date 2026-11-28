import logging
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response

from sunndari_apps.authentication.models import User
from sunndari_apps.authentication.utils import (
    generate_jwt_token,
    generate_refresh_token,
    send_otp_sms,
    send_otp_email,
    SMSDeliveryError,
    verify_google_token,
)
from sunndari_apps.authentication.serializers_auth import (
    PhoneOTPRequestSerializer,
    PhoneOTPVerifySerializer,
    EmailOTPRequestSerializer,
    EmailOTPVerifySerializer,
    RegisterWithPasswordSerializer,
    LoginWithPasswordSerializer,
    ForgotPasswordSerializer,
    ResetPasswordSerializer,
    SetPasswordSerializer,
    normalize_indian_mobile,
    GoogleAuthSerializer,
    TokenRefreshSerializer,
)
from sunndari_apps.common.emailing import EmailDeliveryError
from sunndari_apps.common.utils import Utils
from sunndari.config import Configurations
from sunndari.constants import Constants

logger = logging.getLogger(__name__)


def _phone_accounts(phone_number: str, role: str = None):
    national = phone_number[-10:]
    accounts = User.objects.filter(
        # the exact string too, so accounts stored in some odd legacy format are still found
        phone_number__in=[phone_number, national, '+91' + national, '91' + national]
    )
    return accounts.filter(role=role) if role else accounts


def _find_phone_user(phone_number: str, role: str = None):
    """The account for a validated number, whichever way it was stored (plain, +91… or 91…), so
    one handset cannot get several accounts in a role. With a role, only that role's account; the oldest
    wins if duplicates already exist."""
    return _phone_accounts(phone_number, role).order_by('user_id').first()


def _resolve_phone_account(phone_number: str, role: str = None):
    """(account, ambiguous) for a phone sign-in. One number can hold an Artist and a Customer account, so a request that
    names a role gets that role's account. Without a role a number with a single account (the apps before this change)
    still works, and a number with accounts in two roles is ambiguous: the caller must ask which one."""
    if role:
        return _find_phone_user(phone_number, role), False
    accounts = list(_phone_accounts(phone_number).order_by('user_id'))
    if len({a.role for a in accounts}) > 1:
        return None, True
    return (accounts[0] if accounts else None), False


def _role_conflict_response(message: str) -> Response:
    return Response(Utils.error_response_data(message, [message]), status=status.HTTP_400_BAD_REQUEST)


def _self_deactivated(user: User) -> bool:
    """An artist or customer who deleted their own account (the marker is set only by that). An account an admin switched
    off has no marker, so it can never come back through here."""
    return not user.is_active and user.self_deactivated_at is not None and user.role in ('artist', 'customer')


def _create_role_instance(user: User) -> None:
    if user.role == 'artist':
        from sunndari_apps.artists.models.artist_profile import ArtistProfile
        if not ArtistProfile.objects.filter(user_id=user.user_id).exists():
            ArtistProfile.create_for_user(user_id=user.user_id)


def _issue_token(user: User, fcm_token: str = None) -> Response:
    if not user.is_active:
        return Response(
            Utils.error_response_data(Constants.account_inactive, [Constants.account_inactive]),
            status=status.HTTP_403_FORBIDDEN,
        )
    # The app sends its current device token with every sign-in, so a user who signed up, reinstalled or got a new
    # phone is reachable for push again. An absent or empty value leaves the saved token alone (older app versions).
    if fcm_token and fcm_token.strip():
        User.release_fcm_token(fcm_token, except_user_id=user.user_id)
        user.fcm_token = fcm_token
    access_token = generate_jwt_token(user)
    refresh_token = generate_refresh_token(user)
    user.access_token = access_token
    user.refresh_token = refresh_token
    user.save()
    return Response(
        status=status.HTTP_200_OK,
        data=Utils.success_response_data(
            message=Constants.auth_success,
            data={
                'user_id': user.user_id,
                'name': user.name,
                'email': user.email,
                'phone_number': user.phone_number,
                'role': user.role,
                'fcm_token': user.fcm_token,
                'access_token': access_token,
                'refresh_token': refresh_token,
            }
        )
    )


class PhoneOTPView:
    def request_otp(self, params: dict) -> Response:
        serializer = PhoneOTPRequestSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        phone_number = serializer.validated_data['phone_number']
        role = serializer.validated_data.get('role')

        user, ambiguous = _resolve_phone_account(phone_number, role)
        if ambiguous:
            return _role_conflict_response(Constants.phone_role_required)
        if user is None:
            if not role:
                return Response(
                    Utils.error_response_data(Constants.user_not_found, [Constants.user_not_found]),
                    status=status.HTTP_404_NOT_FOUND
                )
            # Only a NEW account needs a real Indian mobile number; existing ones are left alone.
            try:
                phone_number = normalize_indian_mobile(phone_number)
            except serializers.ValidationError:
                return Response(
                    Utils.error_response_data(Constants.validation_error, [{'phone_number': [Constants.phone_invalid]}]),
                    status=status.HTTP_400_BAD_REQUEST
                )
            try:
                with transaction.atomic():
                    user = User.objects.create(phone_number=phone_number, role=role)
                    _create_role_instance(user)
            except IntegrityError:
                # A simultaneous request created this number's account in this role first: use the account that won.
                user = _find_phone_user(phone_number, role)
                if user is None:
                    raise

        if not user.is_active and not (role == user.role and _self_deactivated(user)):
            # Same response, no SMS: a deactivated account can never use the code (verify refuses
            # it), so sending one only costs money. Nothing new is revealed — verify already says 403.
            return Response(
                Utils.success_response_data(message=Constants.otp_sent),
                status=status.HTTP_200_OK
            )

        if user.is_locked_out():
            return Response(
                Utils.error_response_data(Constants.account_locked, [Constants.account_locked]),
                status=status.HTTP_403_FORBIDDEN
            )

        # The last request time is the saved expiry minus the validity window (no new column).
        if user.otp_expiry:
            requested_at = user.otp_expiry - timedelta(minutes=Configurations.otp_expiry_minutes)
            if timezone.now() - requested_at < timedelta(seconds=Configurations.otp_resend_seconds):
                return Response(
                    Utils.error_response_data(Constants.contact_change_wait, [Constants.contact_change_wait]),
                    status=status.HTTP_400_BAD_REQUEST
                )

        otp = user.generate_otp()
        try:
            send_otp_sms(phone_number, otp, via_gateway=True)
        except SMSDeliveryError:
            # Not a false "OTP sent". The code was not (reliably) delivered, so it is dropped: it
            # must not stay valid, and the resend cooldown must not block the retry.
            User.objects.filter(pk=user.pk).update(otp=None, otp_expiry=None)
            return Response(
                Utils.error_response_data(Constants.sms_send_failed, [Constants.sms_send_failed]),
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        return Response(
            Utils.success_response_data(message=Constants.otp_sent),
            status=status.HTTP_200_OK
        )

    def verify_otp(self, params: dict) -> Response:
        serializer = PhoneOTPVerifySerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        phone_number = serializer.validated_data['phone_number']
        otp = int(serializer.validated_data['otp'])

        user, ambiguous = _resolve_phone_account(phone_number, serializer.validated_data.get('role'))
        if ambiguous:
            return _role_conflict_response(Constants.phone_role_required)
        if user is None:
            return Response(
                Utils.error_response_data(Constants.user_not_found, [Constants.user_not_found]),
                status=status.HTTP_404_NOT_FOUND
            )

        if user.is_locked_out():
            return Response(
                Utils.error_response_data(Constants.account_locked, [Constants.account_locked]),
                status=status.HTTP_403_FORBIDDEN
            )

        if user.otp != otp or not user.otp_expiry or timezone.now() > user.otp_expiry:
            user.increment_otp_attempts()
            return Response(
                Utils.error_response_data(Constants.otp_invalid, [Constants.otp_invalid]),
                status=status.HTTP_400_BAD_REQUEST
            )

        # A right code from the owner of a deleted artist or customer account brings the same account back: nothing but the switch
        # changes (profile, approval, fee and bookings stay as they were; bookings stay OFF until the artist turns them on).
        # Done in one step with the sign-in, so a failure leaves the account deleted.
        with transaction.atomic():
            user.otp = None
            user.otp_expiry = None
            user.otp_attempts = 0
            if _self_deactivated(user):
                user.is_active = True
                user.self_deactivated_at = None
            user.save()
            return _issue_token(user, serializer.validated_data.get('fcm_token'))


class EmailOTPView:
    def request_otp(self, params: dict) -> Response:
        serializer = EmailOTPRequestSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        email = serializer.validated_data['email']
        role = serializer.validated_data.get('role')

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            if not role:
                return Response(
                    Utils.error_response_data(Constants.user_not_found, [Constants.user_not_found]),
                    status=status.HTTP_404_NOT_FOUND
                )
            with transaction.atomic():
                user = User.objects.create(email=email, role=role)
                _create_role_instance(user)

        if user.is_locked_out():
            return Response(
                Utils.error_response_data(Constants.account_locked, [Constants.account_locked]),
                status=status.HTTP_403_FORBIDDEN
            )

        # Same resend cooldown as the phone path (the last request time is the expiry minus the validity window):
        # without it anyone could make this endpoint email a victim's inbox as fast as they can call it.
        if user.otp_expiry:
            requested_at = user.otp_expiry - timedelta(minutes=Configurations.otp_expiry_minutes)
            if timezone.now() - requested_at < timedelta(seconds=Configurations.otp_resend_seconds):
                return Response(
                    Utils.error_response_data(Constants.contact_change_wait, [Constants.contact_change_wait]),
                    status=status.HTTP_400_BAD_REQUEST
                )

        otp = user.generate_otp()
        try:
            send_otp_email(email, otp)
        except EmailDeliveryError:
            # Not a false "OTP sent": the code was not delivered, so it is dropped (it must not stay valid, and the
            # cooldown must not block the retry).
            User.objects.filter(pk=user.pk).update(otp=None, otp_expiry=None)
            return Response(
                Utils.error_response_data(Constants.email_send_failed, [Constants.email_send_failed]),
                status=status.HTTP_503_SERVICE_UNAVAILABLE
            )

        return Response(
            Utils.success_response_data(message=Constants.otp_sent),
            status=status.HTTP_200_OK
        )

    def verify_otp(self, params: dict) -> Response:
        serializer = EmailOTPVerifySerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        email = serializer.validated_data['email']
        otp = int(serializer.validated_data['otp'])

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            return Response(
                Utils.error_response_data(Constants.user_not_found, [Constants.user_not_found]),
                status=status.HTTP_404_NOT_FOUND
            )

        if user.is_locked_out():
            return Response(
                Utils.error_response_data(Constants.account_locked, [Constants.account_locked]),
                status=status.HTTP_403_FORBIDDEN
            )

        if user.otp != otp or not user.otp_expiry or timezone.now() > user.otp_expiry:
            user.increment_otp_attempts()
            return Response(
                Utils.error_response_data(Constants.otp_invalid, [Constants.otp_invalid]),
                status=status.HTTP_400_BAD_REQUEST
            )

        user.otp = None
        user.otp_expiry = None
        user.otp_attempts = 0
        user.save()

        return _issue_token(user, serializer.validated_data.get('fcm_token'))


class PasswordAuthView:
    def register(self, params: dict) -> Response:
        serializer = RegisterWithPasswordSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        data = serializer.validated_data
        email = data.get('email')
        phone_number = data.get('phone_number')

        if email and User.objects.filter(email=email).exists():
            return Response(
                Utils.error_response_data(Constants.email_not_unique, [Constants.email_not_unique]),
                status=status.HTTP_400_BAD_REQUEST
            )
        # One account per number within a role: the same number may still sign up in the other role.
        if phone_number and _find_phone_user(phone_number, data['role']) is not None:
            return _role_conflict_response(Constants.mobile_number_not_unique)

        try:
            with transaction.atomic():
                user = User.objects.create(
                    name=data['name'],
                    email=email,
                    phone_number=phone_number,
                    role=data['role'],
                    fcm_token=data.get('fcm_token'),
                )
                user.set_password(data['password'])
                user.save()
                _create_role_instance(user)
        except IntegrityError:
            # A simultaneous request took this number (in this role) or this email first.
            if phone_number and _find_phone_user(phone_number, data['role']) is not None:
                return _role_conflict_response(Constants.mobile_number_not_unique)
            if email and User.objects.filter(email=email).exists():
                return _role_conflict_response(Constants.email_not_unique)
            raise

        return _issue_token(user, serializer.validated_data.get('fcm_token'))

    def login(self, params: dict) -> Response:
        serializer = LoginWithPasswordSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        username = serializer.validated_data['username']
        password = serializer.validated_data['password']

        user, ambiguous = self._find_user(username, serializer.validated_data.get('role'))
        if ambiguous:
            return _role_conflict_response(Constants.phone_role_required)
        if user is None:
            return Response(
                Utils.error_response_data(Constants.auth_error, [Constants.auth_error]),
                status=status.HTTP_401_UNAUTHORIZED
            )

        if not user.check_password(password):
            return Response(
                Utils.error_response_data(Constants.auth_error, [Constants.auth_error]),
                status=status.HTTP_401_UNAUTHORIZED
            )

        return _issue_token(user, serializer.validated_data.get('fcm_token'))

    @staticmethod
    def _find_user(username: str, role: str = None):
        """(account, ambiguous) for an email or phone number. An email belongs to one account; a phone number can belong to an
        Artist and a Customer account, so a request that names a role gets that role's account, and one that does not is
        ambiguous when the number has accounts in both roles. A role that does not match the account found means no account."""
        if '@' in username:
            user = User.objects.filter(email=username).first()
            return (user if user is not None and (not role or user.role == role) else None), False
        accounts = list(User.objects.filter(phone_number=username).order_by('user_id'))
        if role:
            accounts = [a for a in accounts if a.role == role]
        elif len({a.role for a in accounts}) > 1:
            return None, True
        return (accounts[0] if accounts else None), False

    def forgot_password(self, params: dict) -> Response:
        serializer = ForgotPasswordSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        username = serializer.validated_data['username']
        user, ambiguous = self._find_user(username, serializer.validated_data.get('role'))
        if ambiguous:
            return _role_conflict_response(Constants.phone_role_required)

        # Same response whether or not the account exists (or is locked) — this endpoint
        # must not reveal which emails/phone numbers are registered.
        if user and user.is_active and not user.is_locked_out():
            otp = user.generate_otp()
            if '@' in username:
                try:
                    send_otp_email(username, otp)
                except EmailDeliveryError:
                    # Reporting this would reveal that the account exists, so the reply stays the same and the
                    # failure is logged (the user can simply ask again).
                    logger.warning('Password reset email for user %s could not be delivered', user.user_id)
            else:
                send_otp_sms(username, otp)

        return Response(
            Utils.success_response_data(message=Constants.password_reset_otp_sent),
            status=status.HTTP_200_OK
        )

    def set_password(self, user: User, params: dict) -> Response:
        serializer = SetPasswordSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        # Only for accounts that have no password yet (OTP/Google sign-ups). Replacing an
        # existing one must go through forgot/reset, which proves ownership with a fresh OTP.
        # The row is re-read under a lock so two parallel calls cannot both pass this check.
        with transaction.atomic():
            locked = User.objects.select_for_update().get(pk=user.pk)
            if locked.has_password():
                return Response(
                    Utils.error_response_data(Constants.password_already_set, [Constants.password_already_set]),
                    status=status.HTTP_400_BAD_REQUEST
                )
            locked.set_password(serializer.validated_data['new_password'])
            locked.save(update_fields=['password'])

        return Response(
            Utils.success_response_data(message=Constants.password_set_success),
            status=status.HTTP_200_OK
        )

    def reset_password(self, params: dict) -> Response:
        serializer = ResetPasswordSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        data = serializer.validated_data
        user, ambiguous = self._find_user(data['username'], data.get('role'))
        if ambiguous:
            return _role_conflict_response(Constants.phone_role_required)
        if not user or not user.is_active:
            return Response(
                Utils.error_response_data(Constants.otp_invalid, [Constants.otp_invalid]),
                status=status.HTTP_400_BAD_REQUEST
            )

        if user.is_locked_out():
            return Response(
                Utils.error_response_data(Constants.account_locked, [Constants.account_locked]),
                status=status.HTTP_403_FORBIDDEN
            )

        if user.otp != int(data['otp']) or not user.otp_expiry or timezone.now() > user.otp_expiry:
            user.increment_otp_attempts()
            return Response(
                Utils.error_response_data(Constants.otp_invalid, [Constants.otp_invalid]),
                status=status.HTTP_400_BAD_REQUEST
            )

        # OTP is single-use: nulled in the same write that changes the password. Existing
        # sessions are revoked too — whoever held the old credentials must log in again.
        user.set_password(data['new_password'])
        user.otp = None
        user.otp_expiry = None
        user.otp_attempts = 0
        user.lockout_until = None
        user.access_token = ''
        user.refresh_token = ''
        user.save()

        return Response(
            Utils.success_response_data(message=Constants.password_reset_success),
            status=status.HTTP_200_OK
        )


class GoogleAuthView:
    def authenticate(self, params: dict) -> Response:
        serializer = GoogleAuthSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            google_data = verify_google_token(serializer.validated_data['id_token'])
        except Exception:
            return Response(
                Utils.error_response_data(Constants.auth_error, ['Invalid Google token']),
                status=status.HTTP_401_UNAUTHORIZED
            )

        google_id = google_data['google_id']
        email = google_data.get('email')
        name = google_data.get('name', '')
        role = serializer.validated_data.get('role')

        user = User.objects.filter(google_id=google_id).first()

        if not user and email:
            user = User.objects.filter(email=email).first()

        if not user:
            if not role:
                return Response(
                    Utils.error_response_data(Constants.user_not_found, ['Role is required for first-time Google login']),
                    status=status.HTTP_400_BAD_REQUEST
                )
            with transaction.atomic():
                user = User.objects.create(
                    name=name,
                    email=email,
                    google_id=google_id,
                    role=role,
                )
                _create_role_instance(user)
        else:
            if not user.google_id:
                user.google_id = google_id
                user.save()

        return _issue_token(user, serializer.validated_data.get('fcm_token'))


class TokenRefreshView:
    def refresh(self, params: dict) -> Response:
        import jwt as pyjwt
        from django.conf import settings

        serializer = TokenRefreshSerializer(data=params)
        if not serializer.is_valid():
            return Response(
                Utils.error_response_data(Constants.validation_error, [serializer.errors]),
                status=status.HTTP_400_BAD_REQUEST
            )

        refresh_token = serializer.validated_data['refresh_token']

        try:
            payload = pyjwt.decode(refresh_token, settings.SECRET_KEY, algorithms=['HS256'])
        except pyjwt.ExpiredSignatureError:
            return Response(
                Utils.error_response_data(Constants.refresh_token_invalid, [Constants.refresh_token_invalid]),
                status=status.HTTP_401_UNAUTHORIZED
            )
        except pyjwt.InvalidTokenError:
            return Response(
                Utils.error_response_data(Constants.refresh_token_invalid, [Constants.refresh_token_invalid]),
                status=status.HTTP_401_UNAUTHORIZED
            )

        try:
            user = User.objects.get(user_id=payload['user_id'])
        except User.DoesNotExist:
            return Response(
                Utils.error_response_data(Constants.user_not_found, [Constants.user_not_found]),
                status=status.HTTP_404_NOT_FOUND
            )

        if user.refresh_token != refresh_token:
            return Response(
                Utils.error_response_data(Constants.refresh_token_invalid, [Constants.refresh_token_invalid]),
                status=status.HTTP_401_UNAUTHORIZED
            )

        return _issue_token(user, serializer.validated_data.get('fcm_token'))
