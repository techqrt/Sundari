from rest_framework import serializers


class ArtistProfileSerializer(serializers.Serializer):
    artistId = serializers.IntegerField()
    userId = serializers.IntegerField()
    profilePhotoUrl = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    coverPhotoUrl = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    displayName = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    instagramUrl = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    profileType = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    # Everything the artist works as: freelance, studio or both. profileType is the first of them.
    profileTypes = serializers.ListField(child=serializers.CharField(), required=False)
    specialities = serializers.ListField(child=serializers.IntegerField(), required=False)
    # Own-profile only (private): never part of the public subset.
    isAcceptingBookings = serializers.BooleanField(required=False)
    acceptingLockedByAdmin = serializers.BooleanField(required=False)
    registrationEligible = serializers.BooleanField(required=False)
    publicSlug = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    profileViewCount = serializers.IntegerField(required=False)
    agreementVersion = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    travelTimeBeforeMinutes = serializers.IntegerField(required=False)
    returnBufferMinutes = serializers.IntegerField(required=False)
    dateOfBirth = serializers.DateField(allow_null=True, required=False)
    bio = serializers.CharField(allow_null=True, allow_blank=True)
    yearsExperience = serializers.IntegerField()
    # The range the artist picked (0-1, 1-3, 3-5, 5-10, 10+); null until they pick one: then show yearsExperience
    experienceRange = serializers.ChoiceField(choices=['0-1', '1-3', '3-5', '5-10', '10+'], allow_null=True, required=False)
    city = serializers.CharField(allow_null=True, allow_blank=True)
    serviceRadiusKm = serializers.IntegerField()
    avgRating = serializers.DecimalField(max_digits=3, decimal_places=2)
    totalReviews = serializers.IntegerField()
    # Internal (own-profile only; omitted when another user views the artist)
    commissionRate = serializers.DecimalField(max_digits=5, decimal_places=2, required=False)
    approvalStatusId = serializers.IntegerField(allow_null=True, required=False)
    portfolioApprovalStatus = serializers.BooleanField(required=False)
    # Internal onboarding fields — not populated by cross-app views (e.g. customers'
    # get_artist_detail) that deliberately show a stripped-down profile of other artists.
    baseAddressId = serializers.IntegerField(allow_null=True, required=False)
    termsAcceptedAt = serializers.DateTimeField(allow_null=True, required=False)
    submittedForReviewAt = serializers.DateTimeField(allow_null=True, required=False)
    rejectionReason = serializers.CharField(allow_null=True, allow_blank=True, required=False)
    createdAt = serializers.DateTimeField()
    updatedAt = serializers.DateTimeField()


class ArtistProfileResponseSerializer(serializers.Serializer):
    data = ArtistProfileSerializer()
