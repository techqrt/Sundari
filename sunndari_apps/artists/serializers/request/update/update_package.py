from rest_framework import serializers
from sunndari_apps.artists.models.promo_code import GATEWAY_MINIMUM
from sunndari_apps.artists.dataclasses.request.update.update_package import UpdatePackageRequest


class UpdatePackageSerializer(serializers.Serializer):
    package_id = serializers.IntegerField()
    sub_category_id = serializers.IntegerField(required=False)
    name = serializers.CharField(max_length=200, required=False)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=GATEWAY_MINIMUM, required=False)
    duration_minutes = serializers.IntegerField(min_value=1, required=False)
    description = serializers.CharField(required=False, allow_blank=True)
    makeup_type = serializers.CharField(required=False, allow_blank=True, max_length=50)
    brands = serializers.ListField(child=serializers.CharField(max_length=50), required=False, max_length=10, allow_empty=True)
    product_details = serializers.CharField(required=False, allow_blank=True)
    is_active = serializers.BooleanField(required=False)
    inclusions = serializers.ListField(child=serializers.CharField(max_length=300), required=False)

    def create(self, validated_data) -> UpdatePackageRequest:
        return UpdatePackageRequest(**validated_data)
