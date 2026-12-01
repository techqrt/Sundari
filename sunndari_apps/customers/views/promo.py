from django.core.paginator import Paginator
from rest_framework import status
from rest_framework.response import Response

from sunndari.config import Configurations
from sunndari.constants import Constants
from sunndari_apps.artists.models.promo_code import PromoCode
from sunndari_apps.authentication.models import User
from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.customers.models.booking import Booking
from sunndari_apps.customers.promo import BookingPromo
from sunndari_apps.customers.serializers.response.get.promo_quote import CustomerPromoQuoteResponseSerializer
from sunndari_apps.customers.serializers.response.get_all.promos import PromosResponseGetAllSerializer


def _money(value) -> str:
    return f'{value:.2f}'


class CustomerPromoView:
    """Read-only: what a promo code would do for a customer's booking, and which codes the customer can use. Nothing is
    recorded; a code is reserved only when the payment is started (and counted as used only when it is paid)."""

    @staticmethod
    def _require_customer(user_id: int) -> None:
        if not User.objects.filter(user_id=user_id, role='customer', is_active=True).exists():
            raise ValueError(Constants.user_not_found)

    @Common(response_handler=CustomerPromoQuoteResponseSerializer).exception_handler
    def validate_extract(self, params):
        self._require_customer(params.user_id)
        quote = BookingPromo.quote(params.booking_id, params.user_id, params.promo_code)
        data = {
            'promoCode': quote['promo'].code,
            'bookingId': params.booking_id,
            'totalAmount': _money(quote['total']),
            'discountPercent': _money(quote['discount_percent']),
            'discountAmount': _money(quote['discount']),
            'payableAmount': _money(quote['payable']),
            'currency': Configurations.razorpay_currency,
            'requiresPayment': quote['payable'] > 0,
        }
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.promo_applied, data=data))

    @Common(response_handler=PromosResponseGetAllSerializer).exception_handler
    def get_all_extract(self, params):
        """The codes an admin has listed for customers ('show in app') that this customer can use right now. With a
        booking_id, only the codes that apply to that booking, each with its discount and payable amount; a booking that
        cannot take a promo at all (see BookingPromo.quote) simply has none."""
        self._require_customer(params.user_id)
        if params.booking_id is not None and not Booking.objects.filter(
            booking_id=params.booking_id, customer_id=params.user_id,
        ).exists():
            raise ValueError(Constants.booking_not_found)
        rows = []
        listed = PromoCode.objects.filter(audience='customer', is_active=True, show_in_app=True).order_by('-discount_percent', 'code')
        for promo in listed:
            try:
                PromoCode.find_usable(promo.code, 'customer', customer_id=params.user_id, except_booking_id=params.booking_id)
                quote = BookingPromo.quote(params.booking_id, params.user_id, promo.code) if params.booking_id is not None else None
            except ValueError:
                continue
            row = {
                'promoCode': promo.code, 'discountPercent': _money(promo.discount_percent),
                'validFrom': promo.valid_from, 'validUntil': promo.valid_until,
            }
            if quote is not None:
                row.update({
                    'totalAmount': _money(quote['total']), 'discountAmount': _money(quote['discount']),
                    'payableAmount': _money(quote['payable']),
                })
            rows.append(row)
        pages = Paginator(rows, per_page=params.limit)
        if pages.num_pages < params.page_num:
            raise ValueError('Page limit exceeded!')
        data = Utils.add_page_parameter(
            final_data=list(pages.page(params.page_num)),
            page_num=params.page_num,
            total_page=pages.num_pages,
            present_url=params.present_url,
            next_page_required=pages.num_pages != params.page_num,
        )
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=data))
