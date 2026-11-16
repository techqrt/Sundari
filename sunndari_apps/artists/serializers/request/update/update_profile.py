import re
from datetime import date

from rest_framework import serializers
from sunndari_apps.artists.dataclasses.request.update.update_profile import ArtistProfileUpdateRequest


class ArtistProfileUpdateSerializer(serializers.Serializer):
    display_name = serializers.CharField(required=False, max_length=100)
    travel_time_before_minutes = serializers.IntegerField(required=False, min_value=0, max_value=240)
    return_buffer_minutes = serializers.IntegerField(required=False, min_value=0, max_value=240)
    date_of_birth = serializers.DateField(required=False)
    instagram_url = serializers.URLField(required=False, max_length=300)
    # Single value, still accepted for older app versions (see ArtistProfile.update for how it combines with the list).
    profile_type = serializers.ChoiceField(choices=['freelance', 'studio'], required=False)
    # Everything the artist works as: one or both of freelance and studio, each at most once. If both fields are sent,
    # the list wins.
    profile_types = serializers.ListField(child=serializers.CharField(trim_whitespace=False), required=False, min_length=1, max_length=2)
    PROFILE_TYPES = ('freelance', 'studio')
    bio = serializers.CharField(required=False, allow_blank=True)
    # Pick one of the fixed ranges; it is shown exactly as chosen. years_experience (a plain number) is still accepted
    # for older app versions; if both are sent, the range wins.
    experience_range = serializers.ChoiceField(choices=['0-1', '1-3', '3-5', '5-10', '10+'], required=False)
    years_experience = serializers.IntegerField(required=False, min_value=0)
    city = serializers.CharField(required=False, max_length=100)
    service_radius_km = serializers.IntegerField(required=False, min_value=1)
    base_address_id = serializers.IntegerField(required=False, allow_null=True)

    MIN_AGE_YEARS = 18
    INSTAGRAM_URL = re.compile(r'^https://(www\.)?instagram\.com/[A-Za-z0-9._]{1,30}/?$')

    def validate_profile_types(self, value):
        # A plain text list (not a choice field) so the API schema does not get a second name for the same choices.
        if any(item not in self.PROFILE_TYPES for item in value):
            raise serializers.ValidationError('Choose freelance, studio, or both.')
        if len(set(value)) != len(value):
            raise serializers.ValidationError('Choose each work type only once.')
        return value

    def validate_date_of_birth(self, value):
        today = date.today()
        age = today.year - value.year - ((today.month, today.day) < (value.month, value.day))
        if value > today or age < self.MIN_AGE_YEARS:
            raise serializers.ValidationError(f'Artist must be at least {self.MIN_AGE_YEARS} years old.')
        if age > 100:
            raise serializers.ValidationError('Invalid date of birth.')
        return value

    def validate_instagram_url(self, value):
        if not self.INSTAGRAM_URL.match(value):
            raise serializers.ValidationError('Must be an https://instagram.com/<handle> profile link.')
        return value

    def create(self, validated_data) -> ArtistProfileUpdateRequest:
        return ArtistProfileUpdateRequest(**validated_data)
