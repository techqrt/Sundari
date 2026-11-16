from rest_framework import serializers
from sunndari_apps.artists.dataclasses.request.update.request_start_pin import RequestStartPinRequest


class RequestStartPinSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()

    def create(self, validated_data) -> RequestStartPinRequest:
        return RequestStartPinRequest(**validated_data)
