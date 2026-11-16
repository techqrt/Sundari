from rest_framework import serializers


class ArtistSearchResultSerializer(serializers.Serializer):
    artistId = serializers.IntegerField()
    name = serializers.CharField(allow_null=True, allow_blank=True)
    bio = serializers.CharField(allow_null=True, allow_blank=True)
    city = serializers.CharField(allow_null=True, allow_blank=True)
    yearsExperience = serializers.IntegerField()
    # The range the artist picked (0-1, 1-3, 3-5, 5-10, 10+); null until they pick one: then show yearsExperience
    experienceRange = serializers.ChoiceField(choices=['0-1', '1-3', '3-5', '5-10', '10+'], allow_null=True, required=False)
    avgRating = serializers.DecimalField(max_digits=3, decimal_places=2)
    totalReviews = serializers.IntegerField()
    startingPrice = serializers.DecimalField(max_digits=10, decimal_places=2)
