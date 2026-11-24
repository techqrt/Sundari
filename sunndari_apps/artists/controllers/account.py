from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.artists.serializers.request.delete.delete_account import DeleteAccountSerializer
from sunndari_apps.artists.views.account import ArtistAccountView


class ArtistAccountController:

    @extend_schema(
        description=(
            'Delete your own artist account. The account is switched off, not erased: you can no longer log in, '
            'customers no longer see you or book you, and your bookings, reviews and payments keep their history. '
            'user_id must be your own (another id returns "You can only delete your own account"). The account '
            'cannot be deleted while a paid, confirmed or in-progress booking is still open.'
        ),
        parameters=DeleteAccountSerializer.get_parameters(),
        responses=SwaggerPage.response(description='Account deleted successfully'),
        tags=['Artists - Account'],
    )
    @api_view(['DELETE'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=DeleteAccountSerializer).validate
    def delete_account(request: Request) -> Response:
        return ArtistAccountView().delete_extract(params=request.params)
