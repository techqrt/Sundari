from sunndari_apps.chatbot.tools.validation import ToolError


def call_view(function, request_object):
    """Runs one of Sundari's own views and returns its `data`. A refusal (artist not found, not visible, not yours) becomes a
    ToolError whose text is the view's own message without its prefix."""
    response = function(request_object)
    if response.status_code >= 400:
        message = str((response.data or {}).get('message', 'Not available'))
        raise ToolError(message.replace('Value Error ', '').strip()[:160] or 'Not available')
    return response.data.get('data')


def clip(value, limit: int):
    """Free text written by an artist is cut short before the model sees it (less to carry, less room for tricks)."""
    text = ' '.join(str(value or '').split())
    return text if len(text) <= limit else text[:limit].rstrip() + '…'


def number(value):
    """A money or rating string as a number, or None."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def request_with(request_object, ctx):
    """The views read the signed-in user and the address from attributes the API layer normally sets on the request object."""
    request_object.user_id = ctx.user_id
    request_object.present_url = ctx.present_url or ''        # a list view builds its next-page link from it
    return request_object
