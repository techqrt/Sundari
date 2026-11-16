from rest_framework import status
from rest_framework.response import Response

from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.customers.availability import day_availability, parse_addon_ids
from sunndari_apps.customers.dataclasses.request.get.check_availability import CheckAvailabilityRequest
from sunndari_apps.customers.serializers.response.get.check_availability import AvailabilityResponseSerializer
from sunndari.constants import Constants


class CheckAvailabilityView:
    def __init__(self):
        self.data_get = Constants.data_get

    @Common(response_handler=AvailabilityResponseSerializer).exception_handler
    def get_extract(self, params: CheckAvailabilityRequest):
        artist = ArtistProfile.objects.filter(
            ArtistProfile.public_filter(), artist_id=params.artist_id,
        ).first()
        if not artist:
            raise ValueError(Constants.artist_not_found)

        data = day_availability(
            artist, params.booking_date, package_id=params.package_id,
            addon_ids=parse_addon_ids(params.addon_ids), location_type_id=params.location_type_id,
        )
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message=self.data_get, data=data),
            # Availability changes with every booking, so no cache may keep an old answer.
            headers={'Cache-Control': 'no-store'},
        )
