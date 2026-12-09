from dataclasses import dataclass
from rest_framework import serializers
from sunndari.config import Configurations


@dataclass
class ListFaqsRequest:
    page_num: int = 1
    limit: int = None
    search_key: str = ''
    present_url: str = ''


@dataclass
class GetFaqRequest:
    faq_id: int = None


class ListFaqsSerializer(serializers.Serializer):
    page_num = serializers.IntegerField(default=1, min_value=1)
    # A whole FAQ list fits one page by default, so a screen needs one call.
    limit = serializers.IntegerField(default=Configurations.pagination_max, min_value=1, max_value=Configurations.pagination_max)
    search_key = serializers.CharField(max_length=100, required=False, default='', allow_blank=True)

    def create(self, validated_data) -> ListFaqsRequest:
        return ListFaqsRequest(**validated_data)


class GetFaqSerializer(serializers.Serializer):
    faq_id = serializers.IntegerField(min_value=1, max_value=2 ** 31 - 1)

    def create(self, validated_data) -> GetFaqRequest:
        return GetFaqRequest(**validated_data)
