from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.serializer_validations import SerializerValidations
from sunndari_apps.common.serializers.request.get_all import GetAllSerializer
from sunndari_apps.artists.serializers.request.get.get_booking import GetArtistBookingSerializer
from sunndari_apps.artists.serializers.request.update.update_booking_status import UpdateBookingStatusSerializer
from sunndari_apps.artists.serializers.request.update.on_my_way import OnMyWaySerializer
from sunndari_apps.artists.serializers.request.update.arrived import ArrivedSerializer
from sunndari_apps.artists.serializers.request.update.verify_start_pin import VerifyStartPinSerializer
from sunndari_apps.artists.serializers.request.update.verify_completion_pin import VerifyCompletionPinSerializer
from sunndari_apps.artists.serializers.request.update.request_completion_pin import RequestCompletionPinSerializer
from sunndari_apps.artists.serializers.request.update.confirm_balance import ConfirmBalanceSerializer
from sunndari_apps.artists.serializers.response.get.confirm_balance import ConfirmBalanceResponseSerializer
from sunndari_apps.artists.serializers.request.update.request_start_pin import RequestStartPinSerializer
from sunndari_apps.artists.serializers.request.update.upload_completion_proof import UploadCompletionProofSerializer
from sunndari_apps.customers.serializers.request.get.get_completion_proof import GetCompletionProofSerializer
from sunndari_apps.customers.views.completion_proof import CompletionProofView
from sunndari_apps.customers.serializers.response.get.get_booking import BookingResponseSerializer
from sunndari_apps.customers.serializers.response.get_all.get_all_booking import BookingResponseGetAllSerializer
from sunndari_apps.artists.views.booking import ArtistBookingView


class ArtistBookingController:

    @extend_schema(
        description="Get a single booking belonging to own artist profile. Optional filter_key=paymentStatus with filter_value paid|unpaid returns it only if it matches (otherwise 'booking not found').",
        parameters=GetArtistBookingSerializer.get_parameters(),
        responses=SwaggerPage.response(response=BookingResponseSerializer),
        tags=['Artists - Bookings'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetArtistBookingSerializer).validate
    def get_booking(request: Request) -> Response:
        return ArtistBookingView().get_extract(params=request.params)

    @extend_schema(
        description="List all bookings for own artist profile. filter_key=paymentStatus with filter_value=paid returns only paid bookings, filter_value=unpaid only unpaid ones.",
        parameters=SwaggerPage.get_all_parameters(),
        responses=SwaggerPage.response(response=BookingResponseGetAllSerializer),
        tags=['Artists - Bookings'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetAllSerializer).validate
    def get_all_bookings(request: Request) -> Response:
        return ArtistBookingView().get_all_extract(params=request.params)

    @extend_schema(
        description=(
            "Transition a booking's status. Valid moves: pending→confirmed/cancelled, "
            "confirmed→in_progress/cancelled, in_progress→completed/no_show."
        ),
        request=UpdateBookingStatusSerializer,
        responses=SwaggerPage.response(description='Booking status updated successfully'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=UpdateBookingStatusSerializer).validate
    def update_booking_status(request: Request) -> Response:
        return ArtistBookingView().update_status_extract(params=request.params)

    @extend_schema(
        description=(
            "Mark a confirmed booking as 'on the way'. Only allowed within 2 hours of the "
            "booking's scheduled start time."
        ),
        request=OnMyWaySerializer,
        responses=SwaggerPage.response(description='Marked as on the way'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=OnMyWaySerializer).validate
    def on_my_way(request: Request) -> Response:
        return ArtistBookingView().on_my_way_extract(params=request.params)

    @extend_schema(
        description=(
            "Confirm the artist has arrived. No Booking OTP is needed any more (booking_otp is "
            "optional and ignored). On success, generates the Start Service PIN for the customer."
        ),
        request=ArrivedSerializer,
        responses=SwaggerPage.response(description='Arrival confirmed'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=ArrivedSerializer).validate
    def arrived(request: Request) -> Response:
        return ArtistBookingView().arrived_extract(params=request.params)

    @extend_schema(
        description=(
            "The photo of the finished service (multipart: booking_id, photo). Take it with the camera while the service "
            "is in progress and upload it BEFORE tapping 'Complete service': completion_pin/request and completion_pin/verify "
            "are refused until a photo exists. Allowed only for your own booking while it is in progress; uploading again "
            "replaces the photo. The server stores it privately as a small image with no location or camera data (see "
            "profile/photo/upload for the accepted formats). The server cannot tell a camera shot from a gallery picture, "
            "so use the camera directly in the app. Booking responses show completionProof once it exists."
        ),
        request={'multipart/form-data': UploadCompletionProofSerializer},
        responses=SwaggerPage.response(description='Completion photo uploaded'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=UploadCompletionProofSerializer).validate
    def upload_completion_proof(request: Request) -> Response:
        return ArtistBookingView().upload_completion_proof_extract(params=request.params, photo=request.FILES.get('photo'))

    @extend_schema(
        description='The completion photo of one of your bookings (the image itself). Private: only you can open it, and the booking\'s customer.',
        parameters=GetCompletionProofSerializer.get_parameters(),
        responses={(200, 'image/webp'): bytes},
        tags=['Artists - Bookings'],
    )
    @api_view(['GET'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=GetCompletionProofSerializer).validate
    def get_completion_proof(request: Request) -> Response:
        return CompletionProofView().file_extract(params=request.params, as_artist=True)

    @extend_schema(
        description=(
            "In-Salon bookings only: the artist taps 'Start Service' once the customer is there. Generates the Start "
            "Service PIN and notifies the customer (who reads it via customers/bookings/start_pin/). The booking must "
            "be confirmed and within 2 hours of its start (or later, until it is missed). Calling it again re-sends the "
            "notification (same PIN), at most once a minute. The artist then enters the PIN with start_pin/verify. "
            "An In-Salon booking has no On My Way or Arrived step (both are refused); Home Visit and On-Site Event "
            "bookings keep on_my_way, arrived and the PIN from arrival, and are refused here."
        ),
        request=RequestStartPinSerializer,
        responses=SwaggerPage.response(description='Start Service PIN sent to the customer'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=RequestStartPinSerializer).validate
    def request_start_pin(request: Request) -> Response:
        return ArtistBookingView().request_start_pin_extract(params=request.params)

    @extend_schema(
        description=(
            "Verify the Start Service PIN shown to the customer. On success transitions "
            "the booking to 'in_progress'. The Completion PIN is issued later, by completion_pin/request."
        ),
        request=VerifyStartPinSerializer,
        responses=SwaggerPage.response(description='Service started'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=VerifyStartPinSerializer).validate
    def verify_start_pin(request: Request) -> Response:
        return ArtistBookingView().verify_start_pin_extract(params=request.params)

    @extend_schema(
        description=(
            "Advance-payment bookings only: at the end of the service, before completing it, the artist says whether the "
            "customer handed over the remaining amount. received=true (Yes) records it as a balance payment the artist "
            "declared (not verified by the payment gateway) and the customer's cashback follows; received=false (No) leaves "
            "it owed. Either answer lets the service be completed, and the Completion PIN cannot be requested or accepted "
            "before one is given. A No can later be changed to a Yes; a Yes is final. Asking again for the answer already "
            "given changes nothing. There is no amount to send: it is worked out on the server. The response is the "
            "booking's paymentStatus and paymentSummary after the answer."
        ),
        request=ConfirmBalanceSerializer,
        responses=SwaggerPage.response(response=ConfirmBalanceResponseSerializer),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=ConfirmBalanceSerializer).validate
    def confirm_balance(request: Request) -> Response:
        return ArtistBookingView().confirm_balance_extract(params=request.params)

    @extend_schema(
        description=(
            "The artist taps 'Complete service'. Generates the Completion PIN and notifies the customer "
            "(who reads it via customers/bookings/completion_pin/). Only for an in_progress booking. "
            "Calling it again re-sends the notification (same PIN), at most once a minute. "
            "The artist then enters the PIN with completion_pin/verify."
        ),
        request=RequestCompletionPinSerializer,
        responses=SwaggerPage.response(description='Completion PIN sent to the customer'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=RequestCompletionPinSerializer).validate
    def request_completion_pin(request: Request) -> Response:
        return ArtistBookingView().request_completion_pin_extract(params=request.params)

    @extend_schema(
        description=(
            "Verify the Completion PIN shown to the customer. On success transitions "
            "the booking to 'completed' and closes the booking's chat conversation."
        ),
        request=VerifyCompletionPinSerializer,
        responses=SwaggerPage.response(description='Service completed'),
        tags=['Artists - Bookings'],
    )
    @api_view(['PUT'])
    @permission_classes([IsAuthenticated])
    @SerializerValidations(serializer=VerifyCompletionPinSerializer).validate
    def verify_completion_pin(request: Request) -> Response:
        return ArtistBookingView().verify_completion_pin_extract(params=request.params)
