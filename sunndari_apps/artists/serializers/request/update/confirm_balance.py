from rest_framework import serializers
from sunndari_apps.artists.dataclasses.request.update.confirm_balance import ConfirmBalanceRequest


class ConfirmBalanceSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()
    # true = "Yes, the customer paid the remaining amount"; false = "No, not received". There is no amount to send:
    # what is owed is worked out on the server from the booking.
    received = serializers.BooleanField()

    def create(self, validated_data) -> ConfirmBalanceRequest:
        return ConfirmBalanceRequest(**validated_data)
