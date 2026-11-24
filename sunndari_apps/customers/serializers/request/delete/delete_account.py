from rest_framework import serializers
from drf_spectacular.utils import OpenApiParameter
from drf_spectacular.types import OpenApiTypes
from sunndari_apps.customers.dataclasses.request.delete.delete_account import DeleteCustomerAccountRequest


class DeleteCustomerAccountSerializer(serializers.Serializer):
    user_id = serializers.IntegerField()

    def create(self, validated_data) -> DeleteCustomerAccountRequest:
        # The signed-in user's own id is put on the request afterwards (user_id), so the id sent here is kept apart
        # as target_user_id and compared with it: an account can only be deleted by its owner.
        return DeleteCustomerAccountRequest(target_user_id=validated_data['user_id'])

    @staticmethod
    def get_parameters() -> list:
        return [OpenApiParameter(
            name='user_id', description='ID of your own user account (the user_id you received at login)',
            required=True, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY,
        )]
