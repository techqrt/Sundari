import dataclasses
from datetime import date


@dataclasses.dataclass
class GetDaySlotsRequest:
    booking_date: date = None
    package_id: int = None
    addon_ids: str = ''
    location_type_id: int = None
    user_id: int = None
    present_url: str = None
