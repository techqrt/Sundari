import json
from django.core.paginator import Paginator
from django.db.models import Q
from rest_framework import status
from rest_framework.response import Response

from sunndari.constants import Constants
from sunndari_apps.common.common import Common
from sunndari_apps.common.utils import Utils
from sunndari_apps.core.models.faq import Faq


def _item(row: dict) -> dict:
    """Only what an app needs: nothing about who edited it, when, or whether it is switched on."""
    return {'faqId': row['faq_id'], 'category': row['category'], 'question': row['question'], 'answer': row['answer'], 'displayOrder': row['display_order']}


class FaqView:
    """What the Customer and the Artist app read. One engine for both: `user_type` says which app's endpoint was called, so each app
    can only ever see its own, active entries."""

    FIELDS = ('faq_id', 'category', 'question', 'answer', 'display_order')

    @Common().exception_handler
    def get_all_extract(self, params, user_type: str):
        entries = Faq.active_for(user_type)
        if params.search_key.strip():
            term = params.search_key.strip()
            entries = entries.filter(Q(question__icontains=term) | Q(answer__icontains=term) | Q(category__icontains=term))
        pages = Paginator(list(entries.values(*self.FIELDS)), per_page=params.limit)
        if pages.num_pages < params.page_num:
            raise ValueError('Page limit exceeded!')
        data = Utils.add_page_parameter(
            final_data=[_item(row) for row in pages.page(params.page_num)], page_num=params.page_num, total_page=pages.num_pages,
            present_url=params.present_url, next_page_required=pages.num_pages != params.page_num,
        )
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=json.loads(json.dumps(data, default=str))))

    @Common().exception_handler
    def get_extract(self, params, user_type: str):
        row = Faq.active_for(user_type).filter(faq_id=params.faq_id).values(*self.FIELDS).first()
        if row is None:
            raise ValueError(Constants.data_no_match)
        return Response(status=status.HTTP_200_OK, data=Utils.success_response_data(message=Constants.data_get, data=_item(row)))
