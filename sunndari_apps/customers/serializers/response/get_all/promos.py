from rest_framework import serializers


class PromoListItemSerializer(serializers.Serializer):
    promoCode = serializers.CharField()
    discountPercent = serializers.DecimalField(max_digits=5, decimal_places=2)
    validFrom = serializers.DateTimeField(allow_null=True)
    validUntil = serializers.DateTimeField(allow_null=True)
    totalAmount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, help_text='Only with booking_id.')
    discountAmount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, help_text='Only with booking_id.')
    payableAmount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False, help_text='Only with booking_id.')


class PromosGetAllSerializer(serializers.Serializer):
    data = serializers.ListField(child=PromoListItemSerializer())
    presentPage = serializers.IntegerField()
    totalPage = serializers.IntegerField()


class PromosResponseGetAllSerializer(serializers.Serializer):
    data = PromosGetAllSerializer()
