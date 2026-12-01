from rest_framework import serializers
from sunndari_apps.payments.dataclasses.request.create.initiate_payment import InitiatePaymentRequest


class InitiatePaymentSerializer(serializers.Serializer):
    booking_id = serializers.IntegerField()
    payment_type = serializers.ChoiceField(choices=['full', 'advance', 'balance'], required=False, default='full')
    amount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    redemption_tier_id = serializers.IntegerField(required=False)
    # A customer promo code for the whole booking: the server works out the discount and the amount charged.
    promo_code = serializers.CharField(max_length=40, required=False, allow_blank=True)

    def create(self, validated_data) -> InitiatePaymentRequest:
        return InitiatePaymentRequest(**validated_data)
