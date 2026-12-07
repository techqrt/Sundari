from dataclasses import dataclass


@dataclass
class ArtistDetailRequest:
    artist_id: int
    # False for a lookup that is not a customer viewing the artist's page (the assistant), so it does not count as a profile view.
    record_view: bool = True
