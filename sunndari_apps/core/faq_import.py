"""Reads an FAQ Word document (.docx) into plain entries. Standard library only.

The layout it understands (both supplied documents follow it): a Title, some introduction lines, then Heading 1 lines naming a category,
and under each one a line "C-001  |  The question" followed by the answer in the paragraph(s) below. A final "Developer handover notes"
heading and what follows it is for developers and is not read. Nothing is reworded: the question and the answer are kept as written."""
import re
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass

W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
QUESTION_LINE = re.compile(r'^([A-Z])-(\d{3})\s*\|\s*(.+)$', re.DOTALL)
PREFIX = {'customer': 'C', 'artist': 'A'}
STOP_AT = 'developer handover'


class FaqDocumentError(Exception):
    """The document is not laid out the way the importer expects; `problems` lists every reason."""

    def __init__(self, problems):
        super().__init__('; '.join(problems))
        self.problems = problems


@dataclass
class FaqEntry:
    doc_id: str
    category: str
    question: str
    answer: str


def _paragraphs(path: str) -> list:
    """[(style, text)] for every paragraph. A line break inside a paragraph stays a line break."""
    try:
        with zipfile.ZipFile(path) as docx:
            body = ET.fromstring(docx.read('word/document.xml')).find(W + 'body')
    except FileNotFoundError:
        raise FaqDocumentError([f'{path} was not found'])
    except (OSError, zipfile.BadZipFile, KeyError, ET.ParseError):
        raise FaqDocumentError([f'{path} is not a readable Word (.docx) document'])
    found = []
    for paragraph in body.findall(W + 'p'):
        style = paragraph.find(f'{W}pPr/{W}pStyle')
        text = ''.join('\n' if node.tag == W + 'br' else '\t' if node.tag == W + 'tab' else (node.text or '')
                       for node in paragraph.iter() if node.tag in (W + 't', W + 'br', W + 'tab'))
        found.append((style.get(W + 'val') if style is not None else '', text))
    return found


def parse_faq_document(path: str, user_type: str, max_question: int = 500, max_category: int = 60) -> list:
    """The entries of one document, in document order. Raises FaqDocumentError, listing every problem, when anything looks wrong."""
    prefix, problems, entries, current, category = PREFIX[user_type], [], [], None, ''
    for style, text in _paragraphs(path):
        if style == 'Heading1':
            if text.strip().lower().startswith(STOP_AT):
                break
            category, current = text.strip(), None
            continue
        match = QUESTION_LINE.match(text.strip()) if style != 'Title' else None
        if match:
            if match.group(1) != prefix:
                problems.append(f'{match.group(1)}-{match.group(2)} does not belong in the {user_type} document (expected {prefix}-…)')
            current = {'id': f'{match.group(1)}-{match.group(2)}', 'category': category, 'question': match.group(3).strip(), 'answer': []}
            entries.append(current)
        elif current is not None and text.strip():
            current['answer'].append(text.strip())
    seen_ids, seen_questions, result = set(), set(), []
    for entry in entries:
        label = entry['id']
        if not entry['answer']:
            problems.append(f'{label} has no answer')
        if len(entry['question']) > max_question:
            problems.append(f'{label} has a question longer than {max_question} characters')
        if len(entry['category']) > max_category:
            problems.append(f'{label} has a category longer than {max_category} characters')
        if label in seen_ids:
            problems.append(f'{label} appears twice')
        if entry['question'].lower() in seen_questions:
            problems.append(f'{label} repeats an earlier question: {entry["question"]}')
        seen_ids.add(label)
        seen_questions.add(entry['question'].lower())
        result.append(FaqEntry(label, entry['category'], entry['question'], '\n'.join(entry['answer'])))
    if not entries:
        problems.append('no questions were found (expected lines like "C-001  |  Question")')
    if problems:
        raise FaqDocumentError(problems)
    return result
