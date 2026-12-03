from rest_framework import serializers
from sunndari_apps.artists.serializers.response.get.get_profile import ArtistProfileSerializer
from sunndari_apps.artists.serializers.response.get.get_package import PackageSerializer
from sunndari_apps.artists.serializers.response.get.get_portfolio import PortfolioSerializer
from sunndari_apps.artists.serializers.response.get.service_offering import ServiceOfferingSerializer
from sunndari_apps.artists.serializers.response.get.get_addon import AddOnSerializer
from sunndari_apps.artists.serializers.response.get_all.get_all_service_area import ServiceAreaSerializer
from sunndari_apps.customers.serializers.response.get.get_booking import BookingSalonAddressSerializer


class ArtistDetailSpecialitySerializer(serializers.Serializer):
    subCategoryId = serializers.IntegerField()
    name = serializers.CharField()


class ArtistDetailDataSerializer(serializers.Serializer):
    profile = ArtistProfileSerializer()
    packages = serializers.ListField(child=PackageSerializer())
    # Taken together from the active packages above, once each (capital letters ignored); empty when none names any
    makeupType = serializers.ListField(child=serializers.CharField(), required=False)
    brands = serializers.ListField(child=serializers.CharField(), required=False)
    # The services the artist marked as their specialities (live ones only)
    specialities = serializers.ListField(child=ArtistDetailSpecialitySerializer(), required=False)
    # Only items an admin approved
    portfolio = serializers.ListField(child=PortfolioSerializer())
    services = serializers.ListField(child=ServiceOfferingSerializer())
    addOns = serializers.ListField(child=AddOnSerializer(), required=False)
    serviceAreas = serializers.ListField(child=ServiceAreaSerializer(), required=False)
    # The artist's active salons: what the customer chooses from (as salon_address_id) for an In-Salon booking
    salonAddresses = serializers.ListField(child=BookingSalonAddressSerializer(), required=False)


class ArtistDetailResponseSerializer(serializers.Serializer):
    data = ArtistDetailDataSerializer()
