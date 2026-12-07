from sunndari_apps.chatbot.models import ChatbotFaq
from sunndari_apps.chatbot.tools import Tool, ToolResult
from sunndari_apps.chatbot.tools.validation import ToolError


def _schema(audience: str) -> dict:
    topics = ChatbotFaq.active_topics(audience)
    listing = '; '.join(f'{topic}: {title}' for topic, title in topics)
    return {'type': 'object', 'required': ['topic'], 'properties': {
        'topic': {'type': 'string', 'enum': [topic for topic, _ in topics], 'maxLength': 60, 'description': f'What to explain. Topics: {listing}'}}}


def get_platform_info(ctx, args) -> ToolResult:
    # The entry is looked up for the signed-in person's own audience, never the one a request names.
    entry = ChatbotFaq.get_active(ctx.role, args['topic'])
    if entry is None:
        raise ToolError('There is no approved information about that. Say you do not have it, and suggest the help section of the app.')
    return ToolResult(data={'topic': entry['topic'], 'title': entry['title'], 'answer': entry['answer']})


def tool_for(audience: str) -> Tool:
    return Tool('get_platform_info', 'How Sundari works: ' + ('booking, paying, cancelling, promo codes and other rules' if audience == 'customer' else
                'registering, going live, bookings, commission and other rules') + '. The only source for rules and policies; if it has nothing, say you do not know.',
                lambda: _schema(audience), get_platform_info, available=lambda ctx: bool(ChatbotFaq.active_topics(ctx.role)))
