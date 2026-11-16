from dataclasses import dataclass
from datetime import date


@dataclass
class CheckAvailabilityRequest:
    artist_id: int
    booking_date: date
    package_id: int = None
    addon_ids: str = ''
    location_type_id: int = None
