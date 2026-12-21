"""Every argument Gemini sends to a tool is checked here before any of Sundari's code runs: types, sizes, ranges, allowed values,
and no argument we did not declare. Gemini is not trusted to send well-formed or harmless values."""
import math
import re

_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


class ToolError(Exception):
    """The lookup cannot be done as asked. The text is shown to the model (not to the person), so it says what to change."""


def validate_args(schema: dict, args) -> dict:
    if not isinstance(args, dict):
        raise ToolError('The arguments must be an object.')
    properties = schema.get('properties', {})
    unknown = sorted(set(args) - set(properties))
    if unknown:
        raise ToolError(f'Unknown argument(s): {", ".join(map(str, unknown))}. Allowed: {", ".join(properties) or "none"}.')
    clean = {}
    for name, spec in properties.items():
        if name not in args or args[name] is None:
            if name in schema.get('required', []):
                raise ToolError(f'{name} is required.')
            continue
        clean[name] = _coerce(name, args[name], spec)
    return clean


def _coerce(name: str, value, spec: dict):
    kind = spec.get('type')
    if kind == 'string':
        if not isinstance(value, str):
            raise ToolError(f'{name} must be text.')
        text = _CONTROL.sub('', value).strip()
        if not text:
            raise ToolError(f'{name} must not be empty.')
        if len(text) > spec.get('maxLength', 200):
            raise ToolError(f'{name} is too long.')
        if 'enum' in spec and text not in spec['enum']:
            raise ToolError(f'{name} must be one of: {", ".join(spec["enum"])}.')
        return text
    if kind == 'integer':
        number = _number(name, value)
        if number != int(number):
            raise ToolError(f'{name} must be a whole number.')
        return _bounded(name, int(number), spec)
    if kind == 'number':
        return _bounded(name, float(_number(name, value)), spec)
    if kind == 'boolean':
        if not isinstance(value, bool):
            raise ToolError(f'{name} must be true or false.')
        return value
    if kind == 'array':
        if not isinstance(value, list):
            raise ToolError(f'{name} must be a list.')
        if not spec.get('minItems', 0) <= len(value) <= spec.get('maxItems', 10):
            raise ToolError(f'{name} must have between {spec.get("minItems", 0)} and {spec.get("maxItems", 10)} items.')
        items = [_coerce(name, item, spec.get('items', {'type': 'string'})) for item in value]
        if len(set(items)) != len(items):
            raise ToolError(f'{name} must not repeat a value.')
        return items
    raise ToolError(f'{name} has an unsupported type.')


def _number(name: str, value):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ToolError(f'{name} must be a number.')
    try:
        number = float(value)
    except ValueError:
        raise ToolError(f'{name} must be a number.')
    if not math.isfinite(number):
        raise ToolError(f'{name} must be a number.')
    return number


def _bounded(name: str, number, spec: dict):
    if 'minimum' in spec and number < spec['minimum']:
        raise ToolError(f'{name} must be at least {spec["minimum"]}.')
    if 'maximum' in spec and number > spec['maximum']:
        raise ToolError(f'{name} must be at most {spec["maximum"]}.')
    return number
