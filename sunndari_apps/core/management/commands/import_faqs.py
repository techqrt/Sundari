from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError, connection, transaction

from sunndari_apps.core.faq_import import FaqDocumentError, parse_faq_document
from sunndari_apps.core.models import Faq

ORDER_STEP = 10         # gaps, so an entry can be slotted between two others in the admin


class Command(BaseCommand):
    help = (
        'Loads the Customer and Artist FAQ Word documents into the FAQ table. Every new entry is switched ON. The text is kept exactly '
        'as written; the heading becomes the category and the order of the document becomes the display order (in steps of 10). '
        'An entry that already exists (same app, same question) is left alone, so edits made in Django admin survive and the command '
        'is safe to run again. Nothing is deleted.'
    )

    def add_arguments(self, parser):
        parser.add_argument('--customer', metavar='FILE.docx', help='The Customer FAQ document')
        parser.add_argument('--artist', metavar='FILE.docx', help='The Artist FAQ document')
        parser.add_argument('--dry-run', action='store_true', help='Read and check the documents and report what would be added, without saving anything')

    def handle(self, *args, **options):
        if Faq._meta.db_table not in connection.introspection.table_names():
            raise CommandError('The FAQ table does not exist yet: run  python manage.py migrate  first.')
        documents = [(user_type, options[user_type]) for user_type in ('customer', 'artist') if options[user_type]]
        if not documents:
            raise CommandError('Give at least one document: --customer FILE.docx and/or --artist FILE.docx')
        parsed = []
        for user_type, path in documents:                  # read and check everything first: a bad file changes nothing
            try:
                parsed.append((user_type, parse_faq_document(path, user_type)))
            except FaqDocumentError as error:
                raise CommandError(f'{path}:\n  - ' + '\n  - '.join(error.problems))
        with transaction.atomic():
            for user_type, entries in parsed:
                self._load(user_type, entries, dry_run=options['dry_run'])

    def _load(self, user_type: str, entries: list, dry_run: bool) -> None:
        existing = {question.lower(): answer for question, answer in Faq.objects.filter(user_type=user_type).values_list('question', 'answer')}
        new, kept, different = [], 0, []
        for position, entry in enumerate(entries, start=1):
            if entry.question.lower() in existing:
                kept += 1
                if existing[entry.question.lower()] != entry.answer:
                    different.append(entry.doc_id)
                continue
            new.append(Faq(user_type=user_type, category=entry.category, question=entry.question, answer=entry.answer,
                           display_order=position * ORDER_STEP, is_active=True))
        if not dry_run:
            added = []
            for entry in new:
                try:
                    with transaction.atomic():                         # a savepoint: a question an editor added a moment ago is skipped, never a crash
                        entry.save()
                    added.append(entry)
                except IntegrityError:
                    kept += 1
            new = added
        verb = 'would be added' if dry_run else 'added'
        self.stdout.write(self.style.SUCCESS(
            f'{user_type}: {len(entries)} in the document; {len(new)} {verb} (live); {kept} already there and left unchanged.'))
        if different:
            self.stdout.write(self.style.WARNING(
                f'  {len(different)} existing {user_type} entries have a different answer in the document and were NOT changed: ' + ', '.join(different)))
