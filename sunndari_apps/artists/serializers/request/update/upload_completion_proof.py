from rest_framework import serializers
from sunndari_apps.artists.dataclasses.request.update.upload_completion_proof import UploadCompletionProofRequest


class UploadCompletionProofSerializer(serializers.Serializer):
    """Multipart: `booking_id` plus the picture in the `photo` file field."""
    booking_id = serializers.IntegerField()

    def create(self, validated_data) -> UploadCompletionProofRequest:
        return UploadCompletionProofRequest(**validated_data)
