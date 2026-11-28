import re
from rest_framework import serializers
from django.contrib.auth.password_validation import CommonPasswordValidator, NumericPasswordValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from sunndari_apps.authentication.models import User
from sunndari.constants import Constants


def clean_phone_number(value: str) -> str:
    """Separators removed, nothing else judged: accounts created before number validation existed
    (odd formats) must still be able to log in. Strictness applies only when an account is created."""
    cleaned = re.sub(r'[\s\-()]', '', value)
    if not cleaned:
        raise serializers.ValidationError('Phone number is required.')
    return cleaned


def normalize_indian_mobile(value: str) -> str:
    """Validates an Indian mobile number and returns it without separators, in the form it was
    sent (+91…, 91… or plain 10 digits) so existing accounts and exact-match logins keep working.
    A leading 0 is dropped. Anything that is not an Indian mobile number is rejected: it would
    only create a junk account and cost an SMS."""
    cleaned = re.sub(r'[\s\-()]', '', value)
    digits = cleaned[1:] if cleaned.startswith('+') else cleaned
    if len(digits) == 11 and digits.startswith('0'):
        cleaned = digits = digits[1:]
    national = digits[2:] if len(digits) == 12 and digits.startswith('91') else digits
    if not re.fullmatch(r'[6-9][0-9]{9}', national):
        raise serializers.ValidationError(Constants.phone_invalid)
    return cleaned


def validate_new_password(value: str) -> str:
    """Beyond the 8-character minimum: not purely numeric and not on Django's common-password list."""
    for validator in (NumericPasswordValidator(), CommonPasswordValidator()):
        try:
            validator.validate(value)
        except DjangoValidationError:
            raise serializers.ValidationError(Constants.password_too_common)
    return value

# 'admin' is deliberately not self-assignable: public endpoints can only ever create
# customer/artist accounts. Admin users are created via createsuperuser/Django admin.
PUBLIC_ROLE_CHOICES = [c[0] for c in User.ROLE_CHOICES if c[0] != 'admin']


# ─── Phone OTP ────────────────────────────────────────────────────────────────

class PhoneOTPRequestSerializer(serializers.Serializer):
    phone_number = serializers.CharField(max_length=20)

    def validate_phone_number(self, value):
        return clean_phone_number(value)

    role = serializers.ChoiceField(
        choices=PUBLIC_ROLE_CHOICES,
        required=False,
    )

    def validate(self, data):
        if not data.get('phone_number'):
            raise serializers.ValidationError({'phone_number': 'Phone number is required.'})
        return data


class PhoneOTPVerifySerializer(serializers.Serializer):
    phone_number = serializers.CharField(max_length=20)
    # The device's current push token, sent at every sign-in (see views._issue_token).
    fcm_token = serializers.CharField(required=False, allow_blank=True)
    # Which account the code is for when one number holds both an Artist and a Customer account. Optional: a number
    # with a single account needs none.
    role = serializers.ChoiceField(choices=PUBLIC_ROLE_CHOICES, required=False)

    def validate_phone_number(self, value):
        return clean_phone_number(value)

    otp = serializers.CharField(max_length=6)

    def validate(self, data):
        otp = data.get('otp', '')
        if not otp.isdigit() or len(otp) != 6:
            raise serializers.ValidationError({'otp': 'OTP must be exactly 6 digits.'})
        return data


# ─── Email OTP ────────────────────────────────────────────────────────────────

class EmailOTPRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()
    role = serializers.ChoiceField(
        choices=PUBLIC_ROLE_CHOICES,
        required=False,
    )


class EmailOTPVerifySerializer(serializers.Serializer):
    email = serializers.EmailField()
    otp = serializers.CharField(max_length=6)
    fcm_token = serializers.CharField(required=False, allow_blank=True)

    def validate(self, data):
        otp = data.get('otp', '')
        if not otp.isdigit() or len(otp) != 6:
            raise serializers.ValidationError({'otp': 'OTP must be exactly 6 digits.'})
        return data


# ─── Username / Password ──────────────────────────────────────────────────────

class RegisterWithPasswordSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=100)
    email = serializers.EmailField(required=False)
    phone_number = serializers.CharField(max_length=20, required=False)
    password = serializers.CharField(min_length=8, write_only=True)
    role = serializers.ChoiceField(choices=PUBLIC_ROLE_CHOICES)

    def validate_phone_number(self, value):
        # A new account must have a real Indian mobile number (same rule as OTP sign-up);
        # otherwise junk like "abc" creates an account whose OTP can never be delivered.
        return normalize_indian_mobile(value)

    def validate_password(self, value):
        return validate_new_password(value)
    fcm_token = serializers.CharField(required=False, allow_blank=True)

    def validate(self, data):
        if not data.get('email') and not data.get('phone_number'):
            raise serializers.ValidationError('Either email or phone number is required.')
        return data


class LoginWithPasswordSerializer(serializers.Serializer):
    username = serializers.CharField(help_text='Email or phone number')
    password = serializers.CharField(write_only=True)
    fcm_token = serializers.CharField(required=False, allow_blank=True)
    # Which account this is for when one phone number holds both an Artist and a Customer account. Optional: an email, or a
    # number with a single account, needs none.
    role = serializers.ChoiceField(choices=PUBLIC_ROLE_CHOICES, required=False)


class SetPasswordSerializer(serializers.Serializer):
    new_password = serializers.CharField(min_length=8, write_only=True)
    confirm_password = serializers.CharField(write_only=True)

    def validate_new_password(self, value):
        return validate_new_password(value)

    def validate(self, data):
        if data['new_password'] != data['confirm_password']:
            raise serializers.ValidationError({'confirm_password': Constants.password_mismatch})
        return data


class ForgotPasswordSerializer(serializers.Serializer):
    username = serializers.CharField(help_text='Email or phone number')
    # Which account this is for when one phone number holds both an Artist and a Customer account. Optional: an email, or a
    # number with a single account, needs none.
    role = serializers.ChoiceField(choices=PUBLIC_ROLE_CHOICES, required=False)


class ResetPasswordSerializer(serializers.Serializer):
    username = serializers.CharField(help_text='Email or phone number')
    # Which account this is for when one phone number holds both an Artist and a Customer account. Optional: an email, or a
    # number with a single account, needs none.
    role = serializers.ChoiceField(choices=PUBLIC_ROLE_CHOICES, required=False)
    otp = serializers.CharField(max_length=6)
    new_password = serializers.CharField(min_length=8, write_only=True)

    def validate_new_password(self, value):
        return validate_new_password(value)

    def validate(self, data):
        otp = data.get('otp', '')
        if not otp.isdigit() or len(otp) != 6:
            raise serializers.ValidationError({'otp': 'OTP must be exactly 6 digits.'})
        return data


# ─── Google ───────────────────────────────────────────────────────────────────

class GoogleAuthSerializer(serializers.Serializer):
    id_token = serializers.CharField()
    fcm_token = serializers.CharField(required=False, allow_blank=True)
    role = serializers.ChoiceField(
        choices=PUBLIC_ROLE_CHOICES,
        required=False,
    )


# ─── Token Refresh ────────────────────────────────────────────────────────────

class TokenRefreshSerializer(serializers.Serializer):
    refresh_token = serializers.CharField()
    fcm_token = serializers.CharField(required=False, allow_blank=True)


# ─── Response (Swagger only) ──────────────────────────────────────────────────

class AuthResponseSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()
    name = serializers.CharField()
    email = serializers.EmailField(allow_null=True, allow_blank=True)
    phone_number = serializers.CharField(allow_null=True, allow_blank=True)
    role = serializers.CharField(allow_null=True, allow_blank=True)
    fcm_token = serializers.CharField(allow_null=True, allow_blank=True)
    access_token = serializers.CharField()
    refresh_token = serializers.CharField()
