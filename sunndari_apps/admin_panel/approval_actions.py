"""Deciding from the Centralized Approval Management page. Each type's decision is made by the code that already decides it for the admin
app, called as that code expects (an admin user, the record id and the note): nothing about what approving or rejecting does is
repeated here, so the checks, the history rows, the notifications and the refund stay exactly what they are.

A type is listed in ACTIONS only once it is wired up. A record is decided only while it is still waiting (it must be in the type's pending
list), so a stale page cannot approve what someone already decided, or reject what was approved."""
from dataclasses import dataclass
from typing import Callable

from sunndari_apps.admin_panel.approvals import SOURCES
from sunndari_apps.admin_panel.dataclasses.request.update.approve_artist import ApproveArtistRequest
from sunndari_apps.admin_panel.dataclasses.request.update.reject_artist import RejectArtistRequest
from sunndari_apps.admin_panel.dataclasses.request.update.verify_document import VerifyDocumentRequest
from sunndari_apps.admin_panel.views.artist_document import AdminArtistDocumentView
from sunndari_apps.admin_panel.views.brand import AdminBrandView
from rest_framework.response import Response
from sunndari_apps.artists.models import Portfolio
from sunndari_apps.artists.portfolio_review import review_portfolio_items
from sunndari_apps.core.brand_requests import DecideBrandRequestRequest
from sunndari_apps.admin_panel.views.artist_review import AdminArtistReviewView


@dataclass(frozen=True)
class Outcome:
    done: bool
    message: str


@dataclass(frozen=True)
class Decider:
    permission: str                    # the Django permission needed to decide this type
    approve: Callable                  # (admin_user_id, record_id, note) -> the existing view's Response
    reject: Callable
    reject_needs_reason: bool = False  # the admin API's own rule for this type, which its request serializer (not the view) enforces
    note_max: int = 1000               # the admin API's limit on the note or reason for this type
    approve_permission: str = None     # a further right that approving needs (it creates a record of another type)
    takes_note: bool = True            # whether this type's decision has anywhere to keep a note or reason
    needs_app_admin: bool = True       # whether the existing code acts as a Sundari admin user (portfolio review is the Django staff's own)


def _artist_approve(admin_user_id, artist_id, note):
    return AdminArtistReviewView().approve_extract(params=ApproveArtistRequest(artist_id=artist_id, message=note, user_id=admin_user_id))


def _artist_reject(admin_user_id, artist_id, note):
    return AdminArtistReviewView().reject_extract(params=RejectArtistRequest(artist_id=artist_id, reason=note or None, user_id=admin_user_id))


def _document_decision(decision):
    def decide_document(admin_user_id, document_id, note):
        return AdminArtistDocumentView().verify_extract(
            params=VerifyDocumentRequest(document_id=document_id, decision=decision, reason=note, user_id=admin_user_id))
    return decide_document


def _brand_decision(decision):
    def decide_brand(admin_user_id, request_id, note):
        return AdminBrandView().decide_extract(
            params=DecideBrandRequestRequest(request_id=request_id, decision=decision, note=note, user_id=admin_user_id))
    return decide_brand


def _portfolio_decision(name):
    """The portfolio admin's own review (artists/portfolio_review.py), the code behind its "Approve / Reject selected" actions: silent, no
    note, and a video that is not ready cannot be approved. It acts as the logged-in staff member, so the Django history shows them."""
    def decide_portfolio(admin_user_id, portfolio_id, note):
        item = Portfolio.objects.filter(pk=portfolio_id).first()
        result = review_portfolio_items([item] if item else [], name)
        if result.missing_status:
            return Response(status=400, data={'error': [f"The '{name}' approval status is missing; run the seed_core command."]})
        if result.unready:
            return Response(status=400, data={'error': ['This video is still being processed (or failed), so it cannot be approved yet']})
        if not result.changed:
            return Response(status=400, data={'error': [f'This item is already {name}']})
        return Response(status=200, data={})
    return decide_portfolio


ACTIONS = {
    'artist': Decider('artists.change_artistprofile', _artist_approve, _artist_reject),
    # A rejected document must say why (VerifyDocumentSerializer): the artist is told the reason.
    'document': Decider('artists.change_artistdocument', _document_decision('approved'), _document_decision('rejected'), reject_needs_reason=True),
    # Approving adds the brand to the list, so it also needs the right to add a brand. The note is optional and at most 300 characters.
    'brand': Decider('artists.change_brandrequest', _brand_decision('approved'), _brand_decision('rejected'), note_max=300,
                     approve_permission='core.add_brand'),
    # Silent, as the existing bulk action is: the artist is not told, and there is no note to keep.
    'portfolio': Decider('artists.change_portfolio', _portfolio_decision('approved'), _portfolio_decision('rejected'), takes_note=False,
                         needs_app_admin=False),
}
REASON_REQUIRED = {key for key, decider in ACTIONS.items() if decider.reject_needs_reason}
NOTE_LIMITS = {key: decider.note_max for key, decider in ACTIONS.items()}
TAKES_NOTE = {key for key, decider in ACTIONS.items() if decider.takes_note}
SOURCES_BY_KEY = {source.key: source for source in SOURCES}
VERB = {'approve': 'approved', 'reject': 'rejected'}


def decidable_types(user) -> set:
    return {key for key, decider in ACTIONS.items() if user.has_perm(decider.permission)}


def approvable_types(user) -> set:
    """The types this user may approve: deciding them at all, and any further right approving needs."""
    return {key for key in decidable_types(user) if not ACTIONS[key].approve_permission or user.has_perm(ACTIONS[key].approve_permission)}


def _refusal(response) -> str:
    errors = (response.data or {}).get('error') or []
    return str(errors[0]) if errors else str((response.data or {}).get('message') or 'Could not be decided')


def decide(type_key: str, action: str, record_id: int, admin_user_id: int, note: str = '') -> Outcome:
    decider = ACTIONS.get(type_key)
    if decider is None or action not in VERB:
        raise KeyError(f'{type_key}/{action}')
    source = SOURCES_BY_KEY[type_key]
    note = (note or '').strip() if decider.takes_note else ''
    if len(note) > decider.note_max:
        return Outcome(False, f'The note is too long ({len(note)} characters; the limit is {decider.note_max}). Nothing was changed.')
    if action == 'reject' and decider.reject_needs_reason and not note:
        return Outcome(False, f'A reason is required when rejecting a {source.label.lower()}. Nothing was changed.')
    if not source.pending().filter(pk=record_id).exists():
        return Outcome(False, f'{source.label} #{record_id} is not waiting for approval (already decided, or not found). Nothing was changed.')
    response = getattr(decider, action)(admin_user_id, record_id, note)
    if response.status_code != 200:
        return Outcome(False, f'{source.label} #{record_id} was not {VERB[action]}: {_refusal(response)}')
    return Outcome(True, f'{source.label} #{record_id} {VERB[action]}.')
