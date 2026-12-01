from rest_framework import serializers
from sunndari_apps.customers.dataclasses.request.create.validate_promo import ValidatePromoRequest


class ValidatePromoSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()
    promo_code = serializers.CharField(max_length=40)

    def create(self, validated_data) -> ValidatePromoRequest:
        return ValidatePromoRequest(**validated_data)
