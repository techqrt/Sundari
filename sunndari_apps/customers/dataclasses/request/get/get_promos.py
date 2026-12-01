from dataclasses import dataclass


@dataclass
class GetPromosRequest:
    booking_id: int = None
    page_num: int = 1
    limit: int = 10
    present_url: str = None
    user_id: int = None
