from django.core.management.base import BaseCommand

from sunndari_apps.chatbot.faq_drafts import DRAFTS
from sunndari_apps.chatbot.models import ChatbotFaq


class Command(BaseCommand):
    help = (
        'Creates the starter FAQ entries of the AI assistant as DRAFTS (switched off). Existing entries are never changed, so an edit '
        'made in Django admin is safe. Nothing reaches a customer until an admin reads an entry and switches it on.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--audience', choices=sorted(DRAFTS), help='Only this audience (default: all that have drafts)')

    def handle(self, *args, **options):
        created = kept = 0
        for audience, entries in DRAFTS.items():
            if options.get('audience') and options['audience'] != audience:
                continue
            for order, (topic, title, answer) in enumerate(entries, start=1):
                _, was_created = ChatbotFaq.objects.get_or_create(
                    audience=audience, topic=topic, defaults={'title': title, 'answer': answer, 'is_active': False, 'sort_order': order})
                created += was_created
                kept += not was_created
        self.stdout.write(self.style.SUCCESS(f'FAQ drafts created: {created}; already there (left unchanged): {kept}. All new entries are switched off.'))
