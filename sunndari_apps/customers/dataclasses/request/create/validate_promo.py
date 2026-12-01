from dataclasses import dataclass


@dataclass
class ValidatePromoRequest:
    booking_id: int
    promo_code: str
    user_id: int = None
    present_url: str = None
