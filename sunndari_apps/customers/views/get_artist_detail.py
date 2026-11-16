import json
from rest_framework import status
from rest_framework.response import Response

from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.artists.models.artist_profile import ArtistProfile
from sunndari_apps.artists.models.pricing_package import PricingPackage
from sunndari_apps.artists.models.package_inclusion import PackageInclusion
from sunndari_apps.artists.models.portfolio import Portfolio
from sunndari_apps.artists.models.addon import PackageAddOn
from sunndari_apps.artists.models.service_area import ArtistServiceArea
from sunndari_apps.artists.models.salon_address import ArtistSalonAddress
from sunndari_apps.customers.booking_extras import BookingExtras
from sunndari_apps.artists.models.artist_service_offering import ArtistServiceOffering
from sunndari_apps.artists.utils import ArtistsUtils
from sunndari_apps.customers.serializers.response.get.get_artist_detail import ArtistDetailResponseSerializer
from sunndari_apps.customers.dataclasses.request.get.get_artist_detail import ArtistDetailRequest
from sunndari_apps.core.models.service_sub_category import ServiceSubCategory
from sunndari.constants import Constants


class ArtistDetailView:
    def __init__(self):
        self.data_get = Constants.data_get

    @Common(response_handler=ArtistDetailResponseSerializer).exception_handler
    def get_extract(self, params: ArtistDetailRequest):
        profile_dict = ArtistProfile.objects.filter(
            ArtistProfile.public_filter(), artist_id=params.artist_id,
        ).values(
            'artist_id', 'user_id', 'display_name', 'instagram_url', 'profile_type', 'profile_types', 'is_accepting_bookings', 'bio',
            'years_experience', 'experience_range', 'city', 'service_radius_km', 'avg_rating', 'total_reviews',
            'commission_rate', 'approval_status_id', 'created_at', 'updated_at',
        ).first()
        if not profile_dict:
            raise ValueError(Constants.artist_not_found)

        profile_data = json.loads(ArtistsUtils(entity='profile').mapper([profile_dict]))[0]

        packages_raw = list(PricingPackage.objects.filter(
            artist_id=params.artist_id, is_active=True, **ServiceSubCategory.live_filter('sub_category__'),
        ).values(
            'package_id', 'artist_id', 'sub_category_id', 'name',
            'price', 'duration_minutes', 'description', 'makeup_type', 'brands', 'product_details', 'photo',
            'is_active', 'created_at', 'updated_at',
        ))
        packages_data = ArtistsUtils.map_packages(packages_raw, params.present_url)
        for i, pkg in enumerate(packages_raw):
            inclusions_raw = PackageInclusion.get_for_package(package_id=pkg['package_id'])
            packages_data[i]['inclusions'] = json.loads(ArtistsUtils(entity='inclusion').mapper(inclusions_raw))

        portfolio_raw = list(Portfolio.objects.filter(
            artist_id=params.artist_id, is_active=True, is_work_sample=False, processing_status='ready',
        ).order_by('sort_order', 'portfolio_id').values(
            'portfolio_id', 'artist_id', 'file', 'media_type', 'sub_category_id',
            'caption', 'approval_status_id', 'is_active', 'created_at', 'updated_at',
            'poster', 'duration_seconds', 'processing_status',
        ))
        portfolio_data = json.loads(ArtistsUtils(entity='portfolio').mapper(portfolio_raw))

        services_raw = list(ArtistServiceOffering.objects.filter(
            artist_id=params.artist_id, is_active=True, **ServiceSubCategory.live_filter('sub_category__'),
        ).values(
            'offering_id', 'artist_id', 'sub_category_id',
            'custom_price', 'custom_duration_minutes', 'is_active', 'created_at',
        ))
        services_data = json.loads(ArtistsUtils(entity='service_offering').mapper(services_raw))

        addons_data = ArtistsUtils.map_addons(
            PackageAddOn.get_all(artist_id=params.artist_id, only_active=True)
        )
        areas_data = json.loads(ArtistsUtils(entity='service_area').mapper(
            ArtistServiceArea.get_all(artist_id=params.artist_id, only_active=True)
        ))

        # The salons a customer can choose for an In-Salon booking: the artist's active ones, oldest first, in the same
        # shape a booking later returns them in.
        salons_data = [
            BookingExtras.salon_from_snapshot(salon) for salon in ArtistSalonAddress.get_all_active(params.artist_id)
        ]

        ArtistProfile.record_view(artist_id=params.artist_id)

        data = {
            'profile': profile_data,
            'packages': packages_data,
            'portfolio': portfolio_data,
            'services': services_data,
            'addOns': addons_data,
            'serviceAreas': areas_data,
            'salonAddresses': salons_data,
        }
        return Response(
            status=status.HTTP_200_OK,
            data=Utils.success_response_data(message=self.data_get, data=data)
        )
