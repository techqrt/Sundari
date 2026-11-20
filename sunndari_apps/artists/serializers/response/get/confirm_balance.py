from rest_framework import serializers
from sunndari_apps.customers.serializers.response.get.get_booking import BookingPaymentSummarySerializer


class ConfirmBalanceDataSerializer(serializers.Serializer):
    paymentStatus = serializers.ChoiceField(choices=['paid', 'partially_paid', 'unpaid', 'refunded'])
    paymentSummary = BookingPaymentSummarySerializer()


class ConfirmBalanceResponseSerializer(serializers.Serializer):
    data = ConfirmBalanceDataSerializer()
