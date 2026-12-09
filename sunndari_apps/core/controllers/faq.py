from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.decorators import api_view, authentication_classes, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.common.swagger import SwaggerPage
from sunndari_apps.common.utils import Utils
from sunndari_apps.core.faq_requests import GetFaqSerializer, ListFaqsSerializer
from sunndari_apps.core.views.faq import FaqView

LIST_PARAMETERS = [
    OpenApiParameter(name='page_num', description='Page number', required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY),
    OpenApiParameter(name='limit', description=f'Entries per page (default and maximum {Configurations.pagination_max}, so one call returns the whole list)',
                     required=False, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY),
    OpenApiParameter(name='search_key', description='Only entries whose question, answer or category contains this text',
                     required=False, type=OpenApiTypes.STR, location=OpenApiParameter.QUERY),
]
ONE_PARAMETER = [OpenApiParameter(name='faq_id', required=True, type=OpenApiTypes.INT, location=OpenApiParameter.QUERY)]


def _invalid(serializer) -> Response:
    return Response(status=400, data=Utils.error_response_data(message=Constants.validation_error, error=[serializer.errors]))


def _list(request: Request, user_type: str) -> Response:
    # No SerializerValidations: that decorator reads request.user, and these endpoints are anonymous on purpose (a stray or expired
    # Authorization header is ignored).
    serializer = ListFaqsSerializer(data=request.query_params)
    if not serializer.is_valid():
        return _invalid(serializer)
    params = serializer.create(serializer.validated_data)
    params.present_url = request.build_absolute_uri()
    return FaqView().get_all_extract(params=params, user_type=user_type)


def _one(request: Request, user_type: str) -> Response:
    serializer = GetFaqSerializer(data=request.query_params)
    if not serializer.is_valid():
        return _invalid(serializer)
    return FaqView().get_extract(params=serializer.create(serializer.validated_data), user_type=user_type)


class CustomerFaqController:

    @extend_schema(
        description="The Customer app's FAQs: active entries only, in display order. Public (no login). category is the heading to show a question under.",
        parameters=LIST_PARAMETERS, responses=SwaggerPage.response(description='Customer FAQs'), tags=['Customer - FAQs'])
    @api_view(['GET'])
    @authentication_classes([])
    @permission_classes([AllowAny])
    def get_all_faqs(request: Request) -> Response:
        return _list(request, 'customer')

    @extend_schema(
        description='One Customer FAQ by id. Public (no login). An artist FAQ, an inactive one or an unknown id all give "No matching record found".',
        parameters=ONE_PARAMETER, responses=SwaggerPage.response(description='A Customer FAQ'), tags=['Customer - FAQs'])
    @api_view(['GET'])
    @authentication_classes([])
    @permission_classes([AllowAny])
    def get_faq(request: Request) -> Response:
        return _one(request, 'customer')


class ArtistFaqController:

    @extend_schema(
        description="The Artist app's FAQs: active entries only, in display order. Public (no login). category is the heading to show a question under.",
        parameters=LIST_PARAMETERS, responses=SwaggerPage.response(description='Artist FAQs'), tags=['Artist - FAQs'])
    @api_view(['GET'])
    @authentication_classes([])
    @permission_classes([AllowAny])
    def get_all_faqs(request: Request) -> Response:
        return _list(request, 'artist')

    @extend_schema(
        description='One Artist FAQ by id. Public (no login). A customer FAQ, an inactive one or an unknown id all give "No matching record found".',
        parameters=ONE_PARAMETER, responses=SwaggerPage.response(description='An Artist FAQ'), tags=['Artist - FAQs'])
    @api_view(['GET'])
    @authentication_classes([])
    @permission_classes([AllowAny])
    def get_faq(request: Request) -> Response:
        return _one(request, 'artist')
