from rest_framework import serializers


class BookingAddOnSerializer(serializers.Serializer):
    addOnId = serializers.IntegerField(allow_null=True)
    name = serializers.CharField()
    price = serializers.DecimalField(max_digits=10, decimal_places=2)
    durationMinutes = serializers.IntegerField()


class BookingAddressSerializer(serializers.Serializer):
    addressId = serializers.IntegerField()
    addressLine1 = serializers.CharField()
    addressLine2 = serializers.CharField(allow_null=True, allow_blank=True)
    city = serializers.CharField()
    pinCode = serializers.CharField()


class BookingSalonAddressSerializer(serializers.Serializer):
    salonAddressId = serializers.IntegerField()
    name = serializers.CharField()
    addressLine1 = serializers.CharField()
    addressLine2 = serializers.CharField(allow_null=True, allow_blank=True)
    city = serializers.CharField()
    pinCode = serializers.CharField()
    latitude = serializers.FloatField()
    longitude = serializers.FloatField()


class BookingCompletionProofSerializer(serializers.Serializer):
    uploadedAt = serializers.DateTimeField()
    url = serializers.CharField()


class BookingPaymentSummarySerializer(serializers.Serializer):
    totalAmount = serializers.DecimalField(max_digits=10, decimal_places=2)
    paymentOption = serializers.ChoiceField(choices=['full', 'advance'])
    advanceAmount = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True)   # the online part; null on a full-payment booking
    paidAmount = serializers.DecimalField(max_digits=10, decimal_places=2)                        # cash plus redeemed coins settled so far
    balanceDue = serializers.DecimalField(max_digits=10, decimal_places=2)                        # total minus paidAmount, never below 0
    balanceStatus = serializers.ChoiceField(choices=['received', 'not_received'], allow_null=True)  # the artist's answer about the rest


class BookingSerializer(serializers.Serializer):
    bookingId = serializers.IntegerField()
    customerId = serializers.IntegerField()
    artistId = serializers.IntegerField()
    subCategoryId = serializers.IntegerField()
    packageId = serializers.IntegerField()
    locationTypeId = serializers.IntegerField()
    addressId = serializers.IntegerField(allow_null=True)
    address = BookingAddressSerializer(allow_null=True, required=False)      # full address of the booking
    # The artist's photo of the finished service; null until uploaded. url is an authenticated route (send the Bearer header)
    completionProof = BookingCompletionProofSerializer(allow_null=True, required=False)
    # Worked out from the booking's payments: paid (money held), partially_paid (an advance booking with only its advance paid),
    # refunded (paid then fully refunded) or unpaid
    paymentStatus = serializers.ChoiceField(choices=['paid', 'partially_paid', 'unpaid', 'refunded'], required=False)
    paymentSummary = BookingPaymentSummarySerializer(required=False)
    # The text to show for the status; 'Completed and Payment Received' only when completed AND paid
    statusLabel = serializers.CharField(required=False)
    # In-Salon only: the artist's salon as saved when the booking was made (null for Home Visit / On-Site Event)
    salonAddress = BookingSalonAddressSerializer(allow_null=True, required=False)
    bookingDate = serializers.DateField()
    startTime = serializers.TimeField()
    endTime = serializers.TimeField()
    statusId = serializers.IntegerField()
    totalAmount = serializers.DecimalField(max_digits=10, decimal_places=2)
    # totalAmount = package + add-ons + travelFee (computed server-side at booking time). In CUSTOMER responses a promo code
    # (being paid with, or paid with) is already taken off it; originalAmount is then the price before the code.
    # The three fields below are customer responses only
    originalAmount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    discountAmount = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)   # "0.00" without a code
    promoCode = serializers.CharField(allow_null=True, required=False)   # send it again when retrying the payment
    travelFee = serializers.DecimalField(max_digits=8, decimal_places=2, required=False)
    visitGroup = serializers.CharField(allow_null=True, required=False)     # bookings sharing it are one visit: the travel fee is on one of them
    addOns = serializers.ListField(child=BookingAddOnSerializer(), required=False)
    # Artist-side only (never present in customer responses)
    platformFee = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    netAmount = serializers.DecimalField(max_digits=10, decimal_places=2, allow_null=True, required=False)
    travelMinutesBefore = serializers.IntegerField(allow_null=True, required=False)
    returnBufferMinutes = serializers.IntegerField(allow_null=True, required=False)
    notes = serializers.CharField(allow_null=True, allow_blank=True)
    cancelledBy = serializers.CharField(allow_null=True, allow_blank=True)
    cancellationReason = serializers.CharField(allow_null=True, allow_blank=True)
    expiresAt = serializers.DateTimeField(allow_null=True)
    onMyWayAt = serializers.DateTimeField(allow_null=True)
    arrivedAt = serializers.DateTimeField(allow_null=True)
    serviceStartedAt = serializers.DateTimeField(allow_null=True)
    serviceCompletedAt = serializers.DateTimeField(allow_null=True)
    createdAt = serializers.DateTimeField()
    updatedAt = serializers.DateTimeField()


class BookingResponseSerializer(serializers.Serializer):
    data = BookingSerializer()
