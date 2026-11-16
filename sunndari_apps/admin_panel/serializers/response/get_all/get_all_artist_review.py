from rest_framework import serializers


class ArtistReviewQueueItemSerializer(serializers.Serializer):
    artistId = serializers.IntegerField()
    userId = serializers.IntegerField()
    bio = serializers.CharField(allow_null=True, allow_blank=True)
    yearsExperience = serializers.IntegerField()
    # The range the artist picked (0-1, 1-3, 3-5, 5-10, 10+); null until they pick one: then show yearsExperience
    experienceRange = serializers.ChoiceField(choices=['0-1', '1-3', '3-5', '5-10', '10+'], allow_null=True, required=False)
    city = serializers.CharField(allow_null=True, allow_blank=True)
    serviceRadiusKm = serializers.IntegerField()
    approvalStatusId = serializers.IntegerField(allow_null=True)
    submittedForReviewAt = serializers.DateTimeField(allow_null=True)
    createdAt = serializers.DateTimeField()


class ArtistReviewQueueGetAllSerializer(serializers.Serializer):
    data = serializers.ListField(child=ArtistReviewQueueItemSerializer())
    presentPage = serializers.IntegerField()
    totalPage = serializers.IntegerField()


class ArtistReviewQueueResponseGetAllSerializer(serializers.Serializer):
    data = ArtistReviewQueueGetAllSerializer()
