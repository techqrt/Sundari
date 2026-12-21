"""The assistant's tools: the only way it can read Sundari data. Each tool validates what Gemini asked for, calls code Sundari already
has (the same views the apps use, so every visibility and approval rule applies), and hands back a short, allow-listed result for
the model plus, for the app, a card built by the backend. Gemini never touches the database and never builds a card."""
import json
import logging
from dataclasses import dataclass, field
from typing import Callable

from sunndari.config import Configurations
from sunndari_apps.chatbot.tools.validation import ToolError, validate_args

logger = logging.getLogger(__name__)

MAX_CARDS = 3
MAX_ACTIONS = 4
MAX_STATE_IDS = 10


@dataclass
class ToolContext:
    user_id: int
    role: str
    present_url: str = None         # the address the app used, so photo links come back absolute
    location: object = None         # the customer's CustomerLocation (city + where it came from), None when unknown; customers only


@dataclass
class ToolResult:
    data: dict                      # what the model sees
    card: dict = None               # what the app shows (built here, never by the model)
    actions: list = field(default_factory=list)
    state: dict = field(default_factory=dict)       # what to remember for the next message
    is_error: bool = False


@dataclass
class Tool:
    name: str
    description: str
    schema: Callable[[], dict]      # a function, because some allowed values (FAQ topics) come from the database
    handler: Callable
    available: Callable[[ToolContext], bool] = lambda ctx: True


def tools_for(role: str) -> list:
    from sunndari_apps.chatbot.tools import artist_self, artists, availability, bookings, platform
    if role == 'customer':
        return [*artists.TOOLS, *availability.TOOLS, *bookings.TOOLS, platform.tool_for('customer')]
    if role == 'artist':
        return [*artist_self.TOOLS, platform.tool_for('artist')]
    return []


class ToolRunner:
    """Runs the tools Gemini asks for during one message, enforcing the limits, and collects what the app will show."""

    def __init__(self, role: str, ctx: ToolContext):
        self.ctx = ctx
        self.tools = [tool for tool in tools_for(role) if tool.available(ctx)]
        self.by_name = {tool.name: tool for tool in self.tools}
        self.calls = 0
        self.results = []

    def declarations(self) -> list:
        return [{'type': 'function', 'name': t.name, 'description': t.description, 'parameters': t.schema()} for t in self.tools]

    def __call__(self, name: str, arguments) -> tuple:
        """(what to tell the model, whether it is an error). Never raises: a bad request becomes a message the model can act on."""
        self.calls += 1
        if self.calls > Configurations.chatbot_max_tool_calls:
            return {'error': 'Too many lookups for one message. Answer with what you already have.'}, True
        tool = self.by_name.get(name)
        if tool is None:
            return {'error': f'There is no tool called {str(name)[:40]}. Available: {", ".join(self.by_name)}.'}, True
        try:
            result = tool.handler(self.ctx, validate_args(tool.schema(), arguments))
        except ToolError as error:
            return {'error': str(error)}, True
        except Exception:
            logger.exception('Assistant tool %s failed', tool.name)
            return {'error': 'That lookup failed. Tell the person you could not look it up right now.'}, True
        if len(json.dumps(result.data, ensure_ascii=False, default=str)) > Configurations.chatbot_tool_result_chars:
            return {'error': 'The result was too large. Ask for something narrower.'}, True
        self.results.append(result)
        return result.data, result.is_error

    def collected(self) -> tuple:
        """(cards, actions, state changes) of the lookups that worked. One card per kind (the latest), a few cards at most."""
        cards = {}
        actions, state = [], {}
        for result in self.results:
            if result.is_error:
                continue
            if result.card:
                cards.pop(result.card['type'], None)
                cards[result.card['type']] = result.card
            for action in result.actions:
                if action not in actions:
                    actions.append(action)
            state.update(result.state)
        return list(cards.values())[-MAX_CARDS:], actions[:MAX_ACTIONS], state


def merge_state(old: dict, changes: dict) -> dict:
    """The saved conversation state after a message. Lists of ids stay short; nothing the person typed is kept except what a tool
    validated and echoed back."""
    merged = {**(old or {}), **changes}
    for key, value in list(merged.items()):
        if isinstance(value, list):
            merged[key] = value[:MAX_STATE_IDS]
    return merged
