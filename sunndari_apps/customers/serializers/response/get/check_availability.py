from rest_framework import serializers


class BookedRangeSerializer(serializers.Serializer):
    startTime = serializers.TimeField()
    endTime = serializers.TimeField()


class WorkingWindowSerializer(serializers.Serializer):
    startTime = serializers.TimeField()
    endTime = serializers.TimeField()
    locationTypeId = serializers.IntegerField(allow_null=True)


class AvailabilitySerializer(serializers.Serializer):
    artistId = serializers.IntegerField()
    bookingDate = serializers.DateField()
    dayOfWeek = serializers.IntegerField()
    isBlocked = serializers.BooleanField()
    workingWindow = WorkingWindowSerializer(allow_null=True)
    bookedRanges = serializers.ListField(child=BookedRangeSerializer())
    blockedRanges = serializers.ListField(child=BookedRangeSerializer(), required=False)
    bufferBeforeMinutes = serializers.IntegerField(required=False)
    bufferAfterMinutes = serializers.IntegerField(required=False)
    # The gap between start times (30). A service can be longer: it occupies several steps.
    slotIntervalMinutes = serializers.IntegerField(required=False)
    # The length the list was built for: the package (plus add-ons), or one step when no package was given
    durationMinutes = serializers.IntegerField(required=False)
    # Every start time that can be booked right now, worked out by the server with the rules booking itself uses. Show
    # these; do not work out your own.
    availableSlots = serializers.ListField(child=BookedRangeSerializer(), required=False)
    serverTime = serializers.DateTimeField(required=False)


class AvailabilityResponseSerializer(serializers.Serializer):
    data = AvailabilitySerializer()
