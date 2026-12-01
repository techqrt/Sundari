from rest_framework import serializers


class CustomerPromoQuoteSerializer(serializers.Serializer):
    promoCode = serializers.CharField()
    bookingId = serializers.IntegerField()
    totalAmount = serializers.DecimalField(max_digits=10, decimal_places=2)
    discountPercent = serializers.DecimalField(max_digits=5, decimal_places=2)
    discountAmount = serializers.DecimalField(max_digits=10, decimal_places=2)
    payableAmount = serializers.DecimalField(max_digits=10, decimal_places=2)
    currency = serializers.CharField()
    requiresPayment = serializers.BooleanField(help_text='False when the code covers the whole booking.')


class CustomerPromoQuoteResponseSerializer(serializers.Serializer):
    data = CustomerPromoQuoteSerializer()
