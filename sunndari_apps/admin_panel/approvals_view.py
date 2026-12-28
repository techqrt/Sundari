"""The Centralized Approval Management page of the Django admin. Listing only reads. Deciding is a POST per record that hands over to the type's
existing approval code (approval_actions.py). Only logged-in staff reach it (admin_view, which also enforces CSRF), each type is shown only
to staff who may view it, and a decision needs the right to change that type."""
from django.contrib import admin, messages
from django.contrib.admin.models import CHANGE, LogEntry
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from sunndari_apps.admin_panel import approval_actions
from sunndari_apps.admin_panel.approvals import SOURCES, STATUSES, listing, parse_filters, summary, visible_sources
from sunndari_apps.help_center.admin import sundari_admin_for

MODELS = {source.key: source.model for source in SOURCES}


def _page_number(raw) -> int:
    try:
        return max(int(raw), 1)
    except (TypeError, ValueError):
        return 1


def _back_query(data) -> str:
    """Where to return after a decision: the same filters and page, rebuilt from the known fields only (never a URL taken from the request)."""
    return parse_filters(data).query(_page_number(data.get('page')))


@require_GET
def approvals_page(request):
    filters = parse_filters(request.GET)
    page = _page_number(request.GET.get('page'))
    data = listing(request.user, filters, page)
    context = {**admin.site.each_context(request), 'title': 'Centralized Approval Management', 'filters': filters, 'statuses': STATUSES,
               'types': [(source.key, source.label) for source in visible_sources(request.user)],
               'summary': summary(request.user), 'query': filters.query(), 'back_query': filters.query(data['page']),
               'decidable': approval_actions.decidable_types(request.user), 'approvable': approval_actions.approvable_types(request.user), 'reason_required': approval_actions.REASON_REQUIRED,
               'note_limits': approval_actions.NOTE_LIMITS, 'takes_note': approval_actions.TAKES_NOTE, **data}
    return render(request, 'admin_panel/approvals.html', context)


@require_POST
def decide(request, type_key, record_id, action):
    if type_key not in approval_actions.ACTIONS or action not in approval_actions.VERB:
        raise Http404
    query = _back_query(request.POST)
    back = reverse('admin_approvals') + (f'?{query}' if query else '')
    if type_key not in approval_actions.decidable_types(request.user):
        messages.error(request, 'You do not have permission to decide this type of request.')
        return redirect(back)
    if action == 'approve' and type_key not in approval_actions.approvable_types(request.user):
        messages.error(request, 'Approving this also needs the permission to add the record it creates, which you do not have.')
        return redirect(back)
    acting_admin_id = None
    if approval_actions.ACTIONS[type_key].needs_app_admin:
        acting_admin = sundari_admin_for(request.user)
        if acting_admin is None:
            messages.error(request, 'Your staff account could not be matched to a Sundari admin (same email), so nothing was changed.')
            return redirect(back)
        acting_admin_id = acting_admin.user_id
    outcome = approval_actions.decide(type_key, action, record_id, acting_admin_id, request.POST.get('note', ''))
    if outcome.done:
        LogEntry.objects.log_actions(request.user.pk, MODELS[type_key].objects.filter(pk=record_id), CHANGE,
                                     f'Centralized approvals: {outcome.message}')
    (messages.success if outcome.done else messages.error)(request, outcome.message)
    return redirect(back)


approvals_page = admin.site.admin_view(approvals_page)
decide = admin.site.admin_view(decide)
